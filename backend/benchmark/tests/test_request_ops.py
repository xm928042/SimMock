"""`eq_request` / `contains_request`：把「回显 / 拼接请求里的值」写成断言。

第二轮审计的根因 2：探针上下文太少时，「**按探针值查表**」的模板能拿满分——
它不实现回显，只把「输入→输出」对写死：

    {"order_no": "${'A20260831001' if request.json['orderNo'] == 'A20260831001' else 'B-999'}"}

加第三个探针能挡住这一条攻击，但对手再加一条查表项就绕过了。
正解是**直接断言「输出等于请求里的那个值」**——查表天然过不了。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import check_assert  # noqa: E402

CTX = {"method": "POST", "path": "/x", "headers": {"X-Token": "t1"},
       "query": {"action": "delete"},
       "body": {"orderNo": "A20260831001", "username": "tom123", "email": "tom123@example.com"}}


def test_eq_request_passes_when_the_output_echoes_the_request():
    ok, _ = check_assert({"order_no": "A20260831001"},
                         {"path": "$.order_no", "op": "eq_request",
                          "ctx_path": "$.body.orderNo"}, ctx=CTX)
    assert ok is True


def test_eq_request_catches_a_lookup_table_that_only_handles_known_values():
    """查表模板对**未知**取值会返回兜底常量——这条断言直接抓住。"""
    ok, detail = check_assert({"order_no": "B-999"},
                              {"path": "$.order_no", "op": "eq_request",
                               "ctx_path": "$.body.orderNo"}, ctx=CTX)
    assert ok is False
    assert "A20260831001" in detail


def test_eq_request_works_on_dicts_and_lists():
    ok, _ = check_assert({"labels": {"a": 1}},
                         {"path": "$.labels", "op": "eq_request", "ctx_path": "$.body.labels"},
                         ctx={"body": {"labels": {"a": 1}}})
    assert ok is True
    ok2, _ = check_assert({"labels": {"a": 2}},
                          {"path": "$.labels", "op": "eq_request", "ctx_path": "$.body.labels"},
                          ctx={"body": {"labels": {"a": 1}}})
    assert ok2 is False


def test_contains_request_catches_a_hardcoded_concatenation():
    """multidim-01 的攻击：welcome 硬编码两条成品串，毫无拼接。"""
    ok, detail = check_assert({"welcome": "welcome, amy! mail to amy@x.io"},
                              {"path": "$.welcome", "op": "contains_request",
                               "ctx_path": "$.body.username"}, ctx=CTX)
    assert ok is False
    assert "tom123" in detail


def test_contains_request_passes_on_a_real_concatenation():
    ok, _ = check_assert({"welcome": "welcome, tom123! mail to tom123@example.com"},
                         {"path": "$.welcome", "op": "contains_request",
                          "ctx_path": "$.body.username"}, ctx=CTX)
    assert ok is True


def test_contains_request_only_for_strings():
    ok, _ = check_assert({"welcome": 123},
                         {"path": "$.welcome", "op": "contains_request",
                          "ctx_path": "$.body.username"}, ctx=CTX)
    assert ok is False


def test_missing_ctx_is_a_config_error_not_a_pass():
    """没传请求上下文时**不能**静默通过——那会让断言形同虚设。"""
    ok, detail = check_assert({"order_no": "x"},
                              {"path": "$.order_no", "op": "eq_request",
                               "ctx_path": "$.body.orderNo"}, ctx=None)
    assert ok is False
    assert "配置错误" in detail


def test_bad_ctx_path_is_a_config_error():
    ok, detail = check_assert({"order_no": "x"},
                              {"path": "$.order_no", "op": "eq_request",
                               "ctx_path": "$.nope.deep"}, ctx=CTX)
    assert ok is False
    assert "配置错误" in detail or "取值失败" in detail


def test_ctx_path_missing_is_a_config_error():
    ok, detail = check_assert({"order_no": "x"},
                              {"path": "$.order_no", "op": "eq_request"}, ctx=CTX)
    assert ok is False
    assert "配置错误" in detail
