"""Wave 1 性能优化专项测试（后端）。

覆盖：
1. DB 连接池参数配置与上下界校验；
2. _release_db_before_slow 对普通/嵌套事务的释放行为及并发延迟 Mock 不耗尽连接池；
3. validate_upload_raw 校验等价性（空内容/脚本拒绝/合法 PNG）；
4. SelectiveGZipMiddleware（压缩 /api/v1 大响应，跳过 /mock/* 与 SSE 流）；
5. 静态资源 immutable 缓存头与 SPA fallback 的 no-cache 头。
"""

from __future__ import annotations

import asyncio
import gzip
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.config import Settings
from app.main import SelectiveGZipMiddleware, _setup_spa_fallback, _setup_static_assets, app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.routers.mock import _release_db_before_slow
from app.security import hash_password
from app.services.asset_store import validate_upload_raw

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n"
    + bytes.fromhex("0000000D4948445200000003000000020806000000")
    + b"00000000"
    + b"IEND\xaeB`\x82"
)


def test_db_pool_settings_defaults_and_bounds():
    s = Settings(
        db_url="mysql+aiomysql://u:p@127.0.0.1:3306/simmock_test",
        jwt_secret="x" * 32,
    )
    assert s.db_pool_size == 20
    assert s.db_max_overflow == 30
    assert s.db_pool_recycle == 300
    assert s.db_pool_timeout == 30

    with pytest.raises(ValidationError):
        Settings(
            db_url="mysql+aiomysql://u:p@127.0.0.1:3306/simmock_test",
            jwt_secret="x" * 32,
            db_pool_size=0,
        )
    with pytest.raises(ValidationError):
        Settings(
            db_url="mysql+aiomysql://u:p@127.0.0.1:3306/simmock_test",
            jwt_secret="x" * 32,
            db_max_overflow=-1,
        )
    with pytest.raises(ValidationError):
        Settings(
            db_url="mysql+aiomysql://u:p@127.0.0.1:3306/simmock_test",
            jwt_secret="x" * 32,
            db_pool_recycle=86400,
        )


@pytest.mark.asyncio
async def test_release_db_before_slow_respects_nested_and_closes():
    s_normal = MagicMock()
    s_normal.in_nested_transaction.return_value = False
    s_normal.close = AsyncMock()
    await _release_db_before_slow(s_normal)
    s_normal.close.assert_awaited_once()

    s_nested = MagicMock()
    s_nested.in_nested_transaction.return_value = True
    s_nested.close = AsyncMock()
    await _release_db_before_slow(s_nested)
    s_nested.close.assert_not_awaited()

    await _release_db_before_slow(None)


def test_validate_upload_raw_rules():
    with pytest.raises(ValueError, match="上传内容为空"):
        validate_upload_raw(b"")
    with pytest.raises(ValueError, match="不支持存放"):
        validate_upload_raw(b"<!DOCTYPE html><script>alert(1)</script>")
    with pytest.raises(ValueError, match="不支持存放"):
        validate_upload_raw(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')

    mime, dims = validate_upload_raw(PNG_1X1)
    assert mime == "image/png"
    assert dims == (3, 2)


@pytest.mark.asyncio
async def test_selective_gzip_skips_mock_and_sse():
    mini = FastAPI()
    mini.add_middleware(SelectiveGZipMiddleware, minimum_size=1024, compresslevel=6)

    large_payload = {"data": "A" * 4096}

    @mini.get("/api/v1/big")
    async def _big_api():
        return JSONResponse(large_payload)

    @mini.get("/mock/demo/big")
    async def _big_mock():
        return JSONResponse(large_payload)

    @mini.get("/api/v1/ai/stream")
    async def _sse_by_path():
        async def gen():
            yield b"data: " + (b"X" * 2048) + b"\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @mini.get("/api/v1/events")
    async def _sse_by_media_type():
        async def gen():
            yield b"data: " + (b"Y" * 2048) + b"\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    async with AsyncClient(
        transport=ASGITransport(app=mini), base_url="http://test"
    ) as c:
        headers = {"Accept-Encoding": "gzip"}
        r_api = await c.get("/api/v1/big", headers=headers)
        assert r_api.status_code == 200
        assert r_api.headers.get("content-encoding") == "gzip"
        assert r_api.json() == large_payload

        r_mock = await c.get("/mock/demo/big", headers=headers)
        assert r_mock.status_code == 200
        assert "content-encoding" not in r_mock.headers
        assert r_mock.json() == large_payload

        r_stream = await c.get("/api/v1/ai/stream", headers=headers)
        assert r_stream.status_code == 200
        assert "content-encoding" not in r_stream.headers
        assert b"data: " in r_stream.content

        r_events = await c.get("/api/v1/events", headers=headers)
        assert r_events.status_code == 200
        assert "content-encoding" not in r_events.headers
        assert b"data: " in r_events.content


