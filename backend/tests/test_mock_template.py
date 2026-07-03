"""M3-D：Mock 路由接入模板引擎的端到端测试。

覆盖：
- JSON 模式（默认 Content-Type=application/json）：能识别 ${...} 与 $if/$repeat
- 文本模式（其他 Content-Type）：只识别 ${...} 插值
- 模板渲染失败 → 500 + 标准错误体 + 日志 matched_rule=render_failed
- path_params 注入到模板 ctx.path.*
- request.headers 大小写不敏感
- 空模板（response_body 为 None / 空串）仍能正常返回
"""

from __future__ import annotations

import json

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


async def _seed_project(session, code: str = "tpl") -> Project:
    """快速建一个用户 + 项目，返回项目对象。"""
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _seed_api(
    session,
    project: Project,
    *,
    method: str = "GET",
    path: str = "/echo",
    match_type: str = "exact",
) -> Api:
    api = Api(project_id=project.id, method=method, path=path, match_type=match_type)
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


@pytest.mark.asyncio
async def test_json_mode_renders_placeholders(session):
    """JSON 模式：${request.query.x} 与 $repeat/$if 应被求值。"""
    p = await _seed_project(session)
    api = await _seed_api(session, p, path="/data")
    # 注意：response_body 是 JSON 字符串模板，整段为合法 JSON。
    body = json.dumps(
        {
            "echo": "${request.query.x}",
            "list": [
                "${repeat(3)}",
                {"i": "${index}"},
            ],
            "vip_only": {
                "$if": "request.query.x == 'vip'",
                "tag": "yes",
            },
        }
    )
    session.add(ApiExample(api_id=api.id, is_default=True, response_body=body))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/data?x=vip")
    assert r.status_code == 200
    data = r.json()
    assert data["echo"] == "vip"
    assert data["list"] == [{"i": 0}, {"i": 1}, {"i": 2}]
    assert data["vip_only"] == {"tag": "yes"}


@pytest.mark.asyncio
async def test_json_mode_if_false_drops_key(session):
    """$if=false 时该对象被外层移除。"""
    p = await _seed_project(session)
    api = await _seed_api(session, p, path="/data")
    body = json.dumps(
        {
            "always": 1,
            "vip_only": {
                "$if": "request.query.x == 'vip'",
                "tag": "yes",
            },
        }
    )
    session.add(ApiExample(api_id=api.id, is_default=True, response_body=body))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/data?x=normal")
    assert r.status_code == 200
    assert r.json() == {"always": 1}


@pytest.mark.asyncio
async def test_text_mode_renders_inline_only(session):
    """非 JSON Content-Type 走文本模式：只支持 ${...} 插值。"""
    p = await _seed_project(session)
    api = await _seed_api(session, p, path="/plain")
    session.add(
        ApiExample(
            api_id=api.id,
            is_default=True,
            response_headers={"Content-Type": "text/plain; charset=utf-8"},
            response_body="hello ${request.query.who}",
        )
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/plain?who=world")
    assert r.status_code == 200
    assert r.text == "hello world"
    assert r.headers["content-type"].startswith("text/plain")


@pytest.mark.asyncio
async def test_path_params_in_context(session):
    """template 匹配的 path_params 应注入到 ctx.path.*。"""
    p = await _seed_project(session)
    api = await _seed_api(
        session,
        p,
        path="/orders/{id}",
        match_type="template",
    )
    body = json.dumps({"id": "${path.id}"})
    session.add(ApiExample(api_id=api.id, is_default=True, response_body=body))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/orders/123")
    assert r.status_code == 200
    # path.id 是字符串
    assert r.json() == {"id": "123"}


@pytest.mark.asyncio
async def test_headers_case_insensitive(session):
    """request.headers 访问大小写不敏感。"""
    p = await _seed_project(session)
    api = await _seed_api(session, p, path="/h")
    body = json.dumps({"u": "${request.headers['X-User-Id']}"})
    session.add(ApiExample(api_id=api.id, is_default=True, response_body=body))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/h", headers={"x-user-id": "u-1"})
    assert r.json() == {"u": "u-1"}


@pytest.mark.asyncio
async def test_render_failed_returns_500_and_logs(session):
    """模板抛错 → 500 + template_render_failed + 日志 matched_rule=render_failed。"""
    p = await _seed_project(session)
    api = await _seed_api(session, p, path="/boom")
    # 调用一个不存在的函数 → eval_expression 触发异常
    body = json.dumps({"x": "${no_such_function()}"})
    session.add(ApiExample(api_id=api.id, is_default=True, response_body=body))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/boom")
    assert r.status_code == 500
    err = r.json()
    assert err["error"] == "template_render_failed"
    assert "message" in err

    logs = (await session.execute(select(RequestLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].matched_rule == "render_failed"
    assert logs[0].response_status == 500


@pytest.mark.asyncio
async def test_invalid_json_template_falls_back_to_text(session):
    """JSON 模式但 body 不是合法 JSON → 回退文本模式继续渲染。

    这是友好行为：避免老用例（裸字符串）一接入 M3 就 500。
    """
    p = await _seed_project(session)
    api = await _seed_api(session, p, path="/legacy")
    session.add(
        ApiExample(
            api_id=api.id,
            is_default=True,
            response_body="hello ${request.query.who}",
        )
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/legacy?who=zoe")
    assert r.status_code == 200
    assert r.text == "hello zoe"


@pytest.mark.asyncio
async def test_empty_body_returns_empty(session):
    """response_body 为 None / 空串时仍能返回，不渲染。"""
    p = await _seed_project(session)
    api = await _seed_api(session, p, path="/empty")
    session.add(ApiExample(api_id=api.id, is_default=True, response_body=""))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/tpl/empty")
    assert r.status_code == 200
    assert r.text == ""
