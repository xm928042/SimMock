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
    '{"$if": "true", "$then": 1,}',      # 尾逗号：文本插值后**仍非法**
    '[1, 2,]',                           # 数组尾逗号
    '  {"broken": }',                    # 前导空白 + 坏内容
    '{"a": 1',                           # 截断
])
def test_json_looking_body_whose_fallback_is_still_invalid_json_is_loud(body: str) -> None:
    """回退文本模式后**仍不是合法 JSON** 的 body 必须**大声**。

    ⚠️ 判据是**验证回退结果**，不是看前缀。静默回退的后果是**一条指令都不执行、
    把非法的原文当响应体发出去**（HTTP 200）：用户看到"跑成功但内容不对"却找不到原因。

    ⚠️⚠️ 第一版守卫把「值位置没引号」（`{"a": ${request.json.n}}`）也列在这里 ——
    **那条是错的**：文本插值后它产出的是 `{"a": 1}`，**完全合法的 JSON**，
    而且是**平台自己教的写法**（AI 提示词的 `_find_unquoted_expr` 专门讲这个形态）。
    按前缀一刀切会一次打断开发库 38/233 条示例（2026-10-17 审计实测）。
    见下面那条「回退成功」的守卫。
    """
    from app.routers.mock import render_body_with_fallback
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(body, _body_ctx(), is_json_mode=True)
    assert ei.value.code.startswith("json_"), body


@pytest.mark.parametrize("body", ["hello", "line1\nline2", "  plain text", ""])
def test_plain_text_body_still_falls_back_to_text_mode(body: str) -> None:
    """反方向：老用例存的**纯文本** body 仍要回退文本模式（向下兼容，不能一刀切拒绝）。"""
    from app.routers.mock import render_body_with_fallback

    assert render_body_with_fallback(body, _body_ctx(), is_json_mode=True) == body


@pytest.mark.parametrize("body,expect", [
    # 值位置没引号：**平台自己教的写法**，文本插值后是合法 JSON
    ('{"a": ${request.json.n}}', '{"a": 1}'),
    ('{"a": ${request.json.n}, "b": 2}', '{"a": 1, "b": 2}'),
    # 纯文本老用例：照旧回退
    ('hello', 'hello'),
    ('line1\nline2', 'line1\nline2'),
])
def test_fallback_that_produces_valid_json_is_kept(body: str, expect: str) -> None:
    """回退文本模式后**确实是合法 JSON**（或本来就是纯文本）时，必须保留回退。

    ⚠️ 这条是上面那条的**反方向**，也是 2026-10-17 审计抓到的过度收紧的钉子：
    `{"a": ${request.json.n}}` 这种"值位置没引号"的写法，文本插值后是**完全合法的
    JSON**（开发库 38/233 条示例是这个形态），把它判成 500 会一次打断 16% 的示例。
    """
    from app.routers.mock import render_body_with_fallback

    assert render_body_with_fallback(body, _body_ctx(), is_json_mode=True) == expect


def test_valid_json_template_is_unaffected() -> None:
    """合法 JSON 模板照常渲染；非 JSON 模式照走文本模式。"""
    from app.routers.mock import render_body_with_fallback

    assert render_body_with_fallback(
        '{"v": "${request.json.n}"}', _body_ctx(), is_json_mode=True
    ) == '{"v": 1}'
    assert render_body_with_fallback(
        "${request.json.n}", _body_ctx(), is_json_mode=False
    ) == "1"


def test_text_mode_rejects_json_directive_template() -> None:
    """文本模式遇到「JSON 形状 + 指令键」必须**大声**，不能原样输出指令。

    用户实测路径：响应体是 JSON 模板（含 `$if`），把返回格式切成 XML →
    Content-Type 变成非 JSON → render_text 不解析指令，`$if` / `$then` 会
    原样出现在响应体里。这次用户看到的「变量未定义」只是 `$then` 里碰巧
    有占位符；没有占位符时它**静默返回 200 + 错值**。
    """
    from app.routers.mock import render_body_with_fallback
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(
            '{"v": {"$if": "true", "$then": 1}}', _body_ctx(), is_json_mode=False
        )
    assert ei.value.code == "directives_require_json_format"


