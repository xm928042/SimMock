"""第四轮单元级审计（2026-10-15）的 17 条发现——全部已复现，逐条修。

主题：**同一类错误在不同 op 上行为不一致**。模块自述「配置错误返回干净失败」，
但 `one_of` / `path` 非字符串 / `all_items` 内层错误 / `template_assert` 未知 op
都抛异常；而「永真护栏」只在部分 op 上有（`contains` 挡了空串，
`contains_request` 的 `want` 来自 ctx 就没挡）。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import check_assert, check_cross_probe, check_template_assert  # noqa: E402

# ---------------- P0：永真 ----------------

def test_contains_request_with_an_empty_ctx_value_is_a_config_error():
    """`"" in s` 恒真——和 `contains` 的空串护栏是同一个洞，漏在 ctx 这一侧。"""
    ok, detail = check_assert({"echo": "完全不相干"},
                              {"op": "contains_request", "path": "$.echo", "ctx_path": "$.q"},
                              ctx={"q": ""})
    assert ok is False
    assert "配置错误" in detail


def test_contains_request_requires_a_string_ctx_value():
    """数字 `1` 会在 `"order-21"` 里被子串巧合命中——不是「回显」。"""
    ok, detail = check_assert({"echo": "order-21"},
                              {"op": "contains_request", "path": "$.echo", "ctx_path": "$.q"},
                              ctx={"q": 1})
    assert ok is False
    assert "配置错误" in detail


def test_contains_request_on_a_container_ctx_value_is_a_config_error():
    """容器值请改用 eq_request；`str({'a':1})` 是 Python repr，与 JSON 形态不符。"""
    ok, detail = check_assert({"echo": '{"a": 1}'},
                              {"op": "contains_request", "path": "$.echo", "ctx_path": "$.q"},
                              ctx={"q": {"a": 1}})
    assert ok is False
    assert "配置错误" in detail


def test_eq_path_self_compare_is_caught_across_equivalent_spellings():
    """`$.a` 与 `$['a']` 是同一路径——字面串比较的护栏挡不住换写法。"""
    ok, detail = check_assert({"a": 1}, {"op": "eq_path", "path": "$.a", "value_path": "$['a']"})
    assert ok is False
    assert "配置错误" in detail


def test_num_offset_has_a_self_compare_guard_too():
    """`actual == actual + 0` 恒真——`eq_path` 有自比护栏，同族的 `num_offset` 漏了。"""
    ok, detail = check_assert({"a": 999},
                              {"op": "num_offset", "path": "$.a", "value_path": "$.a", "offset": 0})
    assert ok is False
    assert "配置错误" in detail


def test_lookup_eq_with_explicit_null_key_value_requires_the_key_to_exist():
    """`{"key_value": null}` 绕过「缺 key_value」护栏：`e.get(kf)` 对**没有该键**的元素也返回 None。"""
    ok, detail = check_assert({"a": [{}]},
                              {"op": "lookup_eq", "path": "$.a", "key_field": "k",
                               "key_value": None, "value_field": "v", "value": None})
    assert ok is False


# ---------------- P1：崩溃 → 干净失败 ----------------

def test_non_string_path_fails_cleanly():
    ok, detail = check_assert({"a": 1}, {"op": "eq", "path": 5, "value": 1})
    assert ok is False
    assert "配置错误" in detail


def test_all_items_inner_config_error_does_not_escape():
    ok, detail = check_assert({"a": [{"id": 1}]},
                              {"op": "all_items", "path": "$.a", "sub_path": "id",
                               "inner": {"op": "nope"}})
    assert ok is False
    assert "配置错误" in detail


def test_one_of_non_list_value_fails_cleanly():
    ok, detail = check_assert({"a": 1}, {"op": "one_of", "path": "$.a", "value": "1"})
    assert ok is False
    assert "配置错误" in detail


def test_template_assert_unknown_op_fails_cleanly():
    ok, detail = check_template_assert('{"a":1}', {"op": "nope", "value": "x"})
    assert ok is False
    assert "配置错误" in detail


def test_between_with_reversed_bounds_is_a_config_error():
    ok, detail = check_assert({"a": 5}, {"op": "between", "path": "$.a", "min": 10, "max": 1})
    assert ok is False
    assert "配置错误" in detail


def test_cross_probe_with_a_string_probes_value_is_a_config_error():
    """`list("ab")` 会按字符拆成 ['a','b']——静默工作，不是配置错误该有的样子。"""
    ok, detail = check_cross_probe({"a": {"x": 1}, "b": {"x": 2}},
                                   {"op": "distinct", "probes": "ab", "path": "$.x"})
    assert ok is False
    assert "配置错误" in detail


def test_duplicate_exact_items_fields_is_a_config_error():
    ok, detail = check_assert({"a": [{"x": 1}]},
                              {"op": "exact_items", "path": "$.a", "fields": ["x", "x"]})
    assert ok is False
    assert "配置错误" in detail


# ---------------- P1：假失败 ----------------

def test_template_absent_on_a_text_template_passes():
    """text 模板天然不含 `$` 指令——「不许用 $switch」它**满足**，不该判失败。"""
    assert check_template_assert("Hello ${name}",
                                 {"op": "template_absent", "value": "$switch"})[0] is True


def test_template_contains_searches_decoded_json_not_raw_text():
    """`\\u4e2d\\u6587` 解析后就是「中文」——非 `$` 值走原始文本会假失败。"""
    assert check_template_assert('{"a": "\\u4e2d\\u6587"}',
                                 {"op": "template_contains", "value": "中文"})[0] is True


def test_canon_key_separates_dict_keys_by_type():
    """`{1:'v'}` 与 `{'1':'v'}` 是不同对象——`str(k)` 抹掉了键的类型。"""
    from benchmark.asserts import canon_key

    assert canon_key({1: "v"}) != canon_key({"1": "v"})
