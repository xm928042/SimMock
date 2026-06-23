"""API CRUD 接口测试。

覆盖：
- 创建（合法 / method 非法 / path 缺斜杠 / regex 不可编译 / directory 非本项目）
- 列表（分页 + 过滤）
- 详情 / 修改 / 删除
- batch-move
- 权限（非成员 403）
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.directory import Directory
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str = "alice", code: str = "demo"):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


@pytest.mark.asyncio
async def test_create_api_basic(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={"method": "get", "path": "/users/{id}", "match_type": "template"},
        )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["method"] == "GET"  # 自动 upper
    assert body["path"] == "/users/{id}"
    assert body["match_type"] == "template"
    assert body["priority"] == 0


@pytest.mark.asyncio
async def test_create_api_invalid_method(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={"method": "WAT", "path": "/x"},
        )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_create_api_path_missing_slash(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "users"},
        )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_create_api_invalid_regex(session):
    _, project = await _seed(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("alice"),
            json={
                "method": "GET",
                "path": "/[unclosed",
                "match_type": "regex",
            },
        )
    assert r.status_code == 400
    assert "regex" in r.json()["message"] or "正则" in r.json()["message"]


@pytest.mark.asyncio
async def test_create_api_directory_in_other_project(session):
    _, p1 = await _seed(session, "alice", "p1")
    u, p2 = await _seed(session, "bob", "p2")
    d = Directory(project_id=p2.id, parent_id=0, name="x")
    session.add(d)
    await session.commit()
    await session.refresh(d)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p1.id}/apis",
            headers=_bearer("alice"),
            json={"method": "GET", "path": "/x", "directory_id": d.id},
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_list_apis_pagination_and_filter(session):
    _, project = await _seed(session)
    for i in range(5):
        session.add(
            Api(
                project_id=project.id,
                directory_id=0,
                method="GET" if i % 2 == 0 else "POST",
                path=f"/x/{i}",
                match_type="exact",
            )
        )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{project.id}/apis?page=1&page_size=2",
            headers=_bearer("alice"),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 5
        assert len(body["items"]) == 2

        r2 = await c.get(
            f"/api/v1/projects/{project.id}/apis?method=post",
            headers=_bearer("alice"),
        )
        assert r2.json()["total"] == 2


@pytest.mark.asyncio
async def test_get_api_detail(session):
    _, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/x")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(f"/api/v1/apis/{api.id}", headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["id"] == api.id


@pytest.mark.asyncio
async def test_update_api(session):
    _, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/x", priority=0)
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/apis/{api.id}",
            headers=_bearer("alice"),
            json={"priority": 10, "name": "updated"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["priority"] == 10
    assert body["name"] == "updated"


@pytest.mark.asyncio
async def test_delete_api(session):
    _, project = await _seed(session)
    api = Api(project_id=project.id, method="GET", path="/x")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(f"/api/v1/apis/{api.id}", headers=_bearer("alice"))
        assert r.status_code == 204
        r2 = await c.get(f"/api/v1/apis/{api.id}", headers=_bearer("alice"))
        assert r2.status_code == 404


@pytest.mark.asyncio
async def test_batch_move(session):
    _, project = await _seed(session)
    d = Directory(project_id=project.id, parent_id=0, name="target")
    session.add(d)
    await session.commit()
    await session.refresh(d)

    api_ids = []
    for i in range(3):
        a = Api(project_id=project.id, method="GET", path=f"/x/{i}")
        session.add(a)
        await session.commit()
        await session.refresh(a)
        api_ids.append(a.id)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis/batch-move",
            headers=_bearer("alice"),
            json={"api_ids": api_ids, "target_directory_id": d.id},
        )
        assert r.status_code == 204

        r2 = await c.get(
            f"/api/v1/projects/{project.id}/apis?directory_id={d.id}",
            headers=_bearer("alice"),
        )
        assert r2.json()["total"] == 3


@pytest.mark.asyncio
async def test_non_member_cannot_create_api(session):
    _, project = await _seed(session, "alice", "p1")
    # bob 是另一个用户，不是 project 的成员
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{project.id}/apis",
            headers=_bearer("bob"),
            json={"method": "GET", "path": "/x"},
        )
    assert r.status_code == 403