def test_text_mode_allows_non_json_shaped_text_with_directive_words() -> None:
    """反方向：纯文本模板里只是**出现** `$if` 字样，不是 JSON 形状 → 不许误杀。"""
    from app.routers.mock import render_body_with_fallback

    body = 'note: the key {"$if": "true"} is just literal text'
    assert render_body_with_fallback(body, _body_ctx(), is_json_mode=False) == body


def test_text_mode_allows_json_shaped_body_without_directives() -> None:
    """反方向：JSON 形状但无指令键 → 文本模式继续原样插值（存量 38 条同形）。"""
    from app.routers.mock import render_body_with_fallback

    # 文本模式只做字符串插值，不理解 JSON 引号：1 会被拼进原有引号里。
    assert render_body_with_fallback(
        '{"v": "${request.json.n}"}', _body_ctx(), is_json_mode=False
    ) == '{"v": "1"}'


def test_json_mode_still_renders_json_directives() -> None:
    """正方向：同样板在 JSON 模式下照常求值（守卫不能越过模式边界）。"""
    from app.routers.mock import render_body_with_fallback

    assert render_body_with_fallback(
        '{"v": {"$if": "true", "$then": 1}}', _body_ctx(), is_json_mode=True
    ) == '{"v": 1}'


# ---------------------------------------------------------------------------
# 平台掌控的响应头名（2026-10-16 全局审计：原来只挡 CR/LF，没有名字黑名单）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", [
    "Content-Length", "content-length", "CONTENT-LENGTH",   # 大小写不敏感
    "Transfer-Encoding", "Connection", "Keep-Alive", "Upgrade",
    "Content-Encoding",   # 2026-10-17 审计：这条是后加的，参数表没跟上（零覆盖）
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


# ---------------------------------------------------------------------------
# 响应头判据的**调用点**覆盖（2026-10-17 审计：helper 级守卫对调用点零覆盖）
# ---------------------------------------------------------------------------


async def test_header_value_that_is_not_latin1_does_not_500(session):
    """响应头值**非 latin-1 可编码**时，必须跳过该头而不是 500。

    ⚠️ Starlette 的 `Response.__init__` 会 `v.encode("latin-1")`：中文/阿拉伯文/日文
    的值直接抛 `UnicodeEncodeError`，它逃出 `mock_entry`（那里只 catch
    `TemplateRenderError`）→ FastAPI 默认 **500**，连 `_err_dict` 的友好文案都没有。
    而手册 §6.2 明写"渲染失败时用原文保底，**不会返回 500**"。

    触发形态是**手册 §8.5 自己的例子**：`${faker_ar.name()}` / `${faker("ja_JP").name()}`
    —— 响应头判据放宽后（让 395 条文档示例可渲染）它们才走到这一步。
    """
    p = await _seed_project(session, code="hdrl1")
    api = await _seed_api(session, p, path="/h")
    session.add(
        ApiExample(
            api_id=api.id,
            is_default=True,
            response_headers={
                "X-Ascii": "${faker_en.name()}",     # latin-1 可编码 → 保留
                "X-Cjk": "${faker_zh.name()}",       # 中文 → 必须跳过
                "X-Arabic": "${faker_ar.name()}",    # 阿拉伯文 → 必须跳过
                "X-Literal": "中文常量",              # 常量也一样
            },
            response_body='{"ok": true}',
        )
    )
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/hdrl1/h")
    assert r.status_code == 200, r.text
    assert r.headers.get("x-ascii"), "latin-1 可编码的头不该被跳过"
    assert "x-cjk" not in r.headers
    assert "x-arabic" not in r.headers
    assert "x-literal" not in r.headers


async def test_project_level_global_headers_go_through_the_same_guard(session):
    """**项目级全局头**也必须过同一套判据（平台掌控的头名 + latin-1）。

    ⚠️ 原来那条路径是 `final_headers[str(k)] = str(v)` —— 完全不过判据：
    用户设的项目级 `Content-Length: 3` 会真的发出去（body 10 字节，响应被截断），
    中文头会 500（2026-10-17 审计实测）。
    """
    p = await _seed_project(session, code="hdrgl")
    p.global_headers = {"Content-Length": "3", "X-Cjk": "中文", "X-Ok": "fine"}
    api = await _seed_api(session, p, path="/g")
    session.add(ApiExample(api_id=api.id, is_default=True, response_body='{"ok": true}'))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/hdrgl/g")
    assert r.status_code == 200, r.text
    assert r.headers.get("x-ok") == "fine"
    assert "x-cjk" not in r.headers
    # Content-Length 必须由平台按**实际 body** 决定，不是用户写的 3
    assert r.headers["content-length"] == str(len(r.content))


