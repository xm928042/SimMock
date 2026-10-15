"""第五轮审计：形态断言比 intent 松 + 「按需求算出来」无法验证。

三类：
- `max_decimals`：`between`/`num_kind` 都不查**小数位数**（intent 说「两位小数」）
- `hash_of_request`：`distinct` 会被**随机值**恰好满足——随机 hex 既满足 32 位形态、
  又满足「换 orderId 后不同」，但它与 orderId 无关。要验证「用 X 算 md5」只能**真去算**。
- 探针多样性：没被「为假」探针踩过的条件，实现可以写死或写反。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import check_assert  # noqa: E402

CTX = {"method": "GET", "path": "/orders/ORD-77",
       "path_params": {"orderId": "ORD-77"}}


# ---------------- max_decimals ----------------

def test_max_decimals_catches_too_many_decimal_places():
    """intent 说「两位小数」，模型写 `random_float(0,10000,6)`。"""
    ok, detail = check_assert({"balance": 1234.567891},
                              {"path": "$.balance", "op": "max_decimals", "value": 2})
    assert ok is False
    assert "2" in detail


def test_max_decimals_passes_on_two_places():
    assert check_assert({"b": 1234.56},
                        {"path": "$.b", "op": "max_decimals", "value": 2})[0] is True


def test_max_decimals_passes_on_a_whole_number():
    """整数值（5000.0）用两位小数表示得出来——不算违规。"""
    assert check_assert({"b": 5000.0},
                        {"path": "$.b", "op": "max_decimals", "value": 2})[0] is True


def test_max_decimals_rejects_non_numbers_and_bad_config():
    assert check_assert({"b": "1.23"}, {"path": "$.b", "op": "max_decimals", "value": 2})[0] is False
    ok, detail = check_assert({"b": 1.2}, {"path": "$.b", "op": "max_decimals", "value": -1})
    assert ok is False and "配置错误" in detail


# ---------------- hash_of_request ----------------

def test_hash_of_request_catches_random_hex_pretending_to_be_md5():
    """随机 32 位 hex 满足形态、也满足跨探针 distinct，但与 orderId 无关。"""
    ok, detail = check_assert({"verify_code": "a88c38ca24e9b64e581a29e91efbddd3"},
                              {"path": "$.verify_code", "op": "hash_of_request",
                               "ctx_path": "$.path_params.orderId", "algo": "md5"}, ctx=CTX)
    assert ok is False


def test_hash_of_request_passes_on_the_real_md5():
    import hashlib

    real = hashlib.md5(b"ORD-77").hexdigest()
    assert check_assert({"verify_code": real},
                        {"path": "$.verify_code", "op": "hash_of_request",
                         "ctx_path": "$.path_params.orderId", "algo": "md5"}, ctx=CTX)[0] is True


def test_hash_of_request_supports_sha256_and_requires_a_known_algo():
    import hashlib

    real = hashlib.sha256(b"ORD-77").hexdigest()
    assert check_assert({"c": real}, {"path": "$.c", "op": "hash_of_request",
                                      "ctx_path": "$.path_params.orderId",
                                      "algo": "sha256"}, ctx=CTX)[0] is True
    ok, detail = check_assert({"c": real}, {"path": "$.c", "op": "hash_of_request",
                                            "ctx_path": "$.path_params.orderId",
                                            "algo": "crc32"}, ctx=CTX)
    assert ok is False and "配置错误" in detail


def test_hash_of_request_needs_ctx_and_ctx_path():
    ok, _ = check_assert({"c": "x"}, {"path": "$.c", "op": "hash_of_request",
                                      "ctx_path": "$.q", "algo": "md5"}, ctx=None)
    assert ok is False
    ok2, detail = check_assert({"c": "x"}, {"path": "$.c", "op": "hash_of_request",
                                            "algo": "md5"}, ctx=CTX)
    assert ok2 is False and "配置错误" in detail
