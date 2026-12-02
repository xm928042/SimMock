import pytest

from app.errors import AppError, ErrorCode


def test_apperror_carries_code_and_message():
    e = AppError(ErrorCode.NOT_FOUND, "missing")
    assert e.code == "not_found"
    assert e.status == 404
    assert e.message == "missing"


def test_known_codes_have_distinct_status():
    assert AppError(ErrorCode.UNAUTHORIZED, "x").status == 401
    assert AppError(ErrorCode.FORBIDDEN, "x").status == 403
    assert AppError(ErrorCode.BAD_REQUEST, "x").status == 400
    assert AppError(ErrorCode.CONFLICT, "x").status == 409


# ---------------------------------------------------------------------------
# 文案不许**说谎**：指错方向比不报错更费时间
# ---------------------------------------------------------------------------


def _msg(tpl: str, **kw) -> str:
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    base = dict(method="POST", path="/x", headers={}, query={}, body='{"a":1}',
                path_params={}, vars={"interface": {"items": {"a": 1}},
                                      "global": {"items": {"a": 1}}})
    base.update(kw)
    try:
        render_text(tpl, build_default_context(**base))
    except TemplateRenderError as e:
        return str(e)
    raise AssertionError(f"{tpl} 竟然没报错")


def test_subscript_chain_does_not_invent_a_namespace_name():
    """`${vars.global['items'].missing}` 不许报出一个**不存在**的命名空间名。

    ⚠️ `_split_chain` 曾按 `.` 裸切，把 `vars.global['items']` 当成一段 →
    文案里凭空出现命名空间「vars.global['items']」，用户被告知去改一个
    根本不存在的写法（`_CHAIN_RE` 本身是能正确处理方括号的，只有这一处漏了）。
    """
    m = _msg("${vars.global['items'].missing}")
    assert "命名空间不存在" not in m, m
    assert "missing" in m, m
    assert "vars.global" in m, m


def test_null_request_json_says_so_instead_of_blaming_the_field_name():
    """`request.json` 是 null 时，别让用户去改字段名。

    真实原因是请求体没解析成对象（空串 / 非 JSON / 表单体），字段名再对也取不到。
    实测（2026-10-16）：body 为空时 `${request.json.items}` 与 `${request.json.user.id}`
    给出的是**同一句**"请确认变量名拼写正确"——把人指向错误的方向。
    """
    for tpl in ("${request.json.items}", "${request.json.user.id}"):
        m = _msg(tpl, body="")
        assert "null" in m, m
        assert "request.form" in m, m          # 给出真正该用的写法
        assert "拼写正确" not in m, m
    # 用户写 body_json 时，文案要说 body_json（而不是一律说 request.json）
    m = _msg("${request.body_json.x}", body="")
    assert "request.body_json 是 **null**" in m, m


def test_normal_missing_field_message_is_unchanged():
    """body 正常但字段缺失时，仍是原来那句"拼写/存在性"提示（别把正常场景改坏）。"""
    m = _msg("${request.json.nope}")
    assert "拼写正确" in m and "null" not in m, m


def test_blocked_faker_member_says_blocked_not_a_typo():
    """`faker.<被禁成员>` 的文案必须说"被禁"，不能说"拼写错"。

    说"请确认变量名拼写正确"会把模型引向**反复换名字**，而正确动作是**换写法** ——
    白烧重试。`faker_fns.BLOCKED` 里每个名字都受影响（实测 25 个）。
    """
    # ⚠️ 用**硬编码**的钉子（`tests/test_faker_backdoor_pinned.py` 那份），
    # 不迭代 `faker_fns.BLOCKED` —— 后者会跟着实现缩小：从 BLOCKED 摘掉一个名字，
    # 这条测试的循环跟着变短 → 全绿，而那条文案缺陷对那个名字重新出现
    # （2026-10-16 守卫质量审计实测）。
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    from test_faker_backdoor_pinned import MUST_BE_UNREACHABLE

    for name in sorted(MUST_BE_UNREACHABLE):
        m = _msg("${faker.%s}" % name)
        assert "不能用于模板" in m, f"{name}: {m}"
        assert "拼写正确" not in m, f"{name}: {m}"
        assert f"faker.{name}" in m, f"{name}: {m}"


