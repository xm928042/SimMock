"""AI 工作流步骤执行上下文。

作用：把「当前正在执行哪个 step」放进 ``ContextVar``，让平台写工具里的
``write_audit`` 无需逐处传参就能把行挂到 ``ai_step_id`` 上。

为什么用 contextvar 而不是给 executor 加参数：V2 的平台写执行器是
``build_registry`` 里的闭包，签名统一为 ``(validated) -> dict``；改签名会
牵动 17 个工具与所有直接调用 executor 的测试。绑定点在
``execute_next_step``，工具侧保持零改动。

口径：
行归因是**执行**，不是审批凭证；``auto`` 档没有用户批准事件，
  只能靠 ``ai_step_id`` 反查步骤；
只包住 executor 调用，不包 plan/approve/轮询请求，避免无关被误挂。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator


@dataclass(frozen=True)
class StepExecutionContext:
    task_id: int
    step_id: int
    step_key: str
    user_id: int
    actor_username: str | None = None


_CURRENT: ContextVar[StepExecutionContext | None] = ContextVar(
    "ai_workflow_step_context", default=None,
)


def current_step_context() -> StepExecutionContext | None:
    """返回当前绑定的步骤上下文；不在 executor 调用栈内时为 None。"""
    return _CURRENT.get()


@contextmanager
def bind_step_context(
    step: Any, *, user_id: int, actor_username: str | None = None,
) -> Iterator[StepExecutionContext]:
    """在 ``with`` 范围内把 ``step`` 绑定为当前执行步骤。

    ``step`` 只需有 ``task_id`` / ``id`` / ``step_key`` 三个属性，因此测试可以
    传轻量替身；``user_id`` 必须显式传（step 行本身不存 user，零外键契约下
    也不去反查 task），避免在工具层偷偷查库。
    """
    context = StepExecutionContext(
        task_id=int(step.task_id),
        step_id=int(step.id),
        step_key=str(step.step_key),
        user_id=int(user_id),
        actor_username=actor_username,
    )
    token = _CURRENT.set(context)
    try:
        yield context
    finally:
        _CURRENT.reset(token)


@contextmanager
def bind_step_actor(actor_username: str | None) -> Iterator[StepExecutionContext | None]:
    """在已有步骤上下文内补充操作者用户名（供 ``api.try_send`` 归因调用日志）。"""
    current = _CURRENT.get()
    if current is None or not actor_username:
        yield current
        return
    updated = StepExecutionContext(
        task_id=current.task_id,
        step_id=current.step_id,
        step_key=current.step_key,
        user_id=current.user_id,
        actor_username=str(actor_username)[:50],
    )
    token = _CURRENT.set(updated)
    try:
        yield updated
    finally:
        _CURRENT.reset(token)
