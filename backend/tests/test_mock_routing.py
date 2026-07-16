"""Mock 路由端到端测试。

起 FastAPI 应用 → 发请求 → 验证返回 + 日志落库。
"""

from __future__ import annotations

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


async def _seed_project(session, code: str = "demo"):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id, global_headers={"X-Mock": "1"})
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


@pytest.mark.asyncio
async def test_mock_returns_default_example(session):
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id,
        name="default",
        is_default=True,
        status_code=200,
        response_body='{"hello":"world"}',
        response_headers={"X-Example": "default"},
    )
    session.add(ex)
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/users")
    assert r.status_code == 200
    assert r.json() == {"hello": "world"}
    # 项目 global_headers + example headers 都要附加
    assert r.headers.get("X-Mock") == "1"
    assert r.headers.get("X-Example") == "default"
    assert r.headers.get("content-type", "").startswith("application/json")


@pytest.mark.asyncio
async def test_mock_writes_log(session):
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="POST", path="/echo", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(api_id=api.id, is_default=True, response_body='{"ok":true}')
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/mock/demo/echo?x=1", json={"hi": 1})
    assert r.status_code == 200

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].project_id == p.id
    assert logs[0].api_id == api.id
    assert logs[0].response_status == 200
    assert logs[0].matched_rule == "exact"
    assert logs[0].request_query == {"x": "1"}


@pytest.mark.asyncio
async def test_mock_not_matched_returns_404_and_logs(session):
    p = await _seed_project(session)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/no-such-path")
    assert r.status_code == 404

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].response_status == 404
    assert logs[0].matched_rule == "not_found_api"
    assert r.json() == {"error": "not_found_api", "message": "not found api"}


@pytest.mark.asyncio
async def test_mock_unknown_project_404(session):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/no-project/anything")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_mock_template_path_params(session):
    p = await _seed_project(session)
    api = Api(
        project_id=p.id,
        method="GET",
        path="/orders/{id}",
        match_type="template",
    )
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(api_id=api.id, is_default=True, response_body='{"ok":1}')
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/orders/42")
    assert r.status_code == 200

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert logs[0].matched_rule == "template"


@pytest.mark.asyncio
async def test_mock_api_v1_not_affected(session):
    """以 /api/v1 开头的请求不应被 mock 引擎处理。"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_mock_header_match_selects_example(session):
    """带 X-Tag=vip 的请求选 vip example，否则 default。"""
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    session.add_all(
        [
            ApiExample(
                api_id=api.id,
                name="default",
                is_default=True,
                response_body='"default"',
            ),
            ApiExample(
                api_id=api.id,
                name="vip",
                is_default=False,
                match_headers={"X-Tag": "vip"},
                response_body='"vip"',
            ),
        ]
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        normal = await c.get("/mock/demo/users")
        vip = await c.get("/mock/demo/users", headers={"X-Tag": "vip"})
    assert normal.json() == "default"
    assert vip.json() == "vip"



@pytest.mark.asyncio
async def test_mock_api_without_example_returns_406_and_logs(session):
    """命中接口但该接口下没有可用响应模板 -> 406 + not_matched。"""
    p = await _seed_project(session)
    api = Api(project_id=p.id, method="GET", path="/orders", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/demo/orders")
    assert r.status_code == 406
    assert r.json() == {"error": "not_matched", "message": "not found matched"}

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].response_status == 406
    assert logs[0].matched_rule == "not_matched"
    assert logs[0].api_id == api.id