def test_unknown_faker_name_is_still_a_normal_undefined():
    """反方向：**没被禁**的未知名字仍走通用提示（别把所有 faker 名字都说成"被禁"）。

    ⚠️ `${faker.nope}` 本身**不报错**（`_BoundMethod` 会渲染成一个 repr），
    所以这里用链上更深处取不到的名字来验。
    """
    m = _msg("${faker.locale.nope}")
    assert "不能用于模板" not in m, m


@pytest.mark.parametrize("tpl", [
    "${[nope_var]|string}",
    "${[nope_var]|list|string}",
    "${[request.json.nope]|string}",
    "${[request.json.nope]|list|string}",
])
def test_undefined_inside_container_is_loud_through_string_filter(tpl: str) -> None:
    """`|string` 作用于**含未定义值的容器**时也必须大声。

    ⚠️ Jinja 的 `StrictUndefined` 刻意让 `__repr__` 不抛（为了调试可读性），
    而 `str(容器)` 用的是元素的 `repr` —— 于是 `${[nope_var]|string}` 静默渲染成
    `[Undefined]`（**会进响应体**），而且**同时绕过**两道防线：
    `eval_expression` 顶层的 `isinstance(result, Undefined)` 检查（结果已是 str）、
    以及 `dumps_safe` 的序列化兜底。

    修法：环境用 `_LoudUndefined`（取值 / 判真 / 比较 / **repr** 一律抛）。

    ⚠️ `_msg()` 是**捕获并返回**文案的辅助函数，它自己会断言"必须报错" ——
    所以这里不能用 `pytest.raises`（永远不触发，测试恒红），直接取它的返回值即可：
    真静默渲染成 `[Undefined]` 的话 `_msg` 会当场断言失败。
    """
    m = _msg(tpl)
    assert "[Undefined]" not in m, m


def test_string_filter_still_works_on_normal_containers() -> None:
    """反方向：正常容器不许被 `_LoudUndefined` 误伤。"""
    from app.template.context import build_default_context
    from app.template.engine import render_text

    ctx = build_default_context(method="POST", path="/x", headers={}, query={}, body='{"a":1}')
    assert render_text("${[request.json.a, 2]|string}", ctx) == "[1, 2]"
    assert render_text("${[1, 2]|string}", ctx) == "[1, 2]"


def test_subscript_key_keeps_brackets_in_the_message():
    """文案里含 `-` 的键必须**保留方括号** —— 否则用户照抄会拿到另一个错。

    ⚠️ `_split_chain` 改成按段切之后，`request.headers['X-Missing']` 会切成
    `['request','headers','X-Missing']`；直接 `".".join(chain)` 得到
    `request.headers.X-Missing` —— 而点号写法对含 `-` 的键**根本不能用**
    （请求头名字几乎都含 `-`）。2026-10-16 对抗验证实测 R3。
    """
    m = _msg("${request.headers['X-Missing']}")
    assert "request.headers['X-Missing']" in m, m
    assert "headers.X-Missing" not in m, m
    # 合法标识符仍用点号（别把所有段都加方括号）
    m2 = _msg("${request.json.nope}")
    assert "request.json.nope" in m2, m2


