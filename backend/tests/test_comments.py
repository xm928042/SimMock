"""WP10：项目协作评论。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="c-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="c-p", name="c-p", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


@pytest.mark.asyncio
async def test_comment_create_list_delete(session):
    u, p, a = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "这里要加边界值"},
        )
        assert r.status_code == 201, r.text
        cid = r.json()["id"]
        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}", headers=_bearer(u.username)
        )).json()
        assert len(rows) == 1 and rows[0]["body"] == "这里要加边界值"
        d = await c.delete(f"/api/v1/comments/{cid}", headers=_bearer(u.username))
        assert d.status_code == 204
        rows = (await c.get(f"/api/v1/projects/{p.id}/comments", headers=_bearer(u.username))).json()
        assert rows == []
