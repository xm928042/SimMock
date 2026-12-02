"""模板渲染预算（全局超时）测试。

验证：默认预算内正常渲染不误伤；超预算抛 render_timeout（协作式 deadline）。
"""

from __future__ import annotations

import json

import pytest

import app.template.budget as budget
from app.template import render_json
from app.template.budget import begin_render, check_budget, end_render
from app.template.errors import TemplateRenderError


def test_normal_render_within_budget():
    """默认预算下正常渲染不受影响。"""
    out = render_json('{"x": 1, "y": "hi"}', {})
    assert json.loads(out) == {"x": 1, "y": "hi"}


def test_check_budget_after_deadline_raises():
    """递归/循环检查点超过 deadline 抛 render_timeout。"""
    begin_render()
    try:
        budget._TLS.budget_stack[-1] -= 5  # 标记预算已过 5s
        with pytest.raises(TemplateRenderError) as ei:
            check_budget()
        assert ei.value.code == "render_timeout"
    finally:
        end_render()


def test_render_initial_budget_expired_raises(monkeypatch):
    """预算初始即过期（负预算）→ 渲染首个检查点即抛，验证全局超时真实生效。"""
    monkeypatch.setattr(budget, "_RENDER_BUDGET_MS", -50)
    with pytest.raises(TemplateRenderError) as ei:
        render_json('{"a": 1}', {})
    assert ei.value.code == "render_timeout"


def test_nested_render_restores_outer_budget(monkeypatch):
    """嵌套渲染结束后恢复外层预算——end_render 弹栈正确。"""
    monkeypatch.setattr(budget, "_RENDER_BUDGET_MS", 10000)
    begin_render()
    try:
        render_json('{"inner": "ok"}', {})  # 内层 begin/end
        # 外层预算仍在栈上，未超时
        assert budget._TLS.budget_stack  # 外层尚未弹出
        check_budget()
    finally:
        end_render()