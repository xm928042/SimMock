"""日志查询接口测试。

覆盖：
- 列表 + 筛选
- 详情（含权限）
- 统计
- 清理（仅 owner）+ 按条件清理
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="demo", name="demo", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _add_log(
    session, project, *, method="GET", status=200, path="/x", rule="exact"
) -> RequestLog:
    log = RequestLog(
        project_id=project.id,
        request_method=method,
        request_path=path,
        response_status=status,
        matched_rule=rule,
        request_body="hello",
        response_body="world",
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    return log


@pytest.mark.asyncio
async def test_list_logs_and_filter(session):
    _, p = await _seed(session)
    for i in range(3):
        await _add_log(session, p, method="GET", path=f"/x/{i}")
    await _add_log(session, p, method="POST", path="/y", status=500)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r_all = await c.get(
            f"/api/v1/projects/{p.id}/logs",
            headers=_bearer("alice"),
        )
        assert r_all.status_code == 200
        assert r_all.json()["total"] == 4

        r_filt = await c.get(
            f"/api/v1/projects/{p.id}/logs?method=post",
            headers=_bearer("alice"),
        )
        assert r_filt.json()["total"] == 1

        r_status = await c.get(
            f"/api/v1/projects/{p.id}/logs?status=500",
            headers=_bearer("alice"),
        )
        assert r_status.json()["total"] == 1


@pytest.mark.asyncio
async def test_log_detail(session):
    _, p = await _seed(session)
    log = await _add_log(session, p, path="/detail")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/logs/{log.id}",
            headers=_bearer("alice"),
        )
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == log.id
    assert body["request_path"] == "/detail"
    assert body["request_body"] == "hello"


@pytest.mark.asyncio
async def test_log_detail_non_member_403(session):
    _, p = await _seed(session)
    log = await _add_log(session, p)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(f"/api/v1/logs/{log.id}", headers=_bearer("bob"))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_log_stats(session):
    _, p = await _seed(session)
    await _add_log(session, p)
    await _add_log(session, p)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/logs/stats",
            headers=_bearer("alice"),
        )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    # "hello"(5) + "world"(5) = 10 bytes per log
    assert body["estimated_bytes"] == 20
    assert body["earliest_at"] is not None


@pytest.mark.asyncio
async def test_clear_logs_by_status(session):
    _, p = await _seed(session)
    await _add_log(session, p, status=200)
    await _add_log(session, p, status=200)
    await _add_log(session, p, status=500)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(
            f"/api/v1/projects/{p.id}/logs?status=200",
            headers=_bearer("alice"),
        )
        assert r.status_code == 200
        assert r.json()["deleted"] == 2

    remaining = (await session.execute(select(RequestLog))).scalars().all()
    assert len(remaining) == 1
    assert remaining[0].response_status == 500


@pytest.mark.asyncio
async def test_clear_logs_owner_only(session):
    """非 owner 不能清日志。"""
    _, p = await _seed(session)
    await _add_log(session, p)
    bob = User(username="bob", password_hash=hash_password("p"))
    session.add(bob)
    await session.commit()
    # 把 bob 加成 member
    from app.models.project import ProjectMember

    session.add(ProjectMember(project_id=p.id, user_id=bob.id))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.delete(
            f"/api/v1/projects/{p.id}/logs",
            headers=_bearer("bob"),
        )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_export_logs_csv_and_json(session):
    """REQ-023：导出沿用筛选，CSV 带 BOM，JSON 结构一致。"""
    _, p = await _seed(session)
    await _add_log(session, p, method="GET", path="/a", status=200)
    await _add_log(session, p, method="POST", path="/b", status=404)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p.id}/logs/export?format=csv",
                        headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert "text/csv" in r.headers["content-type"]
        text = r.text
        assert "request_path" in text and "/a" in text and "/b" in text
        r2 = await c.get(
            f"/api/v1/projects/{p.id}/logs/export?format=json&method=POST",
            headers=_bearer("alice"))
        assert r2.status_code == 200, r2.text
        rows = r2.json()
        assert len(rows) == 1 and rows[0]["request_path"] == "/b"
        r3 = await c.get(f"/api/v1/projects/{p.id}/logs/export?format=xml",
                         headers=_bearer("alice"))
        assert r3.status_code == 422


@pytest.mark.asyncio
async def test_clean_expired_logs(session):
    """REQ-023：保留期清理删旧留新；未设置 400。"""
    from datetime import datetime, timedelta

    _, p = await _seed(session)
    old = await _add_log(session, p, path="/old")
    old.created_at = datetime.utcnow() - timedelta(days=40)
    await session.commit()
    await _add_log(session, p, path="/new")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # owner 是 alice（_seed 的 owner）；未设置保留期先 400
        r0 = await c.post(f"/api/v1/projects/{p.id}/logs/clean-expired",
                          headers=_bearer("alice"))
        assert r0.status_code == 400, r0.text
        p.log_retention_days = 30
        await session.commit()
        r = await c.post(f"/api/v1/projects/{p.id}/logs/clean-expired",
                         headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] == 1
    await session.close()
    from app.db import SessionLocal as _SL
    async with _SL() as s2:
        left = (await s2.execute(select(RequestLog).where(RequestLog.project_id == p.id))).scalars().all()
        assert [x.request_path for x in left] == ["/new"]


@pytest.mark.asyncio
async def test_stats_dashboard_fields(session):
    """REQ-027：看板字段（命中/状态分段/平均耗时/Top慢/Top未命中）。"""
    _, p = await _seed(session)
    await _add_log(session, p, method="GET", status=200, path="/fast", rule="exact")
    await _add_log(session, p, method="GET", status=404, path="/nope", rule="not_found_api")
    await _add_log(session, p, method="GET", status=500, path="/boom", rule="render_failed")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(f"/api/v1/projects/{p.id}/logs/stats", headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["total"] == 3
    assert b["matched_count"] == 2 and b["unmatched_count"] == 1
    assert (b["status_2xx"], b["status_4xx"], b["status_5xx"]) == (1, 1, 1)
    assert [t["path"] for t in b["top_miss"]] == ["/nope"]
    assert len(b["top_slow"]) == 3
