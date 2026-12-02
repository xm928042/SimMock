"""Wave 7A (F-3 / SEC-05): 改密与管理员重置密码递增 session_version 使旧 JWT 失效。"""
from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import hash_password

PWD_1 = "Alpha1234"
PWD_2 = "Bravo5678"
PWD_3 = "Charlie9012"


async def _login(c: AsyncClient, username: str, password: str) -> str:
    r = await c.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


@pytest.mark.asyncio
async def test_self_change_password_invalidates_old_tokens_and_returns_fresh_token(session):
    """自改密后，其他设备旧 JWT 在 API 与 Mock 鉴权入口均失效（401），返回的续期 token 立即可用。"""
    alice = User(username="w7a-alice", password_hash=hash_password(PWD_1))
    session.add(alice)
    await session.flush()
    proj = Project(name="p-w7a", code="pw7a", owner_id=alice.id)
    session.add(proj)
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        t_other_device = await _login(c, "w7a-alice", PWD_1)
        t_current = await _login(c, "w7a-alice", PWD_1)

        r = await c.put(
            "/api/v1/users/me/password",
            headers={"Authorization": f"Bearer {t_current}"},
            json={"old_password": PWD_1, "new_password": PWD_2},
        )
        assert r.status_code == 200, r.text
        fresh = r.json()["access_token"]

        # 旧 token 在 API 与 Mock 写鉴权入口均立即失效
        from app.db import SessionLocal
        from app.errors import AppError
        from app.routers.mock import _verify_mock_write_caller

        for stale in (t_other_device, t_current):
            assert (
                await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {stale}"})
            ).status_code == 401
            async with SessionLocal() as s:
                with pytest.raises(AppError):
                    await _verify_mock_write_caller(
                        s, proj, {"Authorization": f"Bearer {stale}"}
                    )

        async with SessionLocal() as s:
            assert await _verify_mock_write_caller(
                s, proj, {"Authorization": f"Bearer {fresh}"}
            ) == "user:w7a-alice"

        # 返回的新 token 立即可用
        me = await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {fresh}"})
        assert me.status_code == 200

        # 错旧密码不会递增 session_version
        bad = await c.put(
            "/api/v1/users/me/password",
            headers={"Authorization": f"Bearer {fresh}"},
            json={"old_password": "WrongOld99", "new_password": PWD_3},
        )
        assert bad.status_code == 401
        assert (
            await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {fresh}"})
        ).status_code == 200


@pytest.mark.asyncio
async def test_admin_single_and_batch_reset_password_invalidate_old_sessions(session):
    """管理员单用户重置与批量重置密码都会递增目标 session_version 并作废其旧 JWT。"""
    admin = User(username="w7a-admin", password_hash=hash_password(PWD_1), is_admin=True)
    u1 = User(username="w7a-u1", password_hash=hash_password(PWD_1))
    u2 = User(username="w7a-u2", password_hash=hash_password(PWD_1))
    session.add_all([admin, u1, u2])
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        t_admin = await _login(c, "w7a-admin", PWD_1)
        t_u1 = await _login(c, "w7a-u1", PWD_1)
        t_u2 = await _login(c, "w7a-u2", PWD_1)

        # 单用户重置 u1
        r1 = await c.put(
            f"/api/v1/users/{u1.id}/password",
            headers={"Authorization": f"Bearer {t_admin}"},
            json={"new_password": PWD_2},
        )
        assert r1.status_code == 204
        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {t_u1}"})).status_code == 401
        # 新密码登录后再批量重置 u1 & u2
        t_u1_v2 = await _login(c, "w7a-u1", PWD_2)
        rb = await c.post(
            "/api/v1/users/batch",
            headers={"Authorization": f"Bearer {t_admin}"},
            json={"action": "reset_password", "user_ids": [u1.id, u2.id], "new_password": PWD_3},
        )
        assert rb.status_code == 200
        assert rb.json()["success"] == 2
        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {t_u1_v2}"})).status_code == 401
        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {t_u2}"})).status_code == 401


