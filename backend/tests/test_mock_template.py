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


# ---------------------------------------------------------------------------
# JSON 模式：**看起来像 JSON** 的坏 body 不许静默回退（2026-10-16 全局审计）
# ---------------------------------------------------------------------------


def _body_ctx():
    from app.template.context import build_default_context

    return build_default_context(method="POST", path="/x", headers={}, query={},
                                 body='{"n": 1}')


@pytest.mark.parametrize("body", [
    '{"$if": "true", "$then": 1,}',      # 多个尾逗号
    '{"a": ${request.json.n}}',          # 值位置没引号
    '[1, 2,]',                           # 数组尾逗号
    '  {"broken": }',                    # 前导空白 + 坏内容
])
def test_json_looking_body_that_fails_to_parse_is_loud(body: str) -> None:
    """以 `{` / `[` 开头但语法错的 body 必须**大声**，不许静默回退成文本模式。

    ⚠️ 静默回退的后果是**一条指令都不执行、原样把模板当响应体发出去**（HTTP 200）：
    用户看到的是"跑成功但内容不对"，而且找不到原因。回退本来是为"老用例存了一行
    纯文本"设计的，不该覆盖"显然想写 JSON"的 body。
    """
    from app.routers.mock import render_body_with_fallback
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(body, _body_ctx(), is_json_mode=True)
    assert ei.value.code == "json_parse_error", body


@pytest.mark.parametrize("body", ["hello", "line1\nline2", "  plain text", ""])
def test_plain_text_body_still_falls_back_to_text_mode(body: str) -> None:
    """反方向：老用例存的**纯文本** body 仍要回退文本模式（向下兼容，不能一刀切拒绝）。"""
    from app.routers.mock import render_body_with_fallback

    assert render_body_with_fallback(body, _body_ctx(), is_json_mode=True) == body


def test_valid_json_template_is_unaffected() -> None:
    """合法 JSON 模板照常渲染；非 JSON 模式照走文本模式。"""
    from app.routers.mock import render_body_with_fallback

    assert render_body_with_fallback(
        '{"v": "${request.json.n}"}', _body_ctx(), is_json_mode=True
    ) == '{"v": 1}'
    assert render_body_with_fallback(
        "${request.json.n}", _body_ctx(), is_json_mode=False
    ) == "1"


# ---------------------------------------------------------------------------
# 平台掌控的响应头名（2026-10-16 全局审计：原来只挡 CR/LF，没有名字黑名单）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", [
    "Content-Length", "content-length", "CONTENT-LENGTH",   # 大小写不敏感
    "Transfer-Encoding", "Connection", "Keep-Alive", "Upgrade",
    "TE", "Trailer", "Proxy-Connection", " TE ",            # 空白容忍
])
def test_platform_controlled_header_names_are_skipped(key: str) -> None:
    """平台自己掌控的响应头名必须**跳过**（返回 None = 不写入）。

    ⚠️ 原来只挡 CR/LF（防注入）。实测 Starlette 会照用户给的 `Content-Length` 发字节
    （`Response(content='x'*10, headers={'Content-Length':'3'}).raw_headers` 里就是 3），
    于是响应体被截断或客户端挂起（2026-10-16 全局审计）。处置口径与 CR/LF 一致：
    **跳过 + 服务端 warning**，不 500（用户自伤，手册 §6.2 已写明会被忽略）。
    """
    from app.routers.mock import _render_header_value
    from app.template.context import build_default_context

    ctx = build_default_context()
    assert _render_header_value("v", ctx, 1, key) is None, key


@pytest.mark.parametrize("key", ["X-Trace", "Content-Type", "Cache-Control",
                                 "Set-Cookie", "X-Content-Length", "X-Transfer-Encoding"])
def test_normal_header_names_still_pass(key: str) -> None:
    """反方向：正常头名不许被误伤（含**只是包含**被禁子串的名字）。"""
    from app.routers.mock import _render_header_value
    from app.template.context import build_default_context

    assert _render_header_value("v", build_default_context(), 1, key) == "v", key
