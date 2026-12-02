"""方案 B 回归测试：验证 mock 路由 `/mock` 主前缀 + 保留段清单。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app, create_app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.reserved_paths import (
    ALL_RESERVED_SEGMENTS,
    FRONTEND_RESERVED_SEGMENTS,
    is_reserved_first_segment,
)
from app.security import hash_password


class TestReservedPaths:
    def test_reserved_api(self):
        assert is_reserved_first_segment("/api/v1/health") is True

    def test_reserved_frontend_prefixes(self):
        for seg in ("/login", "/projects/1", "/audit", "/help/x", "/preferences", "/settings", "/users"):
            assert is_reserved_first_segment(seg) is True, seg

    def test_reserved_mock_prefix_itself(self):
        assert is_reserved_first_segment("/mock/demo/orders") is True

    def test_normal_project_code_not_reserved(self):
        assert is_reserved_first_segment("/demo/users") is False

    def test_reserved_set_contains_key_segments(self):
        for k in ("api", "mock", "projects", "preferences", "settings", "assets", "favicon.ico"):
            assert k in ALL_RESERVED_SEGMENTS

    def test_all_frontend_router_top_segments_reserved(self):
        router_file = Path(__file__).resolve().parents[2] / "frontend" / "src" / "router.ts"
        src = router_file.read_text(encoding="utf-8")
        top_segments = set(re.findall(r"^\s*path:\s*'\/([a-zA-Z0-9_-]+)", src, re.M))
        assert top_segments
        missing = top_segments - FRONTEND_RESERVED_SEGMENTS
        assert not missing, f"Frontend routes missing from FRONTEND_RESERVED_SEGMENTS: {missing}"


async def _seed_project(session, code: str = "prefdemo"):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path="/hello", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id,
        name="default",
        is_default=True,
        status_code=200,
        response_body='{"ok":true}',
        response_format="json",
    )
    session.add(ex)
    await session.commit()
    return p


@pytest.mark.asyncio
async def test_mock_engine_matches_prefixed_url(session):
    """`/mock/{code}/{path}` 主前缀能命中 example。"""
    await _seed_project(session, code="prefdemo")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/prefdemo/hello")
        assert r.status_code == 200
        assert r.json() == {"ok": True}


@pytest.mark.asyncio
async def test_root_path_not_mocked(session):
    """根路径 `/{code}/{path}` 不再走 mock 引擎（统一 /mock 前缀）。"""
    await _seed_project(session, code="legacydemo")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/legacydemo/hello")
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_reserved_prefix_bypasses_mock():
    """`/api/*` 等保留前缀绝对不能被 mock 引擎拦截。"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_spa_fallback_serves_preferences_and_settings(tmp_path, monkeypatch):
    """服务端启用静态托管时，直访 /preferences、/settings 等 SPA 路由应返回 index.html。"""
    from types import SimpleNamespace
    import app.main as main_mod

    (tmp_path / "index.html").write_text("<html><body>simmock-spa</body></html>", encoding="utf-8")
    fake_settings = SimpleNamespace(
        serve_static=True,
        static_dir=str(tmp_path),
        template_max_body_mb=8,
        max_request_body_mb=0,
        cors_origins_list=[],
    )
    monkeypatch.setattr(main_mod, "get_settings", lambda: fake_settings)
    spa_app = create_app()
    transport = ASGITransport(app=spa_app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        for path in ("/preferences", "/preferences?tab=ai", "/settings", "/projects/1/workbench"):
            r = await c.get(path)
            assert r.status_code == 200, path
            assert "simmock-spa" in r.text, path

        for path in ("/api/v1/nonexistent", "/unknown-nonexistent-page"):
            r = await c.get(path)
            assert r.status_code == 404, path
            assert r.json() == {"error": "not_found"}, path
