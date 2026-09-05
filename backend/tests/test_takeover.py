"""R16：admin 旁路写守卫留接管审计；自有项目不记。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.audit_log import AuditLog
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


@pytest.mark.asyncio
async def test_admin_write_leaves_takeover_audit(session):
    session.add(User(username="root", password_hash=hash_password("p"), is_admin=True))
    session.add(User(username="owner", password_hash=hash_password("p")))
    await session.commit()
    o = (await session.execute(select(User).where(User.username == "owner"))).scalars().one()
    p = Project(code="tk", name="tk", owner_id=o.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # admin 给别人的项目加成员（owner 守卫旁路）
        r = await c.post(
            f"/api/v1/projects/{p.id}/members",
            headers=_bearer("root"),
            json={"username": "root"},
        )
        assert r.status_code in (200, 201), r.text
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        rows = (await s2.execute(
            select(AuditLog).where(AuditLog.action == "takeover")
        )).scalars().all()
        assert len(rows) == 1
        assert rows[0].resource_type == "project" and rows[0].resource_id == p.id
        assert "接管" in (rows[0].resource_name or "")


@pytest.mark.asyncio
async def test_owner_write_leaves_no_takeover(session):
    session.add(User(username="owner", password_hash=hash_password("p")))
    await session.commit()
    o = (await session.execute(select(User).where(User.username == "owner"))).scalars().one()
    p = Project(code="tk2", name="tk2", owner_id=o.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}",
            headers=_bearer("owner"),
            json={"description": "x"},
        )
        assert r.status_code == 200, r.text
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        rows = (await s2.execute(
            select(AuditLog).where(AuditLog.action == "takeover")
        )).scalars().all()
        assert rows == []
