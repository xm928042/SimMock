"""step_runner http_request 防御测试：http_headers 类型归一（防 NoneType 500）。

背景（2026-08-31 排查）：JSON 列里的 http_headers 值可能是 int/bool/嵌套结构，
直接透传 httpx 会炸 TypeError 逃成 500（且 mock 主链路只捕 AppError，
异常会跳过调用日志）。_normalize_headers 统一转字符串、丢弃嵌套值。
"""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.services.step_runner import _normalize_headers


def test_normalize_headers_none_passthrough():
    assert _normalize_headers(None) is None


def test_normalize_headers_coerces_scalars():
    assert _normalize_headers({"X-A": 1, "X-B": True, "X-C": 1.5}) == {
        "X-A": "1",
        "X-B": "True",
        "X-C": "1.5",
    }


def test_normalize_headers_drops_nested_values():
    assert _normalize_headers({"X-Ok": "v", "X-Bad": {"a": 1}, "X-Null": None}) == {
        "X-Ok": "v"
    }


def test_normalize_headers_rejects_non_dict():
    with pytest.raises(AppError):
        _normalize_headers(["X-A"])
