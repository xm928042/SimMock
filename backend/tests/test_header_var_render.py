"""响应头 value 模板渲染：自动识别守卫 + 失败保底 + CR/LF 拦截。"""
import re

from app.routers.mock import _render_header_value
from app.template.context import build_default_context
from app.template.engine import render_text


def _guard_should_render(value: str) -> bool:
    """与前端 shouldRender 同语义的最小守卫（已知前缀才渲染）。"""
    inners = re.findall(r"\$\{([^}]*)\}", value)
    if not inners:
        return False
    known = ("request.", "faker.", "path.", "vars.bank.", "vars.project.")
    # 注册表实证（backend/app/template/functions/*/export + manual.py）：
    # 有 random_str/random_int/uuid_v4/uuid_short/now，无 upper/lower/裸 uuid
    fns = ("random_str", "random_int", "uuid_v4", "uuid_short", "now")
    return any(
        s.strip().startswith(known) or s.strip().split("(")[0] in fns
        for s in inners
    )


def _ctx(**kw):
    return build_default_context(method="GET", path="/x", **kw)


def test_plain_passthrough():
    assert _guard_should_render("^\\d+$") is False
    assert _guard_should_render("application/json") is False


def test_request_var_renders():
    assert _guard_should_render("Bearer ${request.method}") is True
    assert render_text("Bearer ${request.method}", {"request": {"method": "GET"}}) == "Bearer GET"


def test_unknown_fn_literal():
    assert _guard_should_render("${no_such_fn()}") is False


def test_unclosed_literal():
    assert _guard_should_render("abc ${oops") is False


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
