"""WP10：项目 Webhook CRUD 与事件校验。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="w-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="w-p", name="w-p", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


@pytest.mark.asyncio
async def test_webhook_crud_and_secret_hidden(session):
    u, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(u.username),
            json={"url": "https://1.1.1.1/hook", "secret": "s3cret", "events": ["example.updated"]},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["has_secret"] is True and "secret" not in body
        wid = body["id"]
        rows = (await c.get(f"/api/v1/projects/{p.id}/webhooks", headers=_bearer(u.username))).json()
        assert len(rows) == 1
        bad = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(u.username),
            json={"url": "https://1.1.1.1/hook", "events": ["nope"]},
        )
        assert bad.status_code == 400
        d = await c.delete(f"/api/v1/projects/{p.id}/webhooks/{wid}", headers=_bearer(u.username))
        assert d.status_code == 204
