"""响应头 value 模板渲染：自动识别守卫 + 失败保底 + CR/LF 拦截。

契约（与前端 varTokens.shouldRender / 手册 §6.2 三方对账，R2 契约审计）：
仅“已知”（函数库函数名 / request. / faker. / path. / vars.interface. / vars.global.）
才求值，其余一律按字面量透出——未知表达式永不求值（防存量字面误伤）。
"""
import json

from app.routers.mock import _header_expr_known, _render_header_value
from app.template.context import build_default_context
from app.template.engine import render_text


def _ctx(**kw):
    return build_default_context(method="GET", path="/x", **kw)


def test_plain_passthrough():
    assert _header_expr_known("^\\d+$") is False
    assert _header_expr_known("application/json") is False


def test_request_var_renders():
    assert _header_expr_known("request.method") is True
    assert render_text("Bearer ${request.method}", {"request": {"method": "GET"}}) == "Bearer GET"


def test_unknown_fn_literal():
    assert _header_expr_known("no_such_fn()") is False


def test_unclosed_literal():
    assert _header_expr_known("abc ${oops") is False


def test_bare_fn_name_not_rendered():
    # R2-D1（手册审计）：裸函数名无括号调用，后端判未知→字面透出（与前端同口径）
    assert _header_expr_known("random_int") is False
    assert _render_header_value("${random_int}", _ctx(), 1, "X-R") == "${random_int}"


def test_bare_expression_never_evaluated():    # R2-D1：裸表达式前端判 unknown，后端此前实际求值（n=2）——必须按字面透出
    assert _header_expr_known("1+1") is False
    assert _header_expr_known("'hi'") is False
    assert _header_expr_known("{'a': 1}") is False
    assert _render_header_value("n=${1+1}", _ctx(), 1, "X-N") == "n=${1+1}"
    assert _render_header_value("${'hi'}", _ctx(), 1, "X-H") == "${'hi'}"


def test_global_var_renders():
    # R2-D2/D6：vars.global.* 可渲染（手册明示，后端须求值）
    assert _header_expr_known("vars.global.token") is True
    ctx = _ctx(vars={"global": {"token": "p123"}})
    assert _render_header_value("T-${vars.global.token}", ctx, 1, "X-T") == "T-p123"


def test_interface_var_renders():
    # 2026-10-14：接口级命名空间 bank→interface，白名单同步改名
    assert _header_expr_known("vars.interface.token") is True
    ctx = _ctx(vars={"interface": {"tok": "i123"}})
    assert _render_header_value("T-${vars.interface.tok}", ctx, 1, "X-T") == "T-i123"


def test_legacy_bank_namespace_not_known():
    # 硬切、不留别名：${vars.bank.x} 已被删除，响应头按字面量透出、永不求值
    # （若哪天又能渲染，说明 bank 被悄悄加回来当别名了）
    assert _header_expr_known("vars.bank.token") is False
    assert _render_header_value("T-${vars.bank.tok}", _ctx(), 1, "X-T") == "T-${vars.bank.tok}"


def test_dict_braces_expression_renders():
    # R2-D3 后端侧：花括号嵌套表达式以后端扫描为准，正确求值（前端 pill 对齐另测）
    assert _header_expr_known("json_parse('{\"a\": 1}')") is True
    assert _render_header_value(
        "${json_parse('{\"a\": 1}')}", _ctx(), 1, "X-J"
    ) == json.dumps({"a": 1}, ensure_ascii=False)


def test_escape_stays_literal():
    # R2-D4：$${ 转义后端输出字面 ${，不求值
    assert _render_header_value("$${foo}", _ctx(), 1, "X-E") == "${foo}"


# ---- 生产 helper 直接断言 ----


def test_helper_plain_passthrough():
    assert _render_header_value("application/json", _ctx(), 1, "Content-Type") == "application/json"


def test_helper_request_var_renders():
    assert _render_header_value("Bearer ${request.method}", _ctx(), 1, "X-Auth") == "Bearer GET"


def test_helper_unknown_fn_falls_back_to_raw():
    raw = "${no_such_fn()}"
    assert _render_header_value(raw, _ctx(), 1, "X-Foo") == raw


def test_helper_unclosed_literal():
    raw = "abc ${oops"
    assert _render_header_value(raw, _ctx(), 1, "X-Foo") == raw


def test_helper_value_with_newline_skipped():
    assert _render_header_value("a\nb", _ctx(), 1, "X-Evil") is None
    assert _render_header_value("a\rb", _ctx(), 1, "X-Evil") is None


def test_helper_key_with_newline_skipped():
    assert _render_header_value("ok", _ctx(), 1, "X-Evil\nInjected: 1") is None
    assert _render_header_value("ok", _ctx(), 1, "X-Evil\rInjected: 1") is None


def test_helper_render_error_falls_back_to_raw():
    # 循环引用：_to_string → json.dumps 抛原生 ValueError（非 TemplateRenderError，
    # 引擎真实可触发；旧 except TemplateRenderError 会漏捕直达 500）
    evil: list = []
    evil.append(evil)
    ctx = _ctx()
    ctx["evil"] = evil
    assert _render_header_value("${evil}", ctx, 1, "X-Foo") == "${evil}"
