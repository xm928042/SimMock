"""M17 延迟策略单元测试。

聚焦 _resolve_delay_ms 工具函数：每种策略给出预期延迟范围。
"""
from types import SimpleNamespace
import random

import pytest

from app.routers.mock import _resolve_delay_ms


def _ex(**kwargs) -> SimpleNamespace:
    """构造一个 example 替身（只关心延迟字段，不需要真 ORM 对象）。"""
    defaults = dict(
        delay_strategy="none",
        delay_min=None,
        delay_max=None,
        response_delay=0,
    )
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_delay_none_returns_zero():
    assert _resolve_delay_ms(_ex(delay_strategy="none")) == 0


def test_delay_fixed_uses_delay_min():
    assert _resolve_delay_ms(_ex(delay_strategy="fixed", delay_min=250)) == 250


def test_delay_fixed_falls_back_to_response_delay_for_old_data():
    """老数据：strategy 缺失 + response_delay=300 → 兜底使用 300。"""
    ex = SimpleNamespace(
        delay_strategy=None, delay_min=None, delay_max=None, response_delay=300
    )
    assert _resolve_delay_ms(ex) == 300


def test_delay_random_max_in_range(monkeypatch):
    """random_max：[0, delay_max] 均匀随机；多次采样应都落在范围内。"""
    ex = _ex(delay_strategy="random_max", delay_max=500)
    for _ in range(50):
        v = _resolve_delay_ms(ex)
        assert 0 <= v <= 500


def test_delay_random_range_in_range():
    ex = _ex(delay_strategy="random_range", delay_min=100, delay_max=200)
    for _ in range(50):
        v = _resolve_delay_ms(ex)
        assert 100 <= v <= 200


def test_delay_random_range_swaps_when_min_gt_max():
    """容错：用户提供 min>max 时不应崩，应自动 swap 后取范围。"""
    ex = _ex(delay_strategy="random_range", delay_min=300, delay_max=100)
    v = _resolve_delay_ms(ex)
    assert 100 <= v <= 300


def test_delay_weak_network_default_range():
    """weak_network 不传 min/max 时应用预设 800~3000。"""
    ex = _ex(delay_strategy="weak_network")
    for _ in range(50):
        v = _resolve_delay_ms(ex)
        assert 800 <= v <= 3000


def test_delay_weak_network_custom_range():
    """weak_network 也允许覆盖预设。"""
    ex = _ex(delay_strategy="weak_network", delay_min=200, delay_max=500)
    for _ in range(30):
        v = _resolve_delay_ms(ex)
        assert 200 <= v <= 500


def test_delay_unknown_strategy_falls_back_to_response_delay():
    """未知策略时使用兼容字段 response_delay。"""
    ex = _ex(delay_strategy="🤔unknown", response_delay=42)
    assert _resolve_delay_ms(ex) == 42
