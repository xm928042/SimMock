"""头像上传 / 读取端点（项目 C）。"""

from __future__ import annotations

import base64
import io

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select

from app.main import app
from app.models.storage_object import StorageObject
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _png(w: int = 64, h: int = 64) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 160, 90)).save(buf, format="PNG")
    return buf.getvalue()


async def _seed(session) -> None:
    session.add_all([
        User(username="alice", password_hash=hash_password("p")),
        User(username="bob", password_hash=hash_password("p")),
    ])
    await session.commit()


async def _upload(c, username: str, data: bytes, filename="a.png", mime="image/png"):
    return await c.post(
        "/api/v1/users/me/avatar",
        headers=_bearer(username),
        files={"file": (filename, data, mime)},
    )


@pytest.mark.asyncio
async def test_upload_png_sets_url_and_get_returns_bytes(session):
    await _seed(session)
    raw = _png()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _upload(c, "alice", raw)
        assert r.status_code == 200, r.text
        url = r.json()["avatar_url"]
        assert url.startswith("/api/v1/users/avatars/")

        got = await c.get(url, headers=_bearer("alice"))
        assert got.status_code == 200, got.text
        assert got.headers["content-type"].startswith("image/png")
        # 服务端会重编码（PNG optimize），不能按输入字节逐字比；按解码结果比
        with Image.open(io.BytesIO(got.content)) as img:
            assert img.size == (64, 64)

        # 其他登录用户也能看（组织内头像）
        got2 = await c.get(url, headers=_bearer("bob"))
        assert got2.status_code == 200

        me = await c.get("/api/v1/users/me", headers=_bearer("alice"))
        assert me.json()["avatar_url"] == url


@pytest.mark.asyncio
async def test_avatar_requires_auth(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _upload(c, "alice", _png())
        url = r.json()["avatar_url"]
        got = await c.get(url)
        assert got.status_code == 401


@pytest.mark.asyncio
async def test_rejects_non_png_jpeg(session):
    await _seed(session)
    buf = io.BytesIO()
    Image.new("P", (10, 10)).save(buf, format="GIF")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _upload(c, "alice", buf.getvalue(), "a.gif", "image/gif")
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.user.avatarUnsupported"


@pytest.mark.asyncio
async def test_rejects_oversize_before_decode(session):
    await _seed(session)
    big = b"not-a-png" * (2 * 1024 * 1024 // 9 + 1)
    assert len(big) > 2 * 1024 * 1024
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _upload(c, "alice", big)
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.user.avatarTooLarge"


@pytest.mark.asyncio
async def test_downscales_large_avatar(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _upload(c, "alice", _png(4000, 1000))
        assert r.status_code == 200, r.text
        object_id = int(r.json()["avatar_url"].rsplit("/", 1)[1])
    obj = await session.get(StorageObject, object_id)
    assert obj is not None
    assert obj.width == 200 and obj.height == 50


@pytest.mark.asyncio
async def test_unreferenced_object_is_404(session):
    await _seed(session)
    obj = StorageObject(
        source="db",
        mime="image/png",
        size_bytes=1,
        sha256="0" * 64,
        content_b64=base64.b64encode(b"x").decode(),
    )
    session.add(obj)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/users/avatars/{obj.id}", headers=_bearer("alice"))
        assert r.status_code == 404, r.text