# ---------------------------------------------------------------------------
# 回退路径的"半执行"（2026-10-17 审计 F-1：本轮最严重的新开口）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("body,why", [
    ('{"a": ${request.json.n}, "$if": "false", "$then": {"x": 1}, "$else": {"x": 2}}',
     "$if 守着的分支会被原样输出"),
    ('{"a": ${request.json.n}, "$raw": 1}', "$raw 被当普通键输出"),
    ('{"a": ${request.json.n}, "$set": {"v": 7}, "b": 1}', "$set 被当普通键输出"),
    ('{"a": ${request.json.n}, "$switch": [{"$else": 1}]}', "$switch 被当普通键输出"),
])
def test_fallback_must_not_silently_emit_directive_keys(body: str, why: str) -> None:
    """回退路径**不许**把对象层指令当普通键输出（"半执行"）。

    ⚠️ 2026-10-17 审计 F-1（本轮最严重的新开口）：判据从"看前缀"改成"验证回退结果是
    合法 JSON"之后，`{"a": ${request.json.n}, "$if": "false", "$then": {...}}` 这种
    "坏 JSON + 指令同体"的 body 会**通过**验证 —— 因为文本插值把 `$if`/`$then` 当普通键
    原样拼出来，结果**恰好是合法 JSON**。于是：**指令一条没执行**，而 `$if` 守着的分支
    内容被直接输出（守卫失效 + 静默错值 + 200）。

    这比"报错"坏得多 —— 用户以为分支生效了。判据补一条：**回退结果的键集合里不得
    出现保留指令键**。
    """
    from app.routers.mock import render_body_with_fallback
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(body, _body_ctx(), is_json_mode=True)
    assert ei.value.code.startswith("json_"), why


# ---------------------------------------------------------------------------
# 2026-10-17 审计 R4：纯文本 body 的真实错误不许被换掉
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("body,expect_code", [
    ("hello ${undefined_var_xyz}", "undefined_variable"),
    ("hello ${1 / 0}", "expression_error"),
])
def test_plain_text_body_keeps_its_own_error_code(body: str, expect_code: str) -> None:
    """**纯文本** body 的失败要抛它**自己的**错误码，不许换成 `json_parse_error`。

    ⚠️ 2026-10-17 审计 R4：回退路径一律 `raise e`（json_parse_error）—— 对一行纯文本，
    "第 1 行第 1 列：缺少有效的 JSON 值"毫无意义；而且把 `undefined_variable` 换掉了，
    连带 `knowledge_for_error()` 的知识块也拿不到（`json_parse_error` 没有回喂条目）
    → AI 修复回路被引向错误方向。
    """
    from app.routers.mock import render_body_with_fallback
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(body, _body_ctx(), is_json_mode=True)
    assert ei.value.code == expect_code, ei.value.code


# ---------------------------------------------------------------------------
# 头名里的制表符 / 空格 / 冒号（2026-10-17 第 5 轮审计 GAP-1/GAP-2）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["X\tY", "X Y", "X:Y", "X\x0bY", "X\x7fY", "X\x00Y"])
def test_header_name_with_illegal_chars_is_skipped(key: str) -> None:
    """按 RFC 7230，制表符 / 空格 / 冒号都不是头名的合法字符 → 必须**跳过**该头。

    ⚠️ 早先只挡控制字符，而且**放行制表符**（理由是 httptools 收得下）。但判据该照
    **协议**写：`X\tY: v` 在客户端那侧会被当成两个头或截断，服务端却照样 200 ——
    "发出去了，但对方读到的不是你以为的"，而用户看不到任何提示。
    """
    from app.routers.mock import _render_header_value
    from app.template.context import build_default_context

    assert _render_header_value("v", build_default_context(), 1, key) is None, key


