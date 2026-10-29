"""全局会话的归属隔离。"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def test_create_list_delete_own_conversation(session):
    await _seed(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "hello"}, headers=_bearer("alice"))
        assert r.status_code == 201
        cid = r.json()["id"]

        r = await c.get("/api/v1/ai/assistant/conversations", headers=_bearer("alice"))
        assert [x["id"] for x in r.json()] == [cid]

        r = await c.delete(f"/api/v1/ai/assistant/conversations/{cid}",
                           headers=_bearer("alice"))
        assert r.status_code == 204


async def test_cross_user_conversation_is_404(session):
    await _seed(session, "alice")
    await _seed(session, "bob")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "alice-only"}, headers=_bearer("alice"))
        cid = r.json()["id"]

        r = await c.get(f"/api/v1/ai/assistant/conversations/{cid}/messages",
                        headers=_bearer("bob"))
        assert r.status_code == 404

        r = await c.delete(f"/api/v1/ai/assistant/conversations/{cid}",
                           headers=_bearer("bob"))
        assert r.status_code == 404
