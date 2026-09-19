"""matches 正则落库校验 + 运行时输入上限（R2 红队 D1）。

- 非法正则 → ValueError（路由层转 422）
- 灾难性回溯模式 → ValueError（0.5s 试跑预算，工作线程）
- 超长 pattern（>500）→ ValueError
- 运行时 matches 仅看输入前 64KB（防漏网模式被匿名请求利用）
"""
from __future__ import annotations

import time

import pytest

from app.services.mock_router import _check_condition, validate_match_regexes


def test_invalid_regex_rejected():
    with pytest.raises(ValueError, match="非法"):
        validate_match_regexes({"X-Foo": {"operator": "matches", "value": "([a-z"}})


def test_catastrophic_pattern_rejected():
    t0 = time.monotonic()
    with pytest.raises(ValueError, match="回溯"):
        validate_match_regexes({"X-Foo": {"operator": "matches", "value": "(a+)+$"}})
    dt = time.monotonic() - t0
    # 上下界双断言： genuine 试跑超时（非子进程瞬时启动失败的假阴转假阳），且校验本身有界
    assert 1.0 < dt < 8, f"试跑耗时异常：{dt:.2f}s"


def test_evil_nested_quantifier_rejected():
    with pytest.raises(ValueError):
        validate_match_regexes({"q": {"operator": "matches", "value": "(a|aa)+$"}})


def test_legit_patterns_pass():
    validate_match_regexes(
        {"X-Id": {"operator": "matches", "value": r"^\d+$"}},
        {"q": {"operator": "matches", "value": r"^[\w.-]+@[\w-]+\.\w+$"}},
        {"H": {"operator": "equalTo", "value": "([a-z"}},  # 非 matches 不校验
        None,
        {},
    )


def test_long_pattern_rejected():
    with pytest.raises(ValueError, match="超长"):
        validate_match_regexes({"X-Foo": {"operator": "matches", "value": "a" * 501}})


def test_runtime_input_capped():
    # 64KB 截断是纵深防线（主防线在落库校验）：超长输入按前缀判定
    # ^a{100000}$ 在完整 100000 个 a 上本应命中，截断后以前 65536 为准 → 不命中，但必须有界
    big = "a" * 100000
    t0 = time.monotonic()
    r = _check_condition(big, "matches", "^a{100000}$", False)
    assert time.monotonic() - t0 < 5
    assert r is False