@pytest.mark.parametrize("key", ["X\tY", "X Y", "X:Y", "X-中文"])
def test_illegal_header_name_is_rejected_before_the_value_is_rendered(key: str) -> None:
    """名字侧判据必须跑在**渲染前**，否则白跑副作用。

    ⚠️ 用可观测副作用的函数当探针：`${incr('hdrname')}` 一旦被求值计数器就 +1。
    名字非法时计数器必须**纹丝不动** —— 只断言"返回 None"挡不住"先渲染再丢弃"
    （2026-10-17 第 5 轮审计 N-8）。
    """
    from app.routers.mock import _render_header_value
    from app.template.context import build_default_context
    from app.template.functions.id_fns import _counter, _reset_counters

    _reset_counters()
    assert _render_header_value(
        "${incr('hdrname')}", build_default_context(), 1, key
    ) is None, key
    assert _counter.get("hdrname", 0) == 0, f"{key!r} 的名字判据跑在渲染之后（值被求值了）"


# ---------------------------------------------------------------------------
# 第 6 轮审计 ①：判据搬家后**两条写头路径必须等价**（我上一轮只改了一条）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["X-中文", "X\x01Y", "X\tY", "X Y", "X:Y", "",
                                 "Xé", "X\xa0Y", "X\x85Y", "Content-Length"])
def test_both_header_paths_share_the_same_name_judgement(key: str) -> None:
    """**项目级 `global_headers`** 与 **Stub 级** 必须用同一套名字侧判据。

    ⚠️ 2026-10-17 第 6 轮审计 ①（**我上一轮引入的回归**）：把"控制字符 / latin-1"
    两条判据从 `_header_ok` 搬进 `_header_name_ok` 时，只把 Stub 路径改成调新函数 ——
    项目级路径（`mock_entry` 里直接调 `_header_ok`）那两条判据**整体消失**：
    非 latin-1 的头名 → Starlette `Response.__init__` 抛 `UnicodeEncodeError` →
    逃出 endpoint → **500，合法头与响应体一起丢**。正是 `bc69cb9` 刚堵上的洞。

    这条守卫同时钉两个入口（`_header_ok` 组合判据 / `_header_name_gate` 总入口）。

    ⚠️ 诚实标注（2026-10-17 第 7 轮守卫质量审计 ⑤）：`_header_name_ok` 里前面那几条
    （控制字符 / tab·空格·冒号 / latin-1）**被最后那条 RFC token 正则完全包含** ——
    删掉它们，这条守卫**仍然全绿**（token 正则兜住同样的输入）。留它们是为了**更具体的
    warning 文案**（"含控制字符" / "无法用 latin-1 编码" 比 "不是合法 token" 更好排查），
    不是因为判据会漏。真正有牙的是那条 token 正则：删掉它 `Xé` / `X\xa0Y` / 空名全红。
    """
    from app.routers.mock import _header_name_gate, _header_ok, _render_header_value
    from app.template.context import build_default_context

    assert _header_ok(key, "v", 1) is False, key
    assert _header_name_gate(key, 1) is False, key
    assert _render_header_value("v", build_default_context(), 1, key) is None, key


@pytest.mark.parametrize("key", ["X-Custom", "X-Demo", "Content-Type", "X-A"])
def test_both_header_paths_still_pass_normal_names(key: str) -> None:
    """反方向：正常头名两条路径都必须放行（收紧不能把常规头也挡了）。"""
    from app.routers.mock import _header_name_gate, _header_ok, _render_header_value
    from app.template.context import build_default_context

    assert _header_ok(key, "v", 1) is True, key
    assert _header_name_gate(key, 1) is True, key
    assert _render_header_value("v", build_default_context(), 1, key) == "v", key


# ---------------------------------------------------------------------------
# 第 7 轮审计 A2/B1/B5：不可见字符的判据必须是 **Unicode 类别**，不是字面量清单
# ---------------------------------------------------------------------------

