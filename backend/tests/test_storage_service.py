"""存储服务测试：三后端分发（local/db 实跑，s3 只钉 SigV4 纯函数）。

真实 S3 不联网：用 AWS 官方文档的 GET Object 示例向量钉 canonical request
与最终签名。local 后端目录用 tmp_path 覆盖 `ai_image_local_dir`。

跑法（需要 MySQL 测试库，同其它 DB 用例）：
    cd backend && python -m pytest tests/test_storage_service.py -v
"""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timezone
from urllib.parse import urlsplit

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.models.storage_object import StorageObject
from app.models.system_setting import SystemSetting
from app.services.storage import (
    S3Config,
    StorageConfigError,
    _s3_url,
    canonical_request,
    delete_object,
    effective_backend,
    open_object,
    save_object,
    sign_headers,
)


async def _read(stream) -> bytes:
    chunks: list[bytes] = []
    async for chunk in stream:
        chunks.append(chunk)
    return b"".join(chunks)


async def _set_setting(session, key: str, value: str) -> None:
    session.add(SystemSetting(key=key, value=value))
    await session.commit()


async def _object_count(session) -> int:
    return int(
        (await session.execute(select(func.count()).select_from(StorageObject))).scalar_one()
    )


@pytest.fixture
def local_dir(tmp_path, monkeypatch):
    """把 local 后端目录指到 tmp_path，避免写 /app/data。"""
    target = tmp_path / "objects"
    monkeypatch.setattr(get_settings(), "ai_image_local_dir", str(target))
    return target


# ---------------------------------------------------------------- 后端选择


async def test_effective_backend_defaults(session):
    assert await effective_backend("asset", session) == "db"
    assert await effective_backend("ai_image", session) == "local"


async def test_effective_backend_reads_settings(session):
    await _set_setting(session, "asset_storage_backend", "local")
    await _set_setting(session, "ai_image_storage_backend", "s3")
    assert await effective_backend("asset", session) == "local"
    assert await effective_backend("ai_image", session) == "s3"


async def test_effective_backend_illegal_value_falls_back_to_default(session):
    await _set_setting(session, "asset_storage_backend", "ftp")
    assert await effective_backend("asset", session) == "db"


async def test_effective_backend_unknown_kind_raises(session):
    # 项目 C 起 avatar 已是合法 kind（头像走统一存储层），未知值换一个真正不存在的
    with pytest.raises(ValueError):
        await effective_backend("no_such_kind", session)


# ---------------------------------------------------------------- local 后端


async def test_local_backend_roundtrip_and_delete(session, local_dir):
    await _set_setting(session, "ai_image_storage_backend", "local")
    data = b"\x89PNG\r\n\x1a\n" + b"payload" * 100

    obj = await save_object(
        session,
        data=data,
        mime="image/png",
        kind="ai_image",
        width=10,
        height=20,
        created_by=7,
    )

    assert obj.id is not None
    assert obj.source == "local"
    assert obj.storage_key
    assert obj.size_bytes == len(data)
    assert obj.sha256 == hashlib.sha256(data).hexdigest()
    assert obj.width == 10 and obj.height == 20 and obj.created_by == 7

    path = local_dir / obj.storage_key
    assert path.read_bytes() == data
    # 目录必须 0700（brief 明确要求）
    assert local_dir.stat().st_mode & 0o777 == 0o700

    assert await _read(open_object(session, obj)) == data

    await delete_object(session, obj)
    await session.flush()  # 模拟调用方 commit：让“删行”变异无法藏在未 flush 状态里
    assert not path.exists()
    # I-1 裁决：只删字节不删行（业务行删除不得让共享对象行消失）
    assert await session.get(StorageObject, obj.id) is not None
    assert await _object_count(session) == 1


async def test_local_backend_thumb_roundtrip_and_delete(session, local_dir):
    await _set_setting(session, "ai_image_storage_backend", "local")
    thumb = b"thumbnail-bytes" * 20

    obj = await save_object(
        session,
        data=b"original",
        mime="image/png",
        kind="ai_image",
        thumb=thumb,
        thumb_mime="image/webp",
    )

    assert obj.thumb_key
    assert obj.thumb_size_bytes == len(thumb)
    thumb_path = local_dir / obj.thumb_key
    assert thumb_path.read_bytes() == thumb
    assert await _read(open_object(session, obj, thumb=True)) == thumb

    await delete_object(session, obj)
    await session.flush()
    assert not thumb_path.exists()
    assert await session.get(StorageObject, obj.id) is not None
    assert await _object_count(session) == 1


