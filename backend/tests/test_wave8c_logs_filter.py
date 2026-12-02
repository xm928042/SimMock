"""Wave 8C 回归测试：调用日志 matched_only / unmatched_only 列表、导出与按筛选清理隔离。"""
from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password


async def _seed_logs_project(session):
    tag = uuid.uuid4().hex[:6]
    u = User(username=f"w8c-log-{tag}", password_hash=hash_password("p"))
    session.add(u)
    await session.flush()
    p = Project(name=f"w8c-{tag}", code=f"w8c-{tag}", owner_id=u.id)
    session.add(p)
    await session.flush()
    api = Api(project_id=p.id, method="GET", path="/orders")
    session.add(api)
    await session.flush()

    log_matched = RequestLog(
        project_id=p.id,
        api_id=api.id,
        api_name="orders",
        request_method="GET",
        request_path=f"/mock/{p.code}/orders",
        response_status=200,
        latency_ms=1,
        matched_rule="exact",
    )
    log_unmatched = RequestLog(
        project_id=p.id,
        api_id=None,
        request_method="GET",
        request_path=f"/mock/{p.code}/missing",
        response_status=404,
        latency_ms=1,
        matched_rule="not_matched",
    )
    session.add_all([log_matched, log_unmatched])
    await session.commit()
    return u, p, log_matched, log_unmatched


@pytest.mark.asyncio
async def test_logs_list_and_export_support_matched_and_unmatched_only(session):
    """list_logs 与 export_logs 均按 matched_only / unmatched_only 精确隔离。"""
    u, p, matched_log, unmatched_log = await _seed_logs_project(session)
    tok = create_access_token(u.username)
    headers = {"Authorization": f"Bearer {tok}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_matched = await client.get(f"/api/v1/projects/{p.id}/logs", params={"matched_only": "true"}, headers=headers)
        assert r_matched.status_code == 200
        assert [row["id"] for row in r_matched.json()["items"]] == [matched_log.id]

        r_unmatched = await client.get(f"/api/v1/projects/{p.id}/logs", params={"unmatched_only": "true"}, headers=headers)
        assert r_unmatched.status_code == 200
        assert [row["id"] for row in r_unmatched.json()["items"]] == [unmatched_log.id]

        r_both = await client.get(
            f"/api/v1/projects/{p.id}/logs",
            params={"matched_only": "true", "unmatched_only": "true"},
            headers=headers,
        )
        assert r_both.status_code == 200
        assert r_both.json()["total"] == 0
        assert r_both.json()["items"] == []

        exp = await client.get(
            f"/api/v1/projects/{p.id}/logs/export",
            params={"matched_only": "true", "format": "json"},
            headers=headers,
        )
        assert exp.status_code == 200
        exported = json.loads(exp.text)
        assert [row["id"] for row in exported] == [matched_log.id]


@pytest.mark.asyncio
async def test_clear_logs_filtered_isolates_unmatched_vs_matched(session):
    """clear_logs 按 unmatched_only / matched_only 清理只删命中集合，不误删另一半日志。"""
    u, p, matched_log, unmatched_log = await _seed_logs_project(session)
    tok = create_access_token(u.username)
    headers = {"Authorization": f"Bearer {tok}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1) unmatched_only=true 且 matched_only=true：互不相交，删 0 条
        d_both = await client.delete(
            f"/api/v1/projects/{p.id}/logs",
            params={"matched_only": "true", "unmatched_only": "true"},
            headers=headers,
        )
        assert d_both.status_code == 200
        assert d_both.json()["deleted"] == 0

        # 2) 仅清未命中：保留 matched_log
        d_unmatched = await client.delete(
            f"/api/v1/projects/{p.id}/logs",
            params={"unmatched_only": "true"},
            headers=headers,
        )
        assert d_unmatched.status_code == 200
        assert d_unmatched.json()["deleted"] == 1

    remaining_after_unmatched = (
        await session.execute(select(RequestLog.id).where(RequestLog.project_id == p.id))
    ).scalars().all()
    assert remaining_after_unmatched == [matched_log.id]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 3) 再清已命中：全部清空
        d_matched = await client.delete(
            f"/api/v1/projects/{p.id}/logs",
            params={"matched_only": "true"},
            headers=headers,
        )
        assert d_matched.status_code == 200
        assert d_matched.json()["deleted"] == 1

    remaining_final = (
        await session.execute(select(RequestLog.id).where(RequestLog.project_id == p.id))
    ).scalars().all()
    assert remaining_final == []
