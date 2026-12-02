import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from app.main import app


@pytest.mark.asyncio
async def test_health_ok():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert "queue_size" in body
        assert body["version"]
        assert body["uptime_s"] >= 0


@pytest.mark.asyncio
async def test_health_liveness_does_not_touch_db(monkeypatch):
    """liveness 的语义：DB 挂了也必须 200，否则容器会被误杀。"""
    import app.routers.health as health

    async def _boom(*args, **kwargs):
        raise AssertionError("liveness 不应调用 DB 探测")

    monkeypatch.setattr(health, "_check_db", _boom)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_health_ready_ok():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["checks"]["db"]["ok"] is True
    assert "render" in body["checks"]
    assert "log_queue" in body["checks"]
    # 启动期渲染池懒建，workers 可以为 0，但结构必须稳定
    assert "thread_pool" in body["checks"]["render"]
    assert "process_pool" in body["checks"]["render"]


@pytest.mark.asyncio
async def test_health_ready_db_down_returns_503(monkeypatch):
    import app.routers.health as health

    async def _down(timeout_s: float = 2.0):
        return {"ok": False, "detail": "OperationalError: refused", "latency_ms": 1.2}

    monkeypatch.setattr(health, "_check_db", _down)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health/ready")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["checks"]["db"]["ok"] is False


@pytest.mark.asyncio
async def test_check_db_timeout_is_structured(monkeypatch):
    import app.routers.health as health

    class _SlowSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, *args, **kwargs):
            await asyncio.sleep(5)

    monkeypatch.setattr(health, "SessionLocal", lambda: _SlowSession())
    result = await health._check_db(timeout_s=0.01)
    assert result["ok"] is False
    assert "timeout" in result["detail"]


def test_pool_stats_never_raise():
    from app.services import render_isolated, render_pool

    tp = render_pool.pool_stats()
    assert tp["ok"] is True
    assert tp["workers"] == 2
    pp = render_isolated.pool_stats()
    assert pp["ok"] is True
    assert pp["workers"] >= 0
