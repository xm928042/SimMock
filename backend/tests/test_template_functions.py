"""内置函数库测试 - 走 render_text 全链路。"""

from __future__ import annotations

import json
import re

import pytest

from app.template import render_text
from app.template.context import build_default_context
from app.template.functions import build_function_namespace
from app.template.functions.id_fns import _reset_counters


@pytest.fixture(autouse=True)
def _clean_incr_counter():
    _reset_counters()
    yield
    _reset_counters()


def _ctx(**kwargs):
    return build_default_context(**kwargs)


def test_random_int_in_range():
    for _ in range(20):
        v = int(render_text("${random_int(1, 5)}", _ctx()))
        assert 1 <= v <= 5


def test_random_choice():
    v = render_text("${random_choice(['a','b','c'])}", _ctx())
    assert v in {"a", "b", "c"}


def test_random_str_length():
    v = render_text("${random_str(10)}", _ctx())
    assert len(v) == 10


def test_uuid_short_length_and_format():
    v = render_text("${uuid_short()}", _ctx())
    assert re.fullmatch(r"[0-9a-f]{8}", v)


def test_uuid_v4_standard_format():
    # 修复 manual 元数据(uuid_v4) 与注册名(旧为 uuid) 不一致：
    # 函数库面板点 uuid_v4 试运行必须能真正调用到该函数。
    v = render_text("${uuid_v4()}", _ctx())
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
        v,
    )


def test_incr_grows():
    a = int(render_text("${incr('k')}", _ctx()))
    b = int(render_text("${incr('k')}", _ctx()))
    assert b == a + 1
    # 不同 key 互不影响
    c = int(render_text("${incr('other')}", _ctx()))
    assert c == 1


def test_snowflake_strictly_increasing():
    a = int(render_text("${snowflake()}", _ctx()))
    b = int(render_text("${snowflake()}", _ctx()))
    assert b > a


def test_md5_value():
    out = render_text("${md5('abc')}", _ctx())
    assert out == "900150983cd24fb0d6963f7d28e17f72"


def test_base64_roundtrip():
    enc = render_text("${base64_encode('hello')}", _ctx())
    assert enc == "aGVsbG8="
    dec = render_text("${base64_decode('aGVsbG8=')}", _ctx())
    assert dec == "hello"


def test_url_encode():
    out = render_text("${url_encode('a b/c')}", _ctx())
    assert out == "a%20b%2Fc"


def test_jwt_roundtrip():
    enc = render_text(
        "${jwt_encode({'uid': 1}, 'secret')}", _ctx()
    )
    # 解码并验证 payload
    payload = json.loads(
        render_text(
            f"${{json_dumps(jwt_decode('{enc}', 'secret'))}}", _ctx()
        )
    )
    assert payload["uid"] == 1


def test_date_format_from_iso():
    out = render_text(
        "${date_format('2026-06-23T10:30:00+00:00', '%Y-%m-%d')}", _ctx()
    )
    assert out == "2026-06-23"


def test_date_add():
    out = render_text(
        "${date_format(date_add('2026-06-23T00:00:00+00:00', days=2), '%Y-%m-%d')}",
        _ctx(),
    )
    assert out == "2026-06-25"


def test_now_ms_is_number():
    out = render_text("${now_ms()}", _ctx())
    assert out.isdigit()


def test_json_dumps_parse():
    out = render_text("${json_dumps({'a': 1})}", _ctx())
    assert json.loads(out) == {"a": 1}


def test_default_fallback():
    assert render_text("${default(None, 'fb')}", _ctx()) == "fb"
    assert render_text("${default('', 'fb')}", _ctx()) == "fb"
    assert render_text("${default('hi', 'fb')}", _ctx()) == "hi"


def test_len_and_range_and_sum():
    assert render_text("${len([1,2,3])}", _ctx()) == "3"
    # range 在模板里返回列表
    assert render_text("${range(3)}", _ctx()) == "[0, 1, 2]"
    assert render_text("${sum([1,2,3,4])}", _ctx()) == "10"


def test_faker_name_returns_string():
    out = render_text("${faker.name()}", _ctx())
    assert isinstance(out, str)
    assert len(out) > 0


