"""用户接口测试：当前用户信息、改密码、创建用户。"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.user import User
from app.security import hash_password, create_access_token, verify_password


# ----------------------------------------------------------------------
# 统一一组合规密码常量
# - VALID_PWD / VALID_PWD2 用作 API 入参，必须满足"长度 8-128 + 大小写 + 数字"
# - 不满足强度的密码只能用在 hash_password() 里塞 ORM password_hash 字段（仅做匹配，
#   不经过 schemas 校验），不能作为接口请求 body
# ----------------------------------------------------------------------
VALID_PWD = "Aa345678"
VALID_PWD2 = "Bb345678"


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
    # 注意：old_password 也要走 API 校验，所以这里必须用合规密码
    session.add(User(username="alice", password_hash=hash_password(VALID_PWD)))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/me/password",
            headers=_bearer("alice"),
            json={"old_password": VALID_PWD, "new_password": VALID_PWD2},
        )
        assert r.status_code == 204

    # 验证 DB 里密码确实改了
    found = (await session.execute(select(User).where(User.username == "alice"))).scalar_one()
    assert verify_password(VALID_PWD2, found.password_hash)
    assert not verify_password(VALID_PWD, found.password_hash)


@pytest.mark.asyncio
async def test_change_password_wrong_old(session):
    # ORM 字段不走强度校验，但 new_password 必须合规
    session.add(User(username="alice", password_hash=hash_password("realpwd")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/me/password",
            headers=_bearer("alice"),
            json={"old_password": "WRONG", "new_password": VALID_PWD2},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_create_user_success(session):
    # admin 测试账号必须标记 is_admin=True，否则 require_admin 直接 403
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "newbie", "password": VALID_PWD},
        )
        assert r.status_code == 201
        assert r.json()["username"] == "newbie"


@pytest.mark.asyncio
async def test_create_user_duplicate_conflict(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="taken", password_hash=hash_password("x")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "taken", "password": VALID_PWD},
        )
        assert r.status_code == 409
        assert r.json()["error"] == "conflict"


@pytest.mark.asyncio
async def test_create_user_requires_auth():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            json={"username": "x", "password": VALID_PWD},
        )
        assert r.status_code == 401


# ----------------------------------------------------------------------
# 用户列表 / 管理员重置密码 / 删除用户（admin 接口测试 admin 必须 is_admin=True）
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_users_returns_all(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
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
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="bob", password_hash=hash_password("oldpwd")))
    await session.commit()
    bob_id = (await session.execute(select(User).where(User.username == "bob"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/users/{bob_id}/password",
            headers=_bearer("admin"),
            json={"new_password": VALID_PWD},
        )
        assert r.status_code == 204

    found = (await session.execute(select(User).where(User.username == "bob"))).scalar_one()
    assert verify_password(VALID_PWD, found.password_hash)
    assert not verify_password("oldpwd", found.password_hash)


@pytest.mark.asyncio
async def test_admin_reset_password_user_not_found(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/9999/password",
            headers=_bearer("admin"),
            json={"new_password": VALID_PWD},
        )
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_admin_reset_password_requires_auth():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/1/password",
            json={"new_password": VALID_PWD},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_delete_user_success(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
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
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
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
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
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


# ----------------------------------------------------------------------
# 管理员权限拦截 - 非 admin 调用用户管理类接口必须 403
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_users_requires_admin(session):
    # 普通用户（is_admin 默认 False）
    session.add(User(username="bob", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users", headers=_bearer("bob"))
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_create_user_requires_admin(session):
    session.add(User(username="bob", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("bob"),
            json={"username": "evil", "password": VALID_PWD},
        )
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_admin_reset_password_requires_admin(session):
    session.add(User(username="bob", password_hash=hash_password("p")))
    session.add(User(username="carol", password_hash=hash_password("p")))
    await session.commit()
    target_id = (
        await session.execute(select(User).where(User.username == "carol"))
    ).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/users/{target_id}/password",
            headers=_bearer("bob"),
            json={"new_password": VALID_PWD},
        )
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_delete_user_requires_admin(session):
    session.add(User(username="bob", password_hash=hash_password("p")))
    session.add(User(username="carol", password_hash=hash_password("p")))
    await session.commit()
    target_id = (
        await session.execute(select(User).where(User.username == "carol"))
    ).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/users/{target_id}", headers=_bearer("bob"))
        assert r.status_code == 403


# ----------------------------------------------------------------------
# 密码强度规则
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_password_strength_too_short(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "newbie", "password": "Aa1"},
        )
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_password_strength_no_upper(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "newbie", "password": "aa345678"},
        )
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_password_strength_no_lower(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "newbie", "password": "AA345678"},
        )
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_password_strength_no_digit(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "newbie", "password": "Aabcdefg"},
        )
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_change_password_weak(session):
    session.add(User(username="alice", password_hash=hash_password(VALID_PWD)))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/me/password",
            headers=_bearer("alice"),
            json={"old_password": VALID_PWD, "new_password": "abc"},
        )
        assert r.status_code == 422


# ----------------------------------------------------------------------
# 新字段 display_name / is_admin
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_create_user_with_display_name(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={
                "username": "newbie",
                "password": VALID_PWD,
                "display_name": "张三",
                "is_admin": False,
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["username"] == "newbie"
        assert body["display_name"] == "张三"
        assert body["is_admin"] is False


@pytest.mark.asyncio
async def test_create_user_promote_admin(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={
                "username": "second-admin",
                "password": VALID_PWD,
                "is_admin": True,
            },
        )
        assert r.status_code == 201
        assert r.json()["is_admin"] is True


# ----------------------------------------------------------------------
# 管理员编辑用户（姓名 / 角色）
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_admin_update_user_display_name(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="bob", password_hash=hash_password("x")))
    await session.commit()
    bob_id = (await session.execute(select(User).where(User.username == "bob"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.patch(
            f"/api/v1/users/{bob_id}",
            headers=_bearer("admin"),
            json={"display_name": "鲍勃"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["display_name"] == "鲍勃"
        # 角色未传，应保留
        assert body["is_admin"] is False


@pytest.mark.asyncio
async def test_admin_update_user_promote(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="bob", password_hash=hash_password("x")))
    await session.commit()
    bob_id = (await session.execute(select(User).where(User.username == "bob"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.patch(
            f"/api/v1/users/{bob_id}",
            headers=_bearer("admin"),
            json={"is_admin": True},
        )
        assert r.status_code == 200
        assert r.json()["is_admin"] is True


@pytest.mark.asyncio
async def test_admin_update_user_clear_display_name(session):
    # display_name 传空字符串视为「清空」
    session.add(User(
        username="admin",
        password_hash=hash_password("p"),
        is_admin=True,
    ))
    session.add(User(
        username="bob",
        display_name="原名",
        password_hash=hash_password("x"),
    ))
    await session.commit()
    bob_id = (await session.execute(select(User).where(User.username == "bob"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.patch(
            f"/api/v1/users/{bob_id}",
            headers=_bearer("admin"),
            json={"display_name": ""},
        )
        assert r.status_code == 200
        assert r.json()["display_name"] is None


@pytest.mark.asyncio
async def test_admin_update_user_cannot_self_demote(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()
    admin_id = (await session.execute(select(User).where(User.username == "admin"))).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.patch(
            f"/api/v1/users/{admin_id}",
            headers=_bearer("admin"),
            json={"is_admin": False},
        )
        assert r.status_code == 400


@pytest.mark.asyncio
async def test_admin_update_user_requires_admin(session):
    session.add(User(username="bob", password_hash=hash_password("p")))
    session.add(User(username="carol", password_hash=hash_password("p")))
    await session.commit()
    target_id = (
        await session.execute(select(User).where(User.username == "carol"))
    ).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.patch(
            f"/api/v1/users/{target_id}",
            headers=_bearer("bob"),
            json={"display_name": "x"},
        )
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_admin_update_user_not_found(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.patch(
            "/api/v1/users/9999",
            headers=_bearer("admin"),
            json={"display_name": "x"},
        )
        assert r.status_code == 404


# ----------------------------------------------------------------------
# 普通用户都可用的 /users/search
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_search_users_by_username_prefix(session):
    session.add(User(username="alice", password_hash=hash_password("p")))
    session.add(User(username="albert", display_name="阿尔伯特", password_hash=hash_password("p")))
    session.add(User(username="bob", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users/search?q=al", headers=_bearer("alice"))
        assert r.status_code == 200
        names = sorted(u["username"] for u in r.json())
        assert names == ["albert", "alice"]


@pytest.mark.asyncio
async def test_search_users_by_display_name(session):
    session.add(User(username="alice", password_hash=hash_password("p")))
    session.add(User(username="u01", display_name="张三", password_hash=hash_password("p")))
    session.add(User(username="u02", display_name="李四", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users/search?q=张", headers=_bearer("alice"))
        assert r.status_code == 200
        body = r.json()
        assert len(body) == 1
        assert body[0]["username"] == "u01"
        assert body[0]["display_name"] == "张三"


@pytest.mark.asyncio
async def test_search_users_empty_q_returns_top_n(session):
    # 关键词留空时，返回前 N 个，便于刚 focus 就有候选
    for i in range(12):
        session.add(User(username=f"user{i:02d}", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            "/api/v1/users/search?limit=5",
            headers=_bearer("user00"),
        )
        assert r.status_code == 200
        assert len(r.json()) == 5


@pytest.mark.asyncio
async def test_search_users_requires_auth():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/users/search?q=a")
        assert r.status_code == 401
