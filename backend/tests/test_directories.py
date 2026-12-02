"""目录 CRUD 接口测试。

覆盖：
- 创建（根目录 / 子目录 / 同级重名 / 跨项目 parent）
- 列表
- 修改（改名 / 移动 / 不能成环 / 不能与自己同级重名）
- 删除（递归子目录）
- 权限（非成员 403、未登录 401）
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.directory import Directory
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_user(session, username: str) -> User:
    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _seed_project(session, owner: User, code: str = "demo") -> Project:
    project = Project(code=code, name="Demo", owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


@pytest.mark.asyncio
async def test_create_root_directory(session):
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/directories",
            headers=_bearer("alice"),
            json={"name": "用户管理"},
        )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "用户管理"
    assert body["parent_id"] == 0
    assert body["project_id"] == project.id


@pytest.mark.asyncio
async def test_create_subdirectory(session):
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)

    parent = Directory(project_id=project.id, parent_id=0, name="root")
    session.add(parent)
    await session.commit()
    await session.refresh(parent)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/directories",
            headers=_bearer("alice"),
            json={"name": "子目录", "parent_id": parent.id},
        )
    assert r.status_code == 201
    assert r.json()["parent_id"] == parent.id


@pytest.mark.asyncio
async def test_create_directory_duplicate_name(session):
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        await c.post(
            f"/api/v1/projects/{project.id}/directories",
            headers=_bearer("alice"),
            json={"name": "dup"},
        )
        r = await c.post(
            f"/api/v1/projects/{project.id}/directories",
            headers=_bearer("alice"),
            json={"name": "dup"},
        )
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_create_directory_with_parent_in_other_project(session):
    alice = await _seed_user(session, "alice")
    p1 = await _seed_project(session, alice, code="p1")
    p2 = await _seed_project(session, alice, code="p2")

    parent = Directory(project_id=p2.id, parent_id=0, name="root")
    session.add(parent)
    await session.commit()
    await session.refresh(parent)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p1.id}/directories",
            headers=_bearer("alice"),
            json={"name": "child", "parent_id": parent.id},
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_list_directories(session):
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)

    for name in ["a", "b", "c"]:
        session.add(Directory(project_id=project.id, parent_id=0, name=name))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/directories",
            headers=_bearer("alice"),
        )
    assert r.status_code == 200
    names = [d["name"] for d in r.json()]
    assert set(names) == {"a", "b", "c"}


@pytest.mark.asyncio
async def test_rename_directory(session):
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)
    d = Directory(project_id=project.id, parent_id=0, name="old")
    session.add(d)
    await session.commit()
    await session.refresh(d)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/directories/{d.id}",
            headers=_bearer("alice"),
            json={"name": "new"},
        )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "new"


@pytest.mark.asyncio
async def test_move_directory_cycle_forbidden(session):
    """父目录不能设置为自身的后代（环检测）。"""
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)
    a = Directory(project_id=project.id, parent_id=0, name="A")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    b = Directory(project_id=project.id, parent_id=a.id, name="B")
    session.add(b)
    await session.commit()
    await session.refresh(b)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        # 把 A 移动到 B 下面，会产生 A->B->A 的环
        r = await c.put(
            f"/api/v1/directories/{a.id}",
            headers=_bearer("alice"),
            json={"parent_id": b.id},
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_delete_directory_cascades(session):
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)
    a = Directory(project_id=project.id, parent_id=0, name="A")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    b = Directory(project_id=project.id, parent_id=a.id, name="B")
    session.add(b)
    await session.commit()
    await session.refresh(b)
    c_dir = Directory(project_id=project.id, parent_id=b.id, name="C")
    session.add(c_dir)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.delete(
            f"/api/v1/directories/{a.id}",
            headers=_bearer("alice"),
        )
        assert r.status_code == 204

        r = await client.get(
            f"/api/v1/projects/{project.id}/directories",
            headers=_bearer("alice"),
        )
    # A/B/C 都应被删除
    assert r.json() == []


@pytest.mark.asyncio
async def test_non_member_cannot_create_directory(session):
    alice = await _seed_user(session, "alice")
    await _seed_user(session, "bob")
    project = await _seed_project(session, alice)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/directories",
            headers=_bearer("bob"),
            json={"name": "x"},
        )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_unauthorized_returns_401(session):
    alice = await _seed_user(session, "alice")
    project = await _seed_project(session, alice)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{project.id}/directories")
    assert r.status_code == 401
