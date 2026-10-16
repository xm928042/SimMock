import pytest



# ---------------------------------------------------------------------------
# 三条调用链必须给出**同一个答案**（"预览通过但真跑不同"是最坏的一类不一致）
# ---------------------------------------------------------------------------


def test_normalize_http_params_semantics():
    """`query` / `path_params` 的归一化语义 = 真实 HTTP 的语义。

    真跑那一侧的值来自真实 HTTP：查询串（`?k=a&k=b` 同名取**最后一个**）与 URL 匹配，
    都是字符串。预览那一侧是前端 JSON，值可以是 bool / int / list ——
    归一化就是把后者拉齐到前者。
    """
    from app.template.context import normalize_http_params

    assert normalize_http_params({"flag": True}) == {"flag": "true"}
    assert normalize_http_params({"flag": False}) == {"flag": "false"}
    assert normalize_http_params({"n": 1}) == {"n": "1"}
    assert normalize_http_params({"k": ["a", "b"]}) == {"k": "b"}   # 同名取最后一个
    assert normalize_http_params({"k": []}) == {"k": ""}
    assert normalize_http_params({"k": None}) == {"k": ""}
    assert normalize_http_params(None) == {}


def test_normalize_http_params_is_identity_on_real_http_values():
    """归一化对**真实 HTTP 的值**必须恒等 —— 它只能把预览拉齐，不能改坏真跑。

    真跑的值来自 `routers/mock.py::_query_dict`（`{k: v for k, v in
    request.query_params.items()}`，恒 str）与 URL 匹配（恒 str）。
    这条是反方向守卫：万一有人把归一化写成"把所有值转成 int"之类，真跑会被改坏。
    """
    from app.template.context import normalize_http_params

    real = {"n": "1", "flag": "true", "q": "", "x": "a b", "zero": "0"}
    assert normalize_http_params(real) == real


def test_preview_and_real_run_render_identically_for_http_params():
    """同一个模板在"预览的输入"与"真跑的输入"下必须渲染出同一个值。

    ⚠️ 为什么在 `build_default_context` 这一层守：三条链（真跑
    `routers/mock.py`、实时预览 `routers/template_tools.py::_build_ctx`、
    AI 校验 `services/ai_assist.py::_build_validation_context`）**都走它**，
    所以"单一入口归一化"就是三条链一致的全部理由。哪天有人绕过它自己拼 ctx，
    这条守卫不会红 —— 但那时三链一致性就已经被破坏了，属于结构变更，得重新审。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text

    # 真跑：值来自真实 HTTP（恒 str）
    real = dict(path_params={"id": "42", "flag": "true"}, query={"n": "1", "flag": "true"})
    # 预览：值来自前端 JSON（原生类型）
    preview = dict(path_params={"id": 42, "flag": True}, query={"n": 1, "flag": True})

    for tpl in ("${path.id == '42'}", "${request.query.n == '1'}",
                "${request.query.flag == 'true'}", "${path.id + 'x'}"):
        a = render_text(tpl, build_default_context(**real))
        b = render_text(tpl, build_default_context(**preview))
        assert a == b, f"{tpl}: 真跑 {a!r} vs 预览 {b!r}"


def test_headers_values_are_normalized_too():
    """`headers` 的值也必须归一化 —— 三个 HTTP 面一个都不能漏。

    ⚠️ 第 9 轮只归一化了 `query` / `path_params`，**漏了 headers**：实测
    `${request.headers['X-Flag'] == 'true'}` 真跑 'true'、预览 'false'，
    与那两个是同一个缺陷。HTTP 头值**恒为字符串**，没有例外。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text

    real = dict(headers={"X-N": "1", "X-Flag": "true"})
    preview = dict(headers={"X-N": 1, "X-Flag": True})
    for tpl in ("${request.headers['X-N'] == '1'}",
                "${request.headers['X-Flag'] == 'true'}",
                "${request.headers['X-N'] + 'x'}"):
        a = render_text(tpl, build_default_context(**real))
        b = render_text(tpl, build_default_context(**preview))
        assert a == b, f"{tpl}: 真跑 {a!r} vs 预览 {b!r}"
    # 大小写不敏感仍然成立（归一化不能把它弄坏）
    assert render_text("${request.headers['x-flag']}",
                       build_default_context(headers={"X-Flag": True})) == "true"


