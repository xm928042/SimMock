"""第三轮对抗审计（单元级）发现的断言实现缺陷——**已全部修复**。

原以 `xfail(strict=True)` 钉住（当时 2.3 基线在跑，口径文件不可中途改）。
口径升 2.4 后一并修掉，标记已摘——这些现在是**回归守卫**。

**共同根因**：`eq` / `ne` / `lookup_eq` 是全文件唯一对「spec 缺字段」无护栏的 op——
它们把 `spec.get(...)` 的 `None` 当成**合法的断言值**参与比较，于是整条断言静默变空。
其余 op（`between` / `len_*` / `gt` / `type` / `one_of`）都对缺字段有护栏。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import canon_key, check_assert, check_cross_probe  # noqa: E402

# ---------------- P0：静默变空断言（最危险，都由「复制粘贴/拼错/忘填」触发） ----------------


def test_ne_without_value_is_a_config_error_not_a_pass():
    assert check_assert({"x": 123}, {"op": "ne", "path": "$.x"})[0] is False


def test_eq_without_value_is_a_config_error():
    assert check_assert({"x": None}, {"op": "eq", "path": "$.x"})[0] is False


def test_lookup_eq_without_key_value_is_a_config_error():
    ok, _ = check_assert([{"b": 999}], {"op": "lookup_eq", "path": "$",
                                        "key_field": "a", "value_field": "b", "value": 999})
    assert ok is False


def test_lookup_eq_without_value_is_a_config_error():
    ok, _ = check_assert([{"a": "k"}], {"op": "lookup_eq", "path": "$",
                                        "key_field": "a", "key_value": "k",
                                        "value_field": "zzz"})
    assert ok is False


def test_eq_path_comparing_a_path_with_itself_is_a_config_error():
    ok, _ = check_assert({"x": [9, 9]}, {"op": "eq_path", "path": "$.x", "value_path": "$.x"})
    assert ok is False


# ---------------- P3：canon_key 大整数碰撞 → 把**正确**输出判成重复 ----------------


def test_canon_key_preserves_large_integer_precision():
    assert canon_key(2 ** 53) != canon_key(2 ** 53 + 1)


def test_canon_key_still_treats_1_and_1_0_as_equal():
    """修大整数碰撞**不能**把这条一起改坏（JSON 里 1 与 1.0 是同一个数）。"""
    assert canon_key(1) == canon_key(1.0)


def test_canon_key_still_separates_bool_from_number():
    assert canon_key(True) != canon_key(1)


def test_distinct_items_does_not_collide_on_large_integers():
    ok, _ = check_assert([{"id": 2 ** 53}, {"id": 2 ** 53 + 1}],
                         {"op": "distinct_items", "path": "$", "sub_path": "id"})
    assert ok is True


# ---------------- P1：配置错误抛异常（本模块自述是「干净失败」） ----------------


def test_regex_with_non_string_value_fails_cleanly():
    ok, detail = check_assert({"x": "a"}, {"op": "regex", "path": "$.x", "value": None})
    assert ok is False and "配置错误" in detail


def test_cross_probe_without_path_fails_cleanly():
    ok, detail = check_cross_probe({"p1": {"a": 1}, "p2": {"a": 2}},
                                   {"op": "distinct", "probes": ["p1", "p2"]})
    assert ok is False and "配置错误" in detail


# ---------------- P2：值域 / 空白串 ----------------


def test_negative_len_bound_is_a_config_error():
    ok, _ = check_assert({"x": []}, {"op": "len_gte", "path": "$.x", "value": -1})
    assert ok is False


def test_whitespace_only_template_needle_is_a_config_error():
    """✅ 已修（随 AST 判定一起）：value 改成 `.strip()` 后判空。"""
    from benchmark.asserts import check_template_assert

    ok, _ = check_template_assert("any text", {"op": "template_contains", "value": " "})
    assert ok is False


def test_cross_probe_with_duplicate_names_is_a_config_error():
    ok, detail = check_cross_probe({"p1": {"a": 1}},
                                   {"op": "distinct", "probes": ["p1", "p1"], "path": "$.a"})
    assert ok is False and "配置错误" in detail
