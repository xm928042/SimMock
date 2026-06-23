"""项目成员管理接口测试。"""

import pytest
from httpx import ASGITransport, AsyncClient
from app.main import app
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
