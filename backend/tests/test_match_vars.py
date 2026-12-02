"""匹配条件变量渲染的纯逻辑测试（可用 ``--noconftest`` 运行）。

覆盖 Task 3：``render_conditions`` / ``example_needs_vars`` 与
``_example_match_score`` / ``select_example`` 的 ``rendered`` / ``vars_ctx`` 接线。
Task 4：逐条件结果与 select_example 对原生条件值的门禁。
不依赖数据库或 conftest fixture。
"""

from __future__ import annotations

from app.services import var_refs as var_refs_module
from app.services.match_conditions import example_needs_vars, render_conditions
from app.services.mock_router import (
    _example_match_score,
    build_condition_results,
    select_example,
)


class Ex:
    id = 1
    is_default = False
    sort_order = 0
    created_at = None
    match_mode = "all"
    match_path_params = None
    match_body = None
    match_headers = None

    def __init__(self, q=None, *, headers=None, mode="all"):
        self.match_query = q
        self.match_headers = headers
        self.match_mode = mode


def test_condition_uses_rendered_value():
    ex = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}})
    rendered = render_conditions(ex, {"global": {"uid": 7}, "interface": {}})
    assert _example_match_score(ex, {}, {"uid": "7"}, rendered=rendered) is not None


def test_undefined_var_makes_condition_unsatisfied():
    ex = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.nope}"}})
    rendered = render_conditions(ex, {"global": {}, "interface": {}})
    assert _example_match_score(ex, {}, {"uid": "7"}, rendered=rendered) is None
    assert rendered[("query", "uid")].error == "variable_undefined"


def test_render_error_never_falls_back_to_raw_placeholder():
    """actual 恰好等于 raw 占位符时，渲染失败也不能按字面兜底命中。"""
    ex = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.nope}"}})
    rendered = render_conditions(ex, {"global": {}, "interface": {}})
    assert (
        _example_match_score(
            ex, {}, {"uid": "${vars.global.nope}"}, rendered=rendered,
        )
        is None
    )


def test_exists_ignores_value_and_is_not_rendered():
    ex = Ex({"uid": {"operator": "exists", "value": "${vars.global.nope}"}})
    rendered = render_conditions(ex, {"global": {}, "interface": {}})
    assert _example_match_score(ex, {}, {"uid": "7"}, rendered=rendered) is not None
    assert rendered[("query", "uid")].rendered is None
    assert rendered[("query", "uid")].error is None


def test_interface_bucket_isolated_from_global():
    ex = Ex({"tok": {"operator": "equalTo", "value": "${vars.interface.tok}"}})
    rendered = render_conditions(ex, {"global": {"tok": "G"}, "interface": {"tok": "I"}})
    assert rendered[("query", "tok")].rendered == "I"


def test_header_key_is_case_insensitive():
    """header 条件键在 rendered 里必须小写，否则 X-Uid 永远查不到渲染值。"""
    ex = Ex(headers={"X-Uid": {"operator": "equalTo", "value": "${vars.global.uid}"}})
    rendered = render_conditions(ex, {"global": {"uid": 7}, "interface": {}})
    assert ("headers", "x-uid") in rendered
    assert _example_match_score(ex, {"x-uid": "7"}, {}, rendered=rendered) is not None


def test_disabled_condition_with_var_is_skipped_entirely():
    """禁用条件不渲染、不参与匹配，也不触发变量加载。"""
    ex = Ex({
        "uid": {"operator": "equalTo", "value": "${vars.global.uid}", "enabled": False},
        "name": {"operator": "equalTo", "value": "alice"},
    })
    rendered = render_conditions(ex, {"global": {}, "interface": {}})
    assert ("query", "uid") not in rendered
    assert example_needs_vars(ex) is False
    assert _example_match_score(ex, {}, {"name": "alice"}, rendered=rendered) is not None


def test_bad_expr_marks_condition_unsatisfied():
    ex = Ex({"uid": {"operator": "equalTo", "value": "${request.query.id}"}})
    rendered = render_conditions(ex, {"global": {}, "interface": {}})
    assert rendered[("query", "uid")].error == "bad_expr"
    assert _example_match_score(ex, {}, {"uid": "7"}, rendered=rendered) is None


def test_scan_truncation_is_bad_expr(monkeypatch):
    """扫描预算耗尽：与非法表达式同档，绝不静默漏扫。"""
    monkeypatch.setattr(
        var_refs_module, "scan_placeholders_ex", lambda text: ([], True),
    )
    ex = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}})
    rendered = render_conditions(ex, {"global": {"uid": 7}, "interface": {}})
    assert rendered[("query", "uid")].error == "bad_expr"
    assert rendered[("query", "uid")].rendered is None


