"""AI 图片上传 / 读取 API（Task 11）。

必须带 conftest 跑（session fixture 来自 MySQL 测试库）：

    pytest tests/test_ai_images_api.py -q

不要加 ``--noconftest``：那样 ``session`` 会落到 locust 的 HttpSession 上，
产生 AttributeError 假红。

local 后端目录用 tmp_path 覆盖 ``ai_image_local_dir``（conftest 没设
``SIMMOCK_AI_IMAGE_LOCAL_DIR``，默认 ``/app/data/ai-images`` 在 macOS 不可写）。
"""

from __future__ import annotations

import io
import os
from datetime import datetime, timedelta, timezone
from io import BytesIO

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import func, select

from app.config import get_settings
from app.main import app
from app.models.ai_image import AIImage
from app.models.storage_object import StorageObject
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.asset_sniff import sniff_mime
from app.services.system_settings import SETTING_DEFS

_URL = "/api/v1/ai/images"


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def local_dir(tmp_path, monkeypatch):
    """把 local 后端目录钉到 tmp_path（照 test_storage_service.py 的现成模式）。"""
    target = tmp_path / "ai-images"
    monkeypatch.setattr(get_settings(), "ai_image_local_dir", str(target))
    return target


def _png(size: tuple[int, int] = (64, 32), color="red") -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _noisy_png(size: tuple[int, int] = (900, 900)) -> bytes:
    """随机像素 PNG（不可压缩，约 2.4MB），用于配额用例。"""
    w, h = size
    img = Image.frombytes("RGB", (w, h), os.urandom(w * h * 3))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session) -> tuple[User, User]:
    alice = User(username="alice", password_hash=hash_password("p"), is_admin=True)
    bob = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([alice, bob])
    await session.commit()
    await session.refresh(alice)
    await session.refresh(bob)
    return alice, bob


async def _set_setting(session, key: str, value: str) -> None:
    session.add(SystemSetting(key=key, value=value))
    await session.commit()


async def _upload(
    client: AsyncClient,
    username: str = "alice",
    images: list[bytes] | None = None,
    filenames: list[str] | None = None,
    content_type: str = "image/png",
):
    if images is None:
        images = [_png()]
    names = filenames or [f"img{i}.png" for i in range(len(images))]
    files = [
        ("files", (name, io.BytesIO(raw), content_type))
        for name, raw in zip(names, images)
    ]
    return await client.post(_URL, headers=_bearer(username), files=files)


# ---------------------------------------------------------------------------
# 设置项注册
# ---------------------------------------------------------------------------


def test_ai_image_settings_registered_with_defaults_and_bilingual_metadata():
    expected = {
        "ai_image_enabled": ("bool", "true"),
        "ai_image_retention_days": ("int", "7"),
        "ai_image_cleanup_interval_h": ("int", "24"),
        "ai_image_cleanup_batch": ("int", "200"),
        "ai_image_per_message_max": ("int", "6"),
        "ai_image_session_quota_mb": ("int", "100"),
        "ai_image_user_quota_mb": ("int", "500"),
    }
    for key, (kind, default) in expected.items():
        meta = SETTING_DEFS[key]
        assert meta["type"] == kind
        assert meta["default"] == default
        assert meta["group"] == "存储"
        assert meta["group_en"] == "Storage"
        assert meta["label_en"] and meta["label_en"] != meta["label"]
        assert meta["description_en"] and meta["description_en"] != meta["description"]
        if kind == "int":
            assert meta["min"] <= int(default) <= meta["max"]

    # 2026-11-17 并入存储组：AI 图片不再单独成 Tab；块内总开关第一、存储后端紧随其后。
    storage_meta = SETTING_DEFS["ai_image_storage_backend"]
    assert storage_meta["group"] == "存储"
    assert storage_meta["group_en"] == "Storage"
    keys = list(SETTING_DEFS)
    assert keys.index("ai_image_storage_backend") == keys.index("ai_image_enabled") + 1
    assert all(meta["group"] != "AI 图片" for meta in SETTING_DEFS.values())


def test_ai_image_model_registered():
    from app.db import Base

    assert "simmock_ai_images" in Base.metadata.tables
    cols = AIImage.__table__.c
    assert cols.user_id.nullable is False
    assert cols.user_id.index is True
    assert cols.conversation_id.nullable is True and cols.conversation_id.index is True
    assert cols.message_id.nullable is True and cols.message_id.index is True
    assert cols.expires_at.nullable is True and cols.expires_at.index is True
    assert cols.object_id.nullable is False
    assert cols.thumb_object_id.nullable is True
    # 零外键
    assert list(AIImage.__table__.foreign_keys) == []