def test_json_literal_null_body_gets_its_own_message():
    """请求体**就是合法的 JSON `null`** 时，不许说"请确认请求体形态"。

    ⚠️ `json` 为 None 有三种原因：body 空串 / body 非法 JSON / body 就是 `null` 字面量。
    第三种下请求体完全合法，说"请确认请求体形态"是在说谎（2026-10-16 对抗验证实测 R6）。
    """
    m_null = _msg("${request.json.nope}", body="null")
    assert "字面量 `null`" in m_null, m_null
    assert "不是合法 JSON" not in m_null, m_null
    # 另两种原因仍走原文案
    m_empty = _msg("${request.json.nope}", body="")
    assert "不是合法 JSON" in m_empty, m_empty
    m_bad = _msg("${request.json.nope}", body="{a:")
    assert "不是合法 JSON" in m_bad, m_bad


@pytest.mark.parametrize("tpl", ["${request.json.zzz.jinja_foo}",
                                 "${request.json.zzz.jinja_pass_arg}"])
def test_missing_key_jinja_prefixed_names_are_loud(tpl: str) -> None:
    """缺键代理上 `jinja_*` 名字必须**大声**，不能静默 `null`。

    ⚠️ 为了让 Jinja 的 `_PassArg.from_obj`（`hasattr(obj, "jinja_pass_arg")`）探测正常，
    `_MissingKey.__getattr__` 曾对 `jinja_*` 前缀**返回 None** —— 但那条路**模板可达**：
    `${request.json.zzz.jinja_foo}` 渲染成 `'null'`，还能写进真实 HTTP 响应头且不记 warning
    （2026-10-16 对抗验证实测 R2）。改成抛 `AttributeError`：探测照常返回 False，
    模板侧则回退到 `obj[...]` → 抛 `UndefinedError` → 大声。
    """
    m = _msg(tpl)
    assert "变量未定义" in m, m


def test_dict_method_call_path_still_works_after_the_jinja_prefix_fix():
    """反方向：改 `jinja_*` 的处理**不能**把"调用真方法"这条路弄坏。

    手册 §7.2 教的 `default(vars.my_ns, {}).get('k', 'N/A')` 依赖它 ——
    它每次调用都会经过 `_PassArg.from_obj` 的探测。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text

    ctx = build_default_context(body='{"a": 1}')
    assert render_text("${default(vars.my_ns, {}).get('k', 'N/A')}", ctx) == "N/A"
    assert render_text("${request.json.get('a')}", ctx) == "1"



@pytest.mark.asyncio
async def test_unhandled_exception_middleware_asgi_paths():
    """纯 ASGI UnhandledExceptionMiddleware：500 兜底、非 HTTP 放行、已发响应头后直接重抛。"""
    import json
    from app.errors import UnhandledExceptionMiddleware

    async def _recv():
        return {"type": "http.request", "body": b"", "more_body": False}

    # 1. 未发响应头前抛异常 -> 500 JSON + errors.internal.unexpected
    sent_err: list[dict] = []

    async def _collect_send(m):
        sent_err.append(m)

    async def _noop_send(m):
        return None

    async def boom_app(scope, receive, send):
        raise RuntimeError("boom")

    mw_err = UnhandledExceptionMiddleware(boom_app)
    await mw_err({"type": "http", "method": "GET", "path": "/x"}, _recv, _collect_send)
    assert sent_err[0]["status"] == 500
    body = json.loads(sent_err[1]["body"].decode("utf-8"))
    assert body["message_key"] == "errors.internal.unexpected"

    # 2. 非 HTTP scope 直接透传
    ws_called = []

    async def ws_app(scope, receive, send):
        ws_called.append(scope["type"])

    mw_ws = UnhandledExceptionMiddleware(ws_app)
    await mw_ws({"type": "websocket", "path": "/ws"}, _recv, _noop_send)
    assert ws_called == ["websocket"]

    # 3. http.response.start 已发后再异常 -> 直接重抛，不写畸形二次 start 帧
    async def after_start_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("mid-stream boom")

    mw_after = UnhandledExceptionMiddleware(after_start_app)
    with pytest.raises(RuntimeError, match="mid-stream boom"):
        await mw_after({"type": "http", "method": "GET", "path": "/s"}, _recv, _noop_send)
