"""用户接口测试：当前用户信息、改密码、创建用户。"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.user import User
from app.security import hash_password, create_access_token, verify_password


def _bearer(username: str) -> dict:
    """生成测试用 Authorization header。"""
    token = create_access_token(username)
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_get_me_returns_current_user(session):
    session.add(User(username="alice", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users/me", headers=_bearer("alice"))
        assert r.status_code == 200
        body = r.json()
        assert body["username"] == "alice"
        assert "password_hash" not in body
        assert "id" in body
        assert "created_at" in body


@pytest.mark.asyncio
async def test_get_me_no_token_returns_401():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users/me")
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_change_password_success(session):
    session.add(User(username="alice", password_hash=hash_password("old123")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/me/password",
            headers=_bearer("alice"),
            json={"old_password": "old123", "new_password": "new456"},
        )
        assert r.status_code == 204

    # 验证 DB 里密码确实改了
    found = (await session.execute(select(User).where(User.username == "alice"))).scalar_one()
    assert verify_password("new456", found.password_hash)
    assert not verify_password("old123", found.password_hash)


@pytest.mark.asyncio
async def test_change_password_wrong_old(session):
    session.add(User(username="alice", password_hash=hash_password("real")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/me/password",
            headers=_bearer("alice"),
            json={"old_password": "WRONG", "new_password": "new456"},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_create_user_success(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "newbie", "password": "secret"},
        )
        assert r.status_code == 201
        assert r.json()["username"] == "newbie"


@pytest.mark.asyncio
async def test_create_user_duplicate_conflict(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    session.add(User(username="taken", password_hash=hash_password("x")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "taken", "password": "secret"},
        )
        assert r.status_code == 409
        assert r.json()["error"] == "conflict"


@pytest.mark.asyncio
async def test_create_user_requires_auth():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            json={"username": "x", "password": "y"},
        )
        assert r.status_code == 401


# ----------------------------------------------------------------------
# 用户列表 / 管理员重置密码 / 删除用户
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_users_returns_all(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    session.add(User(username="bob", password_hash=hash_password("p")))
    session.add(User(username="carol", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users", headers=_bearer("admin"))
        assert r.status_code == 200
        body = r.json()
        # 列表返回的是数组（不分页，V1 用户量不大）
        assert isinstance(body, list)
        usernames = sorted(u["username"] for u in body)
        assert usernames == ["admin", "bob", "carol"]
        # 不能漏 password_hash
        for u in body:
            assert "password_hash" not in u


@pytest.mark.asyncio
async def test_list_users_requires_auth():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users")
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_admin_reset_password_success(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    session.add(User(username="bob", password_hash=hash_password("oldpwd")))
    await session.commit()
    bob_id = (await session.execute(select(User).where(User.username == "bob"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/users/{bob_id}/password",
            headers=_bearer("admin"),
            json={"new_password": "freshone"},
        )
        assert r.status_code == 204

    found = (await session.execute(select(User).where(User.username == "bob"))).scalar_one()
    assert verify_password("freshone", found.password_hash)
    assert not verify_password("oldpwd", found.password_hash)


@pytest.mark.asyncio
async def test_admin_reset_password_user_not_found(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/9999/password",
            headers=_bearer("admin"),
            json={"new_password": "freshone"},
        )
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_admin_reset_password_requires_auth():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/1/password",
            json={"new_password": "freshone"},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_delete_user_success(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    session.add(User(username="bob", password_hash=hash_password("x")))
    await session.commit()
    bob_id = (await session.execute(select(User).where(User.username == "bob"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/users/{bob_id}", headers=_bearer("admin"))
        assert r.status_code == 204

    gone = (await session.execute(select(User).where(User.username == "bob"))).scalar_one_or_none()
    assert gone is None


@pytest.mark.asyncio
async def test_delete_user_cannot_delete_self(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    await session.commit()
    admin_id = (await session.execute(select(User).where(User.username == "admin"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/users/{admin_id}", headers=_bearer("admin"))
        assert r.status_code == 400

    still = (await session.execute(select(User).where(User.username == "admin"))).scalar_one_or_none()
    assert still is not None


@pytest.mark.asyncio
async def test_delete_user_not_found(session):
    session.add(User(username="admin", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete("/api/v1/users/9999", headers=_bearer("admin"))
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_delete_user_requires_auth():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete("/api/v1/users/1")
        assert r.status_code == 401
