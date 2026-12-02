"""WP7：未命中透传与录制。"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password
from app.services import fallback_proxy
from app.services.fallback_proxy import ProxyError, ProxyResult


async def _seed(session, code: str, **kwargs):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id, **kwargs)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


def _cfg(**over):
    cfg = {
        "enabled": True,
        "base_url": "https://1.1.1.1",
        "timeout_s": 5,
        "headers": {},
        "allow_private": False,
    }
    cfg.update(over)
    return cfg


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def test_forward_headers_strips_sensitive_and_honors_config():
    cfg = {"headers": {"X-Api-Key": "k"}}
    out = fallback_proxy._forward_headers(
        {"Authorization": "Bearer leak", "Cookie": "sid=1", "Host": "x", "X-Trace": "t"},
        cfg,
    )
    assert "Authorization" not in out and "Cookie" not in out and "Host" not in out
    assert out["X-Trace"] == "t" and out["X-Api-Key"] == "k"


def test_response_headers_drops_date_and_server():
    """上游 date/server 不能与本服务同名头合并成多值，也不泄漏上游横幅。"""
    out = fallback_proxy._response_headers(httpx.Headers({
        "Date": "Fri, 23 Oct 2026 05:00:00 GMT",
        "Server": "upstream-srv/9.9",
        "X-Trace": "keep",
    }))
    assert "date" not in {k.lower() for k in out}
    assert "server" not in {k.lower() for k in out}
    assert out.get("x-trace") == "keep"


def test_check_url_blocks_private_by_default():
    with pytest.raises(ProxyError):
        fallback_proxy._check_url(_cfg(base_url="http://127.0.0.1:9"))
    # allow_private 只是项目侧开关，仍受全局 http_allow_private 约束；
    # 默认全局关闭，因此这里依旧拦截（不因项目开关放开）。
    with pytest.raises(ProxyError):
        fallback_proxy._check_url(_cfg(base_url="http://127.0.0.1:9", allow_private=True))


@pytest.mark.asyncio
async def test_missing_path_falls_back_and_logs(session, monkeypatch):
    p = await _seed(session, "fb-ok", fallback_upstream=_cfg())

    async def fake_forward(*args, **kwargs):
        assert kwargs["path"] == "/nope"
        return ProxyResult(201, {"Content-Type": "text/plain", "X-Up": "1", "X-Mock-Fallback": "upstream"}, b"from-up")

    monkeypatch.setattr("app.routers.mock.forward", fake_forward)
    async with _client() as c:
        r = await c.get("/mock/fb-ok/nope")
    assert r.status_code == 201 and r.text == "from-up"
    assert r.headers["x-mock-fallback"] == "upstream"
    log = (await session.execute(select(RequestLog).where(RequestLog.project_id == p.id))).scalars().first()
    assert log is not None and log.matched_rule == "fallback_upstream" and log.response_status == 201


@pytest.mark.asyncio
async def test_upstream_error_returns_502_without_detail(session, monkeypatch):
    await _seed(session, "fb-err", fallback_upstream=_cfg())

    async def boom(*args, **kwargs):
        raise ProxyError("secret upstream detail")

    monkeypatch.setattr("app.routers.mock.forward", boom)
    async with _client() as c:
        r = await c.get("/mock/fb-err/nope")
    assert r.status_code == 502
    assert "secret" not in r.text
    assert r.json()["error"] == "upstream_unavailable"


@pytest.mark.asyncio
async def test_record_miss_creates_default_stub_and_is_idempotent(session, monkeypatch):
    p = await _seed(session, "fb-rec", fallback_upstream=_cfg(), record_misses=True)
    api = Api(project_id=p.id, method="GET", path="/orders", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    calls = {"n": 0}

    async def fake_forward(*args, **kwargs):
        calls["n"] += 1
        return ProxyResult(
            200,
            {"Content-Type": "application/json", "Set-Cookie": "sid=upstream"},
            b'{"id":1}',
        )

    monkeypatch.setattr("app.routers.mock.forward", fake_forward)
    async with _client() as c:
        r1 = await c.get("/mock/fb-rec/orders")
        r2 = await c.get("/mock/fb-rec/orders")
    assert r1.status_code == 200 and r2.status_code == 200
    # 第二次已经命中录制的默认 Stub，不再打上游
    assert calls["n"] == 1
    ex = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api.id, ApiExample.is_recorded.is_(True))
    )).scalars().all()
    assert len(ex) == 1 and ex[0].is_default and ex[0].response_body == '{"id":1}'
    assert "Set-Cookie" not in (ex[0].response_headers or {})


@pytest.mark.asyncio
async def test_record_misses_off_does_not_write(session, monkeypatch):
    p = await _seed(session, "fb-norec", fallback_upstream=_cfg(), record_misses=False)
    api = Api(project_id=p.id, method="GET", path="/x", match_type="exact")
    session.add(api)
    await session.commit()

    async def fake_forward(*args, **kwargs):
        return ProxyResult(200, {"Content-Type": "text/plain"}, b"ok")

    monkeypatch.setattr("app.routers.mock.forward", fake_forward)
    async with _client() as c:
        await c.get("/mock/fb-norec/x")
    count = len((await session.execute(select(ApiExample).where(ApiExample.api_id == api.id))).scalars().all())
    assert count == 0


async def test_forward_timeout_raises_proxy_timeout_error(session, monkeypatch):
    """httpx.TimeoutException 必须抛 ProxyTimeoutError（不是普通 ProxyError）。"""
    import httpx

    from app.services import fallback_proxy
    from app.services.fallback_proxy import ProxyTimeoutError

    p = await _seed(session, "fb-real", fallback_upstream=_cfg())
    monkeypatch.setattr(fallback_proxy, "_check_url",
                        lambda cfg: ("https://up.example", "up.example", None))

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def stream(self, *args, **kwargs):
            raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(fallback_proxy.httpx, "AsyncClient", FakeAsyncClient)
    with pytest.raises(ProxyTimeoutError):
        await fallback_proxy.forward(
            p, method="GET", path="/orders", query=None,
            headers={}, body=None,
        )


def test_check_url_pins_https_with_sni(monkeypatch):
    """R6 P2：https 也要钉 IP，SNI/Host 保留域名以通过证书校验。"""
    import ipaddress

    from app.services import fallback_proxy
    from app.services.outbound_guard import OutboundPolicy

    monkeypatch.setattr(
        "app.services.outbound_guard.get_outbound_policy_sync",
        lambda: OutboundPolicy(allow_private=True, allowlist=("127.0.0.1",), denylist=()),
    )
    monkeypatch.setattr(
        "app.services.outbound_guard._resolve_ips",
        lambda _: [ipaddress.ip_address("127.0.0.1")],
    )
    pinned, host_header, sni = fallback_proxy._check_url(
        _cfg(base_url="https://example.com", allow_private=True)
    )
    assert pinned == "https://127.0.0.1"
    assert host_header == "example.com"
    assert sni == "example.com"