def test_request_context_headers_case_insensitive():
    ctx = _ctx(headers={"X-User-Id": "1001"})
    assert render_text("${request.headers['x-user-id']}", ctx) == "1001"
    assert render_text("${request.headers['X-USER-ID']}", ctx) == "1001"


def test_request_json_parsed():
    ctx = _ctx(body='{"name":"alice"}')
    assert render_text("${request.json.name}", ctx) == "alice"


def test_path_params_injected():
    ctx = _ctx(path_params={"order_id": "42"})
    assert render_text("${path.order_id}", ctx) == "42"


def test_http_get_unsafe_url_returns_none():
    # localhost 在 SSRF 黑名单里，应直接返回 None
    out = render_text("${http_get('http://localhost/x')}", _ctx())
    assert out == "null"


# ---------------------------------------------------------------------------
# 静态守卫：函数体不许引用**未绑定的全局名**（改名/搬移漏改的那种）
# ---------------------------------------------------------------------------


def _unbound_globals(fn) -> list[str]:
    """列出函数体里引用了、但既不在 globals 也不是内建的名字（含嵌套 code）。"""
    import builtins
    import dis

    bad: list[str] = []
    code = fn.__code__
    stack = [code]
    while stack:
        c = stack.pop()
        for ins in dis.get_instructions(c):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME") and isinstance(ins.argval, str):
                n = ins.argval
                if n not in fn.__globals__ and not hasattr(builtins, n):
                    bad.append(n)
        stack.extend(k for k in c.co_consts if hasattr(k, "co_code"))
    return bad


def test_no_function_references_an_unbound_global():
    """函数体不许引用未绑定的全局名 —— 这是"改名漏改一处"的**静态**守卫。

    真实事故（2026-10-16）：把 `http_request` 的形参 `json_body` 改名成 `json` 时，
    函数体里 `json=json_body` 那一处漏改。`NameError` 被
    `except Exception: return None` **吞掉**，于是 `http_get` / `http_post` /
    `http_request` **一次请求都不发、永远返回 None** —— 而 `None` 正是文档写明的
    "出错返回值"，调用方分不出（静默）。

    为什么必须是**静态**检查：动态调用测不出来（异常被吞成 None），
    只有 `tests/test_http_fns_ssrf.py` 那种带 mock transport 的测试才会显形 ——
    而它当时没被跑进选测集。静态检查不依赖"记得跑哪个文件"。
    """
    ns = build_function_namespace()
    bad = []
    for name, fn in ns.items():
        if not callable(fn) or not hasattr(fn, "__code__"):
            continue
        for n in _unbound_globals(fn):
            bad.append(f"{name} 引用了未绑定的名字 {n!r}")
    assert not bad, "函数体引用了未绑定全局名（改名/搬移漏改？）：\n  " + "\n  ".join(bad)


@pytest.mark.parametrize("tpl,expect", [
    ("${range(5)}", "[0, 1, 2, 3, 4]"),
    ("${range(1, 5)}", "[1, 2, 3, 4]"),
    ("${range(1, 5, 2)}", "[1, 3]"),
    ("${range(0)}", "[]"),
    ("${range(5, 1)}", "[]"),
    ("${range(5, 1, -1)}", "[5, 4, 3, 2]"),
    ("${range(start=1, stop=5, step=2)}", "[1, 3]"),
])
def test_range_matches_builtin_for_normal_inputs(tpl: str, expect: str) -> None:
    """`range` 的正常写法必须与 Python 内建一致（含按手册写关键字）。"""
    from app.template.context import build_default_context
    from app.template.engine import render_text

    assert render_text(tpl, build_default_context()) == expect


@pytest.mark.parametrize("tpl", ["${range(5, step=2)}", "${range(1, none)}",
                                 "${range(0, none)}", "${range(1, 5, 0)}"])
def test_range_edges_are_loud_not_silent(tpl: str) -> None:
    """`range` 的边界输入必须**大声**，不能静默给错值。

    ⚠️ `stop` 用 `None` 当"没传"的哨兵时，`range(5, step=2)` 会**静默丢掉 step**、
    `${range(1, request.json.stop)}`（JSON null）会静默变成 `range(1)` = `[0]` ——
    而 Python 内建对这两种都是 `TypeError`（2026-10-16 对抗验证实测）。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError):
        render_text(tpl, build_default_context())
