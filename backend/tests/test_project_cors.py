"""WP3：项目级 CORS（/mock/*）行为测试。

覆盖：允许来源的简单请求/预检、未允许来源不放宽、预检不写日志、
非法来源校验、缓存失效。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.main import app
from app.middleware.project_cors import _cache, _origins_for, invalidate
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.schemas.project import _normalize_cors_origins
from app.security import hash_password


async def _seed(session, code: str = "corsdemo", origins=None):
    invalidate(code)
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id, cors_origins=origins)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(
            api_id=api.id,
            name="default",
            is_default=True,
            status_code=200,
            response_body='{"ok":true}',
        )
    )
    await session.commit()
    invalidate(code)
    return p


@pytest.mark.asyncio
async def test_allowed_origin_simple_request_gets_headers(session):
    await _seed(session, origins=["http://app.test"])
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/corsdemo/users", headers={"Origin": "http://app.test"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://app.test"
    assert "origin" in r.headers["vary"].lower()
    assert "X-Mock-Api-Id" in r.headers["access-control-expose-headers"]
    # 不擅自发 credentials
    assert "access-control-allow-credentials" not in r.headers
    # R4 P1-3：/mock 也是同源页面，必须防脚本执行（存储型 XSS 会偷 localStorage token）
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "script-src 'none'" in r.headers["content-security-policy"]


@pytest.mark.asyncio
async def test_disallowed_origin_is_not_reflected(session):
    await _seed(session, origins=["http://app.test"])
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/corsdemo/users", headers={"Origin": "http://evil.test"})
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.asyncio
async def test_allowed_preflight_returns_204_without_log(session):
    await _seed(session, origins=["http://app.test"])
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.options(
            "/mock/corsdemo/users",
            headers={
                "Origin": "http://app.test",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Custom, Content-Type",
            },
        )
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == "http://app.test"
    assert r.headers["access-control-allow-methods"] == "GET"
    assert "X-Custom" in r.headers["access-control-allow-headers"]
    assert r.headers["x-mock-cors"] == "preflight"
    count = (await session.execute(select(func.count(RequestLog.id)))).scalar_one()
    assert count == 0


@pytest.mark.asyncio
async def test_disallowed_preflight_falls_through_to_mock(session):
    await _seed(session, origins=["http://app.test"])
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.options(
            "/mock/corsdemo/users",
            headers={
                "Origin": "http://evil.test",
                "Access-Control-Request-Method": "GET",
            },
        )
    # R4 P2-3：非白名单预检不再转发上游（旧行为会落到 mock 404），
    # 直接 204 且不发 ACAO，避免把预检请求变成上游探测/日志噪声。
    assert r.status_code == 204
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.asyncio
async def test_origin_without_project_config_is_untouched(session):
    await _seed(session, origins=None)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/corsdemo/users", headers={"Origin": "http://app.test"})
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.asyncio
async def test_cache_invalidated_after_project_update(session):
    p = await _seed(session, code="cachetest", origins=None)
    invalidate()
    assert await _origins_for("cachetest") == ()
    p.cors_origins = ["http://new.test"]
    await session.commit()
    # 未失效时仍读缓存（5 秒 TTL 内）
    assert await _origins_for("cachetest") == ()
    invalidate("cachetest")
    assert await _origins_for("cachetest") == ("http://new.test",)
    _cache.clear()


def test_normalize_cors_origins_accepts_and_dedupes():
    assert _normalize_cors_origins(
        ["HTTP://App.Test:3000/", "http://app.test:3000"]
    ) == ["http://app.test:3000"]
    assert _normalize_cors_origins(None) is None
    assert _normalize_cors_origins([]) == []


@pytest.mark.parametrize(
    "bad",
    [
        ["*"],
        ["http://app.test/path"],
        ["http://app.test?x=1"],
        ["ftp://app.test"],
        ["http://user:pw@app.test"],
        [""],
        [f"http://h{i}.test" for i in range(21)],
    ],
)
def test_normalize_cors_origins_rejects_bad(bad):
    with pytest.raises(ValueError):
        _normalize_cors_origins(bad)