@pytest.mark.asyncio
async def test_sequential_password_changes_bump_session_version_monotonically(session):
    """连续两次改密必须单调递增 session_version，且前一版 token 失效。"""
    u = User(username="w7a-seq", password_hash=hash_password(PWD_1))
    session.add(u)
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        t0 = await _login(c, "w7a-seq", PWD_1)
        r1 = await c.put(
            "/api/v1/users/me/password",
            headers={"Authorization": f"Bearer {t0}"},
            json={"old_password": PWD_1, "new_password": PWD_2},
        )
        assert r1.status_code == 200
        t1 = r1.json()["access_token"]
        r2 = await c.put(
            "/api/v1/users/me/password",
            headers={"Authorization": f"Bearer {t1}"},
            json={"old_password": PWD_2, "new_password": PWD_3},
        )
        assert r2.status_code == 200
        t2 = r2.json()["access_token"]

        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {t1}"})).status_code == 401
        assert (await c.get("/api/v1/users/me", headers={"Authorization": f"Bearer {t2}"})).status_code == 200

    from app.db import SessionLocal

    async with SessionLocal() as s:
        row = (await s.execute(select(User).where(User.username == "w7a-seq"))).scalar_one()
        assert row.session_version == 2


@pytest.mark.asyncio
async def test_concurrent_change_password_and_interleaved_batch_reset_preserve_sv(session, monkeypatch):
    """Challenger R1 P1 回归：并发改密绝不跳过重验或丢更新 sv；批量重置 FOR UPDATE 必刷新 identity_map。"""
    import time
    from app.db import SessionLocal
    from app.routers import users as users_router
    from app.security import decode_token_claims
    from app.services.system_settings import set_setting

    u = User(username="w7a-conc", password_hash=hash_password(PWD_1))
    adm = User(username="w7a-concadm", password_hash=hash_password(PWD_1), is_admin=True)
    session.add_all([u, adm])
    await session.commit()
    u_id = u.id

    await set_setting(session, "jwt_expires_min", "123", None)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        t0 = await _login(c, "w7a-conc", PWD_1)
        t_adm = await _login(c, "w7a-concadm", PWD_1)

        # 1) 并发两次同旧密码改密：恰好一个 200、一个 401，sv 只递增到 1，且延续 jwt_expires_min=123
        before_ts = int(time.time())
        r_a, r_b = await asyncio.gather(
            c.put("/api/v1/users/me/password", headers={"Authorization": f"Bearer {t0}"}, json={"old_password": PWD_1, "new_password": PWD_2}),
            c.put("/api/v1/users/me/password", headers={"Authorization": f"Bearer {t0}"}, json={"old_password": PWD_1, "new_password": PWD_3}),
        )
        statuses = sorted([r_a.status_code, r_b.status_code])
        assert statuses == [200, 401], (r_a.text, r_b.text)
        winner = r_a if r_a.status_code == 200 else r_b
        win_claims = decode_token_claims(winner.json()["access_token"])
        assert win_claims["sv"] == 1
        ttl = int(win_claims["exp"]) - before_ts
        assert 118 * 60 <= ttl <= 125 * 60, ttl

        # 2) batch_operate_users 在预加载与 FOR UPDATE 之间发生并发 sv 递增（1 -> 5）：
        #    因 populate_existing=True，最终 sv 必须是 6，绝不能退回 2。
        orig_hash_fn = users_router.hash_password
        hooked = {"done": False}

        def interleaved_hash(pwd: str) -> str:
            if not hooked["done"]:
                hooked["done"] = True
                import pymysql
                from app.config import get_settings
                from sqlalchemy.engine import make_url
                u_url = make_url(get_settings().db_url)
                conn = pymysql.connect(
                    host=u_url.host, port=u_url.port or 3306,
                    user=u_url.username, password=u_url.password,
                    database=u_url.database, autocommit=True,
                )
                try:
                    with conn.cursor() as cur:
                        cur.execute("UPDATE simmock_users SET session_version = 5 WHERE id = %s", (u_id,))
                finally:
                    conn.close()
            return orig_hash_fn(pwd)

        monkeypatch.setattr(users_router, "hash_password", interleaved_hash)
        rb = await c.post(
            "/api/v1/users/batch",
            headers={"Authorization": f"Bearer {t_adm}"},
            json={"action": "reset_password", "user_ids": [u_id], "new_password": PWD_3},
        )
        assert rb.status_code == 200, rb.text

    async with SessionLocal() as s:
        final_u = (await s.execute(select(User).where(User.id == u_id))).scalar_one()
        assert final_u.session_version == 6
