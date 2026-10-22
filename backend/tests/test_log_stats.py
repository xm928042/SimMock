from __future__ import annotations

from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(u: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


async def _seed(session):
    u = User(username="statsuser", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="stats", name="stats", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path="/hit", name="命中接口")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    hit = ApiExample(api_id=api.id, name="命中 Stub")
    never = ApiExample(api_id=api.id, name="僵尸 Stub")
    session.add_all([hit, never])
    await session.commit()
    await session.refresh(hit)
    await session.refresh(never)
    return u, p, api, hit, never


def _log(p, api_id, example_id, *, status, path, latency, ts, rule="exact"):
    return RequestLog(
        project_id=p.id,
        api_id=api_id,
        example_id=example_id,
        api_name="命中接口" if api_id else None,
        example_name="命中 Stub" if example_id else None,
        request_method="GET",
        request_path=path,
        response_status=status,
        latency_ms=latency,
        matched_rule=rule,
        created_at=ts,
    )


@pytest.mark.asyncio
async def test_stats_aggregates(session):
    _, p, api, hit, never = await _seed(session)
    t = datetime(2026, 10, 23, 10, 0, 0)
    session.add_all(
        [
            _log(p, api.id, hit.id, status=200, path="/hit", latency=10, ts=t),
            _log(p, api.id, hit.id, status=500, path="/hit", latency=30, ts=t),
            _log(p, None, None, status=404, path="/missing", latency=20, ts=t, rule="not_matched"),
            _log(p, None, None, status=404, path="/missing", latency=40, ts=t, rule="not_matched"),
            _log(p, api.id, hit.id, status=200, path="/slow", latency=100, ts=t),
        ]
    )
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/logs/stats",
            params={
                "since": "2026-10-23T00:00:00",
                "until": "2026-10-23T23:59:59",
                "bucket": "hour",
            },
            headers=_bearer("statsuser"),
        )
    assert r.status_code == 200, r.text
    body = r.json()
    s = body["summary"]
    assert s["total"] == 5
    assert s["matched"] == 3
    assert s["unmatched"] == 2
    assert s["errors"] == 1
    assert s["p50_ms"] == 30
    assert s["p95_ms"] == 100
    assert s["p99_ms"] == 100
    assert body["bucket"] == "hour"
    assert len(body["timeline"]) == 24
    assert sum(x["total"] for x in body["timeline"]) == 5
    status_counts = {x["status"]: x["count"] for x in body["status_codes"]}
    assert status_counts[404] == 2
    assert status_counts[200] == 2
    assert status_counts[500] == 1
    assert body["top_unmatched"][0] == {"path": "/missing", "count": 2}
    assert body["top_slow"][0]["avg_ms"] == 100.0
    names = [x["name"] for x in body["never_hit_stubs"]]
    assert "僵尸 Stub" in names
    assert "命中 Stub" not in names


@pytest.mark.asyncio
async def test_stats_empty_and_bad_range(session):
    _, p, *_ = await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/logs/stats",
            params={"since": "2026-10-23T00:00:00", "until": "2026-10-23T01:00:00"},
            headers=_bearer("statsuser"),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["summary"]["total"] == 0
        assert body["summary"]["p50_ms"] is None
        assert all(x["total"] == 0 for x in body["timeline"])

        bad = await c.get(
            f"/api/v1/projects/{p.id}/logs/stats",
            params={"since": "2026-10-24T00:00:00", "until": "2026-10-23T00:00:00"},
            headers=_bearer("statsuser"),
        )
        assert bad.status_code == 400
