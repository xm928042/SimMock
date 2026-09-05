"""登录接口测试。"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from app.main import app
from app.models.user import User
from app.security import hash_password


@pytest.mark.asyncio
async def test_login_returns_200_with_token(session):
    session.add(User(username="alice", password_hash=hash_password("pwd123")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "pwd123"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["token_type"] == "bearer"
        assert "access_token" in body
        assert body["expires_in"] > 0


@pytest.mark.asyncio
async def test_login_wrong_password(session):
    session.add(User(username="bob", password_hash=hash_password("pwd123")))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "bob", "password": "WRONG"},
        )
        assert r.status_code == 401
        assert r.json()["error"] == "unauthorized"


@pytest.mark.asyncio
async def test_login_user_doesnt_exist():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "noone", "password": "whatever"},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_failed_login_writes_audit(session):
    """REQ-038：登录失败写审计（admin 聚合页可见）。"""
    from app.models.audit_log import AuditLog

    session.add(User(username="alice", password_hash=hash_password("p")))
    await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/v1/auth/login", json={"username": "alice", "password": "wrong"})
        assert r.status_code == 401
        r2 = await c.post("/api/v1/auth/login", json={"username": "ghost", "password": "x"})
        assert r2.status_code == 401
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        rows = (await s2.execute(select(AuditLog).where(AuditLog.action == "login_failed"))).scalars().all()
        assert len(rows) == 2
        assert {x.username for x in rows} == {"alice", "ghost"}
