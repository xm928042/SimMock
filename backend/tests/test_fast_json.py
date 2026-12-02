"""FastJSONResponse（orjson 加速 + 标准库回退）单元测试。"""

from __future__ import annotations

import decimal

from fastapi.responses import JSONResponse

from app.main import app
from app.utils.fast_json import FastJSONResponse


def test_app_uses_fast_json_response_as_default():
    assert app.router.default_response_class is FastJSONResponse


def test_fast_json_response_matches_starlette_byte_for_byte():
    payload = {
        "ok": True,
        "message": "项目列表获取成功",
        "items": [
            {"id": 1, "name": "订单中心", "ratio": 0.25, "tags": ["a", "中文"], "empty": None},
            {"id": 2, "name": "支付网关", "ratio": -1.5, "tags": [], "nested": {"k": False}},
        ],
    }
    expected = JSONResponse(content=payload).body
    actual = FastJSONResponse(content=payload).body
    assert actual == expected


def test_fast_json_response_falls_back_on_large_int_and_decimal():
    # 超过 64 位整数：orjson 抛 TypeError，必须透明回退到标准 JSONResponse
    huge_int_payload = {"big": 10**30, "label": "超大整数"}
    assert FastJSONResponse(content=huge_int_payload).body == JSONResponse(content=huge_int_payload).body

    # 非 str 键（int key）：OPT_NON_STR_KEYS 能直接序列化为字符串键，等价标准 json.dumps
    int_key_payload = {1: "one", "中文": 2}
    assert FastJSONResponse(content=int_key_payload).body == JSONResponse(content=int_key_payload).body

    # 未注册自定义/Decimal 类型：orjson 抛 TypeError，回退后仍按标准规则报错而不是静默丢数据
    import pytest

    with pytest.raises(TypeError):
        FastJSONResponse(content={"d": decimal.Decimal("1.23")})
