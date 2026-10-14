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