def test_any_mode_does_not_fall_back_when_only_condition_is_undefined():
    """any 模式：唯一生效条件渲染失败 → 不命中，不能因 declared 计数兜底。"""
    ex = Ex(
        {"uid": {"operator": "equalTo", "value": "${vars.global.nope}"}},
        mode="any",
    )
    assert (
        select_example(
            [ex], {}, {"uid": "7"}, vars_ctx={"global": {}, "interface": {}}
        )
        is None
    )


def test_legacy_string_condition_is_rendered_as_equal_to():
    ex = Ex({"uid": "${vars.global.uid}"})
    rendered = render_conditions(ex, {"global": {"uid": 7}, "interface": {}})
    assert rendered[("query", "uid")].raw == "${vars.global.uid}"
    assert rendered[("query", "uid")].rendered == "7"
    assert _example_match_score(ex, {}, {"uid": "7"}, rendered=rendered) is not None


def test_non_string_value_is_stringified_as_raw():
    ex = Ex({"uid": {"operator": "equalTo", "value": 7}})
    rendered = render_conditions(ex, {"global": {}, "interface": {}})
    assert rendered[("query", "uid")].raw == "7"
    assert rendered[("query", "uid")].error is None
    assert _example_match_score(ex, {}, {"uid": "7"}, rendered=rendered) is not None


def test_example_needs_vars_true_for_enabled_var_condition():
    ex = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}})
    assert example_needs_vars(ex) is True


def test_example_needs_vars_ignores_exists_and_disabled():
    ex = Ex({
        "a": {"operator": "exists", "value": "${vars.global.a}"},
        "b": {"operator": "equalTo", "value": "${vars.global.b}", "enabled": False},
        "c": {"operator": "equalTo", "value": "plain"},
    })
    assert example_needs_vars(ex) is False


def test_select_example_without_vars_ctx_keeps_literal_comparison():
    """vars_ctx=None 时行为与改动前逐字一致：`${...}` 按字面比较。"""
    ex = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}})
    assert select_example([ex], {}, {"uid": "${vars.global.uid}"}) is ex


def test_condition_results_expose_rendered_and_error():
    """渲染值/错误码必须逐条回传，不能只给汇总结论。"""
    ex = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.uid}"},
             "x": {"operator": "equalTo", "value": "${vars.global.nope}"}})
    rows = build_condition_results(ex, {}, {"uid": "7", "x": "1"}, None, None,
                                   {"global": {"uid": 7}, "interface": {}})
    by_key = {r["key"]: r for r in rows}
    assert by_key["uid"]["ok"] is True and by_key["uid"]["rendered"] == "7"
    assert by_key["x"]["ok"] is False
    assert by_key["x"]["error"] == "variable_undefined"
    assert by_key["x"]["missing"] == ["vars.global.nope"]


def test_condition_results_preserve_native_expected_values():
    """vars_ctx 已装载时，原生 bool/None/dict/list/int 仍按既有字面语义比较。"""
    ex = Ex({"flag": {"operator": "equalTo", "value": True},
             "nil": {"operator": "equalTo", "value": None},
             "obj": {"operator": "equalTo", "value": {"a": 1}},
             "arr": {"operator": "equalTo", "value": [1, 2]},
             "num": {"operator": "equalTo", "value": 7}})
    rows = build_condition_results(
        ex, {},
        {"flag": "True", "nil": "None", "obj": "{'a': 1}",
         "arr": "[1, 2]", "num": "7"},
        None, None, {"global": {}, "interface": {}},
    )
    by_key = {r["key"]: r for r in rows}
    assert by_key["flag"]["raw"] == "True"
    assert by_key["nil"]["raw"] == "None"
    assert by_key["obj"]["raw"] == "{'a': 1}"
    assert by_key["arr"]["raw"] == "[1, 2]"
    assert by_key["num"]["raw"] == "7"
    assert all(r["rendered"] is None and r["error"] is None
               and r["missing"] == [] and r["ok"] is True for r in rows)
    assert by_key["num"]["actual"] == "7"
    assert all(set(r) == {
        "group", "key", "operator", "raw", "rendered", "actual",
        "ok", "error", "missing",
    } for r in rows)

    bool_actual = Ex()
    bool_actual.match_body = {"flag": {"operator": "equalTo", "value": "true"}}
    rows = build_condition_results(bool_actual, {}, {}, '{"flag":true}', None,
                                   {"global": {}, "interface": {}})
    assert rows[0]["actual"] == "true" and rows[0]["ok"] is True