async def test_local_backend_open_missing_file_raises(session, local_dir):
    await _set_setting(session, "ai_image_storage_backend", "local")
    obj = await save_object(
        session, data=b"gone", mime="image/png", kind="ai_image"
    )
    (local_dir / obj.storage_key).unlink()

    with pytest.raises(FileNotFoundError):
        await _read(open_object(session, obj))


async def test_open_thumb_without_thumb_key_raises(session):
    obj = await save_object(session, data=b"no-thumb", mime="text/plain", kind="asset")
    with pytest.raises(FileNotFoundError):
        await _read(open_object(session, obj, thumb=True))


# ---------------------------------------------------------------- db 后端


async def test_db_backend_roundtrip_and_delete(session):
    # asset 默认后端 = db
    data = b"hello storage " * 50

    obj = await save_object(session, data=data, mime="text/plain", kind="asset")

    assert obj.source == "db"
    assert obj.storage_key is None
    assert obj.content_b64 == base64.b64encode(data).decode("ascii")
    assert obj.size_bytes == len(data)
    assert await _read(open_object(session, obj)) == data

    await delete_object(session, obj)
    await session.flush()
    assert obj.content_b64 is None
    # 行保留（只删字节不删行），读取显式失败而不是悬空
    assert await session.get(StorageObject, obj.id) is not None
    assert await _object_count(session) == 1
    with pytest.raises(FileNotFoundError):
        await _read(open_object(session, obj))


async def test_db_backend_thumb_roundtrip_and_delete(session):
    thumb = b"tiny-thumb"

    obj = await save_object(
        session,
        data=b"original-db",
        mime="image/png",
        kind="asset",
        thumb=thumb,
        thumb_mime="image/webp",
    )

    assert obj.thumb_key and obj.thumb_key.startswith("row:")
    assert obj.thumb_size_bytes == len(thumb)
    assert await _read(open_object(session, obj, thumb=True)) == thumb

    thumb_row_id = int(obj.thumb_key.split(":", 1)[1])
    await delete_object(session, obj)
    await session.flush()
    # 缩略图行保留、字节置 NULL（I-1：thumb 行同理）
    thumb_row = await session.get(StorageObject, thumb_row_id)
    assert thumb_row is not None and thumb_row.content_b64 is None
    assert obj.content_b64 is None
    assert await _object_count(session) == 2
    with pytest.raises(FileNotFoundError):
        await _read(open_object(session, obj, thumb=True))


async def test_delete_tolerates_missing_local_files(session, local_dir):
    await _set_setting(session, "ai_image_storage_backend", "local")
    obj = await save_object(
        session,
        data=b"bytes",
        mime="image/png",
        kind="ai_image",
        thumb=b"thumb",
    )
    (local_dir / obj.storage_key).unlink()
    (local_dir / obj.thumb_key).unlink()

    await delete_object(session, obj)  # 缺失视为已删，不得抛
    assert await _object_count(session) == 1


async def test_delete_tolerates_missing_db_thumb_row(session):
    obj = await save_object(
        session, data=b"bytes", mime="image/png", kind="asset", thumb=b"thumb"
    )
    thumb_row = await _db_thumb_row_for_test(session, obj.thumb_key)
    await session.delete(thumb_row)
    await session.commit()

    await delete_object(session, obj)  # 缩略图行已删：缺失视为已删
    assert await _object_count(session) == 1


async def _db_thumb_row_for_test(session, thumb_key: str):
    row_id = int(thumb_key.split(":", 1)[1])
    return await session.get(StorageObject, row_id)


# ---------------------------------------------------------------- 去重


async def test_sha256_reuses_existing_row_same_source(session):
    data = b"same-bytes" * 10
    first = await save_object(session, data=data, mime="text/plain", kind="asset")
    second = await save_object(session, data=data, mime="text/plain", kind="asset")

    assert second.id == first.id
    assert await _object_count(session) == 1


