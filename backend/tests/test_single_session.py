"""单点登录（single_session 开关）测试。

覆盖：
1. 开关打开后，新登录会把旧登录挤下线（旧 token 401「登录态已失效」，新 token 200）
2. 开关默认关闭：多处登录互不影响
3. 打开开关不影响已登录会话（与 jwt_expires_min 同口径：下次登录起生效）
4. 存量无 sv 声明的 token 不受影响（向前兼容）
5. 设置注册表包含 single_session（登录安全组，bool，默认 false），管理员可开合
"""

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.system_settings import set_setting


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str = "alice") -> None:
    session.add(User(username=username, password_hash=hash_password("pwd123")))
    await session.commit()


async def _login(c: AsyncClient, username: str = "alice") -> str:
    r = await c.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "pwd123"},
    )
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


async def _authed_get(c: AsyncClient, token: str):
    return await c.get("/api/v1/projects", headers={"Authorization": f"Bearer {token}"})


@pytest.mark.asyncio
async def test_single_session_kicks_previous_login(session):
    """开关打开：第二次登录后旧 token 失效、新 token 可用。"""
    await _seed(session)
    await set_setting(session, "single_session", "true", None)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        t1 = await _login(c)
        t2 = await _login(c)
        assert t1 != t2

        r = await _authed_get(c, t1)
        assert r.status_code == 401
        assert r.json()["message"] == "登录态已失效，请重新登录"

        r = await _authed_get(c, t2)
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_multi_login_allowed_when_off(session):
    """开关关闭（默认）：两处登录的 token 同时有效。"""
    await _seed(session)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        t1 = await _login(c)
        t2 = await _login(c)
        assert (await _authed_get(c, t1)).status_code == 200
        assert (await _authed_get(c, t2)).status_code == 200


@pytest.mark.asyncio
async def test_toggle_on_does_not_kill_existing_session(session):
    """打开开关本身不踢人：已登录会话用到下次登录被挤掉为止。"""
    await _seed(session)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        t1 = await _login(c)
        await set_setting(session, "single_session", "true", None)
        # 开关刚打开，旧会话仍在
        assert (await _authed_get(c, t1)).status_code == 200
        # 再次登录才挤掉它
        t2 = await _login(c)
        assert (await _authed_get(c, t1)).status_code == 401
        assert (await _authed_get(c, t2)).status_code == 200


@pytest.mark.asyncio
async def test_legacy_token_without_sv_claim(session):
    """存量 token（无 sv 声明）按版本 0 处理，与 user 默认值相等，不受影响。"""
    await _seed(session)
    token = create_access_token("alice")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await _authed_get(c, token)
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_single_session_setting_registered(session):
    """注册表包含 single_session：bool、登录安全组、默认关闭；管理员 PUT 生效。"""
    session.add(User(username="root", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
        assert r.status_code == 200, r.text
        it = {i["key"]: i for i in r.json()["settings"]}["single_session"]
        assert it["type"] == "bool"
        assert it["group"] == "登录安全"
        assert it["effective"] is False
        assert it["source"] == "default"

        r = await c.put(
            "/api/v1/system-settings/single_session",
            headers=_bearer("root"),
            json={"value": True},
        )
        assert r.status_code == 200, r.text
        assert r.json()["effective"] is True
