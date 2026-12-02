"""对账服务：人工裁决外部 effect 的最终事实。

``reconcile_succeeded``：证据必填；effect → ``reconciled_succeeded``；只有该步骤
  所有 ordinal 都 known 才完成步骤；没有捕获输出时标 ``completed_unverified``
  （下游 $ref 不可用）。部分 ordinal 失败时步骤落 ``failed`` + 明确剩余风险。
``reconcile_not_executed``：**只记录结论与证据**，effect →
  ``reconciled_not_executed``，步骤与任务保持 ``awaiting_reconciliation``；
  本函数**不分配新代**，重发必须走 ``confirm_retry``。
``confirm_retry``：包装 workflow 的唯一 generation 分配入口，
  只负责授权与处理人归属；七步语义全部复用 ``workflow.confirm_retry``。

授权三选一（§7.5.1）：authorizing user / 项目写角色 / 平台管理员。只读、跨用户、
权限已撤销一律拒绝并写 ``reconcile_denied`` 后抛 ``ai_permission_denied``。

``AuditLog.action`` 是 String(20)：``reconcile_not_executed``（22 字符）放不进去，
非执行结论的动作固定写 ``reconcile_not_exec``（17），完整结论在
``snapshot_after.conclusion`` 里。
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import can_write_project, refresh_actor_current
from app.services.project_locks import lock_project_shared
from app.models.ai_effect import AIWorkflowEffect, AIWorkflowEffectGeneration
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.audit_log import AuditLog
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant import observability as obs
from app.services.ai_assistant.permissions import PERMISSION_DENIED_ERROR_CODE
from app.services.ai_assistant.v2 import workflow
from app.services.ai_assistant.v2.effects import (
    lock_effect_row,
    lock_effect_scope,
    lock_step_row,
    lock_task_row,
)
from app.services.ai_assistant.v2.enums import RECONCILE_KINDS
from app.services.ai_assistant.v2.state import require_action

EVIDENCE_MAX_LENGTH = 2000

ACTION_SUCCEEDED = "reconcile_succeeded"
ACTION_NOT_EXECUTED = "reconcile_not_exec"
ACTION_DENIED = "reconcile_denied"
ACTION_RETRY_ACTOR = "confirm_retry_actor"

CONCLUDED_EFFECT_STATES = frozenset({
    "reconciled_succeeded", "reconciled_not_executed",
})

#: 结果已确定的状态（含旧调用失败/废弃）；其余（prepared/dispatched/ambiguous）
#: 仍算 unresolved，步骤必须留在 awaiting_reconciliation。
KNOWN_EFFECT_STATES = frozenset({
    "succeeded", "reconciled_succeeded", "failed_known",
    "reconciled_not_executed", "abandoned",
})

SUCCEEDED_EFFECT_STATES = frozenset({"succeeded", "reconciled_succeeded"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _error(code: str, detail: str | None = None) -> workflow.WorkflowError:
    return workflow.WorkflowError(code, detail)


def _normalize_evidence(evidence: Any) -> str:
    text = evidence.strip() if isinstance(evidence, str) else ""
    if not text:
        raise _error("reconcile_evidence_required", "对账必须提供核实证据")
    if len(text) > EVIDENCE_MAX_LENGTH:
        raise _error(
            "reconcile_evidence_too_long",
            f"证据最多 {EVIDENCE_MAX_LENGTH} 字符",
        )
    return text


async def _load_task(session: AsyncSession, task_id: int | None) -> AIWorkflowTask:
    if task_id is None:
        raise _error("task_not_found")
    task = (await session.execute(
        select(AIWorkflowTask)
        .where(AIWorkflowTask.id == task_id)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if task is None:
        raise _error("task_not_found")
    return task


async def _load_effect(
    session: AsyncSession, *, task_id: int, effect_id: int,
) -> AIWorkflowEffect:
    effect = (await session.execute(
        select(AIWorkflowEffect)
        .where(AIWorkflowEffect.id == effect_id)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if effect is None or effect.task_id != task_id:
        raise _error("effect_not_found")
    return effect


def _write_audit(
    session: AsyncSession, *, task: AIWorkflowTask, effect: AIWorkflowEffect,
    actor: User | None, action: str,
    snapshot_before: dict[str, Any] | None = None,
    snapshot_after: dict[str, Any] | None = None,
) -> None:
    actor_id = getattr(actor, "id", None)
    username = getattr(actor, "username", None) or (
        str(actor_id) if actor_id is not None else "anonymous"
    )
    session.add(AuditLog(
        project_id=getattr(task, "project_id", None),
        user_id=actor_id if isinstance(actor_id, int) else None,
        username=str(username)[:50],
        # 里只存了 effect 身份；append-only 的 effect 行才是状态事实源。
        action=action,
        resource_type="ai_effect",
        resource_id=effect.id,
        resource_name=(effect.effect_identity or "")[:200],
        snapshot_before=snapshot_before,
        snapshot_after=snapshot_after,
    ))


async def _actor_can_reconcile(
    session: AsyncSession, *, task: AIWorkflowTask, actor: User | None,
) -> bool:
    """authorizing user / 项目写角色 / 平台管理员三选一（持锁后刷新身份，拦截禁用/被移出成员）。"""
    if actor is None:
        return False
    if task.project_id is None:
        # 无项目归属的任务没有 Project 锁可持；仍需刷新当前身份（防已删/禁用）。
        fresh = await refresh_actor_current(session, actor)
        if fresh is None:
            return False
        return (
            int(fresh.id) == int(task.user_id)
            or bool(getattr(fresh, "is_admin", False))
        )
    # 项目角色分支（含原任务发起人）：先取 Project S 并持有到调用方提交
    # effect/generation 变更，等待锁期间成员被移除/降级、账号禁用、管理员降权均可见。
    # 锁序：Project → User → Task → Step/Effect。
    if not await lock_project_shared(session, task.project_id):
        return False
    fresh = await refresh_actor_current(session, actor)
    if fresh is None:
        return False
    if bool(getattr(fresh, "is_admin", False)):
        return True
    project = (await session.execute(
        select(Project).where(Project.id == task.project_id)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if project is not None:
        # 与项目写入口共用同一判据（owner 或 role != viewer 的成员）。
        return await can_write_project(session, project, fresh, current=True)
    return False


async def _authorize(
    session: AsyncSession, *, task: AIWorkflowTask, effect: AIWorkflowEffect,
    actor: User | None, action: str,
    conclusion: str | None = None, reason: str | None = None,
) -> None:
    if await _actor_can_reconcile(session, task=task, actor=actor):
        return
    _write_audit(
        session, task=task, effect=effect, actor=actor, action=ACTION_DENIED,
        snapshot_before={
            "task_id": task.id,
            "step_key": effect.step_key,
            "effect_ordinal": effect.effect_ordinal,
            "requested_action": action,
            "conclusion": conclusion,
            "reason": reason,
            "actor_id": getattr(actor, "id", None),
        },
    )
    # 拒绝也必须留下痕迹：先提交再抛，否则随请求回滚一起丢失。
    await session.commit()
    obs.incr(obs.GRANT_DENIED, labels={"capability": "ai_effect"})
    obs.log_event(
        "grant_denied", level=logging.WARNING, task_id=task.id,
        conversation_id=task.conversation_id, step_key=effect.step_key,
        effect_id=effect.id, capability="ai_effect", action=action,
        reason="reconcile_forbidden",
    )
    raise _error(PERMISSION_DENIED_ERROR_CODE, "无权处理该任务的对账")


async def _slot_latest_states(
    session: AsyncSession, *, task_id: int, step_key: str,
) -> dict[int, str]:
    """每个 ordinal 的**最新** effect 状态（按 generation, id 取最大）。

    同一 slot 可能同时存在旧的 abandoned 行与新代 prepared/succeeded 行；
    「步骤是否 all known」必须看最新一行，不能把历史失败行算进去。
    """
    rows = (await session.execute(
        select(
            AIWorkflowEffect.effect_ordinal,
            AIWorkflowEffect.generation,
            AIWorkflowEffect.id,
            AIWorkflowEffect.state,
        ).where(
            AIWorkflowEffect.task_id == task_id,
            AIWorkflowEffect.step_key == step_key,
        ).order_by(AIWorkflowEffect.id.asc())
        .with_for_update()
    )).all()
    latest: dict[int, tuple[int, int, str]] = {}
    for ordinal, generation, effect_id, state in rows:
        rank = (int(generation or 0), int(effect_id))
        current = latest.get(int(ordinal))
        if current is None or rank > (current[0], current[1]):
            latest[int(ordinal)] = (rank[0], rank[1], str(state))
    return {ordinal: value[2] for ordinal, value in latest.items()}


async def _sync_task_status(
    session: AsyncSession, task: AIWorkflowTask, *, now: datetime,
) -> None:
    """按步骤行收敛任务状态；优先级与 execute_next_step 收尾一致。"""
    steps = list((await session.execute(
        select(AIWorkflowStep)
        .where(AIWorkflowStep.task_id == task.id)
        .order_by(AIWorkflowStep.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalars().all())
    if any(step.status == "awaiting_approval" for step in steps):
        status = "awaiting_approval"
    elif any(step.status == "awaiting_reconciliation" for step in steps):
        status = "awaiting_reconciliation"
    elif any(step.status == "pending" for step in steps):
        status = "queued"
    elif any(step.status == "failed" for step in steps):
        status = "failed"
    elif any(step.status == "blocked" for step in steps):
        status = "blocked"
    elif steps and all(step.status == "completed" for step in steps):
        status = "completed"
    else:
        status = "queued"
    task.status = status
    if status == "completed":
        task.completed_at = now


async def _apply_succeeded_step_conclusion(
    session: AsyncSession, *, task: AIWorkflowTask, effect: AIWorkflowEffect,
    now: datetime,
) -> None:
    """reconcile_succeeded 之后推进步骤结论（§7.5）。

    - 还有 unresolved ordinal → 步骤保持 awaiting_reconciliation；
    - 全部 known 且全部成功 → completed + ``completed_unverified``（输出缺失）；
    - 全部 known 但含失败/未执行 → failed + ``effect_partial_success``，
      剩余风险交给卡片展示，绝不假装整步成功。
    """
    states = await _slot_latest_states(
        session, task_id=task.id, step_key=effect.step_key,
    )
    if not states or any(
        state not in KNOWN_EFFECT_STATES for state in states.values()
    ):
        await _sync_task_status(session, task, now=now)
        return

    step = (await session.execute(
        select(AIWorkflowStep)
        .where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == effect.step_key,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    # 已取消/已完成的步骤不允许被对账复活：只收敛任务状态。
    if step is None or step.status != "awaiting_reconciliation":
        await _sync_task_status(session, task, now=now)
        return

    step.finished_at = now
    if all(state in SUCCEEDED_EFFECT_STATES for state in states.values()):
        step.status = "completed"
        # 没有捕获外部输出：要求标 completed_unverified。error_code
        # 是机器可读标记（completed 步骤不展示错误文案），下游 $ref 因此没有
        # 可信输出可用。
        step.error_code = "completed_unverified"
        step.error_detail = {
            "code": "completed_unverified",
            "message": "外部结果已人工确认，但平台没有捕获输出；依赖此步骤输出的后续步骤不可用。",
            "message_en": (
                "The external result was confirmed manually, but no output "
                "was captured, so downstream steps cannot reference it."
            ),
        }
    else:
        step.status = "failed"
        step.error_code = "effect_partial_success"
        step.error_detail = {
            "code": "effect_partial_success",
            "message": "部分外部调用未成功，剩余风险需人工核实后再决定是否重试。",
            "message_en": (
                "Some external calls did not succeed; verify the remaining "
                "risk before retrying."
            ),
        }
    await _sync_task_status(session, task, now=now)


async def _reconcile(
    session: AsyncSession, *, effect: AIWorkflowEffect, actor: User | None,
    evidence: Any, conclusion: str,
) -> AIWorkflowEffect:
    text = _normalize_evidence(evidence)
    effect = await _load_effect(
        session, task_id=effect.task_id, effect_id=effect.id,
    )
    task = await _load_task(session, effect.task_id)
    action = "reconcile_succeeded" if conclusion == "succeeded" else \
        "reconcile_not_executed"
    await _authorize(
        session, task=task, effect=effect, actor=actor,
        action=action, conclusion=conclusion,
    )
    # 「二次 reconcile」必须报更精确的 typed error：第一次成功后任务通常已
    # completed，先过 require_action 会把结论错误地变成 action_not_allowed。
    if effect.state in CONCLUDED_EFFECT_STATES:
        raise _error(
            "effect_already_reconciled", f"effect 已是 {effect.state}",
        )
    require_action(task, action)

    now = _now()
    await lock_task_row(session, task.id)
    # 锁内重读并在锁内再判一次（P1-1）：并发取消可能在上面预检查之后提交。
    # 必须是**加锁读**（current read）而不是普通 SELECT + populate_existing：
    # 默认 REPEATABLE READ 下普通 SELECT 仍读事务快照，看不到并发提交的取消。
    # 取到最新行后重判动作：预检查时还是 awaiting_reconciliation、锁内已变成
    # cancelled_with_effect 的任务，对账仍然允许（收口债务），但下面不得再
    # 推进步骤/任务状态。
    task = (await session.execute(
        select(AIWorkflowTask)
        .where(AIWorkflowTask.id == task.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    require_action(task, action)
    cancelled_with_effect = task.status == "cancelled_with_effect"
    await lock_step_row(session, task.id, effect.step_key)
    async with lock_effect_scope(
        session, user_id=effect.user_id, scope_key=effect.effect_scope_key,
    ):
        await lock_effect_row(session, effect.id)
        fresh = (await session.execute(
            select(AIWorkflowEffect)
            .where(AIWorkflowEffect.id == effect.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )).scalar_one()
        if fresh.state in CONCLUDED_EFFECT_STATES:
            raise _error(
                "effect_already_reconciled", f"effect 已是 {fresh.state}",
            )
        # succeeded 只接受 ambiguous：dispatched 必须等恢复扫描转 ambiguous
        # （§7.4「等 deadline + grace 后对账」，绝不抢跑）。not_executed 额外
        # 接受 prepared——commit_outcome_unknown 分支里 effect 可能仍是 prepared。
        allowed = (
            {"ambiguous"} if conclusion == "succeeded"
            else {"prepared", "ambiguous"}
        )
        if fresh.state not in allowed:
            raise _error(
                "reconcile_invalid_state",
                f"{conclusion} 不能用于 {fresh.state} 的 effect",
            )
        target_state = (
            "reconciled_succeeded" if conclusion == "succeeded"
            else "reconciled_not_executed"
        )
        result = await session.execute(
            update(AIWorkflowEffect).where(
                AIWorkflowEffect.id == fresh.id,
                AIWorkflowEffect.state == fresh.state,
            ).values(
                state=target_state,
                # 行上的 reconcile_kind 描述**为什么进入对账**（§7.3 三值）；
                # 结论本身由 state 承担，不能把 reconcile_not_executed 写进该列。
                reconcile_kind="unknown_result",
                finished_at=now,
            )
        )
        if result.rowcount != 1:
            await session.rollback()
            raise _error("effect_already_reconciled", "effect 状态已被并发改写")
        _write_audit(
            session, task=task, effect=fresh, actor=actor,
            action=(
                ACTION_SUCCEEDED if conclusion == "succeeded"
                else ACTION_NOT_EXECUTED
            ),
            snapshot_before={
                "task_id": task.id,
                "step_key": fresh.step_key,
                "effect_ordinal": fresh.effect_ordinal,
                "generation": fresh.generation,
                "previous_state": fresh.state,
                "reconcile_kind": "unknown_result",
            },
            snapshot_after={
                "conclusion": conclusion,
                "evidence": text,
                "state": target_state,
                "handled_by": getattr(actor, "id", None),
            },
        )
        # 取消后的对账只结清 effect 债务：任务/步骤一律不动（不复活计划）。
        # 取消分支连 _sync_task_status 都不能调——它会按步骤行把任务改写成
        # queued/completed，等于绕过取消。
        if conclusion == "succeeded" and not cancelled_with_effect:
            await _apply_succeeded_step_conclusion(
                session, task=task, effect=fresh, now=now,
            )
        # not_executed：只记录结论；步骤/任务保持 awaiting_reconciliation，
        # 新代分配由 confirm_retry 单独完成（§7.5）。

    await session.commit()
    await session.refresh(fresh)
    return fresh


async def reconcile_succeeded(
    session: AsyncSession, *, effect: AIWorkflowEffect, actor: User | None,
    evidence: str,
) -> AIWorkflowEffect:
    reconciled = await _reconcile(
        session, effect=effect, actor=actor, evidence=evidence,
        conclusion="succeeded",
    )
    obs.incr(obs.RECONCILED_SUCCEEDED)
    obs.log_event(
        "reconciled_succeeded", task_id=reconciled.task_id,
        conversation_id=reconciled.conversation_id,
        step_key=reconciled.step_key, effect_id=reconciled.id,
        actor_id=getattr(actor, "id", None),
    )
    return reconciled


async def reconcile_not_executed(
    session: AsyncSession, *, effect: AIWorkflowEffect, actor: User | None,
    evidence: str,
) -> AIWorkflowEffect:
    reconciled = await _reconcile(
        session, effect=effect, actor=actor, evidence=evidence,
        conclusion="not_executed",
    )
    obs.incr(obs.RECONCILED_NOT_EXECUTED)
    obs.log_event(
        "reconciled_not_executed", task_id=reconciled.task_id,
        conversation_id=reconciled.conversation_id,
        step_key=reconciled.step_key, effect_id=reconciled.id,
        actor_id=getattr(actor, "id", None),
    )
    return reconciled


async def confirm_retry(
    session: AsyncSession, *, task_id: int, effect_id: int,
    actor: User | None, confirmation_token: str, reason: str,
) -> AIWorkflowEffectGeneration:
    """``confirm_retry`` 的对账入口：授权 + 处理人归属，七步语义复用 workflow。

        workflow.confirm_retry 目前只认 owner/admin；项目写角色由本层放行后以
        authorizing user 为主体的方式调用（effect 的授权主体始终是任务所有者），
        并在委托发生时补一条 ``confirm_retry_actor`` 记录真实处理人。
    """
    effect = await _load_effect(session, task_id=task_id, effect_id=effect_id)
    task = await _load_task(session, effect.task_id)
    await _authorize(
        session, task=task, effect=effect, actor=actor,
        action="confirm_retry", reason=reason,
    )
    await session.refresh(task)
    require_action(task, "confirm_retry")
    if reason not in RECONCILE_KINDS:
        raise _error(
            "confirm_retry_reason_invalid",
            f"reason 必须是 {', '.join(RECONCILE_KINDS)}",
        )
    actor_id = int(getattr(actor, "id"))
    delegated = (
        actor_id != int(task.user_id)
        and not bool(getattr(actor, "is_admin", False))
    )
    row = await workflow.confirm_retry(
        session,
        task_id=task.id,
        step_key=effect.step_key,
        effect_ordinal=effect.effect_ordinal,
        effect_id=effect.id,
        confirmation_token=confirmation_token,
        reason=reason,
        user_id=int(task.user_id) if delegated else actor_id,
        delegated=delegated,
    )
    if delegated:
        _write_audit(
            session, task=task, effect=effect, actor=actor,
            action=ACTION_RETRY_ACTOR,
            snapshot_before={
                "reason": reason,
                "principal_user_id": task.user_id,
                "from_generation": row.from_generation,
            },
            snapshot_after={"delegated_to_authorizing_user": True},
        )
        await session.commit()
    return row
