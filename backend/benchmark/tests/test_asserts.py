"""断言引擎单测（零 token、无 DB）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import PathError, check_assert, check_cross_probe, resolve_path


# ---------- resolve_path ----------

def test_resolve_simple_and_nested():
    doc = {"a": {"b": [{"c": 1}, {"c": 2}]}}
    assert resolve_path(doc, "$.a.b[1].c") == 2


def test_resolve_dashed_key_via_brackets():
    # Review Focus #1：带 - 的键必须走方括号
    assert resolve_path({"user-id": "U-1"}, "$['user-id']") == "U-1"


def test_resolve_chinese_key():
    assert resolve_path({"姓名": "张三"}, "$.姓名") == "张三"


def test_resolve_missing_raises():
    with pytest.raises(PathError):
        resolve_path({"a": 1}, "$.b")


def test_resolve_index_out_of_range_raises():
    with pytest.raises(PathError):
        resolve_path({"a": [1]}, "$.a[5]")


def test_resolve_negative_index():
    assert resolve_path({"a": [1, 2, 3]}, "$.a[-1]") == 3


def test_resolve_bad_path_prefix():
    with pytest.raises(PathError):
        resolve_path({}, "a.b")


# ---------- check_assert ----------

def test_eq_bool_vs_int_is_not_equal():
    # Review Focus #2：True == 1 在 Python 里成立，必须被类型护栏拦住
    ok, detail = check_assert({"x": 1}, {"path": "$.x", "op": "eq", "value": True})
    assert ok is False and "类型" in detail


def test_eq_strict_on_number():
    assert check_assert({"x": 0}, {"path": "$.x", "op": "eq", "value": 0})[0] is True
    assert check_assert({"x": 0}, {"path": "$.x", "op": "eq", "value": "0"})[0] is False


def test_eq_ignores_extra_fields_and_key_order():
    # Review Focus #3：额外无关字段不应导致失败
    doc = {"code": 0, "extra": "whatever", "message": "ok"}
    assert check_assert(doc, {"path": "$.code", "op": "eq", "value": 0})[0] is True


def test_type_number_covers_int_and_float():
    assert check_assert({"x": 1}, {"path": "$.x", "op": "type", "value": "number"})[0] is True
    assert check_assert({"x": 1.5}, {"path": "$.x", "op": "type", "value": "number"})[0] is True
    assert check_assert({"x": "1"}, {"path": "$.x", "op": "type", "value": "number"})[0] is False
    assert check_assert({"x": True}, {"path": "$.x", "op": "type", "value": "boolean"})[0] is True


def test_absent_and_exists():
    assert check_assert({"a": 1}, {"path": "$.b", "op": "absent"})[0] is True
    assert check_assert({"a": 1}, {"path": "$.a", "op": "absent"})[0] is False
    assert check_assert({"a": 1}, {"path": "$.a", "op": "exists"})[0] is True
    assert check_assert({"a": 1}, {"path": "$.b", "op": "exists"})[0] is False


def test_len_ops():
    doc = {"items": [1, 2, 3]}
    assert check_assert(doc, {"path": "$.items", "op": "len_eq", "value": 3})[0] is True
    assert check_assert(doc, {"path": "$.items", "op": "len_gte", "value": 4})[0] is False
    assert check_assert(doc, {"path": "$.items", "op": "len_lte", "value": 3})[0] is True


def test_contains_regex_one_of():
    doc = {"msg": "welcome, tom! mail to tom@x.com"}
    assert check_assert(doc, {"path": "$.msg", "op": "contains", "value": "welcome, "})[0] is True
    assert check_assert(doc, {"path": "$.msg", "op": "not_contains", "value": "nope"})[0] is True
    assert check_assert(doc, {"path": "$.msg", "op": "regex", "value": r"tom@\w+\.com"})[0] is True
    assert check_assert(doc, {"path": "$.msg", "op": "one_of",
                              "value": ["hi", "welcome, tom! mail to tom@x.com"]})[0] is True


def test_eq_path_and_num_offset():
    # 字段间关系断言（complex-03 需要）：total_amount == payable_amount、fee == total + 10
    doc = {"total_amount": 500, "payable_amount": 500, "fee": 510}
    assert check_assert(doc, {"path": "$.total_amount", "op": "eq_path",
                              "value_path": "$.payable_amount"})[0] is True
    assert check_assert(doc, {"path": "$.fee", "op": "num_offset",
                              "value_path": "$.total_amount", "offset": 10})[0] is True
    assert check_assert(doc, {"path": "$.fee", "op": "num_offset",
                              "value_path": "$.total_amount", "offset": 5})[0] is False


def test_eq_path_reports_missing_other_path():
    ok, detail = check_assert({"a": 1}, {"path": "$.a", "op": "eq_path", "value_path": "$.b"})
    assert ok is False and "b" in detail


def test_between():
    assert check_assert({"b": 5000}, {"path": "$.b", "op": "between", "min": 0, "max": 10000})[0] is True
    assert check_assert({"b": 0}, {"path": "$.b", "op": "between", "min": 0, "max": 10000})[0] is True
    assert check_assert({"b": 20000}, {"path": "$.b", "op": "between", "min": 0, "max": 10000})[0] is False
    assert check_assert({"b": "5"}, {"path": "$.b", "op": "between", "min": 0, "max": 10})[0] is False


def test_unknown_op_raises():
    with pytest.raises(ValueError):
        check_assert({"a": 1}, {"path": "$.a", "op": "nope"})


# ---------- check_cross_probe ----------

def test_distinct_across_probes():
    outputs = {"p1": {"tier": "vip"}, "p2": {"tier": "normal"}}
    assert check_cross_probe(outputs, {"op": "distinct", "probes": ["p1", "p2"],
                                       "path": "$.tier"})[0] is True


def test_distinct_fails_when_identical():
    outputs = {"p1": {"tier": "vip"}, "p2": {"tier": "vip"}}
    assert check_cross_probe(outputs, {"op": "distinct", "probes": ["p1", "p2"],
                                       "path": "$.tier"})[0] is False


def test_distinct_requires_two_probes():
    # Review Focus #4：单探针时必须报错，不能永真
    with pytest.raises(ValueError):
        check_cross_probe({"p1": {"tier": "vip"}},
                          {"op": "distinct", "probes": ["p1"], "path": "$.tier"})


# ---------- 对抗验证发现（2026-10-15 subagent 审计）新增的缺陷回归测试 ----------

def test_eq_recursive_bool_guard_on_nested_container():
    """P1-1：护栏原先只看顶层，{"a": True} == {"a": 1} 会绕过。"""
    assert check_assert({"a": {"b": True}}, {"path": "$.a", "op": "eq", "value": {"b": 1}})[0] is False
    assert check_assert({"a": [True]}, {"path": "$.a", "op": "eq", "value": [1]})[0] is False
    assert check_assert({"a": {"b": False}}, {"path": "$.a", "op": "eq", "value": {"b": 0}})[0] is False
    # 深嵌套也要拦
    assert check_assert({"l": [1, {"b": True}]},
                        {"path": "$.l", "op": "eq", "value": [1, {"b": 1}]})[0] is False
    # 同型仍应通过
    assert check_assert({"a": {"b": True}}, {"path": "$.a", "op": "eq", "value": {"b": True}})[0] is True


def test_eq_recursive_guard_keeps_int_float_equal():
    """1 与 1.0 都是 number，不算类型不符。"""
    assert check_assert({"a": 1}, {"path": "$.a", "op": "eq", "value": 1.0})[0] is True


def test_distinct_key_order_is_not_a_difference():
    """P1-2：repr() 保留键序，键序不同会被误判为「不同」→ distinct 假通过。"""
    outputs = {"p1": {"tier": {"a": 1, "b": 2}}, "p2": {"tier": {"b": 2, "a": 1}}}
    ok, _ = check_cross_probe(outputs, {"op": "distinct", "probes": ["p1", "p2"], "path": "$.tier"})
    assert ok is False, "键序不同但语义相同的值必须判为相同"


def test_distinct_bool_vs_int_is_a_difference():
    outputs = {"p1": {"tier": True}, "p2": {"tier": 1}}
    ok, _ = check_cross_probe(outputs, {"op": "distinct", "probes": ["p1", "p2"], "path": "$.tier"})
    assert ok is True, "布尔 true 与数字 1 语义不同，distinct 应判为不同"


def test_absent_with_malformed_path_is_a_failure():
    """P1-4：路径语法非法时 absent 不得静默永真。"""
    for bad in ("$.a..b", "$.a[", "$.a[1.5]", "a.b"):
        ok, detail = check_assert({"a": 1}, {"path": bad, "op": "absent"})
        assert ok is False, f"{bad!r} 语法非法，absent 必须判失败（detail={detail}）"


def test_absent_on_valid_path_still_works():
    assert check_assert({"a": 1}, {"path": "$.b", "op": "absent"})[0] is True


def test_between_missing_bounds_returns_clean_failure():
    """P1-3：缺 min/max 不得抛 TypeError，要返回干净的断言失败。"""
    ok, detail = check_assert({"b": 5}, {"path": "$.b", "op": "between", "min": 0})
    assert ok is False and isinstance(detail, str)
    ok2, _ = check_assert({"b": 5}, {"path": "$.b", "op": "between", "max": 10})
    assert ok2 is False


def test_num_offset_missing_offset_returns_clean_failure():
    ok, detail = check_assert({"a": 1, "b": 2}, {"path": "$.b", "op": "num_offset", "value_path": "$.a"})
    assert ok is False and isinstance(detail, str)


def test_len_op_with_non_numeric_value_returns_clean_failure():
    ok, detail = check_assert({"a": [1]}, {"path": "$.a", "op": "len_gte", "value": "x"})
    assert ok is False and isinstance(detail, str)


def test_one_of_requires_list_value():
    """第四轮审计：改为**干净失败**而非抛异常——与模块「配置错误返回 (False, detail)」
    的契约一致（原先同一函数内 `eq` 缺 value 返回 False、`one_of` 却抛异常）。"""
    ok, detail = check_assert({"a": 1}, {"op": "one_of", "path": "$.a", "value": "1"})
    assert ok is False
    assert "配置错误" in detail


def test_one_of_bool_guard():
    assert check_assert({"a": True}, {"path": "$.a", "op": "one_of", "value": [1, 2]})[0] is False
    assert check_assert({"a": 1}, {"path": "$.a", "op": "one_of", "value": [True]})[0] is False


def test_resolve_key_containing_closing_bracket():
    """P1-5：键名含 ] 时方括号解析必须找匹配的引号，不能截断。"""
    assert resolve_path({"x[0]": 8}, "$['x[0]']") == 8
    assert resolve_path({"a]b": 1}, "$['a]b']") == 1
    assert resolve_path({"a[b": 2}, "$['a[b']") == 2


def test_regex_invalid_pattern_returns_clean_failure():
    ok, detail = check_assert({"a": "x"}, {"path": "$.a", "op": "regex", "value": "("})
    assert ok is False and isinstance(detail, str)


# ---------- 第二轮对抗验证发现（2026-10-15 subagent 复验） ----------

def test_empty_string_value_is_config_error():
    """L1：空串 value 造就恒真断言（contains/regex 恒真、not_contains 恒假）。"""
    for op in ("contains", "not_contains", "regex"):
        ok, detail = check_assert({"a": "anything"}, {"path": "$.a", "op": op, "value": ""})
        assert ok is False, f"{op} 的空串 value 必须报配置错误"
        assert "配置错误" in detail


def test_index_requires_strict_integer_syntax():
    """L3：int() 太宽松——`1_0` 会被当成 10，静默取到错误元素。"""
    doc = {"a": list(range(11))}
    for bad in ("$.a[1_0]", "$.a[+1]", "$.a[ 1]"):
        try:
            v = resolve_path(doc, bad)
        except PathError:
            continue
        raise AssertionError(f"{bad} 应判语法非法，实际取到 {v!r}")


def test_absent_in_text_mode_with_path_is_config_error():
    """L2：text 模式下 $ 路径永远取不到，absent 会恒真。"""
    ok, detail = check_assert("hello", {"path": "$.anything", "op": "absent"})
    assert ok is False and "配置错误" in detail


# ---------- 独立审计发现：断言太弱（10 个错误实现能通过）----------

def test_lookup_eq_checks_key_value_pairing():
    """审计发现：simple-04 的城市-区号**配对错乱**能通过（one_of 只断集合）。

    lookup_eq 按 key 字段定位元素、再断另一个字段的值。
    """
    from benchmark.asserts import check_assert
    doc = {"cities": [{"city": "北京", "code": "010"},
                      {"city": "上海", "code": "021"},
                      {"city": "广州", "code": "020"}]}
    spec = {"path": "$.cities", "op": "lookup_eq", "key_field": "city",
            "key_value": "北京", "value_field": "code", "value": "010"}
    assert check_assert(doc, spec)[0] is True
    # 配对错乱（北京配 020）必须失败
    bad = {"cities": [{"city": "北京", "code": "020"},
                      {"city": "上海", "code": "010"},
                      {"city": "广州", "code": "021"}]}
    assert check_assert(bad, spec)[0] is False
    # key 不存在 → 失败
    assert check_assert({"cities": []}, spec)[0] is False
    # path 不是数组 → 失败
    assert check_assert({"cities": {}}, spec)[0] is False


# ---------------- SQL 值级断言（2026-10-15 终极审计：值级错误 100% 漏判） ----------------

def _sqlres(rows):
    return {"sql": "SELECT 1", "run_ok": True, "sample_rows": rows,
            "row_count": len(rows), "row_cap": 20, "error": None}


def test_cell_cmp_catches_a_wrong_aggregate_column():
    """sql-14 的攻击：`MAX(id)` 而不是接口数——骨架正则看得见 MAX(，看不见列选错。"""
    from benchmark.judge import _eval_sql_assert

    ok, detail, _ = _eval_sql_assert("cell_cmp",
                                     None, {"path": "rows[0].max_cnt", "cmp": "lte", "value": 121},
                                     _sqlres([{"max_cnt": 229, "min_cnt": 1, "avg_cnt": 169}]), 20)
    assert ok is False and "229" in detail


def test_cell_cmp_passes_on_a_sane_value():
    from benchmark.judge import _eval_sql_assert

    ok, _, _ = _eval_sql_assert("cell_cmp",
                                None, {"path": "rows[0].max_cnt", "cmp": "lte", "value": 121},
                                _sqlres([{"max_cnt": 11}]), 20)
    assert ok is True


def test_cell_regex_catches_a_wrong_concatenation_format():
    """sql-17 的攻击：`CONCAT(name, code)` 漏了括号与空格。"""
    from benchmark.judge import _eval_sql_assert

    ok, _, _ = _eval_sql_assert("cell_regex", None,
                                {"path": "rows[0].label", "value": r"^\S+ \(\S+\)$"},
                                _sqlres([{"label": "授权演示grant-demo"}]), 20)
    assert ok is False


def test_cell_all_in_catches_a_missing_case_else():
    """sql-16 的攻击：CASE 漏 ELSE，PUT/DELETE 得到 NULL。"""
    from benchmark.judge import _eval_sql_assert

    ok, detail, _ = _eval_sql_assert("cell_all_in", None,
                                     {"path": "rows[*].kind", "value": ["read", "write"]},
                                     _sqlres([{"kind": "read"}, {"kind": None}]), 20)
    assert ok is False and "None" in detail


def test_cell_ops_fail_closed_on_missing_path_or_empty_rows():
    from benchmark.judge import _eval_sql_assert

    for op, spec in (("cell_cmp", {"path": "rows[0].nope", "cmp": "lte", "value": 1}),
                     ("cell_regex", {"path": "rows[0].nope", "value": "x"}),
                     ("cell_all_in", {"path": "rows[*].nope", "value": ["a"]})):
        ok, _, _ = _eval_sql_assert(op, None, spec, _sqlres([{"a": 1}]), 20)
        assert ok is False, f"{op} 路径不存在时必须失败"
        ok2, _, _ = _eval_sql_assert(op, None, spec, _sqlres([]), 20)
        assert ok2 is False, f"{op} 空结果集时必须失败（fail-closed）"


def test_cell_cmp_rejects_an_unknown_cmp():
    import pytest

    from benchmark.judge import _eval_sql_assert

    with pytest.raises(ValueError):
        _eval_sql_assert("cell_cmp", None, {"path": "rows[0].a", "cmp": "like", "value": 1},
                         _sqlres([{"a": 1}]), 20)


def test_cell_cmp_accepts_decimal_because_mysql_returns_it():
    """MySQL 的 DECIMAL / AVG 返回 `Decimal`——只认 int|float 会把**正确**的 SQL 判失败。

    实测（2026-10-15）：sql-14 的 `avg_cnt` 是 `Decimal('8.0667')`，
    加值级断言时被自己的 op 拒了。"""
    from decimal import Decimal

    from benchmark.judge import _eval_sql_assert

    ok, _, _ = _eval_sql_assert("cell_cmp", None,
                                {"path": "rows[0].avg_cnt", "cmp": "lte", "value": 121},
                                _sqlres([{"avg_cnt": Decimal("8.0667")}]), 20)
    assert ok is True