async def test_dedupe_is_scoped_by_source(session, local_dir):
    data = b"shared-across-kinds"

    db_obj = await save_object(session, data=data, mime="text/plain", kind="asset")
    local_obj = await save_object(
        session, data=data, mime="text/plain", kind="ai_image"
    )

    assert db_obj.source == "db"
    assert local_obj.source == "local"
    assert db_obj.id != local_obj.id
    assert await _object_count(session) == 2


async def test_dedupe_backfills_missing_thumb(session, local_dir):
    """去重命中时若旧行没有缩略图，后续带 thumb 的写入必须补上。

    否则同一份内容永远拿不到缩略图（`thumb_key` 空 → `open_object(thumb=True)`
    直接报缺失）。
    """
    await _set_setting(session, "ai_image_storage_backend", "local")
    data = b"same-bytes-without-thumb-first"

    first = await save_object(session, data=data, mime="image/webp", kind="ai_image")
    assert first.thumb_key is None

    thumb = b"thumbnail-bytes" * 10
    second = await save_object(
        session,
        data=data,
        mime="image/webp",
        kind="ai_image",
        thumb=thumb,
        thumb_mime="image/webp",
    )

    assert second.id == first.id, "同字节必须复用同一对象行"
    assert second.thumb_key
    assert second.thumb_size_bytes == len(thumb)
    assert await _read(open_object(session, second, thumb=True)) == thumb
    assert await _object_count(session) == 1


async def test_shared_deduped_row_is_kept_after_delete(session):
    """I-1：去重共享行不得被业务删除连带删行（否则另一业务方 object_id 悬空）。"""
    data = b"shared-payload" * 10
    a = await save_object(session, data=data, mime="text/plain", kind="asset")
    b = await save_object(session, data=data, mime="text/plain", kind="asset")
    assert b.id == a.id  # 去重：两个业务方共享一行

    await delete_object(session, a)
    await session.flush()

    row = await session.get(StorageObject, a.id)
    assert row is not None, "只删字节不删行：共享对象行必须保留"
    assert row.content_b64 is None
    # 诚实边界：本任务不引入引用计数，无法在字节层区分“共享/独占”，
    # 因此共享行的字节同样被清空；另一引用读取显式失败而不是悬空。
    with pytest.raises(FileNotFoundError):
        await _read(open_object(session, b))


async def test_delete_one_object_keeps_other_source_readable(session, local_dir):
    """同一字节存两个 source（两行）：删其一不影响另一业务方读出字节。"""
    data = b"same-bytes-two-sources"
    db_obj = await save_object(session, data=data, mime="text/plain", kind="asset")
    local_obj = await save_object(
        session, data=data, mime="text/plain", kind="ai_image"
    )
    assert db_obj.id != local_obj.id

    await delete_object(session, db_obj)
    assert await _read(open_object(session, local_obj)) == data


# ---------------------------------------------------------------- 错误路径


async def test_unknown_source_raises(session):
    obj = StorageObject(source="ftp", mime="text/plain", sha256="0" * 64, size_bytes=0)
    session.add(obj)
    await session.commit()

    with pytest.raises(ValueError):
        await _read(open_object(session, obj))
    with pytest.raises(ValueError):
        await delete_object(session, obj)


async def test_s3_backend_without_config_raises_before_network(session):
    await _set_setting(session, "asset_storage_backend", "s3")
    with pytest.raises(StorageConfigError):
        await save_object(session, data=b"x", mime="text/plain", kind="asset")


# ---------------------------------------------------------------- SigV4（纯函数）

# AWS 官方示例：GET Object（Signature Version 4）
# https://docs.aws.amazon.com/AmazonS3/latest/API/sig-v4-header-based-auth.html
_AWS_EMPTY_SHA256 = (
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
)
_AWS_URL = "https://examplebucket.s3.amazonaws.com/test.txt"
_AWS_CANONICAL_REQUEST = (
    "GET\n"
    "/test.txt\n"
    "\n"
    "host:examplebucket.s3.amazonaws.com\n"
    "range:bytes=0-9\n"
    f"x-amz-content-sha256:{_AWS_EMPTY_SHA256}\n"
    "x-amz-date:20130524T000000Z\n"
    "\n"
    "host;range;x-amz-content-sha256;x-amz-date\n"
    f"{_AWS_EMPTY_SHA256}"
)


