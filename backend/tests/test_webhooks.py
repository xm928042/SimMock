"""WP10：项目 Webhook CRUD 与事件校验。"""

from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="w-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="w-p", name="w-p", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


@pytest.mark.asyncio
async def test_webhook_crud_and_secret_hidden(session):
    u, p = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(u.username),
            json={"url": "https://1.1.1.1/hook", "secret": "s3cret", "events": ["example.updated"]},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["has_secret"] is True and "secret" not in body
        wid = body["id"]
        rows = (await c.get(f"/api/v1/projects/{p.id}/webhooks", headers=_bearer(u.username))).json()
        assert len(rows) == 1
        bad = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(u.username),
            json={"url": "https://1.1.1.1/hook", "events": ["nope"]},
        )
        assert bad.status_code == 400
        cleared = await c.put(
            f"/api/v1/projects/{p.id}/webhooks/{wid}",
            headers=_bearer(u.username),
            json={"secret": ""},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["has_secret"] is False
        d = await c.delete(f"/api/v1/projects/{p.id}/webhooks/{wid}", headers=_bearer(u.username))
        assert d.status_code == 204


@pytest.mark.asyncio
async def test_webhook_boundaries(session):
    """私网 URL 400；空事件 400；viewer 不能写。"""
    from app.models.project import ProjectMember

    u, p = await _seed(session)
    viewer = User(username="w-viewer", password_hash=hash_password("p"))
    session.add(viewer)
    await session.commit()
    await session.refresh(viewer)
    session.add(ProjectMember(project_id=p.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        private = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(u.username),
            json={"url": "http://127.0.0.1/hook", "events": ["example.updated"]},
        )
        assert private.status_code == 400, private.text
        empty = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(u.username),
            json={"url": "https://1.1.1.1/hook", "events": []},
        )
        assert empty.status_code == 400, empty.text
        denied = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(viewer.username),
            json={"url": "https://1.1.1.1/hook", "events": ["example.updated"]},
        )
        assert denied.status_code == 403, denied.text
        member = User(username="w-member", password_hash=hash_password("p"))
        session.add(member)
        await session.commit()
        await session.refresh(member)
        session.add(ProjectMember(project_id=p.id, user_id=member.id, role="member"))
        await session.commit()
        member_denied = await c.post(
            f"/api/v1/projects/{p.id}/webhooks",
            headers=_bearer(member.username),
            json={"url": "https://1.1.1.1/hook", "events": ["example.updated"]},
        )
        assert member_denied.status_code == 403, member_denied.text


def test_webhook_hmac_signature():
    from app.services.webhooks import sign
    assert sign("s3cret", b'{"a":1}') == "sha256=5910e62016ef5034272c926c27071992a465c2335cecf41851bda071577f4f6d"


@pytest.mark.asyncio
async def test_emit_event_filters_by_subscription(monkeypatch, session):
    from app.models.webhook import Webhook
    from app.services import webhooks as wh

    u, p = await _seed(session)
    session.add(Webhook(project_id=p.id, url="https://1.1.1.1/hook", events=["example.updated"]))
    await session.commit()
    calls: list[tuple[str, dict]] = []

    async def fake_send(row, event, payload):
        calls.append((event, payload))

    monkeypatch.setattr(wh, "_send", fake_send)
    await wh.emit_event(p.id, "example.updated", {"example_id": 1})
    await wh.emit_event(p.id, "example.created", {"example_id": 1})
    await asyncio.sleep(0.05)
    assert [c[0] for c in calls] == ["example.updated"]
