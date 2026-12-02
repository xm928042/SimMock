"""非字符串匹配条件值在变量上下文存在时必须保持字面语义。"""

from __future__ import annotations

from app.services.match_conditions import example_needs_vars, render_conditions
from app.services.mock_router import _example_match_score, select_example


class Ex:
    id = 1
    is_default = False
    sort_order = 0
    created_at = None
    match_mode = "all"
    match_path_params = None
    match_body = None
    match_headers = None

    def __init__(self, q=None, *, id=1, is_default=False):
        self.id = id
        self.is_default = is_default
        self.match_query = q


_LITERAL = {"text": "${request.query.id}"}
# Python 对 dict 的 str() 与 _check_condition 的 str(expected) 是同一份字面文本。
_LITERAL_TEXT = str(_LITERAL)


def test_non_string_condition_value_stays_literal_with_vars_ctx():
    ex = Ex({"payload": {"operator": "equalTo", "value": _LITERAL}})
    ctx = {"global": {}, "interface": {}}
    rendered = render_conditions(ex, ctx)

    assert example_needs_vars(ex) is False
    assert rendered[("query", "payload")].raw == _LITERAL_TEXT
    assert rendered[("query", "payload")].rendered is None
    assert rendered[("query", "payload")].error is None
    assert rendered[("query", "payload")].missing == ()
    assert (
        _example_match_score(
            ex, {}, {"payload": _LITERAL}, rendered=rendered,
        )
        is not None
    )


def test_string_var_condition_does_not_break_sibling_literal_example():
    # A 用 undefined 变量触发 vars_ctx 装载，并让自己在渲染后不命中；
    # B 是非字符串字面条件，不应被 A 带来的 vars_ctx 拖累。
    a = Ex(
        {"uid": {"operator": "equalTo", "value": "${vars.global.nope}"}},
        id=1,
    )
    b = Ex(
        {"payload": {"operator": "equalTo", "value": _LITERAL}},
        id=2,
    )
    ctx = {"global": {}, "interface": {}}

    assert example_needs_vars(a) is True
    assert example_needs_vars(b) is False
    rendered_a = render_conditions(a, ctx)
    rendered_b = render_conditions(b, ctx)
    assert rendered_a[("query", "uid")].error == "variable_undefined"
    assert rendered_b[("query", "payload")].error is None
    assert (
        _example_match_score(a, {}, {"uid": "7"}, rendered=rendered_a) is None
    )
    assert (
        _example_match_score(
            b, {}, {"payload": _LITERAL}, rendered=rendered_b,
        )
        is not None
    )
    assert (
        select_example(
            [a, b], {}, {"payload": _LITERAL}, vars_ctx=ctx,
        )
        is b
    )
