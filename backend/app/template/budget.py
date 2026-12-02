"""渲染预算：wall-clock deadline，防止单次模板渲染无限卡死。

背景：Python 单事件循环无法中断 CPU 忙循环；signal(SIGALRM) 仅主线程可用，
而模板渲染在 FastAPI 线程池/worker 线程执行。故采用协作式 deadline——
渲染入口设 thread-local 预算，递归/循环检查点逐处核对，超时抛 render_timeout。

配合既有护栏：repeat 上限（10000）、递归深度上限（100）、网络内置函数自带
timeout —— 三者把"单步最长时长"限界，本预算把"总时长"限界，二者互补。

线程安全：thread-local stack，嵌套渲染各自压栈，互不串扰。
"""

from __future__ import annotations

import threading
import time

from app.template.errors import TemplateRenderError

# 单次渲染总预算（毫秒）。超出抛 render_timeout。
_RENDER_BUDGET_MS = 5000

_TLS = threading.local()


def begin_render() -> None:
    """当前线程压入一层渲染预算；支持嵌套（内层结束后恢复外层）。"""
    stack = getattr(_TLS, "budget_stack", None)
    if stack is None:
        stack = _TLS.budget_stack = []
    stack.append(time.monotonic() + _RENDER_BUDGET_MS / 1000.0)


def end_render() -> None:
    """弹出一层渲染预算（渲染结束 finally 中调用）。"""
    stack = getattr(_TLS, "budget_stack", None)
    if stack:
        stack.pop()


def check_budget() -> None:
    """渲染检查点；已超预算时抛 render_timeout。"""
    stack = getattr(_TLS, "budget_stack", None)
    if not stack:
        return
    if time.monotonic() > stack[-1]:
        raise TemplateRenderError(
            "render_timeout", f"模板渲染超过预算 {_RENDER_BUDGET_MS}ms",
            message_en=(
                f"Template rendering exceeded the budget of {_RENDER_BUDGET_MS}ms"
            ),
        )