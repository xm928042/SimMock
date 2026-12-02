"""统一存储服务：`local` / `s3` / `db` 三后端 + 按行 `source` 分发。

设计口径：

**一个文件一行**（`simmock_storage_objects`）。`source` 决定字节在哪：
  `db` 落在本行 `content_b64`、`local` 落在 `ai_image_local_dir` 下的文件、
  `s3` 落在 S3 协议后端（OSS/MinIO 同协议）。读/删都按**行自己的 source**
  分发，所以切换后端只影响新写入，旧行照常可读。
**sha256 去重**：同 `sha256 + source` 复用已有行（不引入引用计数）。删除对象
  只清字节、**保留对象行**——业务行删除若连带删行，会让共享该行的其它业务方
  `object_id` 悬空；孤儿行/文件由 的 GC 统一清理。去重只比内容与来源，
  跨 kind 也复用。
**local**：随机 UUID 键、目录 0700、临时文件 + `os.replace` 原子替换。
**s3**：不新增 SDK 依赖，手写 AWS SigV4（`hmac`/`hashlib` 纯函数），
  PUT/GET/DELETE 用 `httpx.AsyncClient`。endpoint/bucket/凭据全部来自系统
  设置，本模块不出现任何其它出站 URL。
**db 缩略图**：对象表没有 `thumb_content_b64` 列，
  db 后端的缩略图另起一行存储，父行 `thumb_key` 记 `row:<id>`。local/s3 的
  `thumb_key` 就是普通对象键，语义一致：它只是一个不透明键，由 source 解释。
`save_object` / `delete_object` 只 flush，不 commit——事务边界留给调用方。

`effective_backend` 在 brief 里写成同步函数，但系统设置读取（`get_str_setting`）
本身是 async + 需要 session；这里按父任务口径实现为
`async def effective_backend(kind, session)`，调用方 `await`。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import AsyncExitStack
import hashlib
import hmac
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Mapping
from urllib.parse import quote, unquote, urlsplit

import httpx
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.storage_object import StorageObject
from app.services import http_pool

_ORIG_ASYNC_CLIENT = httpx.AsyncClient
from app.services.outbound_guard import OutboundBlocked, assert_url_allowed, format_pinned_url
from app.services.secret_box import decrypt_secret
from app.services.system_settings import get_str_setting

# kind -> (系统设置键, 默认后端)。把这两个键注册进 SETTING_DEFS；
# 未注册时 get_str_setting 读不到库值也会回退默认值，语义一致。
_KIND_SETTINGS: dict[str, tuple[str, str]] = {
    "asset": ("asset_storage_backend", "db"),
    "ai_image": ("ai_image_storage_backend", "local"),
    # 评论图片与 AI 图片同属图片存储：复用同一个后端设置，不新增系统设置项。
    "comment_image": ("ai_image_storage_backend", "local"),
    # 项目 C：头像。体积小（≤200px 压缩后通常 <50KB），默认跟数据库走，
    # 这样单机/多实例部署都不用额外挂盘；管理员可切 local/s3。
    "avatar": ("avatar_storage_backend", "db"),
}
_VALID_BACKENDS = frozenset({"db", "local", "s3"})

# db 后端缩略图行的引用前缀（对象表没有 thumb_content_b64 列）
_DB_THUMB_PREFIX = "row:"

_S3_TIMEOUT_S = 30.0
_CHUNK_SIZE = 64 * 1024


class StorageConfigError(RuntimeError):
    """s3 后端配置缺失/非法。在发出任何网络请求之前抛出。"""


@dataclass(frozen=True)
class S3Config:
    """S3 后端显式配置。"""

    endpoint: str
    bucket: str
    access_key: str
    # 永不进 repr/日志（审查 Minor：防未来日志泄密）
    secret_key: str = field(repr=False)
    region: str = "us-east-1"
    path_prefix: str = ""


# ---------------------------------------------------------------- 后端选择


async def effective_backend(kind: str, session: AsyncSession) -> str:
    """按 kind 读系统设置决定后端；非法库值回退默认（asset→db, ai_image→local）。

    未知 kind 抛 `ValueError`（brief Step 1 要求）。
    """
    try:
        setting_key, default = _KIND_SETTINGS[kind]
    except KeyError:
        raise ValueError(f"未知的存储对象类型：{kind!r}") from None

    stored = (await get_str_setting(session, setting_key, default) or "").strip().lower()
    return stored if stored in _VALID_BACKENDS else default


# ---------------------------------------------------------------- 写入


async def object_bytes_present(
    obj: StorageObject, session: AsyncSession | None = None,
) -> bool:
    """对象行指向的字节是否还在（去重/秒传命中时校验，防复用悬空对象）。"""
    if obj.source == "db":
        return obj.content_b64 is not None
    if obj.source == "local":
        if not obj.storage_key:
            return False
        try:
            return (_local_root() / obj.storage_key).is_file()
        except OSError:
            return False
    if not obj.storage_key:
        return False
    if session is None:
        return True
    try:
        cfg = await _s3_config(session)
        return await _s3_head(cfg, obj.storage_key)
    except (StorageConfigError, httpx.HTTPError):
        return False


_object_bytes_present = object_bytes_present


async def _is_autocommit(session: AsyncSession) -> bool:
    """测试夹具使用 AUTOCOMMIT 引擎，不能启用 SAVEPOINT。"""
    conn_fn = getattr(session, "connection", None)
    if not callable(conn_fn):
        return True
    conn = await conn_fn()
    return bool((await conn.execute(text("SELECT @@autocommit"))).scalar())


async def _query_existing_for_update(
    session: AsyncSession, backend: str, digest: str,
) -> StorageObject | None:
    return (
        await session.execute(
            select(StorageObject)
            .where(
                StorageObject.sha256 == digest,
                StorageObject.source == backend,
            )
            .with_for_update()
            .limit(1)
        )
    ).scalar_one_or_none()


async def _reuse_existing_object(
    session: AsyncSession,
    existing: StorageObject,
    *,
    raw: bytes,
    mime: str,
    digest: str,
    thumb: bytes | None,
    thumb_mime: str | None,
    width: int | None,
    height: int | None,
) -> StorageObject:
    # 去重命中不代表字节还在：AI 图片 TTL/评论删除会先删字节、保留对象行
    # 等孤儿 GC；在此期间上传同内容会命中这条悬空行（本地文件没了 /
    # db 的 content_b64 被清空），后续读取 404。写回同内容字节即可，
    # 共享该对象的其它业务行也一并恢复。
    restored = not await object_bytes_present(existing, session=session)
    if restored:
        if existing.source == "db":
            existing.content_b64 = base64.b64encode(raw).decode("ascii")
        elif existing.source == "local":
            existing.storage_key = await _local_write(
                raw, key=existing.storage_key or digest
            )
        else:  # s3：没有廉价 HEAD 时同内容覆盖写，幂等
            cfg = await _s3_config(session)
            existing.storage_key = existing.storage_key or _s3_object_key(
                cfg, name=digest
            )
            await _s3_put(cfg, existing.storage_key, raw, mime)
        existing.size_bytes = len(raw)
        existing.mime = mime
        if width is not None:
            existing.width = width
        if height is not None:
            existing.height = height
        await session.flush()
    # 去重命中不代表缩略图也齐全：首次写入可能没有 thumb（例如纯字节
    # 上传），而后续调用带 thumb。这里补写缩略图，否则同一份内容永远
    # 拿不到缩略图（`thumb_key` 空 → open_object(thumb=True) 报缺失）。
    if thumb is not None and (
        restored
        or not existing.thumb_key
        or not await _object_thumb_present(session, existing)
    ):
        thumb_raw = bytes(thumb)
        existing.thumb_size_bytes = len(thumb_raw)
        existing.thumb_key = await _store_thumb(
            session,
            existing.source,
            thumb_raw,
            thumb_mime or mime,
            parent_obj=existing,
        )
        await session.flush()
    return existing


async def _object_thumb_present(
    session: AsyncSession, obj: StorageObject,
) -> bool:
    """缩略图字节是否还在（key 存在不代表字节存在）。"""
    if not obj.thumb_key:
        return False
    if obj.source == "local":
        try:
            return (_local_root() / obj.thumb_key).is_file()
        except OSError:
            return False
    if obj.source == "db":
        try:
            row = await _db_thumb_row(session, obj.thumb_key)
        except FileNotFoundError:
            return False
        return row.content_b64 is not None
    try:
        cfg = await _s3_config(session)
        return await _s3_head(cfg, obj.thumb_key)
    except (StorageConfigError, httpx.HTTPError):
        return False


async def save_object(
    session: AsyncSession,
    *,
    data: bytes,
    mime: str,
    kind: str,
    thumb: bytes | None = None,
    thumb_mime: str | None = None,
    width: int | None = None,
    height: int | None = None,
    created_by: int | None = None,
) -> StorageObject:
    """保存一份字节，返回对象行；同 `sha256 + source` 复用已有行。

    加行锁防与孤儿 GC 并发冲突；遇 `(source, sha256)` 唯一约束竞争时
    回查胜出者并复用。调用方负责 commit；本函数只 flush 拿到 id。
    """
    raw = bytes(data)
    backend = await effective_backend(kind, session)
    digest = hashlib.sha256(raw).hexdigest()

    existing = await _query_existing_for_update(session, backend, digest)
    if existing is not None:
        return await _reuse_existing_object(
            session,
            existing,
            raw=raw,
            mime=mime,
            digest=digest,
            thumb=thumb,
            thumb_mime=thumb_mime,
            width=width,
            height=height,
        )

    obj = StorageObject(
        source=backend,
        mime=mime,
        size_bytes=len(raw),
        sha256=digest,
        width=width,
        height=height,
        created_by=created_by,
    )

    if backend == "db":
        obj.content_b64 = base64.b64encode(raw).decode("ascii")
    elif backend == "local":
        obj.storage_key = await _local_write(raw, key=digest)
    else:  # s3
        cfg = await _s3_config(session)
        obj.storage_key = _s3_object_key(cfg, name=digest)
        await _s3_put(cfg, obj.storage_key, raw, mime)

    autocommit = await _is_autocommit(session)
    try:
        if autocommit:
            session.add(obj)
            await session.flush()
        else:
            async with session.begin_nested():
                session.add(obj)
                await session.flush()
    except IntegrityError:
        if autocommit:
            await session.rollback()
        winner = await _query_existing_for_update(session, backend, digest)
        if winner is None:
            raise
        return await _reuse_existing_object(
            session,
            winner,
            raw=raw,
            mime=mime,
            digest=digest,
            thumb=thumb,
            thumb_mime=thumb_mime,
            width=width,
            height=height,
        )

    if thumb is not None:
        thumb_raw = bytes(thumb)
        obj.thumb_size_bytes = len(thumb_raw)
        obj.thumb_key = await _store_thumb(
            session,
            backend,
            thumb_raw,
            thumb_mime or mime,
            parent_obj=obj,
        )
        await session.flush()

    return obj


async def _store_thumb(
    session: AsyncSession,
    backend: str,
    thumb: bytes,
    mime: str,
    *,
    parent_obj: StorageObject,
) -> str:
    """把缩略图写进同一后端，返回父行 `thumb_key` 的值。

    local/s3 的缩略图键绑定父对象 sha256（`<sha256>.thumb`），避免不同原图
    恰巧生成同字节缩略图时共用文件导致一方删除误伤另一方。db 后端按
    `(db, sha256)` 复用行（若与父图同哈希则直接指向父行本身，避免自冲突）。
    """
    if backend == "db":
        thumb_digest = hashlib.sha256(thumb).hexdigest()
        if thumb_digest == parent_obj.sha256:
            return f"{_DB_THUMB_PREFIX}{parent_obj.id}"
        existing_thumb = await _query_existing_for_update(
            session, "db", thumb_digest
        )
        if existing_thumb is not None:
            if existing_thumb.content_b64 is None:
                existing_thumb.content_b64 = base64.b64encode(thumb).decode("ascii")
                existing_thumb.size_bytes = len(thumb)
                existing_thumb.mime = mime
                await session.flush()
            return f"{_DB_THUMB_PREFIX}{existing_thumb.id}"

        row = StorageObject(
            source="db",
            mime=mime,
            size_bytes=len(thumb),
            sha256=thumb_digest,
            content_b64=base64.b64encode(thumb).decode("ascii"),
        )
        autocommit = await _is_autocommit(session)
        try:
            if autocommit:
                session.add(row)
                await session.flush()
            else:
                async with session.begin_nested():
                    session.add(row)
                    await session.flush()
            return f"{_DB_THUMB_PREFIX}{row.id}"
        except IntegrityError:
            if autocommit:
                await session.rollback()
            winner = await _query_existing_for_update(session, "db", thumb_digest)
            if winner is None:
                raise
            if winner.content_b64 is None:
                winner.content_b64 = base64.b64encode(thumb).decode("ascii")
                winner.size_bytes = len(thumb)
                winner.mime = mime
                await session.flush()
            return f"{_DB_THUMB_PREFIX}{winner.id}"

    if backend == "local":
        key = parent_obj.thumb_key or f"{parent_obj.sha256}.thumb"
        return await _local_write(thumb, key=key)

    cfg = await _s3_config(session)
    key = parent_obj.thumb_key or _s3_object_key(
        cfg, name=f"{parent_obj.sha256}.thumb"
    )
    await _s3_put(cfg, key, thumb, mime)
    return key


# ---------------------------------------------------------------- 读取


async def open_object(
    session: AsyncSession, obj: StorageObject, *, thumb: bool = False
) -> AsyncIterator[bytes]:
    """按 `obj.source` 分发读取；`thumb=True` 读缩略图。

    返回异步字节流（64KB 分块）。字节缺失抛 `FileNotFoundError`，未知
    source 抛 `ValueError`。
    """
    if obj.source not in _VALID_BACKENDS:
        raise ValueError(f"未知的存储来源：{obj.source!r}")

    key = obj.thumb_key if thumb else obj.storage_key
    if thumb and not key:
        raise FileNotFoundError(f"对象 {obj.id} 没有缩略图")
    if not thumb and obj.source != "db" and not key:
        raise FileNotFoundError(f"对象 {obj.id} 没有存储键")

    if obj.source == "db":
        if thumb:
            row = await _db_thumb_row(session, key)
            payload = row.content_b64
        else:
            payload = obj.content_b64
        if payload is None:
            raise FileNotFoundError(f"对象 {obj.id} 的 db 字节已删除")
        raw = base64.b64decode(payload)
        for start in range(0, len(raw), _CHUNK_SIZE):
            yield raw[start:start + _CHUNK_SIZE]
        return

    if obj.source == "local":
        raw = await _local_read(key)
        for start in range(0, len(raw), _CHUNK_SIZE):
            yield raw[start:start + _CHUNK_SIZE]
        return

    if obj.source == "s3":
        cfg = await _s3_config(session)
        async for chunk in _s3_get(cfg, key):
            yield chunk
        return

    raise ValueError(f"未知的存储来源：{obj.source!r}")


async def _db_thumb_row(session: AsyncSession, key: str) -> StorageObject:
    """解析 db 缩略图键 `row:<id>` 并取行。"""
    if not key.startswith(_DB_THUMB_PREFIX):
        raise FileNotFoundError(f"无法解析 db 缩略图键：{key!r}")
    try:
        row_id = int(key[len(_DB_THUMB_PREFIX):])
    except ValueError:
        raise FileNotFoundError(f"无法解析 db 缩略图键：{key!r}") from None
    row = await session.get(StorageObject, row_id)
    if row is None:
        raise FileNotFoundError(f"db 缩略图行 {row_id} 不存在")
    return row


# ---------------------------------------------------------------- 删除


async def delete_object(session: AsyncSession, obj: StorageObject) -> None:
    """只删字节、不删对象行（thumb 一并删字节；缺失视为已删）。

        调用方负责 commit。**刻意保留 `StorageObject` 行**：sha256 去重会让多个
        业务行共享同一对象行，业务行删除若连带删行，会让其它业务方的 `object_id`
        悬空。brief 不引入引用计数，因此这里不做引用
        检查；行与残留文件由 的孤儿 GC 统一清理。

        db 后端把 `content_b64` 置 NULL（db 缩略图行同理），local/s3 删文件。
        本函数幂等：重复调用不会报错。
    """
    if obj.source == "db":
        if obj.thumb_key and obj.thumb_key.startswith(_DB_THUMB_PREFIX):
            try:
                thumb_row = await _db_thumb_row(session, obj.thumb_key)
            except FileNotFoundError:
                pass  # 缩略图行已不存在：缺失视为已删（与 local/s3 同口径）
            else:
                thumb_row.content_b64 = None
        obj.content_b64 = None
        await session.flush()
        return

    if obj.source == "local":
        for key in (obj.storage_key, obj.thumb_key):
            if key:
                await _local_unlink(key)
    elif obj.source == "s3":
        cfg = await _s3_config(session)
        for key in (obj.storage_key, obj.thumb_key):
            if key:
                await _s3_delete(cfg, key)
    else:
        raise ValueError(f"未知的存储来源：{obj.source!r}")


# ---------------------------------------------------------------- local 后端


def _local_root() -> Path:
    """local 根目录：不存在则创建，权限钉死 0700。"""
    root = Path(get_settings().ai_image_local_dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def _local_path(key: str) -> Path:
    """把存储键收敛到根目录内的单层文件名（防手工改库造成的路径穿越）。"""
    if (
        not key
        or key in (".", "..")
        or key != os.path.basename(key)
        or "/" in key
        or "\\" in key
    ):
        raise ValueError(f"非法 local 存储键：{key!r}")
    return _local_root() / key


async def _local_write(data: bytes, *, key: str | None = None) -> str:
    """写临时文件 + fsync + os.replace 原子替换，返回存储键。"""
    return await asyncio.to_thread(_local_write_sync, data, key)


def _local_write_sync(data: bytes, key: str | None = None) -> str:
    root = _local_root()
    if key is None:
        key = uuid.uuid4().hex
        target = root / key
    else:
        target = _local_path(key)
    fd, tmp_name = tempfile.mkstemp(dir=str(root), prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    return key


async def _local_read(key: str) -> bytes:
    path = _local_path(key)
    try:
        return await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError:
        raise FileNotFoundError(f"local 对象文件不存在：{key}") from None


async def _local_unlink(key: str) -> None:
    path = _local_path(key)
    try:
        await asyncio.to_thread(path.unlink)
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------- S3 后端


async def _s3_config(session: AsyncSession) -> S3Config:
    """读系统设置里的 S3 连接信息；凭据解密后仅在内存中使用。"""
    endpoint = (await get_str_setting(session, "storage_s3_endpoint", "")).strip()
    bucket = (await get_str_setting(session, "storage_s3_bucket", "")).strip().strip("/")
    region = (await get_str_setting(session, "storage_s3_region", "us-east-1")).strip()
    prefix = (await get_str_setting(session, "storage_s3_path_prefix", "")).strip().strip("/")
    access_enc = (await get_str_setting(session, "storage_s3_access_key_enc", "")).strip()
    secret_enc = (await get_str_setting(session, "storage_s3_secret_key_enc", "")).strip()

    parts = urlsplit(endpoint)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise StorageConfigError(
            "S3 存储未配置：storage_s3_endpoint 必须是 http(s) 地址"
        )
    if not bucket:
        raise StorageConfigError("S3 存储未配置：storage_s3_bucket 为空")
    if not access_enc or not secret_enc:
        raise StorageConfigError("S3 存储未配置：缺少 access key / secret key")

    try:
        access_key = decrypt_secret(access_enc)
        secret_key = decrypt_secret(secret_enc)
    except ValueError as exc:
        raise StorageConfigError(f"S3 凭据解密失败：{exc}") from exc
    if not access_key or not secret_key:
        raise StorageConfigError("S3 存储未配置：凭据解密后为空")

    return S3Config(
        endpoint=endpoint,
        bucket=bucket,
        access_key=access_key,
        secret_key=secret_key,
        region=region or "us-east-1",
        path_prefix=prefix,
    )


def _s3_object_key(cfg: S3Config, *, name: str | None = None) -> str:
    obj_name = name or uuid.uuid4().hex
    return f"{cfg.path_prefix}/{obj_name}" if cfg.path_prefix else obj_name


def _s3_url(cfg: S3Config, key: str) -> str:
    """path-style URL：endpoint/bucket/key（MinIO 与 OSS 均可用）。"""
    bucket = quote(cfg.bucket, safe="")
    encoded_key = quote(key, safe="/-_.~")
    return f"{cfg.endpoint.rstrip('/')}/{bucket}/{encoded_key}"


def _s3_signed_headers(cfg: S3Config, method: str, url: str, payload: bytes) -> dict[str, str]:
    return sign_headers(
        method=method,
        url=url,
        payload=payload,
        access_key=cfg.access_key,
        secret_key=cfg.secret_key,
        region=cfg.region,
    )


async def _prepare_s3_request(url: str, headers: dict[str, str]) -> tuple[str, dict[str, str] | None]:
    """SigV4 签名完成后执行统一出站 SSRF 校验并钉死 IP（支持 IPv6 与 HTTPS SNI）。"""
    try:
        pinned_ip, _h, _p, _s = await asyncio.to_thread(assert_url_allowed, url)
    except OutboundBlocked as exc:
        raise StorageConfigError(str(exc)) from exc
    pinned_url, host_header, sni = format_pinned_url(url, pinned_ip)
    headers["host"] = host_header
    extensions = {"sni_hostname": sni} if sni else None
    return pinned_url, extensions


async def _acquire_s3_client(
    stack: AsyncExitStack, extensions: dict[str, str] | None
) -> tuple[httpx.AsyncClient, dict[str, Any]]:
    """优先复用无 Cookie 且按 SNI 隔离的共享连接池，保留测试 monkeypatch 兼容性。"""
    if httpx.AsyncClient is _ORIG_ASYNC_CLIENT:
        sni = extensions.get("sni_hostname") if extensions else None
        client = await stack.enter_async_context(
            http_pool.acquire_shared_async_client(sni_hostname=sni)
        )
        return client, {"timeout": _S3_TIMEOUT_S}
    client = await stack.enter_async_context(
        httpx.AsyncClient(
            timeout=_S3_TIMEOUT_S, follow_redirects=False, trust_env=False
        )
    )
    return client, {}


async def _s3_head(cfg: S3Config, key: str) -> bool:
    url = _s3_url(cfg, key)
    headers = _s3_signed_headers(cfg, "HEAD", url, b"")
    pinned_url, extensions = await _prepare_s3_request(url, headers)
    async with AsyncExitStack() as stack:
        client, extra = await _acquire_s3_client(stack, extensions)
        resp = await client.head(
            pinned_url, headers=headers, extensions=extensions, **extra
        )
        if resp.status_code in (404, 410):
            return False
        resp.raise_for_status()
        return True


async def _s3_put(cfg: S3Config, key: str, data: bytes, mime: str) -> None:
    url = _s3_url(cfg, key)
    headers = _s3_signed_headers(cfg, "PUT", url, data)
    headers["content-type"] = mime
    pinned_url, extensions = await _prepare_s3_request(url, headers)
    async with AsyncExitStack() as stack:
        client, extra = await _acquire_s3_client(stack, extensions)
        resp = await client.put(
            pinned_url, content=data, headers=headers, extensions=extensions, **extra
        )
        resp.raise_for_status()


async def _s3_get(cfg: S3Config, key: str) -> AsyncIterator[bytes]:
    url = _s3_url(cfg, key)
    headers = _s3_signed_headers(cfg, "GET", url, b"")
    pinned_url, extensions = await _prepare_s3_request(url, headers)
    async with AsyncExitStack() as stack:
        client, extra = await _acquire_s3_client(stack, extensions)
        async with client.stream(
            "GET", pinned_url, headers=headers, extensions=extensions, **extra
        ) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes():
                if chunk:
                    yield chunk


async def _s3_delete(cfg: S3Config, key: str) -> None:
    url = _s3_url(cfg, key)
    headers = _s3_signed_headers(cfg, "DELETE", url, b"")
    pinned_url, extensions = await _prepare_s3_request(url, headers)
    async with AsyncExitStack() as stack:
        client, extra = await _acquire_s3_client(stack, extensions)
        resp = await client.delete(
            pinned_url, headers=headers, extensions=extensions, **extra
        )
        if resp.status_code == 404:
            return
        resp.raise_for_status()


# ---------------------------------------------------------------- AWS SigV4
#
# 纯函数：canonical request / string-to-sign / 派生签名密钥。真实网络调用在
# 上面 `_s3_*`，测试只钉这些纯函数（AWS 官方示例向量）。


def _uri_encode(value: str) -> str:
    """RFC 3986 unreserved 之外全部百分号编码（AWS 要求大写十六进制）。"""
    return quote(value, safe="-_.~")


def _canonical_query(query: str) -> str:
    pairs: list[tuple[str, str]] = []
    for part in query.split("&"):
        if not part:
            continue
        name, _, value = part.partition("=")
        pairs.append((_uri_encode(unquote(name)), _uri_encode(unquote(value))))
    pairs.sort()
    return "&".join(f"{name}={value}" for name, value in pairs)


def _normalize_headers(headers: Mapping[str, str]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for name, value in headers.items():
        normalized[name.strip().lower()] = " ".join(str(value).strip().split())
    return normalized


def canonical_request(
    method: str,
    url: str,
    headers: Mapping[str, str],
    payload_hash: str,
) -> tuple[str, str]:
    """返回 `(canonical_request, signed_headers)`。headers 大小写不敏感。

    `url` 必须是**已 percent-encoded** 的（本模块唯一构造方 `_s3_url` 用
    `quote(safe="/-_.~")` 编一次）。`urlsplit(url).path` 已经是编码后的形态，
    这里直接使用，**不能再过一遍编码器**——否则 `%20` 会变成 `%2520`，含空格/
    中文的 path_prefix 会全部 `SignatureDoesNotMatch`（审查 I-2）。
    """
    parts = urlsplit(url)
    normalized = _normalize_headers(headers)
    names = sorted(normalized)
    signed_headers = ";".join(names)
    canonical_headers = "".join(f"{name}:{normalized[name]}\n" for name in names)
    request = (
        f"{method.upper()}\n"
        f"{parts.path or '/'}\n"
        f"{_canonical_query(parts.query)}\n"
        f"{canonical_headers}\n"
        f"{signed_headers}\n"
        f"{payload_hash}"
    )
    return request, signed_headers


def _signing_key(secret_key: str, datestamp: str, region: str, service: str) -> bytes:
    def _hmac(key: bytes, message: str) -> bytes:
        return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

    k_date = _hmac(f"AWS4{secret_key}".encode("utf-8"), datestamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    return _hmac(k_service, "aws4_request")


def sign_headers(
    *,
    method: str,
    url: str,
    payload: bytes,
    access_key: str,
    secret_key: str,
    region: str = "us-east-1",
    service: str = "s3",
    now: datetime | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """生成带 `Authorization` 的请求头（SigV4 header-based auth）。"""
    moment = now or datetime.now(timezone.utc)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    datestamp = moment.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    headers: dict[str, str] = {
        "host": urlsplit(url).netloc,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    for name, value in (extra_headers or {}).items():
        headers[name.strip().lower()] = value

    canonical, signed_headers = canonical_request(
        method, url, headers, payload_hash
    )
    scope = f"{datestamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        "AWS4-HMAC-SHA256\n"
        f"{amz_date}\n"
        f"{scope}\n"
        f"{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
    )
    signature = hmac.new(
        _signing_key(secret_key, datestamp, region, service),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    headers["Authorization"] = (
        "AWS4-HMAC-SHA256 "
        f"Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, "
        f"Signature={signature}"
    )
    return headers
