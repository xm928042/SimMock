"""V2 任务状态机：唯一一份 ``status -> 允许的动作`` 表。

所有会改状态的入口（approve/run/pause/resume/retry/cancel/edit/reject/
replan_*）都先过 :func:`require_action`。集中成一张表的原因是新状态
（``replanning`` / ``awaiting_plan_confirmation``）漏接门禁时不会报错，
而是「检查期间仍能 run/approve」——这类缺陷只在评审里才被看见。

动作语义：
``approve`` 批准单步；``run`` 推进下一步执行
``edit`` 保存单步输入或整份替换计划
``reject`` 驳回单步，进入二次对话
``retry`` 重试失败步骤
``replan_confirm`` / ``replan_reject`` 确认或拒绝重排后的计划

未登记的状态一律拒绝：新增状态而忘了登记时，行为是「什么都不许做」，
不是「什么都允许」。
"""
from __future__ import annotations

from typing import Any

# 读动作（GET/列表）不经过这张表；只有 mutating 入口过门禁。
_PLAN_ACTIONS = frozenset({"approve", "run", "cancel", "edit", "retry", "reject"})
# 暂停只对「会自己往下跑」的任务有意义：queued 期间前端 continueTask 会连续
# 执行已放行的步骤，pause 让自动链在下一步之前停下（execute_next_step 取步前
# 检查 pause_requested）。awaiting_approval 是静止的人工地闸——没有正在执行
# 的东西，暂停只会把状态翻成 paused 再让你恢复（用户实拍：点了
# 没有任何效果）。
_AUTO_RUN_ACTIONS = _PLAN_ACTIONS | {"pause"}

ALLOWED_ACTIONS: dict[str, frozenset[str]] = {
    # 计划已生成但尚未进入人工审批流（预留给异步编排失败重试）。
    "draft": frozenset({"edit", "cancel"}),
    # 必须先回答澄清问题才能批准/执行（workflow 层 needs_input 双检查）；
    # 但「修改」不锁死：保存输入走 PATCH 链且不抬状态，
    # 驳回走重排对话。未回答前 approve/run/retry 仍不可用。
    "needs_clarification": frozenset({"cancel", "edit", "reject"}),
    "awaiting_approval": _PLAN_ACTIONS,
    "queued": _AUTO_RUN_ACTIONS,
    "running": frozenset({"run", "pause", "cancel"}),
    "paused": frozenset({"resume", "approve", "cancel", "edit", "retry", "reject"}),
    # blocking 只阻止 approve/run，不阻止保存。
    "blocked": frozenset({"edit", "retry", "reject", "cancel"}),
    "failed": frozenset({"approve", "retry", "cancel", "edit", "reject"}),
    # 执行结果未知（外部系统事实未确认）：只允许对账裁决、confirm_retry 或取消。
    # 读动作（view_effect）不经过本表。
    "awaiting_reconciliation": frozenset({
        "reconcile_succeeded", "reconcile_not_executed", "confirm_retry",
        "cancel",
    }),
    # 取消伴随已发生的 effect：保留债务供对账派生，不再接受推进动作。
    # 对账两动作是**收口**而不是推进：关掉它们，取消后的 ambiguous 债务就
    # 永远无法结清。confirm_retry/run/retry/
    # approve 仍然关闭——取消之后不得复活计划。
    "cancelled_with_effect": frozenset({
        "reconcile_succeeded", "reconcile_not_executed",
    }),
    "cancelling": frozenset(),
    "cancelled": frozenset(),
    "completed": frozenset(),
    # 异步重排进行中：只允许取消，其余动作等新计划落库。
    "replanning": frozenset({"cancel"}),
    # 已生成待确认的新计划：旧计划仍可读，但执行/批准必须等用户裁决。
    "awaiting_plan_confirmation": frozenset({
        "replan_confirm", "replan_reject", "cancel",
    }),
    # 两段式编排：先出执行大纲让用户二次确认，确认后才编译具体步骤；期间不可运行/审批。
    "awaiting_outline": frozenset({
        "outline_confirm", "outline_revise", "cancel",
    }),
    # 混合执行人工接力检查点：等待用户完成人工操作（如配置数据源/上传文件）后继续或跳过。
    "awaiting_checkpoint": frozenset({
        "checkpoint_continue", "checkpoint_skip", "cancel",
    }),
}


def require_action(task: Any, action: str) -> None:
    """Raise ``WorkflowError("action_not_allowed")`` unless task allows it.

    ``task`` 只要求有 ``status`` 属性，测试可以传轻量替身。

    WorkflowError 定义在 ``workflow`` 模块；这里延迟导入是为了避免
    ``workflow -> state -> workflow`` 的循环导入。
    """
    from app.services.ai_assistant.v2.workflow import WorkflowError

    allowed = ALLOWED_ACTIONS.get(task.status)
    if allowed is None or action not in allowed:
        raise WorkflowError("action_not_allowed")