def test_canonical_request_matches_aws_example():
    headers = {
        "Host": "examplebucket.s3.amazonaws.com",
        "Range": "bytes=0-9",
        "x-amz-content-sha256": _AWS_EMPTY_SHA256,
        "x-amz-date": "20130524T000000Z",
    }
    canonical, signed = canonical_request(
        "GET", _AWS_URL, headers, _AWS_EMPTY_SHA256
    )
    assert signed == "host;range;x-amz-content-sha256;x-amz-date"
    assert canonical == _AWS_CANONICAL_REQUEST


def test_signature_matches_aws_example():
    headers = sign_headers(
        method="GET",
        url=_AWS_URL,
        payload=b"",
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        now=datetime(2013, 5, 24, tzinfo=timezone.utc),
        extra_headers={"Range": "bytes=0-9"},
    )
    assert headers["x-amz-date"] == "20130524T000000Z"
    assert headers["x-amz-content-sha256"] == _AWS_EMPTY_SHA256
    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 "
        "Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


def test_signature_changes_with_payload():
    kwargs = dict(
        method="PUT",
        url=_AWS_URL,
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        now=datetime(2013, 5, 24, tzinfo=timezone.utc),
    )
    a = sign_headers(payload=b"a", **kwargs)["Authorization"]
    b = sign_headers(payload=b"b", **kwargs)["Authorization"]
    assert a != b


def test_s3_url_encodes_key_once_and_canonical_uri_matches():
    """I-2：path_prefix 含空格/中文时只能编码一次，canonical URI 与发送 path 一致。"""
    cfg = S3Config(
        endpoint="https://oss.example.com",
        bucket="my-bucket",
        access_key="ak",
        secret_key="sk",
        region="cn-hangzhou",
        path_prefix="图片 目录",
    )
    key = f"{cfg.path_prefix}/图 1.png"
    url = _s3_url(cfg, key)
    path = urlsplit(url).path

    assert "%20" in path  # 空格被编码
    assert "%E5%9B%BE" in path  # “图”的 UTF-8 百分号编码
    assert "%25" not in path  # 没有把 % 再编码成 %25（双重编码）

    canonical, _ = canonical_request(
        "PUT",
        url,
        {"host": urlsplit(url).netloc, "x-amz-date": "20260101T000000Z"},
        "a" * 64,
    )
    # canonical request 第二行必须与真正发出的 path 逐字一致
    assert canonical.split("\n")[1] == path


def test_s3_config_repr_hides_secret():
    cfg = S3Config(
        endpoint="https://oss.example.com",
        bucket="b",
        access_key="ak",
        secret_key="super-secret-key",
    )
    assert "super-secret-key" not in repr(cfg)
    assert "ak" in repr(cfg)  # access key 非敏感，可出现在 repr