#: 各类不可见 / 格式字符（含"网上隐形字符生成器"的常客）。
_INVISIBLE_CHARS = [
    "\ufeff", "\u200b", "\u2060",          # BOM / ZWSP / word-joiner
    "\u200c", "\u200d",                     # ZWNJ / ZWJ
    "\xad",                                  # 软连字符（浏览器复制断行文本时会插）
    "\u200e", "\u200f",                     # LRM / RLM
    "\u202a", "\u202e",                     # bidi 嵌入 / 覆盖
    "\u2061", "\u2063",                     # 不可见运算符
    "\u034f",                                # 组合字素连接符
    "\ufe0f",                                # 变体选择符
    "\u115f", "\u1160", "\u3164", "\uffa0",  # Hangul / 半角 Hangul 填充符
    "\u2800",                                # BRAILLE PATTERN BLANK（渲染完全空白）
    "\ufffc",                                # OBJECT REPLACEMENT CHARACTER
    "\U0001d159",                            # MUSICAL SYMBOL NULL NOTEHEAD
    "\x00", "\x1f",                         # 控制字符
    "\t", "\n", " ", "\u00a0", "\u3000",   # 各类空白
]


@pytest.mark.parametrize("ch", _INVISIBLE_CHARS)
def test_fallback_guard_sees_through_every_invisible_prefix(ch: str) -> None:
    """**任意**不可见字符做前缀，都不能让回退守卫整条失效（第 7 轮审计 A2）。

    ⚠️ 原判据是固定集合 `[\s\ufeff\u200b\u2060\x00-\x1f]`，而 Unicode 的 Cf 类别有
    **170** 个字符 —— 补集里任意一个（ZWNJ / 软连字符 / LRM / bidi 控制符 / Hangul
    填充符…）都让 body 被判成"纯文本"→ 守卫不执行 → 200 且 `$if` 分支原样泄漏。
    判据改成 `unicodedata.category` 后，这类字符一个都跑不掉。
    """
    from app.routers.mock import render_body_with_fallback
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    raw = ch + '{"a": ${request.json.n}, "$if": "false", "$then": {"secret": 1}}'
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(raw, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_"), repr(ch)


@pytest.mark.parametrize("ch", _INVISIBLE_CHARS)
def test_detect_mode_sees_through_every_invisible_prefix(ch: str) -> None:
    """`_detect_mode` 也要用同一判据（第 7 轮审计 B5）。

    ⚠️ 它原来用 `lstrip()` —— 不认 BOM/零宽/软连字符，于是带这些前缀的模板被判成
    **text 模式** → `/template/validate` 跳过 `json.loads` + `_walk_validate` →
    **编辑器一条红线都不画**，而引擎按 Content-Type 走的是 JSON 模式。
    """
    from app.routers.template_tools import _detect_mode

    assert _detect_mode(ch + '{"a": 1}', "auto") == "json", repr(ch)
    # 反方向：真正的文本模板仍判 text
    assert _detect_mode(ch + "hello ${x}", "auto") == "text", repr(ch)


def test_invisible_judgement_covers_every_nonprintable_category() -> None:
    """不可见字符的判据必须覆盖**所有**"屏幕上不可见"的 Unicode 类别。

    ⚠️ 2026-10-17 全表扫描（第 7 轮审计的**补集**）：判据只列 Cc/Cf/Zs/Zl/Zp + 几个填充符时，
    **Cn（未分配码位，82 万个）与 Co（私用区，13 万个）** 整类漏网 —— 每一个都能当隐形前缀
    把 `{"a": ${x}, "$if": ...}` 判成"纯文本"，让回退守卫**整条不执行**（200 + `$if` 分支
    原样泄漏）。补上这两类后，全表扫描的结论是：不可打印类别
    `{Cc, Cf, Cs, Co, Cn, Zl, Zp, Zs}` + 组合记号（Mn/Me）+ 四个 Hangul 填充符 = **完整清单**。

    这条守卫按**类别**断言（全表扫描，约 1 秒）：任何"判据漏了一整类"的改动都会红。
    """
    import unicodedata as _ud

    from app.template.engine import _is_invisible

    missing: dict[str, list[str]] = {}
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:          # 代理区：合法字符串里出现不了
            continue
        ch = chr(cp)
        if ch.isprintable() or _is_invisible(ch):
            continue
        missing.setdefault(_ud.category(ch), []).append(f"U+{cp:04X}")
    assert not missing, (
        "这些类别里有「屏幕上不可见、判据却没覆盖」的字符（可当隐形前缀绕过守卫）："
        + "；".join(f"{k}（{len(v)} 个，例 {v[:3]}）" for k, v in missing.items())
    )


@pytest.mark.parametrize("cp", [0x0378, 0x0380, 0xE000, 0xF8FF, 0x10FFFD])
def test_unassigned_and_private_use_prefixes_are_seen_through(cp: int) -> None:
    """未分配码位 / 私用区字符做前缀，同样不能绕过回退守卫（全表扫描查出的两类缺口）。"""
    from app.routers.mock import render_body_with_fallback
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    raw = chr(cp) + '{"a": ${request.json.n}, "$if": "false", "$then": {"secret": 1}}'
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(raw, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_"), f"U+{cp:04X}"


def test_mock_render_goes_through_a_thread() -> None:
    """`mock_entry` 的渲染必须走 `asyncio.to_thread`（别在事件循环里跑 CPU 密集活）。

    ⚠️ 2026-10-17 第 9 轮自查：渲染是**同步 CPU 密集**的，而 `/mock/...` 是**免认证公开**
    端点 —— 直接调用会把整个事件循环占住。实测（58 KB / 3000 个表达式的模板）：

        直接调用：渲染 1730 ms，心跳**只采到 1 次**，最大滞后 **1720 ms**（循环全程被堵）
        线程池：  渲染 1831 ms，心跳采到 70 次，最大滞后 **112 ms**（GIL 决定还剩约 100ms
                  的切片，但秒级阻塞没了）

    时序断言会 flaky，所以这里钉**调用形态**（结构性、确定性）：渲染那行必须是
    `await asyncio.to_thread(...)`。改回直接调用就会红。
    """
    import ast
    import inspect
    import textwrap

    from app.routers import mock as mock_mod

    _assert_render_is_threaded(mock_mod.mock_entry)


def test_preview_render_goes_through_a_thread() -> None:
    """`/template/preview` 的渲染也必须走线程池（同一条理由，只是端点要登录）。

    ⚠️ 预览吃的是**任意用户输入**（编辑器里粘一份大模板），同样会把事件循环占住。
    """
    from app.routers import template_tools

    _assert_render_is_threaded(template_tools.preview)


def _assert_render_is_threaded(fn) -> None:
    """这个 async 端点里的渲染必须包在 `asyncio.to_thread` 里（结构性断言，不 flaky）。"""
    import ast
    import inspect
    import textwrap

    src = inspect.getsource(fn)
    tree = ast.parse(textwrap.dedent(src))
    # 渲染必须经**有界渲染池**（`services.render_pool.run_render`）：它既不在事件循环里
    # 跑 CPU 密集活，又限了并发（GIL 下并行只会让每份更慢、集体撞 5s 墙钟预算）。
    calls = {
        n.func.id for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "run_render" in calls, (
        f"{fn.__name__} 里没有 run_render —— 渲染又回到事件循环里跑 CPU 密集活了"
        "（大模板会把所有用户的请求一起卡住）"
    )
    direct = {
        n.func.id for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    } & {"render_body_with_fallback", "render_json", "render_text"}
    assert not direct, (
        f"{fn.__name__} 直接调了 {sorted(direct)} —— 必须包在 asyncio.to_thread 里"
    )


@pytest.mark.asyncio
async def test_bomb_template_is_killed_end_to_end(session, monkeypatch):
    """端到端：**闸拦不住**的炸弹必须被进程硬界中止，且服务随后仍可用。

    ⚠️ 第 14 轮审计的架构结论：静态判据不可 sound（第 12–14 轮合计 8 条 P0，且
    `"x" * request.json.n` 这类变量参数**关不掉**），唯一能中断 GIL 内 C 调用的是
    kill 一个进程。这条用例走**真实的 mock 端点**（免认证公开）：

    1. 存一份 `request.json.a ** request.json.b`（`_pow_bomb_reason` 对"变量底数 ×
       变量指数"判不出来 → 返回 None）；
    2. 请求它 → 必须在硬超时内返回 500（而不是把整个服务/测试卡死）；
    3. 再请求一个正常模板 → 必须 200（worker 已被重建）。
    """
    import time

    from app.services import render_isolated as ri

    # 只在这条用例里把硬超时压到 1 s：走真实的 kill 路径，又不用等满 10 s。
    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 1.0)

    p = await _seed_project(session, code="bomb")
    api = await _seed_api(session, p, method="POST", path="/bomb")
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_body='{"a": "${request.json.a ** request.json.b}"}',
    ))
    api_ok = await _seed_api(session, p, path="/ok")
    session.add(ApiExample(
        api_id=api_ok.id, is_default=True, response_body='{"a": "${1+1}"}',
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        t0 = time.perf_counter()
        r = await c.post("/mock/bomb/bomb", json={"a": 10**400, "b": 10**6})
        elapsed = time.perf_counter() - t0
        assert r.status_code == 500, r.text
        assert elapsed < 10.0, f"没有被硬超时中止（{elapsed:.1f}s）"
        # worker 已重建 → 正常模板照旧 200
        r2 = await c.get("/mock/bomb/ok")
        assert r2.status_code == 200, r2.text
        assert r2.json() == {"a": 2}


# ---------------------------------------------------------------------------
# 响应头模板的**进程隔离**（2026-10-17 第 15 轮审计）
# ---------------------------------------------------------------------------


async def test_stub_header_values_are_rendered_in_subprocess(session, monkeypatch):
    """响应头模板必须在**子进程**里渲染，不许在进程内调 `render_text`。

    ⚠️ 洞的形态：`${faker.lexify('?'*10000000)}` 实测 6.0 s、`bothify` 6.2 s，
    全程持有 GIL —— 而响应头是在**免认证**的 `/mock/...` 热路径上求值的，
    于是整个事件循环被冻住；兜底还会把异常吞成"用原文"，服务端一条日志都没有。

    守卫方式：把父进程的 `render_text` 换成一调就炸，响应头仍能渲染出来 ⇒ 走的是子进程。
    （spawn 子进程重新 import 模块，不受 monkeypatch 影响；body 渲染本来就在子进程里。）
    """
    from app.routers import mock as mock_router

    def _boom(*a, **k):  # noqa: ANN002, ANN003
        raise AssertionError("响应头在进程内渲染了")

    monkeypatch.setattr(mock_router, "render_text", _boom)

    p = await _seed_project(session, code="hdrsub")
    api = await _seed_api(session, p, path="/h")
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_headers={"X-Dyn": "${faker_en.name()}", "X-Lit": "plain"},
        response_body='{"ok": true}',
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/hdrsub/h")
    assert r.status_code == 200, r.text
    dyn = r.headers.get("x-dyn") or ""
    # 必须是**渲染结果**而不是原文保底：进程内渲染被 monkeypatch 炸掉后，
    # `_render_header_value` 会吞异常并回退原文 —— 只看"非空"会放过这种假绿。
    assert dyn and "${" not in dyn, f"响应头没在子进程里渲染（拿到 {dyn!r}）"
    assert r.headers.get("x-lit") == "plain"


async def test_header_bomb_is_killed_and_does_not_block_event_loop(session, monkeypatch):
    """响应头炸弹：到点 kill 子进程，且**事件循环全程可响应**。

    变异验证：把调用点改回 `_render_header_value`（进程内）→ 这条会红（心跳几乎不跳）。
    超时压到 1s 是为了测试快：bomb 本身要 6s，靠 kill 中止。
    """
    import asyncio
    import time

    from app.services import render_isolated as ri

    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 1.0)

    p = await _seed_project(session, code="hdrbomb")
    api = await _seed_api(session, p, path="/h")
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_headers={"X-Bomb": "${faker.lexify('?'*10000000)}"},
        response_body='{"ok": true}',
    ))
    await session.commit()

    ticks = 0

    async def _heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        hb = asyncio.create_task(_heartbeat())
        try:
            t0 = time.perf_counter()
            r = await c.get("/mock/hdrbomb/h")
            elapsed = time.perf_counter() - t0
        finally:
            hb.cancel()
    assert r.status_code == 200, r.text
    assert elapsed < 5.0, f"没有被硬超时中止（{elapsed:.1f}s）"
    # 1s 的渲染窗口里事件循环仍在转（进程内渲染时这里接近 0）
    assert ticks >= 5, f"事件循环被占住了（1s 内只跳了 {ticks} 次）"
    # 失败那条按手册 §6.2 用**原文保底**（不是丢弃、不是 500）
    assert r.headers.get("x-bomb") == "${faker.lexify('?'*10000000)}"