# ---------------------------------------------------------------------------
# 上传
# ---------------------------------------------------------------------------


async def test_upload_returns_metadata_persists_rows_and_expiry(session):
    alice, _bob = await _seed(session)
    async with _client() as c:
        r = await _upload(c)

    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"images"}
    assert len(body["images"]) == 1
    item = body["images"][0]
    assert set(item) == {"id", "width", "height", "size_bytes", "thumb_size_bytes"}
    assert (item["width"], item["height"]) == (64, 32)

    row = (await session.execute(select(AIImage))).scalar_one()
    obj = await session.get(StorageObject, row.object_id)
    assert obj is not None
    assert obj.source == "local"
    assert obj.mime == "image/webp"
    assert item["id"] == row.id
    assert row.user_id == alice.id
    assert row.conversation_id is None
    assert row.message_id is None
    assert row.thumb_object_id is None
    assert obj.width == 64 and obj.height == 32
    # 响应大小取 StorageObject 实际字节，不是压缩前输入大小
    assert item["size_bytes"] == obj.size_bytes == len((await _read_object(obj)))
    assert item["thumb_size_bytes"] == obj.thumb_size_bytes > 0

    # expires_at = now + ai_image_retention_days（默认 7 天）
    assert row.expires_at is not None
    delta = row.expires_at - datetime.now(timezone.utc)
    assert timedelta(days=6, hours=23) < delta < timedelta(days=7, minutes=1)


async def _read_object(obj: StorageObject) -> bytes:
    from app.services.storage import open_object

    chunks = []
    agen = open_object(None, obj)  # local 后端不需要 session
    async for chunk in agen:
        chunks.append(chunk)
    return b"".join(chunks)


async def test_upload_disabled_returns_403_before_size_gates(session):
    await _seed(session)
    await _set_setting(session, "ai_image_enabled", "false")

    # 故意传一个 10MB+1 的超大文件：若开关判定在大小闸门之后，会先报 400 大小超限。
    huge = b"\x00" * (10 * 1024 * 1024 + 1)
    async with _client() as c:
        r = await _upload(c, images=[huge], filenames=["huge.png"])

    assert r.status_code == 403, r.text
    assert r.json()["error"] == "forbidden"
    assert r.json()["message_key"] == "errors.ai.imageDisabled"


async def test_upload_too_many_files_400(session):
    await _seed(session)
    async with _client() as c:
        r = await _upload(c, images=[_png() for _ in range(7)])

    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.imageCountExceeded"
    assert r.json()["params"] == {"p1": "6", "p2": "7"}
    count = (await session.execute(select(func.count()).select_from(AIImage))).scalar_one()
    assert count == 0


async def test_upload_accepts_default_six_files(session):
    """默认上限 6：正好 6 张必须通过，不能是从 4 改 6 后的差一错误。"""
    await _seed(session)
    async with _client() as c:
        r = await _upload(c, images=[_png() for _ in range(6)])

    assert r.status_code == 200, r.text
    count = (await session.execute(select(func.count()).select_from(AIImage))).scalar_one()
    assert count == 6


async def test_upload_single_file_over_10mb_400(session):
    await _seed(session)
    huge = b"\x00" * (10 * 1024 * 1024 + 1)
    async with _client() as c:
        r = await _upload(c, images=[huge], filenames=["big.png"])

    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.imageTooLarge"
    assert "big.png" in r.json()["message"]
    assert r.json()["params"]["p3"] == "10"


async def test_upload_svg_400_unsupported(session):
    await _seed(session)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
    async with _client() as c:
        r = await _upload(c, images=[svg], filenames=["x.svg"], content_type="image/svg+xml")

    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.imageUnsupported"


async def test_upload_quota_exceeded_400_and_nothing_persisted(session):
    await _seed(session)
    await _set_setting(session, "ai_image_user_quota_mb", "1")

    raw = _noisy_png()  # > 1MB
    assert len(raw) > 1024 * 1024
    async with _client() as c:
        r = await _upload(c, images=[raw])

    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.imageQuotaExceeded"
    assert r.json()["params"]["p2"] == "1"
    # 文案必须说明「本次上传后将超过」，而不是已完成占用的旧口径
    assert "本次上传后将超过个人配额" in r.json()["message"]
    assert (await session.execute(select(func.count()).select_from(AIImage))).scalar_one() == 0
    assert (await session.execute(select(func.count()).select_from(StorageObject))).scalar_one() == 0


