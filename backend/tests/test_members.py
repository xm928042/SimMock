"""项目成员管理接口测试。"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import hash_password, create_access_token


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_user(session, username: str):
    session.add(User(username=username, password_hash=hash_password("p")))
    await session.commit()


async def _create_project(client, owner_username: str, code: str = "test-1") -> int:
    r = await client.post(
        "/api/v1/projects",
        headers=_bearer(owner_username),
        json={"code": code, "name": "Test"},
    )
    assert r.status_code == 201
    return r.json()["id"]


@pytest.mark.asyncio
async def test_list_members_includes_owner(session):
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")

        r = await c.get(f"/api/v1/projects/{pid}/members", headers=_bearer("alice"))
        assert r.status_code == 200
        members = r.json()
        assert len(members) == 1
        assert members[0]["username"] == "alice"
        assert members[0]["role"] == "owner"


@pytest.mark.asyncio
async def test_add_member_success(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")

        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob"},
        )
        assert r.status_code == 201
        assert r.json()["username"] == "bob"
        assert r.json()["role"] == "member"

        # 列表应该有 2 个：alice(owner) + bob(member)
        r = await c.get(f"/api/v1/projects/{pid}/members", headers=_bearer("alice"))
        usernames = {m["username"] for m in r.json()}
        assert usernames == {"alice", "bob"}


@pytest.mark.asyncio
async def test_add_member_user_not_exist(session):
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "ghost"},
        )
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_add_member_duplicate(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob"},
        )
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob"},
        )
        assert r.status_code == 409


@pytest.mark.asyncio
async def test_add_owner_as_member_rejected(session):
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "alice"},
        )
        assert r.status_code == 409


@pytest.mark.asyncio
async def test_add_member_only_owner(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    await _seed_user(session, "carol")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        # bob 不是 owner -> 403
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("bob"),
            json={"username": "carol"},
        )
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_remove_member_success(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob"},
        )

        # 查 bob 的 user_id
        members = (await c.get(
            f"/api/v1/projects/{pid}/members", headers=_bearer("alice")
        )).json()
        bob_id = next(m["user_id"] for m in members if m["username"] == "bob")

        r = await c.delete(
            f"/api/v1/projects/{pid}/members/{bob_id}", headers=_bearer("alice")
        )
        assert r.status_code == 204


@pytest.mark.asyncio
async def test_cannot_remove_owner(session):
    await _seed_user(session, "alice")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        members = (await c.get(
            f"/api/v1/projects/{pid}/members", headers=_bearer("alice")
        )).json()
        alice_id = members[0]["user_id"]
        r = await c.delete(
            f"/api/v1/projects/{pid}/members/{alice_id}", headers=_bearer("alice")
        )
        assert r.status_code == 400


async def _project_with_member(c, pid: str, owner: str, member: str) -> int:
    """给项目添加一个成员，返回该成员的 user_id。"""
    await c.post(
        f"/api/v1/projects/{pid}/members",
        headers=_bearer(owner),
        json={"username": member},
    )
    members = (await c.get(
        f"/api/v1/projects/{pid}/members", headers=_bearer(owner)
    )).json()
    return next(m["user_id"] for m in members if m["username"] == member)


@pytest.mark.asyncio
async def test_transfer_owner_success(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        bob_id = await _project_with_member(c, pid, "alice", "bob")

        r = await c.post(
            f"/api/v1/projects/{pid}/transfer",
            headers=_bearer("alice"),
            json={"user_id": bob_id},
        )
        assert r.status_code == 200
        assert r.json()["username"] == "bob"
        assert r.json()["role"] == "owner"

        # bob 成为负责人，alice 自动变为普通成员
        members = (await c.get(
            f"/api/v1/projects/{pid}/members", headers=_bearer("bob")
        )).json()
        roles = {m["username"]: m["role"] for m in members}
        assert roles == {"bob": "owner", "alice": "member"}

        # 前负责人不再有 owner 权限：删成员应 403
        r = await c.delete(
            f"/api/v1/projects/{pid}/members/{bob_id}", headers=_bearer("alice")
        )
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_transfer_owner_requires_member(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "carol")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        # REQ-034：carol 不是成员也可转让（自动先加入），断言一步完成
        r = await c.get("/api/v1/users/search?q=carol", headers=_bearer("alice"))
        carol_id = next(u["id"] for u in r.json() if u["username"] == "carol")
        r = await c.post(
            f"/api/v1/projects/{pid}/transfer",
            headers=_bearer("alice"),
            json={"user_id": carol_id},
        )
        assert r.status_code == 200, r.text
        # 转让后 carol 是 owner 且不在成员表（owner 不入表）
        proj = await c.get(f"/api/v1/projects/{pid}", headers=_bearer("carol"))
        assert proj.status_code == 200


@pytest.mark.asyncio
async def test_transfer_owner_only_owner(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        await _project_with_member(c, pid, "alice", "bob")
        members = (await c.get(
            f"/api/v1/projects/{pid}/members", headers=_bearer("alice")
        )).json()
        alice_id = next(m["user_id"] for m in members if m["username"] == "alice")

        # bob（普通成员）无权转让
        r = await c.post(
            f"/api/v1/projects/{pid}/transfer",
            headers=_bearer("bob"),
            json={"user_id": alice_id},
        )
        assert r.status_code == 403
        # 转让给自己（已是负责人）应 400
        r = await c.post(
            f"/api/v1/projects/{pid}/transfer",
            headers=_bearer("alice"),
            json={"user_id": alice_id},
        )
        assert r.status_code == 400


@pytest.mark.asyncio
async def test_batch_add_members_mixed(session):
    """REQ-032：批量添加逐行成功/失败，单行失败不影响其他。"""
    owner = User(username="owner", password_hash=hash_password("p"))
    session.add(owner)
    session.add(User(username="u1", password_hash=hash_password("p")))
    session.add(User(username="u2", password_hash=hash_password("p")))
    await session.commit()
    await session.refresh(owner)
    p = Project(code="mb", name="mb", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    u2 = (await session.execute(select(User).where(User.username == "u2"))).scalars().one()
    session.add(ProjectMember(project_id=p.id, user_id=u2.id))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/members/batch",
            headers=_bearer("owner"),
            json={"usernames": ["u1", "u2", "ghost", "owner", "", "u1"]},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"] == ["u1"]
    # reason 是前端 i18n 的输入（不能只断言中文 message：英文界面直出中文就靠它避免）
    assert {f["username"]: (f["message"], f["reason"]) for f in body["failed"]} == {
        "u2": ("已是成员", "already_member"),
        "ghost": ("用户不存在", "not_found"),
        "owner": ("owner 无需添加", "owner"),
    }


@pytest.mark.asyncio
async def test_transfer_to_non_member_auto_adds(session):
    """REQ-034：转让给非成员时自动先加入，一步完成。"""
    owner = User(username="owner", password_hash=hash_password("p"))
    session.add(owner)
    session.add(User(username="newbie", password_hash=hash_password("p")))
    await session.commit()
    await session.refresh(owner)
    nb = (await session.execute(select(User).where(User.username == "newbie"))).scalars().one()
    p = Project(code="tf", name="tf", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/transfer",
            headers=_bearer("owner"),
            json={"user_id": nb.id},
        )
    assert r.status_code == 200, r.text
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        p2 = (await s2.execute(select(Project).where(Project.id == p.id))).scalars().one()
        assert p2.owner_id == nb.id
        mems = (await s2.execute(
            select(ProjectMember).where(ProjectMember.project_id == p.id))).scalars().all()
        assert {m.user_id for m in mems} == {owner.id}


@pytest.mark.asyncio
async def test_viewer_read_ok_write_forbidden(session):
    """REQ-033：viewer 可读不可写；可升级为 member。"""
    owner = User(username="owner", password_hash=hash_password("p"))
    session.add(owner)
    session.add(User(username="eye", password_hash=hash_password("p")))
    await session.commit()
    await session.refresh(owner)
    eye = (await session.execute(select(User).where(User.username == "eye"))).scalars().one()
    p = Project(code="vw", name="vw", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=eye.id, role="viewer"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 读：成员列表可见
        r = await c.get(f"/api/v1/projects/{p.id}/members", headers=_bearer("eye"))
        assert r.status_code == 200, r.text
        # 写：建接口被拦
        w = await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("eye"),
            json={"method": "GET", "path": "/x", "match_type": "exact"},
        )
        assert w.status_code == 403, w.text
        # owner 升级为 member 后可写
        u = await c.patch(
            f"/api/v1/projects/{p.id}/members/{eye.id}",
            headers=_bearer("owner"),
            json={"role": "member"},
        )
        assert u.status_code == 200, u.text
        assert u.json()["role"] == "member"
        w2 = await c.post(
            f"/api/v1/projects/{p.id}/apis",
            headers=_bearer("eye"),
            json={"method": "GET", "path": "/x", "match_type": "exact"},
        )
        assert w2.status_code == 201, w2.text


@pytest.mark.asyncio
async def test_project_admin_can_manage_members_not_transfer_or_delete(session):
    """WP17：项目 admin 可加人/改角色，但不能转让负责人或删项目。"""
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    await _seed_user(session, "carol")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob", "role": "admin"},
        )
        assert r.status_code == 201, r.text
        bob_id = r.json()["user_id"]

        # admin 可加人
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("bob"),
            json={"username": "carol"},
        )
        assert r.status_code == 201, r.text
        carol_id = r.json()["user_id"]

        # admin 可改角色
        r = await c.patch(
            f"/api/v1/projects/{pid}/members/{carol_id}",
            headers=_bearer("bob"),
            json={"role": "viewer"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["role"] == "viewer"

        # admin 不能转让负责人
        r = await c.post(
            f"/api/v1/projects/{pid}/transfer",
            headers=_bearer("bob"),
            json={"user_id": bob_id},
        )
        assert r.status_code == 403, r.text

        # admin 不能删项目
        r = await c.delete(f"/api/v1/projects/{pid}", headers=_bearer("bob"))
        assert r.status_code == 403, r.text

        # admin 可改项目设置 / 创建项目令牌（a7546bb6 把这两项扩到项目
        # admin；前端 canManageProjectSettings 同口径）；转让与删除仍走
        # require_owner。
        r = await c.put(
            f"/api/v1/projects/{pid}",
            headers=_bearer("bob"),
            json={"name": "hijack"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "hijack"
        r = await c.post(
            f"/api/v1/projects/{pid}/tokens",
            headers=_bearer("bob"),
            json={"name": "ci"},
        )
        assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_viewer_cannot_manage_members(session):
    await _seed_user(session, "alice")
    await _seed_user(session, "eye")
    await _seed_user(session, "carol")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "eye", "role": "viewer"},
        )
        assert r.status_code == 201, r.text
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("eye"),
            json={"username": "carol"},
        )
        assert r.status_code == 403, r.text


# ---- 添加成员弹窗候选 + 批量移除（2026-11-16）----


@pytest.mark.asyncio
async def test_member_candidates_exclude_owner_and_members(session):
    """候选接口只返回尚未加入项目的用户：排除 owner 与现有成员。"""
    owner = User(username="owner", password_hash=hash_password("p"))
    session.add(owner)
    session.add_all([
        User(username="joined", password_hash=hash_password("p")),
        User(username="free1", password_hash=hash_password("p")),
        User(username="free2", password_hash=hash_password("p")),
    ])
    await session.commit()
    await session.refresh(owner)
    joined = (await session.execute(select(User).where(User.username == "joined"))).scalars().one()
    p = Project(code="cand", name="cand", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=joined.id))
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/member-candidates", headers=_bearer("owner")
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert {u["username"] for u in body["items"]} == {"free1", "free2"}
        assert body["total"] == 2

        r = await c.get(
            f"/api/v1/projects/{p.id}/member-candidates",
            headers=_bearer("owner"),
            params={"q": "free2"},
        )
        assert r.status_code == 200, r.text
        assert {u["username"] for u in r.json()["items"]} == {"free2"}


@pytest.mark.asyncio
async def test_member_candidates_requires_project_admin(session):
    """普通成员（非 admin/owner）不能拉候选名单。"""
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    await _seed_user(session, "carol")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob"},
        )
        r = await c.get(
            f"/api/v1/projects/{pid}/member-candidates", headers=_bearer("bob")
        )
        assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_batch_remove_members_mixed(session):
    """批量移除逐条成功/失败：owner 与非成员失败，其余成功。"""
    owner = User(username="owner", password_hash=hash_password("p"))
    session.add(owner)
    session.add_all([
        User(username="keep", password_hash=hash_password("p")),
        User(username="drop", password_hash=hash_password("p")),
    ])
    await session.commit()
    await session.refresh(owner)
    keep = (await session.execute(select(User).where(User.username == "keep"))).scalars().one()
    drop = (await session.execute(select(User).where(User.username == "drop"))).scalars().one()
    p = Project(code="rmb", name="rmb", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add_all([
        ProjectMember(project_id=p.id, user_id=keep.id),
        ProjectMember(project_id=p.id, user_id=drop.id),
    ])
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/members/batch-remove",
            headers=_bearer("owner"),
            json={"user_ids": [drop.id, owner.id, 999999]},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["removed"] == [drop.id]
        assert {f["user_id"]: f["message"] for f in body["failed"]} == {
            owner.id: "owner 无需移除",
            999999: "该用户不是项目成员",
        }

        members = (
            await c.get(f"/api/v1/projects/{p.id}/members", headers=_bearer("owner"))
        ).json()
        assert {m["username"] for m in members} == {"owner", "keep"}


@pytest.mark.asyncio
async def test_batch_remove_members_requires_project_admin(session):
    """普通成员不能批量移除。"""
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    await _seed_user(session, "carol")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        carol_id = (
            await c.post(
                f"/api/v1/projects/{pid}/members",
                headers=_bearer("alice"),
                json={"username": "carol"},
            )
        ).json()["user_id"]
        await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob"},
        )
        r = await c.post(
            f"/api/v1/projects/{pid}/members/batch-remove",
            headers=_bearer("bob"),
            json={"user_ids": [carol_id]},
        )
        assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_batch_remove_members_over_limit(session):
    """单次上限 50，超限整批拒绝（避免一次事务锁太久）。"""
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        r = await c.post(
            f"/api/v1/projects/{pid}/members/batch-remove",
            headers=_bearer("alice"),
            json={"user_ids": list(range(1, 52))},
        )
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.member.batchTooLarge"


@pytest.mark.asyncio
async def test_batch_remove_members_admin_positive(session):
    """项目管理员（非 owner）也能批量移除成员。"""
    await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    await _seed_user(session, "carol")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        r = await c.post(
            f"/api/v1/projects/{pid}/members",
            headers=_bearer("alice"),
            json={"username": "bob", "role": "admin"},
        )
        assert r.status_code == 201, r.text
        carol_id = (
            await c.post(
                f"/api/v1/projects/{pid}/members",
                headers=_bearer("alice"),
                json={"username": "carol"},
            )
        ).json()["user_id"]

        r = await c.post(
            f"/api/v1/projects/{pid}/members/batch-remove",
            headers=_bearer("bob"),
            json={"user_ids": [carol_id]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["removed"] == [carol_id]


@pytest.mark.asyncio
async def test_batch_remove_members_dedup_ids(session):
    """重复 user_id 只处理一次：不会在 removed 里重复、也不会重复审计。"""
    owner = User(username="owner", password_hash=hash_password("p"))
    session.add(owner)
    session.add(User(username="drop", password_hash=hash_password("p")))
    await session.commit()
    await session.refresh(owner)
    drop = (await session.execute(select(User).where(User.username == "drop"))).scalars().one()
    p = Project(code="dedup", name="dedup", owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    session.add(ProjectMember(project_id=p.id, user_id=drop.id))
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/members/batch-remove",
            headers=_bearer("owner"),
            json={"user_ids": [drop.id, drop.id]},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["removed"] == [drop.id]
        assert body["failed"] == []


@pytest.mark.asyncio
async def test_batch_remove_members_101_still_400(session):
    """上限在路由层校验：101 个也必须是 400 + 可读文案，不能退化成 422。"""
    await _seed_user(session, "alice")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        pid = await _create_project(c, "alice")
        r = await c.post(
            f"/api/v1/projects/{pid}/members/batch-remove",
            headers=_bearer("alice"),
            json={"user_ids": list(range(1, 102))},
        )
        assert r.status_code == 400, r.text
        assert r.json()["message_key"] == "errors.member.batchTooLarge"
