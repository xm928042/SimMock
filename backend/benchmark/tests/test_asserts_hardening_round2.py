"""第三轮对抗审计（单元级）发现的断言实现缺陷——已复现，**待修**。

标 `xfail(strict=True)`：修好时变 XPASS 报失败，逼我摘标记。
为什么不现在修：`benchmark/asserts.py` 是**口径文件**（judge 依赖它），
而 2.3 基线正在跑——中途改会让同一个 `judge_version` 标签覆盖两种行为，
比改错更糟。和 B2/B4 一起在下一轮改，口径升 2.4 后统一重跑。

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


@pytest.mark.xfail(strict=True, reason="P0：ne 缺 value 时对任何非 null 值恒真")
def test_ne_without_value_is_a_config_error_not_a_pass():
    assert check_assert({"x": 123}, {"op": "ne", "path": "$.x"})[0] is False


@pytest.mark.xfail(strict=True, reason="P0：eq 缺 value 时 actual 恰为 None 也算通过")
def test_eq_without_value_is_a_config_error():
    assert check_assert({"x": None}, {"op": "eq", "path": "$.x"})[0] is False


@pytest.mark.xfail(strict=True, reason="P0：lookup_eq 缺 key_value 会匹配「没有该键」的元素")
def test_lookup_eq_without_key_value_is_a_config_error():
    ok, _ = check_assert([{"b": 999}], {"op": "lookup_eq", "path": "$",
                                        "key_field": "a", "value_field": "b", "value": 999})
    assert ok is False


@pytest.mark.xfail(strict=True, reason="P0：lookup_eq 缺 value 时元素没有该字段就通过")
def test_lookup_eq_without_value_is_a_config_error():
    ok, _ = check_assert([{"a": "k"}], {"op": "lookup_eq", "path": "$",
                                        "key_field": "a", "key_value": "k",
                                        "value_field": "zzz"})
    assert ok is False


@pytest.mark.xfail(strict=True, reason="P0：eq_path 的 path 与 value_path 相同时恒真（自比）")
def test_eq_path_comparing_a_path_with_itself_is_a_config_error():
    ok, _ = check_assert({"x": [9, 9]}, {"op": "eq_path", "path": "$.x", "value_path": "$.x"})
    assert ok is False


# ---------------- P3：canon_key 大整数碰撞 → 把**正确**输出判成重复 ----------------


@pytest.mark.xfail(strict=True, reason="P3：canon_key 用 float() 归一，≥2^53 的整数丢精度")
def test_canon_key_preserves_large_integer_precision():
    assert canon_key(2 ** 53) != canon_key(2 ** 53 + 1)


def test_canon_key_still_treats_1_and_1_0_as_equal():
    """修大整数碰撞**不能**把这条一起改坏（JSON 里 1 与 1.0 是同一个数）。"""
    assert canon_key(1) == canon_key(1.0)


def test_canon_key_still_separates_bool_from_number():
    assert canon_key(True) != canon_key(1)


@pytest.mark.xfail(strict=True, reason="P3：大整数在 distinct_items 上产生假失败")
def test_distinct_items_does_not_collide_on_large_integers():
    ok, _ = check_assert([{"id": 2 ** 53}, {"id": 2 ** 53 + 1}],
                         {"op": "distinct_items", "path": "$", "sub_path": "id"})
    assert ok is True


# ---------------- P1：配置错误抛异常（本模块自述是「干净失败」） ----------------


@pytest.mark.xfail(strict=True, reason="P1：regex 的 value 非字符串时 TypeError")
def test_regex_with_non_string_value_fails_cleanly():
    ok, detail = check_assert({"x": "a"}, {"op": "regex", "path": "$.x", "value": None})
    assert ok is False and "配置错误" in detail


@pytest.mark.xfail(strict=True, reason="P1：check_cross_probe 缺 path 时 KeyError")
def test_cross_probe_without_path_fails_cleanly():
    ok, detail = check_cross_probe({"p1": {"a": 1}, "p2": {"a": 2}},
                                   {"op": "distinct", "probes": ["p1", "p2"]})
    assert ok is False and "配置错误" in detail


# ---------------- P2：值域 / 空白串 ----------------


@pytest.mark.xfail(strict=True, reason="P2：len_gte 传负数对任何有长度的值恒真")
def test_negative_len_bound_is_a_config_error():
    ok, _ = check_assert({"x": []}, {"op": "len_gte", "path": "$.x", "value": -1})
    assert ok is False


@pytest.mark.xfail(strict=True, reason="P2：template_contains 只挡空串，空白串恒真")
def test_whitespace_only_template_needle_is_a_config_error():
    from benchmark.asserts import check_template_assert

    ok, _ = check_template_assert("any text", {"op": "template_contains", "value": " "})
    assert ok is False


@pytest.mark.xfail(strict=True, reason="P3：重复同名探针绕过「≥2 探针」护栏，配置错误报成断言失败")
def test_cross_probe_with_duplicate_names_is_a_config_error():
    ok, detail = check_cross_probe({"p1": {"a": 1}},
                                   {"op": "distinct", "probes": ["p1", "p1"], "path": "$.a"})
    assert ok is False and "配置错误" in detail