async def test_batch_invalid_image_leaks_no_bytes_or_rows(session, local_dir):
    """批次原子性：第二张解不开时，第一张也不得留下文件/对象行。"""
    await _seed(session)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
    async with _client() as c:
        r = await _upload(
            c,
            images=[_png((20, 10), "green"), svg],
            filenames=["ok.png", "bad.svg"],
        )

    assert r.status_code == 400, r.text
    assert r.json()["message_key"] == "errors.ai.imageUnsupported"
    # 阶段一全在内存：任何一张失败都零落盘、零行
    assert not local_dir.exists() or list(local_dir.iterdir()) == []
    assert (await session.execute(select(func.count()).select_from(AIImage))).scalar_one() == 0
    assert (
        await session.execute(select(func.count()).select_from(StorageObject))
    ).scalar_one() == 0


async def test_batch_save_failure_cleans_up_saved_bytes(
    session, local_dir, monkeypatch
):
    """阶段二中途失败：已写出的对象字节必须删掉，未提交的行必须回滚。"""
    await _seed(session)
    from app.routers import ai_images as router_mod

    real_save = router_mod.save_object
    calls = {"n": 0}

    async def flaky_save(session_, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated storage backend failure")
        return await real_save(session_, **kwargs)

    monkeypatch.setattr(router_mod, "save_object", flaky_save)
    async with _client() as c:
        r = await _upload(
            c,
            images=[_png((20, 10), "green"), _png((30, 10), "blue")],
        )

    # 未捕获异常走全局 500 兜底；重点是下面「已写出的字节被清理、行被回滚」
    assert r.status_code == 500, r.text
    assert r.json()["error"] == "internal_error"
    assert calls["n"] == 2
    # 第一张的原图 + 缩略图文件都已被清理
    assert not local_dir.exists() or list(local_dir.iterdir()) == []
    assert (await session.execute(select(func.count()).select_from(AIImage))).scalar_one() == 0
    assert (
        await session.execute(select(func.count()).select_from(StorageObject))
    ).scalar_one() == 0


async def test_batch_save_failure_keeps_preexisting_deduped_bytes(
    session, local_dir, monkeypatch
):
    """清理只针对本批次新写的对象；去重命中的历史对象绝不能被删。"""
    await _seed(session)
    old = _png((40, 20), "green")
    async with _client() as c:
        first = (await _upload(c, images=[old])).json()["images"][0]

    from app.routers import ai_images as router_mod

    real_save = router_mod.save_object
    calls = {"n": 0}

    async def flaky_save(session_, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated storage backend failure")
        return await real_save(session_, **kwargs)

    monkeypatch.setattr(router_mod, "save_object", flaky_save)
    async with _client() as c:
        r = await _upload(
            c,
            images=[old, _png((41, 21), "blue")],
            filenames=["old.png", "new.png"],
        )
        assert r.status_code == 500, r.text

        # 历史图片仍可读：去重行被误删的话这里会 404
        got = await c.get(f"{_URL}/{first['id']}", headers=_bearer("alice"))
        assert got.status_code == 200, got.text
        assert got.content[:4] == b"RIFF"

    assert calls["n"] == 2
    assert (await session.execute(select(func.count()).select_from(AIImage))).scalar_one() == 1
    assert (
        await session.execute(select(func.count()).select_from(StorageObject))
    ).scalar_one() == 1


async def test_upload_requires_auth(session):
    await _seed(session)
    async with _client() as c:
        r = await c.post(_URL, files=[("files", ("a.png", io.BytesIO(_png()), "image/png"))])
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


async def test_owner_get_and_thumb_headers_and_bytes(session):
    await _seed(session)
    async with _client() as c:
        uploaded = (await _upload(c)).json()["images"][0]
        image_id = uploaded["id"]

        r = await c.get(f"{_URL}/{image_id}", headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "image/webp"
        assert r.headers["cache-control"] == "private"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.content[:4] == b"RIFF" and r.content[8:12] == b"WEBP"

        t = await c.get(f"{_URL}/{image_id}/thumb", headers=_bearer("alice"))
        assert t.status_code == 200, t.text
        assert t.headers["content-type"] == "image/webp"
        assert t.headers["cache-control"] == "private"
        assert t.headers["x-content-type-options"] == "nosniff"
        assert sniff_mime(t.content) == "image/webp"


async def test_non_owner_get_404_and_unknown_id_404(session):
    await _seed(session)
    async with _client() as c:
        image_id = (await _upload(c)).json()["images"][0]["id"]

        for path in (f"{_URL}/{image_id}", f"{_URL}/{image_id}/thumb"):
            r = await c.get(path, headers=_bearer("bob"))
            assert r.status_code == 404, (path, r.status_code, r.text)
            assert r.json()["error"] == "not_found"

        for path in (f"{_URL}/999999", f"{_URL}/999999/thumb"):
            r = await c.get(path, headers=_bearer("alice"))
            assert r.status_code == 404, (path, r.status_code, r.text)


async def test_get_returns_404_when_local_bytes_missing(session, local_dir):
    """R2-5：open_object 的校验延迟到首次迭代；GET 必须预读首块。

    删掉本地文件后，若端点不预读，StreamingResponse 已发 200 头，
    客户端会拿到 200 + 空 body。这里钉死「必须是 404」。
    """
    await _seed(session)
    async with _client() as c:
        image_id = (await _upload(c)).json()["images"][0]["id"]

        row = (
            await session.execute(select(AIImage).where(AIImage.id == image_id))
        ).scalar_one()
        obj = await session.get(StorageObject, row.object_id)

        # 原图文件删掉：GET 原图必须 404（而不是 200 + 空 body）
        (local_dir / obj.storage_key).unlink()
        r = await c.get(f"{_URL}/{image_id}", headers=_bearer("alice"))
        assert r.status_code == 404, (r.status_code, r.text)
        assert r.json()["error"] == "not_found"

        # local 后端的缩略图是独立文件：原图不在时 thumb 仍可读
        t = await c.get(f"{_URL}/{image_id}/thumb", headers=_bearer("alice"))
        assert t.status_code == 200, (t.status_code, t.text)

        # 再删缩略图文件：thumb 也必须 404
        (local_dir / obj.thumb_key).unlink()
        t = await c.get(f"{_URL}/{image_id}/thumb", headers=_bearer("alice"))
        assert t.status_code == 404, (t.status_code, t.text)
        assert t.json()["error"] == "not_found"


def _http_status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://s3.example.com/object")
    return httpx.HTTPStatusError(
        "s3 failure",
        request=request,
        response=httpx.Response(status, request=request),
    )


def _raising_open(exc: BaseException):
    """伪装 open_object：首次 __anext__ 就抛指定异常（async generator 形态）。"""

    async def _open(*args, **kwargs):
        raise exc
        yield b""  # pragma: no cover - 只为保持 async generator 形态

    return _open


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_error", "expected_key"),
    [
        (_http_status_error(404), 404, "not_found", "errors.asset.notFound"),
        (_http_status_error(410), 404, "not_found", "errors.asset.notFound"),
        (_http_status_error(500), 502, "upstream_error", "errors.ai.imageUnavailable"),
        (PermissionError("denied"), 400, "bad_request", "errors.asset.contentCorrupt"),
    ],
)
async def test_get_maps_backend_read_failures(
    session, monkeypatch, exc, expected_status, expected_error, expected_key
):
    """S3 404/410→404，S3 其它状态/网络错→502，本地 IO 错→400（不是裸 500）。"""
    await _seed(session)
    async with _client() as c:
        image_id = (await _upload(c)).json()["images"][0]["id"]

        from app.routers import ai_images as router_mod

        monkeypatch.setattr(router_mod, "open_object", _raising_open(exc))
        r = await c.get(f"{_URL}/{image_id}", headers=_bearer("alice"))

    assert r.status_code == expected_status, r.text
    assert r.json()["error"] == expected_error
    assert r.json()["message_key"] == expected_key


async def test_get_closes_backend_stream_when_first_chunk_raises(session, monkeypatch):
    """预读失败时也要显式关闭后端流（避免连接/文件句柄悬空）。"""
    await _seed(session)

    class _BoomStream:
        def __init__(self) -> None:
            self.closed = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise PermissionError("denied")

        async def aclose(self) -> None:
            self.closed = True

    stream = _BoomStream()
    async with _client() as c:
        image_id = (await _upload(c)).json()["images"][0]["id"]

        from app.routers import ai_images as router_mod

        monkeypatch.setattr(router_mod, "open_object", lambda *a, **kw: stream)
        r = await c.get(f"{_URL}/{image_id}", headers=_bearer("alice"))

    assert r.status_code == 400, r.text
    assert stream.closed is True
