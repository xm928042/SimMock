"""安全相关测试：响应头 + 登录限流。"""
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.ratelimit import _WindowLimiter, _parse


@pytest.mark.asyncio
async def test_security_headers_present():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "strict-transport-security" not in r.headers


def test_rate_limiter_allows_then_blocks():
    lim = _WindowLimiter()
    assert lim.allow("k", 2, 60.0) is True
    assert lim.allow("k", 2, 60.0) is True
    assert lim.allow("k", 2, 60.0) is False


def test_rate_limiter_window_expires():
    lim = _WindowLimiter()
    assert lim.allow("k", 1, 0.0) is True
    assert lim.allow("k", 1, 0.0) is True


def test_parse_rate_spec():
    assert _parse("5/minute") == (5, 60.0)
    assert _parse("3/second") == (3, 1.0)
    assert _parse("100/hour") == (100, 3600.0)
    assert _parse("garbage") == (10, 60.0)