async def test_header_batch_isolates_per_item_failures():
    """批量渲染里一条失败不影响其它条（语义与逐条渲染一致）。"""
    from app.routers.mock import _render_header_values_isolated

    out = await _render_header_values_isolated(
        ["plain-${request.query.q}", "${nope.x}"],
        {"method": "GET", "query": {"q": "v"}},
        1,
    )
    assert out[0] == "plain-v"
    assert out[1] is None      # 失败 → 调用方按原文保底


async def test_oversized_header_value_is_dropped(session):
    """超过 64KB 的响应头 value 直接丢弃（第 17 轮审计 P2-5）。

    `response_headers` 没有长度校验，项目成员可以存 4MB 的头值；此后每个**免认证**
    `/mock` 请求都要在事件循环里扫它（线性化后 4MB 仍要 ~1.6s）。
    """
    p = await _seed_project(session, code="hdrbig")
    api = await _seed_api(session, p, path="/h")
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_headers={
            "X-Big": "x" * (64 * 1024 + 1),
            "X-Ok": "y" * 1024,
        },
        response_body='{"ok": true}',
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/hdrbig/h")
    assert r.status_code == 200, r.text
    assert "x-big" not in r.headers, "超长头值应被丢弃"
    assert r.headers.get("x-ok") == "y" * 1024


