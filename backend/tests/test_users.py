"""用户接口测试：当前用户信息、改密码、创建用户。"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.project import Project, ProjectMember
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
    old_headers = _bearer("alice")
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            "/api/v1/users/me/password",
            headers=old_headers,
            json={"old_password": VALID_PWD, "new_password": VALID_PWD2},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["token_type"] == "bearer"
        new_token = body["access_token"]
        assert (await c.get("/api/v1/users/me", headers=old_headers)).status_code == 401
        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {new_token}"})).status_code == 200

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
            json={"username": "newbie", "password": VALID_PWD, "display_name": "新人"},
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
            json={"username": "taken", "password": VALID_PWD, "display_name": "占用"},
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
        # 列表返回分页壳 {items, total, page, page_size}
        assert body["total"] == 3
        assert body["page"] == 1
        usernames = sorted(u["username"] for u in body["items"])
        assert usernames == ["admin", "bob", "carol"]
        # 不能漏 password_hash
        for u in body["items"]:
            assert "password_hash" not in u


@pytest.mark.asyncio
async def test_list_users_pagination(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    for i in range(5):
        session.add(User(username=f"u{i}", password_hash=hash_password("p")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            "/api/v1/users",
            params={"page": 2, "page_size": 2},
            headers=_bearer("admin"),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 6
        assert body["page"] == 2
        assert body["page_size"] == 2
        assert [u["username"] for u in body["items"]] == ["u1", "u2"]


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
async def test_delete_user_keeps_projects_and_transfers_ownership(session):
    """删用户保留其名下项目：项目存活，负责人转给执行删除的管理员，
    原成员关系（其它用户）不受影响。"""
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="bob", password_hash=hash_password("x")))
    session.add(User(username="carol", password_hash=hash_password("y")))
    await session.commit()
    users = {
        u.username: u
        for u in (await session.execute(select(User))).scalars().all()
    }
    session.add(Project(code="bob-proj", name="BobProj", owner_id=users["bob"].id))
    await session.commit()
    proj_id = (
        await session.execute(select(Project.id).where(Project.code == "bob-proj"))
    ).scalar_one()
    # carol 是该项目的成员
    session.add(ProjectMember(project_id=proj_id, user_id=users["carol"].id, role="member"))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/users/{users['bob'].id}", headers=_bearer("admin"))
        assert r.status_code == 204

    assert (
        await session.execute(select(User).where(User.username == "bob"))
    ).scalar_one_or_none() is None
    proj = (await session.execute(select(Project).where(Project.id == proj_id))).scalar_one()
    assert proj.owner_id == users["admin"].id
    # carol 的成员关系保留
    kept = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == proj_id,
                ProjectMember.user_id == users["carol"].id,
            )
        )
    ).scalar_one_or_none()
    assert kept is not None


@pytest.mark.asyncio
async def test_cannot_directly_delete_or_disable_admin(session):
    """不能直接删除/禁用管理员：先降级为普通用户后才能操作。"""
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="boss", password_hash=hash_password("x"), is_admin=True))
    await session.commit()
    boss_id = (
        await session.execute(select(User).where(User.username == "boss"))
    ).scalar_one().id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # 直接删除管理员 → 400
        r = await c.delete(f"/api/v1/users/{boss_id}", headers=_bearer("admin"))
        assert r.status_code == 400
        # 直接禁用管理员 → 400
        r = await c.patch(
            f"/api/v1/users/{boss_id}",
            headers=_bearer("admin"),
            json={"is_disabled": True},
        )
        assert r.status_code == 400
        # 降级为普通用户后再删/禁都放行
        r = await c.patch(
            f"/api/v1/users/{boss_id}",
            headers=_bearer("admin"),
            json={"is_admin": False},
        )
        assert r.status_code == 200
        r = await c.patch(
            f"/api/v1/users/{boss_id}",
            headers=_bearer("admin"),
            json={"is_disabled": True},
        )
        assert r.status_code == 200
        r = await c.patch(
            f"/api/v1/users/{boss_id}",
            headers=_bearer("admin"),
            json={"is_disabled": False},
        )
        assert r.status_code == 200
        r = await c.delete(f"/api/v1/users/{boss_id}", headers=_bearer("admin"))
        assert r.status_code == 204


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
                "display_name": "第二管理员",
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
async def test_admin_update_user_cannot_clear_display_name(session):
    # 2026-11-13 起昵称必填（要显示在评论/操作日志），空串不再表示「清空」而是 400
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
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.user.displayNameInvalid"

        # 不传 display_name（None）仍表示「不修改」，只改角色
        r = await c.patch(
            f"/api/v1/users/{bob_id}",
            headers=_bearer("admin"),
            json={"is_admin": True},
        )
        assert r.status_code == 200, r.text
        assert r.json()["display_name"] == "原名"


@pytest.mark.asyncio
async def test_create_user_requires_display_name(session):
    """新建用户昵称必填：缺失/空白/超长 → 400（errors.user.displayNameInvalid）。"""
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        for payload in (
            {"username": "u1", "password": VALID_PWD},
            {"username": "u1", "password": VALID_PWD, "display_name": ""},
            {"username": "u1", "password": VALID_PWD, "display_name": "   "},
            {"username": "u1", "password": VALID_PWD, "display_name": "x" * 101},
        ):
            r = await c.post("/api/v1/users", headers=_bearer("admin"), json=payload)
            assert r.status_code == 400, (payload, r.text)
            assert r.json()["message_key"] == "errors.user.displayNameInvalid"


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


@pytest.mark.asyncio
async def test_list_users_q_and_role_filter(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="alice", password_hash=hash_password("p"), display_name="爱丽丝"))
    session.add(User(username="bob", password_hash=hash_password("p"), display_name="爱丽丝的好友"))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # 用户名模糊
        r = await c.get("/api/v1/users", params={"q": "ali"}, headers=_bearer("admin"))
        assert r.status_code == 200
        assert {u["username"] for u in r.json()["items"]} == {"alice"}
        # 姓名模糊
        r = await c.get("/api/v1/users", params={"q": "爱丽丝"}, headers=_bearer("admin"))
        assert r.status_code == 200
        assert {u["username"] for u in r.json()["items"]} == {"alice", "bob"}
        # 角色筛选
        r = await c.get("/api/v1/users", params={"is_admin": True}, headers=_bearer("admin"))
        assert r.status_code == 200
        assert {u["username"] for u in r.json()["items"]} == {"admin"}
        r = await c.get("/api/v1/users", params={"is_admin": False}, headers=_bearer("admin"))
        assert r.status_code == 200
        assert {u["username"] for u in r.json()["items"]} == {"alice", "bob"}
        # 组合
        r = await c.get("/api/v1/users", params={"q": "爱丽丝", "is_admin": False},
                        headers=_bearer("admin"))
        assert r.status_code == 200
        assert {u["username"] for u in r.json()["items"]} == {"alice", "bob"}


@pytest.mark.asyncio
async def test_disable_user_blocks_login_and_token(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="dave", password_hash=hash_password(VALID_PWD)))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # 禁用
        r = await c.patch("/api/v1/users/2", headers=_bearer("admin"),
                          json={"is_disabled": True})
        assert r.status_code == 200, r.text
        assert r.json()["is_disabled"] is True
        # 登录被拒（403 明确提示，非 401，方便前端区分展示）
        r = await c.post("/api/v1/auth/login",
                         json={"username": "dave", "password": VALID_PWD})
        assert r.status_code == 403
        # 旧 token 鉴权失败
        r = await c.get("/api/v1/users/me", headers=_bearer("dave"))
        assert r.status_code == 401
        # 启用后恢复
        r = await c.patch("/api/v1/users/2", headers=_bearer("admin"),
                          json={"is_disabled": False})
        assert r.status_code == 200
        assert r.json()["is_disabled"] is False
        r = await c.post("/api/v1/auth/login",
                         json={"username": "dave", "password": VALID_PWD})
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_cannot_disable_self(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.patch("/api/v1/users/1", headers=_bearer("admin"),
                          json={"is_disabled": True})
        assert r.status_code == 400


async def _seed_batch_users(session):
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="boss", password_hash=hash_password("x"), is_admin=True))
    session.add(User(username="u1", password_hash=hash_password("x")))
    session.add(User(username="u2", password_hash=hash_password("x")))
    await session.commit()
    users = {
        u.username: u
        for u in (await session.execute(select(User))).scalars().all()
    }
    return users


@pytest.mark.asyncio
async def test_batch_reset_password(session):
    users = await _seed_batch_users(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users/batch",
            headers=_bearer("admin"),
            json={
                "action": "reset_password",
                "user_ids": [users["u1"].id, users["u2"].id],
                "new_password": VALID_PWD,
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body == {"total": 2, "success": 2, "failed": []}
        # 新密码可登录
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "u1", "password": VALID_PWD},
        )
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_batch_reset_password_weak_rejected(session):
    users = await _seed_batch_users(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users/batch",
            headers=_bearer("admin"),
            json={
                "action": "reset_password",
                "user_ids": [users["u1"].id],
                "new_password": "weak",
            },
        )
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_batch_disable_mixed(session):
    users = await _seed_batch_users(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users/batch",
            headers=_bearer("admin"),
            json={
                "action": "disable",
                "user_ids": [users["u1"].id, users["boss"].id, users["admin"].id, 9999],
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total"] == 4
        assert body["success"] == 1
        assert {f["user_id"] for f in body["failed"]} == {
            users["boss"].id, users["admin"].id, 9999,
        }
        # 接口用独立 session，断言前过期本地缓存
        session.expire_all()
        u1 = (
            await session.execute(select(User).where(User.username == "u1"))
        ).scalar_one()
        assert u1.is_disabled is True


@pytest.mark.asyncio
async def test_batch_delete_keeps_projects(session):
    users = await _seed_batch_users(session)
    session.add(
        Project(code="u1-proj", name="U1", owner_id=users["u1"].id)
    )
    await session.commit()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users/batch",
            headers=_bearer("admin"),
            json={
                "action": "delete",
                "user_ids": [users["u1"].id, users["u2"].id, users["boss"].id],
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total"] == 3
        assert body["success"] == 2
        assert [f["username"] for f in body["failed"]] == ["boss"]
    # 项目保留并转给 admin
    proj = (
        await session.execute(select(Project).where(Project.code == "u1-proj"))
    ).scalar_one()
    assert proj.owner_id == users["admin"].id


@pytest.mark.asyncio
async def test_batch_invalid_action_rejected(session):
    users = await _seed_batch_users(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/users/batch",
            headers=_bearer("admin"),
            json={"action": "explode", "user_ids": [users["u1"].id]},
        )
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_must_change_password_cycle(session):
    """REQ-035：新建置 True → 登录返回 flag → 自改清除 → 重置再置 True。"""
    session.add(User(username="admin", password_hash=hash_password("p"), is_admin=True))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # admin 新建用户 bob（初始密码满足强度：大小写+数字）
        r = await c.post(
            "/api/v1/users",
            headers=_bearer("admin"),
            json={"username": "bob", "password": "Init1234", "display_name": "B"},
        )
        assert r.status_code == 201, r.text
        assert r.json()["must_change_password"] is True
        bob_id = r.json()["id"]
        # bob 登录：响应带 flag
        lr = await c.post(
            "/api/v1/auth/login", json={"username": "bob", "password": "Init1234"}
        )
        assert lr.status_code == 200, lr.text
        assert lr.json()["must_change_password"] is True
        # bob 自改密码 → flag 清除，旧 token 立即失效，返回新 token 可用
        old_bob_headers = _bearer("bob")
        cr = await c.put(
            "/api/v1/users/me/password",
            headers=old_bob_headers,
            json={"old_password": "Init1234", "new_password": "Newpass99"},
        )
        assert cr.status_code == 200, cr.text
        new_bob_headers = {"Authorization": f"Bearer {cr.json()['access_token']}"}
        assert (await c.get("/api/v1/users/me", headers=old_bob_headers)).status_code == 401
        me = await c.get("/api/v1/users/me", headers=new_bob_headers)
        assert me.status_code == 200
        assert me.json()["must_change_password"] is False
        # admin 重置 → flag 再次置 True，新 token 也立即失效，须重登
        rr = await c.put(
            f"/api/v1/users/{bob_id}/password",
            headers=_bearer("admin"),
            json={"new_password": "Reset1234"},
        )
        assert rr.status_code == 204, rr.text
        assert (await c.get("/api/v1/users/me", headers=new_bob_headers)).status_code == 401
        lr2 = await c.post(
            "/api/v1/auth/login", json={"username": "bob", "password": "Reset1234"}
        )
        assert lr2.status_code == 200
        me2 = await c.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {lr2.json()['access_token']}"},
        )
        assert me2.json()["must_change_password"] is True


@pytest.mark.asyncio
async def test_list_users_page_size_upper_limit_is_200(session):
    """用户列表 page_size 上限是 200（前端 page-sizes 的最大档），不是 100。

    回归：UserManagementView.vue 的 :page-sizes 是 [20, 50, 100, 200]，而这里曾是
    le=100 —— 选「200条/页」直接 422，表格仍显示上一次的 20 行。

    判别力：users.py 的 le=200 改回 le=100 → ok 那条断言立刻红；
    删掉上限改成无上限 → over 那条断言立刻红。
    """
    # 这些用户一个都不登录，password_hash 只需非空：205 次 bcrypt 太慢，共用一个
    shared_hash = hash_password("p")
    session.add(User(username="admin", password_hash=shared_hash, is_admin=True))
    for i in range(204):
        session.add(User(username=f"u{i:03d}", password_hash=shared_hash))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        ok = await c.get("/api/v1/users", params={"page_size": 200}, headers=_bearer("admin"))
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["page_size"] == 200
        assert body["total"] == 205
        assert len(body["items"]) == 200

        over = await c.get("/api/v1/users", params={"page_size": 201}, headers=_bearer("admin"))
    # 上限还在（不是被改成无上限）
    assert over.status_code == 422, over.text
    err = over.json()["detail"][0]
    assert err["loc"] == ["query", "page_size"]
    assert err["type"] == "less_than_equal"
