"""探针加固新增断言 op 的测试（对应审计 A1 的四个根因）。

根因 1：数组只采样 [0] 与 [N-1] → 中间元素可以整个是空对象
根因 2：形态断言分不出「随机生成」与「写死常量」→ 需要数值区间/比较
根因 4：intent 里的「不要 X」「必须用 $switch」行为判定看不见
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import check_assert  # noqa: E402


# ---------- 根因 1：数组全元素覆盖 ----------

def test_all_items_catches_empty_objects_in_the_middle():
    """审计实测的致命攻击：100 条里 98 条是空对象。"""
    doc = {"records": [{"name": "张三"}] + [{} for _ in range(98)] + [{"name": "李四"}]}
    ok, detail = check_assert(doc, {
        "path": "$.records", "op": "all_items", "sub_path": "name",
        "inner": {"op": "regex", "value": "[\\u4e00-\\u9fa5]"}})

    assert ok is False
    assert "1" in detail or "records[1]" in detail, detail


def test_all_items_passes_when_every_element_is_complete():
    doc = {"records": [{"name": "张三"}, {"name": "李四"}, {"name": "王五"}]}
    ok, detail = check_assert(doc, {
        "path": "$.records", "op": "all_items", "sub_path": "name",
        "inner": {"op": "regex", "value": "[\\u4e00-\\u9fa5]"}})

    assert ok is True, detail


def test_all_items_supports_nested_sub_path():
    doc = {"users": [{"profile": {"email": "a@b.c"}}, {"profile": {"email": "x@y.z"}}]}
    ok, _ = check_assert(doc, {
        "path": "$.users", "op": "all_items", "sub_path": "profile.email",
        "inner": {"op": "regex", "value": "@"}})
    assert ok is True


def test_all_items_fails_on_empty_array_instead_of_being_vacuously_true():
    """空数组上「每个元素都满足」是**永真**——那正是审计里最阴的一类假信号。"""
    ok, detail = check_assert({"records": []}, {
        "path": "$.records", "op": "all_items", "sub_path": "name",
        "inner": {"op": "exists"}})

    assert ok is False
    assert "空" in detail


def test_all_items_reports_which_index_failed():
    doc = {"items": [{"seq": 1}, {"seq": 2}, {"nope": 3}]}
    ok, detail = check_assert(doc, {
        "path": "$.items", "op": "all_items", "sub_path": "seq",
        "inner": {"op": "type", "value": "number"}})

    assert ok is False
    assert "[2]" in detail, detail


# ---------- 根因 2：数值比较（抓写死的占位常量与边界） ----------

def test_gt_catches_a_placeholder_zero_timestamp():
    """multidim-03 攻击：query_time 写死 0 却匹配 number 形态。"""
    ok, detail = check_assert({"query_time": 0}, {
        "path": "$.query_time", "op": "gt", "value": 1_000_000_000_000})
    assert ok is False
    assert "1000000000000" in detail


def test_gte_is_inclusive_at_the_boundary():
    assert check_assert({"level": "A", "score": 90}, {
        "path": "$.score", "op": "gte", "value": 90})[0] is True
    assert check_assert({"score": 89}, {
        "path": "$.score", "op": "gte", "value": 90})[0] is False


def test_lt_and_lte():
    assert check_assert({"n": 4}, {"path": "$.n", "op": "lt", "value": 5})[0] is True
    assert check_assert({"n": 5}, {"path": "$.n", "op": "lte", "value": 5})[0] is True
    assert check_assert({"n": 6}, {"path": "$.n", "op": "lte", "value": 5})[0] is False


def test_comparison_ops_reject_non_numbers():
    ok, detail = check_assert({"n": "5"}, {"path": "$.n", "op": "gt", "value": 1})
    assert ok is False
    assert "数字" in detail or "string" in detail


def test_comparison_ops_reject_bool():
    """True 在 Python 里是 1——不挡住会让 `gt` 在布尔上悄悄通过。"""
    ok, _ = check_assert({"n": True}, {"path": "$.n", "op": "gt", "value": 0})
    assert ok is False


# ---------- 根因 4：顶层键集合（抓多塞字段 / 信封） ----------

def test_keys_subset_catches_a_sneaked_in_extra_field():
    """simple-01 攻击：intent 说「不要任何随机内容」，模板塞了 trace_id。"""
    doc = {"code": 0, "message": "ok", "data": {"version": "1.0.0"}, "trace_id": "abc"}
    ok, detail = check_assert(doc, {
        "path": "$", "op": "keys_subset", "value": ["code", "message", "data"]})

    assert ok is False
    assert "trace_id" in detail


def test_keys_subset_passes_with_a_subset():
    ok, _ = check_assert({"a": 1}, {"path": "$", "op": "keys_subset", "value": ["a", "b"]})
    assert ok is True


def test_keys_eq_requires_exactly_these_keys():
    assert check_assert({"a": 1, "b": 2}, {
        "path": "$", "op": "keys_eq", "value": ["a", "b"]})[0] is True
    ok, detail = check_assert({"a": 1}, {"path": "$", "op": "keys_eq", "value": ["a", "b"]})
    assert ok is False
    assert "b" in detail


# ---------- 根因 2 的数组形态：元素之间必须两两不同 ----------

def test_distinct_items_catches_five_identical_orders():
    """complex-02 攻击：5 条订单全是同一个常量对象，all_items 抓不到（每条都合法）。"""
    doc = {"orders": [{"order_id": "abcdef12", "amount": 100} for _ in range(5)]}
    ok, detail = check_assert(doc, {
        "path": "$.orders", "op": "distinct_items", "sub_path": "order_id"})

    assert ok is False
    assert "相同" in detail or "重复" in detail


def test_distinct_items_passes_when_elements_differ():
    doc = {"orders": [{"order_id": "a1"}, {"order_id": "b2"}, {"order_id": "c3"}]}
    assert check_assert(doc, {
        "path": "$.orders", "op": "distinct_items", "sub_path": "order_id"})[0] is True


def test_distinct_items_needs_at_least_two_elements():
    """单元素「两两不同」永真——必须显式失败，否则是假信号。"""
    ok, detail = check_assert({"orders": [{"id": "a"}]}, {
        "path": "$.orders", "op": "distinct_items", "sub_path": "id"})
    assert ok is False
    assert "2" in detail


def test_distinct_items_rejects_non_array():
    ok, _ = check_assert({"orders": {}}, {
        "path": "$.orders", "op": "distinct_items", "sub_path": "id"})
    assert ok is False


# ---------- 根因 5：元素多带字段（第二轮审计，7 个用例） ----------

def test_exact_items_catches_an_extra_junk_field():
    """实测攻击：每个元素多带 `"junk": 1`——`all_items` 只看指定字段，抓不到。"""
    doc = {"gifts": [{"name": "redpack", "amount": 8, "junk": "!!!"}]}
    ok, detail = check_assert(doc, {"path": "$.gifts", "op": "exact_items",
                                    "fields": ["name", "amount"]})
    assert ok is False
    assert "junk" in detail


def test_exact_items_catches_a_missing_field():
    doc = {"gifts": [{"name": "redpack"}]}
    ok, detail = check_assert(doc, {"path": "$.gifts", "op": "exact_items",
                                    "fields": ["name", "amount"]})
    assert ok is False
    assert "amount" in detail


def test_exact_items_passes_on_exact_elements():
    doc = {"gifts": [{"name": "a", "amount": 1}, {"name": "b", "amount": 2}]}
    assert check_assert(doc, {"path": "$.gifts", "op": "exact_items",
                              "fields": ["name", "amount"]})[0] is True


def test_exact_items_fails_on_empty_array():
    """空数组上「每个元素都恰好这些字段」永真——显式失败。"""
    ok, detail = check_assert({"gifts": []}, {"path": "$.gifts", "op": "exact_items",
                                              "fields": ["name"]})
    assert ok is False
    assert "空" in detail


def test_exact_items_rejects_a_non_object_element():
    ok, _ = check_assert({"gifts": [1, 2]}, {"path": "$.gifts", "op": "exact_items",
                                             "fields": ["name"]})
    assert ok is False


def test_exact_items_requires_a_non_empty_field_list():
    ok, detail = check_assert({"gifts": [{"a": 1}]}, {"path": "$.gifts", "op": "exact_items",
                                                      "fields": []})
    assert ok is False
    assert "配置错误" in detail
