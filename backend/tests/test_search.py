"""REQ-060：全局搜索（可见性过滤 + 上限）。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


@pytest.mark.asyncio
async def test_global_search_scoped(session):
    session.add(User(username="alice", password_hash=hash_password("p")))
    session.add(User(username="bob", password_hash=hash_password("p")))
    await session.commit()
    await session.refresh(
        (await session.execute(select(User).where(User.username == "alice"))).scalars().one()
    )
    alice = (await session.execute(select(User).where(User.username == "alice"))).scalars().one()
    bob = (await session.execute(select(User).where(User.username == "bob"))).scalars().one()
    p1 = Project(code="s1", name="搜一", owner_id=alice.id)
    p2 = Project(code="s2", name="搜二", owner_id=bob.id, is_public=False)
    session.add_all([p1, p2])
    await session.commit()
    await session.refresh(p1)
    await session.refresh(p2)
    a = Api(project_id=p2.id, method="GET", path="/secret", name="机密")
    session.add(a)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # alice 搜不到 bob 私项目的接口
        r = await c.get("/api/v1/search", params={"q": "secret"}, headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert r.json()["apis"] == []
        # 项目名可搜到自己的
        r2 = await c.get("/api/v1/search", params={"q": "搜一"}, headers=_bearer("alice"))
        assert [p["code"] for p in r2.json()["projects"]] == ["s1"]
        # bob 搜到自己的
        r3 = await c.get("/api/v1/search", params={"q": "secret"}, headers=_bearer("bob"))
        assert [x["path"] for x in r3.json()["apis"]] == ["/secret"]
