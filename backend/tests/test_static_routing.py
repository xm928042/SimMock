"""方案 B 回归测试：验证 mock 路由 `/mock` 主前缀 + 保留段清单。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.reserved_paths import (
    ALL_RESERVED_SEGMENTS,
    is_reserved_first_segment,
)
from app.security import hash_password


class TestReservedPaths:
    def test_reserved_api(self):
        assert is_reserved_first_segment("/api/v1/health") is True

    def test_reserved_frontend_prefixes(self):
        for seg in ("/login", "/projects/1", "/audit", "/help/x"):
            assert is_reserved_first_segment(seg) is True, seg

    def test_reserved_mock_prefix_itself(self):
        assert is_reserved_first_segment("/mock/demo/orders") is True

    def test_normal_project_code_not_reserved(self):
        assert is_reserved_first_segment("/demo/users") is False

    def test_reserved_set_contains_key_segments(self):
        for k in ("api", "mock", "projects", "assets", "favicon.ico"):
            assert k in ALL_RESERVED_SEGMENTS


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