@pytest.mark.asyncio
async def test_static_assets_immutable_and_spa_no_cache(tmp_path: Path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "index-abc123.js").write_text("console.log('" + "a" * 2000 + "');", encoding="utf-8")
    (dist / "index.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")

    monkeypatch.setenv("SIMMOCK_SERVE_STATIC", "true")
    monkeypatch.setenv("SIMMOCK_STATIC_DIR", str(dist))
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        mini = FastAPI()
        mini.add_middleware(SelectiveGZipMiddleware, minimum_size=1024, compresslevel=6)
        sdir = _setup_static_assets(mini)
        assert sdir is not None
        _setup_spa_fallback(mini, sdir)

        async with AsyncClient(
            transport=ASGITransport(app=mini), base_url="http://test"
        ) as c:
            r_js = await c.get("/assets/index-abc123.js", headers={"Accept-Encoding": "gzip"})
            assert r_js.status_code == 200
            assert r_js.headers.get("cache-control") == "public, max-age=31536000, immutable"
            assert r_js.headers.get("content-encoding") == "gzip"

            r_html = await c.get("/projects")
            assert r_html.status_code == 200
            assert r_html.headers.get("cache-control") == "no-cache"
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_concurrent_delayed_mock_does_not_exhaust_pool(session):
    """20 个并发带延迟 Mock 请求在主延迟前已归还 DB 连接，全部 200 通过且无超时。"""
    u = User(username="perf-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)

    p = Project(code="perfproj", name="perfproj", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    api = Api(project_id=p.id, method="GET", path="/slow", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    ex = ApiExample(
        api_id=api.id,
        name="slow",
        is_default=True,
        status_code=200,
        response_body='{"ok":true}',
        delay_strategy="fixed",
        delay_min=150,
    )
    session.add(ex)
    await session.commit()

    from app.services import log_writer

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            resps = await asyncio.gather(*[c.get("/mock/perfproj/slow") for _ in range(20)])

        assert all(r.status_code == 200 for r in resps)
        assert all("content-encoding" not in r.headers for r in resps)
    finally:
        await log_writer.stop()


@pytest.mark.asyncio
async def test_legacy_upstream_refs_writeback_failure_does_not_poison_main_session(
    session, monkeypatch
):
    """W1-1 回归：存量 example.upstream_refs=None 回写 commit 失败不应污染主 session。"""
    from app.models.asset import Asset
    from app.routers import mock as mock_router

    u = User(username="wb-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)

    p = Project(code="wbproj", name="wbproj", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)

    asset = Asset(
        project_id=p.id,
        kind="url",
        name="target",
        mime="text/plain",
        filename="target",
        size_bytes=0,
        url="https://example.com/ok",
        delivery="attachment",
        created_by=u.id,
    )
    session.add(asset)
    await session.commit()
    await session.refresh(asset)

    api = Api(project_id=p.id, method="GET", path="/legacy-asset", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    ex = ApiExample(
        api_id=api.id,
        name="legacy",
        is_default=True,
        status_code=200,
        response_format="asset",
        response_body=f"asset:{asset.id}",
        upstream_refs=None,
    )
    session.add(ex)
    await session.commit()

    class _FailingWritebackSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def execute(self, *args, **kwargs):
            return None

        async def commit(self):
            raise RuntimeError("simulated writeback commit failure")

    monkeypatch.setattr(mock_router, "SessionLocal", lambda: _FailingWritebackSession())

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.get("/mock/wbproj/legacy-asset", follow_redirects=False)

    assert r.status_code == 302
    assert r.headers.get("location") == "https://example.com/ok"

