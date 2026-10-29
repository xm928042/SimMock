"""个人可用 AI 配置的选择 API 与管理员「允许个人使用」开关。"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.ai_config import AIConfig
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    u = User(username="alice", password_hash=hash_password("p"))
    admin = User(username="root", password_hash=hash_password("p"), is_admin=True)
    session.add_all([u, admin])
    session.add_all([
        AIConfig(name="personal", scope="system", base_url="http://x", model="m1",
                 api_key_enc="x", allow_personal_use=True, is_enabled=True),
        AIConfig(name="project-only", scope="system", base_url="http://x", model="m2",
                 api_key_enc="x", allow_personal_use=False, is_enabled=True),
    ])
    await session.commit()
    await session.refresh(u)
    return u


async def _config_id(session, name: str) -> int:
    return (await session.execute(
        select(AIConfig.id).where(AIConfig.name == name)
    )).scalar_one()


async def test_list_only_personal_configs(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/users/me/ai-configs", headers=_bearer("alice"))
    assert r.status_code == 200
    assert [x["name"] for x in r.json()] == ["personal"]


async def test_set_default_rejects_non_personal(session):
    await _seed(session)
    # 不写死自增 id：测试库每次清行但不重置 AUTO_INCREMENT
    blocked = await _config_id(session, "project-only")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put("/api/v1/users/me/ai-config", json={"config_id": blocked},
                        headers=_bearer("alice"))
    assert r.status_code == 400


async def test_set_default_accepts_personal(session):
    await _seed(session)
    allowed = await _config_id(session, "personal")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put("/api/v1/users/me/ai-config", json={"config_id": allowed},
                        headers=_bearer("alice"))
        assert r.status_code == 204
        r = await c.get("/api/v1/users/me/ai-configs", headers=_bearer("alice"))
    rows = r.json()
    assert [x["id"] for x in rows if x["is_default"]] == [allowed]


async def test_admin_toggles_allow_personal_use(session):
    await _seed(session)
    target = await _config_id(session, "project-only")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put(f"/api/v1/ai-providers/{target}",
                        json={"allow_personal_use": True},
                        headers=_bearer("root"))
        assert r.status_code == 200
        assert r.json()["allow_personal_use"] is True
