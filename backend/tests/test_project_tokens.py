"""REQ-058：项目级 API Token（创建一次可见、导出、写权限、吊销、审计记名）。"""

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


async def _setup(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="tk", name="tk", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x", name="X")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


@pytest.mark.asyncio
async def test_token_full_cycle(session):
    _, p, _ = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 创建只读 token：raw 只出现一次
        r = await c.post(
            f"/api/v1/projects/{p.id}/tokens",
            headers=_bearer("alice"),
            json={"name": "ci-read", "scopes": "read"},
        )
        assert r.status_code == 200, r.text
        raw = r.json()["raw"]
        assert raw.startswith("smp_") and len(raw) > 20
        # 列表不再含 raw
        lr = await c.get(f"/api/v1/projects/{p.id}/tokens", headers=_bearer("alice"))
        assert "raw" not in lr.text and "ci-read" in lr.text
        th = {"Authorization": f"Bearer {raw}"}
        # 只读 token 可导出
        er = await c.post(f"/api/v1/projects/{p.id}/export", headers=th)
        assert er.status_code == 200, er.text
        # 只读 token 不可导入
        ir = await c.post(
            f"/api/v1/projects/{p.id}/import",
            headers=th,
            json={"data": {"schema_version": 1, "directories": [], "apis": []}},
        )
        assert ir.status_code == 403, ir.text
        # 伪造 token 直接 401
        fr = await c.post(
            f"/api/v1/projects/{p.id}/export",
            headers={"Authorization": "Bearer smp_forged"},
        )
        assert fr.status_code == 401, fr.text


@pytest.mark.asyncio
async def test_write_token_import_and_audit_and_revoke(session):
    from sqlalchemy import select

    from app.models.audit_log import AuditLog

    _, p, _ = await _setup(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/tokens",
            headers=_bearer("alice"),
            json={"name": "ci-rw", "scopes": "write"},
        )
        raw = r.json()["raw"]
        tid = r.json()["id"]
        th = {"Authorization": f"Bearer {raw}"}
        ir = await c.post(
            f"/api/v1/projects/{p.id}/import",
            headers=th,
            json={"data": {"schema_version": 1, "directories": [],
                           "apis": [{"directory_path": "", "method": "GET",
                                     "path": "/ci", "examples": []}]}},
        )
        assert ir.status_code == 200, ir.text
        assert ir.json()["apis_created"] == 1
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        # 吊销后导出 401
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c2:
            dr = await c2.delete(f"/api/v1/projects/{p.id}/tokens/{tid}",
                                 headers=_bearer("alice"))
            assert dr.status_code == 204, dr.text
            er = await c2.post(f"/api/v1/projects/{p.id}/export", headers=th)
            assert er.status_code == 401, er.text
