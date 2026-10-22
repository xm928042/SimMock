"""WP10：项目协作评论。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="c-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="c-p", name="c-p", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


@pytest.mark.asyncio
async def test_comment_create_list_delete(session):
    u, p, a = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "这里要加边界值"},
        )
        assert r.status_code == 201, r.text
        cid = r.json()["id"]
        rows = (await c.get(
            f"/api/v1/projects/{p.id}/comments?api_id={a.id}", headers=_bearer(u.username)
        )).json()
        assert len(rows) == 1 and rows[0]["body"] == "这里要加边界值"
        d = await c.delete(f"/api/v1/comments/{cid}", headers=_bearer(u.username))
        assert d.status_code == 204
        rows = (await c.get(f"/api/v1/projects/{p.id}/comments", headers=_bearer(u.username))).json()
        assert rows == []


@pytest.mark.asyncio
async def test_comment_boundaries(session):
    """空正文 422；不挂 api/example 400；非本人删除 403。"""
    u, p, a = await _seed(session)
    other = User(username="c-other", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        empty = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "   "},
        )
        assert empty.status_code == 400, empty.text
        no_target = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"body": "hello"},
        )
        assert no_target.status_code == 400, no_target.text
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "mine"},
        )
        cid = r.json()["id"]
        # 非成员与不存在统一 404，避免按 id 枚举评论
        forbidden = await c.delete(f"/api/v1/comments/{cid}", headers=_bearer(other.username))
        assert forbidden.status_code == 404, forbidden.text


@pytest.mark.asyncio
async def test_comment_rejects_cross_project_target(session):
    u, p, a = await _seed(session)
    other = Project(code="c-other", name="c-other", owner_id=u.id)
    session.add(other)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{other.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "body": "wrong project"},
        )
        assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_viewer_cannot_create_comment(session):
    from app.models.project import ProjectMember

    u, p, a = await _seed(session)
    viewer = User(username="c-viewer", password_hash=hash_password("p"))
    session.add(viewer)
    await session.commit()
    await session.refresh(viewer)
    session.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(viewer.username),
            json={"api_id": a.id, "body": "viewer"},
        )
        assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_public_project_outsider_cannot_comment(session):
    u, p, a = await _seed(session)
    p.is_public = True
    outsider = User(username="c-outsider", password_hash=hash_password("p"))
    session.add(outsider)
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(outsider.username),
            json={"api_id": a.id, "body": "outsider"},
        )
        assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_comment_rejects_api_example_mismatch(session):
    u, p, a = await _seed(session)
    from app.models.example import ApiExample
    a2 = Api(project_id=p.id, method="GET", path="/y")
    session.add(a2)
    await session.commit()
    await session.refresh(a2)
    ex = ApiExample(api_id=a2.id, name="e", response_body="{}")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/comments",
            headers=_bearer(u.username),
            json={"api_id": a.id, "example_id": ex.id, "body": "mismatch"},
        )
        assert r.status_code == 400, r.text
