from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.services import metrics as metrics_svc


@pytest.mark.asyncio
async def test_metrics_exposition(monkeypatch):
    monkeypatch.setenv("SIMMOCK_METRICS_TOKEN", "test-token")
    metrics_svc.reset()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/metrics", headers={"Authorization": "Bearer test-token"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert "simmock_up 1" in body
    assert "simmock_db_up 1" in body
    assert "simmock_log_queue_size" in body
    assert 'simmock_render_pending{pool="small"}' in body
    assert "simmock_http_requests_total" in body


@pytest.mark.asyncio
async def test_metrics_token(monkeypatch):
    monkeypatch.setenv("SIMMOCK_METRICS_TOKEN", "s3cret")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/metrics")
        assert r.status_code == 401
        r = await c.get("/metrics", headers={"Authorization": "Bearer s3cret"})
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_metrics_counts_mock_requests(monkeypatch):
    monkeypatch.setenv("SIMMOCK_METRICS_TOKEN", "test-token")
    metrics_svc.reset()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await c.get("/mock/nope/x")
        r = await c.get("/metrics", headers={"Authorization": "Bearer test-token"})
    assert 'simmock_mock_requests_total{status="4xx"} 1' in r.text


@pytest.mark.asyncio
async def test_metrics_disabled_without_token(monkeypatch):
    monkeypatch.delenv("SIMMOCK_METRICS_TOKEN", raising=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/metrics")
    assert r.status_code == 404