def test_condition_results_omit_disabled_and_keep_existence_rows():
    ex = Ex({
        "off": {"operator": "equalTo", "value": "x", "enabled": False},
        "has": {"operator": "exists", "value": "${vars.global.nope}"},
        "gone": {"operator": "absent", "value": "${vars.global.nope}"},
    })
    rows = build_condition_results(ex, {}, {"has": "1"}, None, None,
                                   {"global": {}, "interface": {}})
    by_key = {r["key"]: r for r in rows}
    assert set(by_key) == {"has", "gone"}
    assert by_key["has"]["rendered"] is None and by_key["has"]["ok"] is True
    assert by_key["gone"]["rendered"] is None and by_key["gone"]["ok"] is True
    assert all(r["error"] is None and r["missing"] == [] for r in rows)


def test_condition_results_header_case_body_and_rendered_override():
    ex = Ex(
        headers={
            "X-Uid": {"operator": "equalTo", "value": "${vars.global.uid}"},
            "Off": {"operator": "equalTo", "value": "x", "enabled": False},
        },
    )
    ex.match_body = {"user.id": {"operator": "equalTo", "value": "7"}}
    rows = build_condition_results(ex, {"X-UID": "7"}, {}, '{"user":{"id":"7"}}',
                                   None, {"global": {"uid": 7}, "interface": {}})
    by_key = {r["key"]: r for r in rows}
    assert by_key["x-uid"]["group"] == "headers"
    assert by_key["x-uid"]["rendered"] == "7" and by_key["x-uid"]["ok"] is True
    assert by_key["user.id"]["group"] == "body"
    assert by_key["user.id"]["actual"] == "7" and by_key["user.id"]["ok"] is True
    assert "off" not in by_key

    rendered = render_conditions(ex, {"global": {"uid": 7}, "interface": {}})
    reused = build_condition_results(
        ex, {"X-UID": "7"}, {}, '{"user":{"id":"7"}}', None,
        {"global": {}, "interface": {}}, rendered=rendered,
    )
    assert reused[0]["rendered"] == "7" and reused[0]["ok"] is True


def test_condition_results_bad_expr_escape_and_truncation(monkeypatch):
    ex = Ex({"bad": {"operator": "equalTo", "value": "${request.query.id}"}})
    rows = build_condition_results(ex, {}, {"bad": "7"}, None, None,
                                   {"global": {}, "interface": {}})
    assert rows[0]["error"] == "bad_expr" and rows[0]["ok"] is False
    assert rows[0]["rendered"] is None and rows[0]["missing"] == []

    escaped = Ex({"lit": {"operator": "equalTo", "value": "$${vars.global.uid}"}})
    rows = build_condition_results(escaped, {}, {"lit": "${vars.global.uid}"},
                                   None, None, {"global": {}, "interface": {}})
    assert rows[0]["raw"] == "$${vars.global.uid}"
    assert rows[0]["rendered"] == "${vars.global.uid}"
    assert rows[0]["ok"] is True and rows[0]["error"] is None

    monkeypatch.setattr(
        var_refs_module, "scan_placeholders_ex", lambda text: ([], True),
    )
    truncated = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}})
    rows = build_condition_results(truncated, {}, {"uid": "7"}, None, None,
                                   {"global": {"uid": 7}, "interface": {}})
    assert rows[0]["error"] == "bad_expr" and rows[0]["ok"] is False


def test_select_example_keeps_native_values_with_loaded_vars_ctx():
    """vars_ctx 已装载时，原生 bool/None/dict/list 仍按既有字面语义命中。"""
    cases = [
        (True, "True"), (None, "None"),
        ({"a": 1}, "{'a': 1}"), ([1, 2], "[1, 2]"),
    ]
    ctx = {"global": {}, "interface": {}}
    for value, actual in cases:
        ex = Ex({"v": {"operator": "equalTo", "value": value}})
        assert select_example([ex], {}, {"v": actual}, vars_ctx=ctx) is ex

    var = Ex({"uid": {"operator": "equalTo", "value": "${vars.global.uid}"}})
    assert select_example([var], {}, {"uid": "7"}, vars_ctx=ctx) is None
    assert select_example(
        [var], {}, {"uid": "7"}, vars_ctx={"global": {"uid": 7}, "interface": {}},
    ) is var