async def test_oversized_header_name_is_dropped(session):
    """超长响应头**名字**也丢弃（第 18 轮审计 P2-2：原来只给 Stub 的 value 加了闸）。"""
    p = await _seed_project(session, code="hdrname")
    api = await _seed_api(session, p, path="/h")
    long_name = "X-" + "a" * 300
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_headers={long_name: "v", "X-Ok": "v"},
        response_body='{"ok": true}',
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/hdrname/h")
    assert r.status_code == 200, r.text
    assert long_name.lower() not in r.headers
    assert r.headers.get("x-ok") == "v"


async def test_too_many_response_headers_are_capped(session):
    """响应头条数上限 64（第 19 轮审计 P2-2）：扫描在父进程事件循环里跑。"""
    p = await _seed_project(session, code="hdrcap")
    api = await _seed_api(session, p, path="/h")
    headers = {f"X-H{i}": f"v{i}" for i in range(70)}
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_headers=headers, response_body='{"ok": true}',
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/hdrcap/h")
    assert r.status_code == 200, r.text
    emitted = [k for k in r.headers if k.startswith("x-h")]
    assert len(emitted) == 64, len(emitted)


async def test_plain_large_headers_are_all_kept(session):
    """总预算是按**工作量**算的：5 条 60KB 纯文本头成本很小，必须全部保留。

    （第 21 轮审计 P1：按字符数计预算会让正常大头被误丢。）
    """
    p = await _seed_project(session, code="hdrbud2")
    api = await _seed_api(session, p, path="/h")
    big = "y" * 60_000
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_headers={f"X-B{i}": big for i in range(5)},
        response_body='{"ok": true}',
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/hdrbud2/h")
    assert r.status_code == 200, r.text
    emitted = [k for k in r.headers if k.startswith("x-b")]
    assert len(emitted) == 5, len(emitted)


async def test_pathological_headers_cannot_burn_unbounded_scan_work(session):
    """64 条 4KB 的 `"${"` 病态头：总工作量预算 4M 会截断，不能烧 4.3s。

    第 21 轮审计 P1：只按字符数计预算时，64×4KB（才 256KB）能烧 64M 次比较 ≈ 4.3s；
    现在按**实际扫描工作量**扣，单条上限 64n（4KB→256K），总预算 4M。
    """
    import time

    p = await _seed_project(session, code="hdrwork")
    api = await _seed_api(session, p, path="/h")
    headers = {f"X-P{i}": "${" * 2048 for i in range(64)}      # 每条 4096 字符
    session.add(ApiExample(
        api_id=api.id, is_default=True,
        response_headers=headers, response_body='{"ok": true}',
    ))
    await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        t0 = time.perf_counter()
        r = await c.get("/mock/hdrwork/h")
        elapsed = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    assert elapsed < 2.0, f"病态头扫描没有被预算截断（{elapsed:.2f}s）"
    emitted = [k for k in r.headers if k.startswith("x-p")]
    assert len(emitted) < 64, len(emitted)