async def test_local_backend_uses_content_addressed_keys(session, local_dir):
    """local 后端采用 sha256 内容寻址键，并发写入不会产生多份孤立文件名。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    data = b"content-addressed-payload"
    thumb = b"content-addressed-thumb"
    expected_digest = hashlib.sha256(data).hexdigest()

    obj = await save_object(
        session,
        data=data,
        mime="image/png",
        kind="ai_image",
        thumb=thumb,
        thumb_mime="image/webp",
    )
    assert obj.storage_key == expected_digest
    assert obj.thumb_key == f"{expected_digest}.thumb"
    assert (local_dir / expected_digest).read_bytes() == data
    assert (local_dir / f"{expected_digest}.thumb").read_bytes() == thumb


async def test_db_backend_thumb_dedupes_and_handles_self_hash(session):
    """db 后端缩略图按内容去重，且缩略图与原图同字节时直接自引用而不撞唯一键。"""
    thumb = b"shared-db-thumb"
    a = await save_object(
        session, data=b"origin-a", mime="image/png", kind="asset",
        thumb=thumb, thumb_mime="image/png",
    )
    b = await save_object(
        session, data=b"origin-b", mime="image/png", kind="asset",
        thumb=thumb, thumb_mime="image/png",
    )
    assert a.thumb_key == b.thumb_key
    assert await _object_count(session) == 3  # origin-a, origin-b, shared thumb

    same = await save_object(
        session, data=b"same-as-thumb", mime="image/png", kind="asset",
        thumb=b"same-as-thumb", thumb_mime="image/png",
    )
    assert same.thumb_key == f"row:{same.id}"
    assert await _read(open_object(session, same, thumb=True)) == b"same-as-thumb"


async def test_save_object_recovers_from_concurrent_integrity_error(session, monkeypatch):
    """并发插入撞 (source, sha256) 唯一约束时，回查胜出者并返回同一行。"""
    import app.services.storage as storage_mod

    data = b"concurrent-race-bytes"
    winner = await save_object(session, data=data, mime="text/plain", kind="asset")
    await session.commit()

    real_query = storage_mod._query_existing_for_update
    calls = 0

    async def miss_first_time(sess, backend, digest):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None  # 模拟并发事务尚未看到彼此时的首次未命中
        return await real_query(sess, backend, digest)

    monkeypatch.setattr(storage_mod, "_query_existing_for_update", miss_first_time)

    second = await save_object(session, data=data, mime="text/plain", kind="asset")
    assert second.id == winner.id
    assert calls >= 2
    assert await _object_count(session) == 1


async def test_save_object_recovers_in_non_autocommit_session_savepoint(session, monkeypatch):
    """生产 SessionLocal（非 autocommit）并发撞唯一约束时，SAVEPOINT 回滚且不破坏外层事务。"""
    import app.services.storage as storage_mod
    from app.db import SessionLocal

    data = b"concurrent-savepoint-race"
    async with SessionLocal() as s1:
        winner = await save_object(s1, data=data, mime="text/plain", kind="asset")
        await s1.commit()
        winner_id = winner.id

    real_query = storage_mod._query_existing_for_update
    calls = 0

    async def miss_first_time(sess, backend, digest):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return await real_query(sess, backend, digest)

    monkeypatch.setattr(storage_mod, "_query_existing_for_update", miss_first_time)

    async with SessionLocal() as s2:
        # 同一事务内预先写入一行系统设置，确保 SAVEPOINT 回滚不会丢掉外层事务
        s2.add(SystemSetting(key="savepoint_probe", value="1"))
        second = await save_object(s2, data=data, mime="text/plain", kind="asset")
        assert second.id == winner_id
        await s2.commit()

    async with SessionLocal() as s3:
        assert (await s3.get(SystemSetting, "savepoint_probe")) is not None
        assert await _object_count(s3) == 1


async def test_s3_backend_restores_missing_object_and_reports_presence(session, monkeypatch):
    """回归 F2：s3 后端 HEAD 返回 404 时 object_bytes_present 返回 False 且 save_object 触发覆盖写恢复。"""
    import app.services.storage as storage_mod
    from app.services.storage import object_bytes_present

    await _set_setting(session, "asset_storage_backend", "s3")
    await _set_setting(session, "storage_s3_endpoint", "https://s3.example.com")
    await _set_setting(session, "storage_s3_bucket", "bkt")
    await _set_setting(session, "storage_s3_access_key_enc", "enc_ak")
    await _set_setting(session, "storage_s3_secret_key_enc", "enc_sk")
    monkeypatch.setattr(storage_mod, "decrypt_secret", lambda v: v)
    monkeypatch.setattr(storage_mod, "assert_url_allowed", lambda u: ("93.184.216.34", "s3.example.com", 443, True))

    stored: dict[str, bytes] = {}

    async def fake_put(cfg, key, data, mime):
        stored[key] = data

    async def fake_head(cfg, key):
        return key in stored

    monkeypatch.setattr(storage_mod, "_s3_put", fake_put)
    monkeypatch.setattr(storage_mod, "_s3_head", fake_head)

    payload = b"s3-payload-bytes"
    obj = await save_object(session, data=payload, mime="text/plain", kind="asset")
    assert obj.source == "s3"
    assert await object_bytes_present(obj, session=session) is True

    # 模拟 S3 侧字节已被删但 DB 对象行仍在宽限期内
    stored.clear()
    assert await object_bytes_present(obj, session=session) is False

    repaired = await save_object(session, data=payload, mime="text/plain", kind="asset")
    assert repaired.id == obj.id
    assert stored.get(obj.storage_key) == payload
    assert await object_bytes_present(repaired, session=session) is True