def test_path_params_preserves_none_from_non_participating_regex_groups():
    """`path_params` 的 `None` 必须**原样保留** —— 它表示"这个正则组没参与匹配"。

    ⚠️ `mock_router._match_regex` 用 `m.groupdict()`，可选组不参与匹配时就是 `None`，
    所以 `path_params` 的取值域是 `str | None`（**不是**恒 str）。
    把 None 归一化成空串，会把真跑的输出从 `null` 改成 `''`（`|length` 从报错变成 0）——
    用"统一类型"改坏了事实（2026-10-16 对抗验证实测 R4）。

    对照：`query` / `headers` 里没有"值为 None"这种形态（HTTP 里恒为字符串），
    它们把 None 归成空串是安全的。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    ctx = build_default_context(path_params={"id": None})
    assert render_text("${path.id}", ctx) == "null"
    with pytest.raises(TemplateRenderError):
        render_text("${path.id|length}", ctx)
    # 正常值不受影响
    assert render_text("${path.id}", build_default_context(path_params={"id": "42"})) == "42"
    # query 的 None 仍归空串（HTTP 语义）
    assert render_text("${request.query.k}", build_default_context(query={"k": None})) == ""


def test_repeated_params_take_the_last_value_in_all_three_places():
    """同名重复参数在**三处**都必须取最后一个：`request.query` / `request.form` / 路由匹配。

    ⚠️ 2026-10-16 全局审计：`request.form` 原来取**第一个**（`parse_qs` 后取 `v[0]`），
    而**三处**都声称"取最后一个" —— 手册 §7.4（"重复 key 取最后一个"）、
    `mock_router._parse_body`（`parse_qsl` 循环赋值）、`_query_dict` 的 docstring
    （"与表单 body 解析、match_query 保持一致"）。三处声称一致、实际只有它不一致。
    """
    from starlette.requests import Request

    from app.routers.mock import _query_dict
    from app.services.mock_router import _parse_body
    from app.template.context import build_default_context
    from app.template.engine import render_text

    raw = "a=1&a=2&a=3"
    # ⚠️ `request.query` 那一侧必须用**真实生产者** `_query_dict` 喂，
    # 不能自己写 `query={"a": "3"}` —— 那样验的是"我假设生产者会给什么"，
    # 把 `_query_dict` 改成取第一个这条守卫照样绿（2026-10-17 守卫质量审计实测）。
    scope = {
        "type": "http", "method": "GET", "path": "/x",
        "query_string": raw.encode(), "headers": [],
    }
    produced = _query_dict(Request(scope))
    assert produced.get("a") == "3", f"生产者 `_query_dict` 取到的是 {produced.get('a')!r}"
    ctx = build_default_context(method="POST", path="/x", query=produced, body=raw)
    assert render_text("${request.query.a}", ctx) == "3"
    assert render_text("${request.form.a}", ctx) == "3"
    parsed, kind = _parse_body(raw)
    assert kind == "form"
    assert parsed["a"] == "3", f"路由匹配那条取到的是 {parsed['a']!r}，应为最后一个"
    # 单值与空值不受影响
    ctx2 = build_default_context(method="POST", path="/x", body="a=1&b=&c=3")
    assert render_text("${request.form.a}", ctx2) == "1"
    assert render_text("${request.form.b}", ctx2) == ""
    assert render_text("${request.form.c}", ctx2) == "3"


def test_denied_header_names_are_not_evaluated():
    """被平台拒掉的响应头名必须**渲染前早退** —— 不许白跑一遍副作用。

    ⚠️ 2026-10-17 审计 F-5：把 deny 检查从"渲染前"挪到渲染后（统一进 `_header_ok`）之后，
    本该被丢弃的头**先真的求值了一遍**：Stub 写
    `Content-Length: ${vars.global.probe.touch()}` 或 `${http_request(...)}` 时，
    副作用在免认证热路径上白跑（实测执行 1 次 vs 父提交 0 次）。这与该函数自己写的
    "宁可丢这个头，也不能 500"原则相悖。
    """
    from app.routers.mock import _render_header_value
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.functions.id_fns import _reset_counters

    ctx = build_default_context()
    # ⚠️ 观测点必须用**已知的**库函数：`incr` 每次调用推进一个内部计数器，
    # 所以"被拒的头有没有被求值"可以直接读出来。
    # 第一版守卫用 `${probe.touch()}` —— 而 `probe` 不是已知命名空间，那个值走的是
    # **字面量透出**分支、根本不会被求值，于是 `calls == 0` **恒成立**（守卫空转，
    # 2026-10-17 我自己的变异验证当场抓到）。
    for key in ("Content-Length", "Connection", "Content-Encoding"):
        _reset_counters()
        assert _render_header_value("${incr('probe')}", ctx, 1, key) is None
        assert render_text("${incr('probe')}", ctx) == "1", (
            f"{key} 被拒却仍然求值了（计数器被推进）"
        )
    # 对照：正常的头名会真的求值
    _reset_counters()
    assert _render_header_value("${incr('probe')}", ctx, 1, "X-Ok") == "1"
    assert render_text("${incr('probe')}", ctx) == "2"


@pytest.mark.parametrize("value", ["vt\x0bhere", "a\x00b", "a\x7fb", "ff\x0c", "cr\rlf\n"])
def test_header_values_with_control_chars_are_rejected(value: str) -> None:
    """响应头值里的**控制字符**必须被拒 —— h11 会因此**掐断连接**（比 500 更糟）。

    ⚠️ 2026-10-17 审计：`_header_ok` 原来只挡 CR/LF + latin-1，而 h11 的头部值判据是
    `[^\\x00\\s]+(?:[ \\t]+[^\\x00\\s]+)*` —— `\\x0b` / `\\x0c` / `\\x00` 会被它判非法，
    于是 uvicorn 直接 `RemoteDisconnected`，**一个字节都没回**，客户端拿不到任何解释。
    可达路径：数据银行从外部接口/SQL 捕获的值带控制字符 → 写进响应头。
    """
    from app.routers.mock import _header_ok

    assert not _header_ok("X-T", value, 1), repr(value)


def test_header_values_with_tab_are_still_allowed() -> None:
    """反方向：**制表符**是 h11 明确允许的（`[ \\t]+`），不许误伤。"""
    from app.routers.mock import _header_ok

    assert _header_ok("X-T", "ok\ttab", 1)
    assert _header_ok("X-T", "plain", 1)
