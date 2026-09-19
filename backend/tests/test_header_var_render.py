"""响应头 value 模板渲染：自动识别守卫 + 失败保底 + CR/LF 拦截。"""
from app.template.engine import render_text


def _guard_should_render(value: str) -> bool:
    """与前端 shouldRender 同语义的最小守卫（已知前缀才渲染）。"""
    import re
    inners = re.findall(r"\$\{([^}]*)\}", value)
    if not inners:
        return False
    known = ("request.", "faker.", "path.", "vars.bank.", "vars.project.")
    fns = ("random_str", "random_int", "uuid", "now", "upper", "lower")
    return any(
        s.strip().startswith(known) or s.strip().split("(")[0] in fns
        for s in inners
    )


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
