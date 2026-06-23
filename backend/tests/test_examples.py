"""Example CRUD 测试。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _setup(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="demo", name="demo", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


@pytest.mark.asyncio
async def test_create_example(session):
    _, _, api = await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={
                "name": "ok",
                "status_code": 200,
                "response_body": '{"hello":"world"}',
                "is_default": True,
            },
        )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["is_default"] is True
    assert body["status_code"] == 200


@pytest.mark.asyncio
async def test_only_one_default_per_api(session):
    """两个 example 都设 is_default=True 时，旧的应被自动取消。"""
    _, _, api = await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r1 = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "v1", "is_default": True},
        )
        r2 = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"name": "v2", "is_default": True},
        )
        assert r1.status_code == 201
        assert r2.status_code == 201

        lst = (
            await c.get(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
            )
        ).json()
    # 只能有一个 default，且是后创建的 v2
    defaults = [e for e in lst if e["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["name"] == "v2"


@pytest.mark.asyncio
async def test_update_example_switch_default(session):
    _, _, api = await _setup(session)
    e1 = ApiExample(api_id=api.id, name="a", is_default=True)
    e2 = ApiExample(api_id=api.id, name="b", is_default=False)
    session.add_all([e1, e2])
    await session.commit()
    await session.refresh(e1)
    await session.refresh(e2)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/examples/{e2.id}",
            headers=_bearer("alice"),
            json={"is_default": True},
        )
        assert r.status_code == 200

        lst = (
            await c.get(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
            )
        ).json()
    defaults = [e for e in lst if e["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["id"] == e2.id


@pytest.mark.asyncio
async def test_delete_example(session):
    _, _, api = await _setup(session)
    e = ApiExample(api_id=api.id, name="a")
    session.add(e)
    await session.commit()
    await session.refresh(e)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(
            f"/api/v1/examples/{e.id}", headers=_bearer("alice")
        )
    assert r.status_code == 204


@pytest.mark.asyncio
async def test_status_code_validation(session):
    _, _, api = await _setup(session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("alice"),
            json={"status_code": 999},
        )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_non_member_cannot_create_example(session):
    _, _, api = await _setup(session)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/apis/{api.id}/examples",
            headers=_bearer("bob"),
            json={"name": "x"},
        )
    assert r.status_code == 403
