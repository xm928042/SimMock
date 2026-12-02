"""Durable V2 workflow lifecycle and guarded step execution."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Sequence

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import ValidationError

from app.models.ai_effect import (
    AIWorkflowEffect, AIWorkflowEffectGeneration, AIWorkflowEffectScope,
)
from app.models.ai_workflow import (
    AIWorkflowApprovalRecord, AIWorkflowPlanHistory, AIWorkflowStep,
    AIWorkflowTask,
)
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services.ai_assistant import observability as obs
from app.services.ai_assistant.authorize import authorize_grant
from app.services.ai_assistant.permissions import (
    PERMISSION_DENIED_ERROR_CODE,
    UserAIPermissions,
    action_allowed,
)
from app.services.ai_assistant.v2.body_text import restore_body, restore_plan_bodies, split_body
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.effects import (
    abandon_prepared_for_task,
    abandon_prepared_in_slot,
    allocate_generation,
    authoritative_effect_states,
    canonical_digest,
    classify_dispatch_loss,
    commit_effect,
    current_generation,
    derive_effect_scope_key,
    dispatch_effect,
    effect_input_digest,
    effect_states_for_slot,
    lock_effect_row,
    lock_effect_scope,
    mark_effect_outcome,
    mark_timed_out_dispatched_as_ambiguous,
    prepare_effect,
    task_has_outstanding_effects,
)
from app.services.ai_assistant.v2.enums import (
    LEDGER_EFFECT_CLASSES, RECONCILE_KINDS,
)
from app.services.ai_assistant.v2.execution_context import bind_step_context
from app.services.ai_assistant.v2.registry import (
    ToolRegistry, ToolValidationIssue, typed_ref_step_issues,
)
from app.services.ai_assistant.v2.state import require_action
from app.services.ai_assistant.v2.tool_forms import TOOL_FORMS


LEASE_SECONDS = 90
MAX_ATTEMPTS = 3
MANUAL_CHECKPOINT_TOOL = "workflow.manual_checkpoint"
_DONE_STEP_STATUSES = frozenset({"completed", "skipped"})

# 任务协议版本（0094）。V2 effect ledger 与对账状态从版本 2 起；NULL 表示
# 灰度前的存量任务（协议 1）。新建任务由 create_task 显式写当前版本。
CURRENT_PROTOCOL_VERSION = 2
# 协议 2 才引入的任务状态：旧代码的状态矩阵里没有它们，遇到会按
# action_not_allowed 拒绝；这里再让声明 supported<2 的领取查询显式排除。
PROTOCOL_V2_STATUSES = frozenset({"awaiting_reconciliation", "cancelled_with_effect"})

logger = logging.getLogger(__name__)

# 可编辑的步骤状态；「任务能否保存」由 state.py 的动作矩阵裁决
# （edit 动作）。blocked 必须可保存：用户改完输入后由路由重跑 review，
# blocking 只阻止 approve/run，不阻止保存。
EDITABLE_STEP_STATUSES = frozenset({"awaiting_approval", "pending", "failed", "blocked"})


class WorkflowError(ValueError):
    def __init__(self, code: str, detail: str | None = None):
        self.code = code
        # 可选的用户可诊断原因：执行期失败时持久化到 step.error_detail，
        # 任务卡据此显示具体原因（而不是只有一个错误码）。
        self.detail = detail
        super().__init__(code)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _set_step_error(
    step: AIWorkflowStep, code: str | None,
    detail: dict[str, Any] | None = None,
) -> None:
    """错误码和详情必须一起写。

    详情为计划校验失败或执行器主动给出的可诊断原因；执行成功/换一种失败
    原因时必须清空旧详情，否则任务卡仍会显示上一次的文案。
    """
    step.error_code = code
    step.error_detail = detail


def _digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


#: 这些步骤终态要在 commit_step 之后计 ``step_failure``（completed 不计）。
_STEP_FAILURE_STATUSES = frozenset({"failed", "awaiting_reconciliation", "blocked"})


def _effect_ids(handles: Sequence[tuple[int, str]]) -> list[int]:
    return [effect_id for effect_id, _ in handles]


def _record_step_outcome(
    *, task: AIWorkflowTask, step_key: str, tool: str, status: str,
    error_code: str | None, effect_ids: Sequence[int],
    trace_id: str | None,
) -> None:
    """commit_step（或 blocked 直写）之后的单一口径。

    只认最终状态：``failed`` / ``awaiting_reconciliation`` / ``blocked`` 计
    ``step_failure``，``completed`` 不计。整步级事件用 ``effect_ids`` 列表，
    不拿某个 ordinal 的 id 冒充。
    """
    if status not in _STEP_FAILURE_STATUSES:
        return
    obs.incr(
        obs.STEP_FAILURE,
        labels={"error_code": error_code or status, "tool": tool},
    )
    obs.log_event(
        "step_failure", task_id=task.id, conversation_id=task.conversation_id,
        step_key=step_key, trace_id=trace_id, tool=tool, status=status,
        error_code=error_code, effect_ids=list(effect_ids),
    )


def _record_step_commit_fenced(
    *, task: AIWorkflowTask, step_key: str, tool: str, stage: str,
    trace_id: str | None,
) -> None:
    """``commit_step`` CAS 0 行（租约丢失）。与 ``lease_reclaimed`` 语义不同。"""
    obs.incr(obs.STEP_COMMIT_FENCED, labels={"tool": tool, "stage": stage})
    obs.log_event(
        "step_commit_fenced", task_id=task.id,
        conversation_id=task.conversation_id, step_key=step_key,
        trace_id=trace_id, tool=tool, stage=stage,
    )


def _record_grant_denied(
    *, task: AIWorkflowTask, step_key: str, capability: str, action: str,
    reason: str, trace_id: str | None,
) -> None:
    obs.incr(obs.GRANT_DENIED, labels={"capability": capability})
    obs.log_event(
        "grant_denied", level=logging.WARNING, task_id=task.id,
        conversation_id=task.conversation_id, step_key=step_key,
        trace_id=trace_id, capability=capability, action=action,
        reason=reason,
    )


def _record_task_success(
    *, task: AIWorkflowTask, previous_status: str, trace_id: str | None,
) -> None:
    """任务从非 ``completed`` 迁入时计一次（两处置位共用）。"""
    if previous_status == "completed":
        return
    obs.incr(obs.TASK_SUCCESS)
    obs.log_event(
        "task_success", task_id=task.id, conversation_id=task.conversation_id,
        trace_id=trace_id,
    )


def _record_cancel_debt(*, task: AIWorkflowTask) -> None:
    """取消时请求已发出（cancelled_with_effect）→ ambiguous 债务。

    只在任务真正迁入 cwe 的转换点计一次；重复调用
    ``_cancel_effect_outcome`` 不得重复计数。
    """
    obs.incr(obs.AMBIGUOUS_COUNT, labels={"reason": "cancel_debt"})
    obs.log_event(
        "effect_ambiguous", level=logging.WARNING, task_id=task.id,
        conversation_id=task.conversation_id, reason="cancel_debt",
    )


def _new_lease_token() -> str:
    return uuid.uuid4().hex


async def claim_step(
    session: AsyncSession, *, task_id: int, step_key: str, worker_id: str,
    supported_protocol_version: int = CURRENT_PROTOCOL_VERSION,
) -> str:
    """Claim one pending step and rotate its lease token.

    The WHERE clause is the fence: only a pending step whose lease is free (or
    still held by the same worker) can be claimed.  Rotating the token on every
    claim makes a zombie worker's later ``commit_step`` match 0 rows.

    Protocol fence (0094): the worker declares the protocol version it
    supports.  Legacy tasks (NULL) stay claimable by anyone; a task stamped
    with a newer version is never claimable by an older declaration.  A worker
    declaring ``< CURRENT_PROTOCOL_VERSION`` additionally may not claim tasks
    that carry ledger rows or a protocol-2 status — an old binary cannot
    commit or reconcile those.  Both live in the CAS predicate itself (a
    fence, not a pre-check), so even a caller that skips the guard gets 0
    rows.

    The caller owns the transaction; ``execute_next_step`` commits right after.
    """
    claimable_tasks = select(AIWorkflowTask.id).where(
        AIWorkflowTask.id == AIWorkflowStep.task_id,
        or_(
            AIWorkflowTask.protocol_version.is_(None),
            AIWorkflowTask.protocol_version <= supported_protocol_version,
        ),
    )
    if supported_protocol_version < CURRENT_PROTOCOL_VERSION:
        claimable_tasks = claimable_tasks.where(
            ~AIWorkflowTask.status.in_(sorted(PROTOCOL_V2_STATUSES)),
            ~exists().where(AIWorkflowEffect.task_id == AIWorkflowTask.id),
        )
    now = _utcnow()
    token = _new_lease_token()
    result = await session.execute(
        update(AIWorkflowStep)
        .where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == step_key,
            AIWorkflowStep.status == "pending",
            AIWorkflowStep.task_id.in_(claimable_tasks),
            or_(
                AIWorkflowStep.lease_expires_at.is_(None),
                AIWorkflowStep.lease_expires_at <= now,
                AIWorkflowStep.lease_owner == worker_id,
            ),
        )
        .values(
            status="running",
            error_code=None,
            error_detail=None,
            attempts=AIWorkflowStep.attempts + 1,
            started_at=func.coalesce(AIWorkflowStep.started_at, now),
            lease_owner=worker_id,
            lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
            lease_token=token,
        )
    )
    if result.rowcount != 1:
        raise WorkflowError("step_already_leased")
    return token


async def commit_step(
    session: AsyncSession, *, task_id: int, step_key: str, lease_token: str,
    status: str, output_json: Any = None,
    error_code: str | None = None,
    error_detail: dict[str, Any] | None = None,
) -> int:
    """Finish a step only while ``lease_token`` still owns the running row.

    Returns the affected row count.  0 means the lease was reclaimed or taken
    over; callers must not overwrite the winner's state in that case.
    """
    result = await session.execute(
        update(AIWorkflowStep)
        .where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == step_key,
            AIWorkflowStep.status == "running",
            AIWorkflowStep.lease_token == lease_token,
        )
        .values(
            status=status,
            output_json=output_json,
            error_code=error_code,
            error_detail=error_detail,
            finished_at=_utcnow(),
            lease_owner=None,
            lease_expires_at=None,
            lease_token=None,
        )
    )
    return result.rowcount


async def heartbeat_step(
    session: AsyncSession, *, task_id: int, step_key: str, lease_token: str,
    lease_seconds: int = LEASE_SECONDS,
) -> int:
    """Renew a running step's lease; 0 rows means the token is stale."""
    result = await session.execute(
        update(AIWorkflowStep)
        .where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == step_key,
            AIWorkflowStep.status == "running",
            AIWorkflowStep.lease_token == lease_token,
        )
        .values(lease_expires_at=_utcnow() + timedelta(seconds=lease_seconds))
    )
    return result.rowcount


async def release_task_lease(
    session: AsyncSession, *, task_id: int, lease_token: str | None,
) -> int:
    """Fenced release of a task-level lease (replanning worker takeover).

    ``lease_token`` may be ``None`` for rows written before migration 0091;
    SQLAlchemy renders that as ``IS NULL`` so the release still matches.
    Returns the affected row count; 0 means someone else already took over.
    The matching release also bumps ``crash_count`` (a dead worker is a crash,
    not a semantic retry).
    """
    result = await session.execute(
        update(AIWorkflowTask)
        .where(
            AIWorkflowTask.id == task_id,
            AIWorkflowTask.lease_token == lease_token,
        )
        .values(
            lease_owner=None,
            lease_expires_at=None,
            lease_token=None,
            crash_count=func.coalesce(AIWorkflowTask.crash_count, 0) + 1,
        )
    )
    return result.rowcount


async def _reclaim_expired_step_leases(
    session: AsyncSession, *, task: AIWorkflowTask,
    steps: list[AIWorkflowStep], now: datetime | None = None,
) -> int:
    """Reclaim expired running steps; ``crash_count``++ but ``attempts`` untouched.

    Each reclaim is itself a conditional UPDATE keyed by the observed token, so
    two concurrent scans (or a zombie worker's late claim) cannot both win.
    ``attempts`` is only consumed by ``claim_step`` on a real new execution.
    """
    now = now or _utcnow()
    reclaimed = 0
    for stale in steps:
        if stale.status != "running":
            continue
        if stale.lease_expires_at is not None and stale.lease_expires_at > now:
            continue
        next_status = "failed" if stale.attempts >= MAX_ATTEMPTS else "pending"
        result = await session.execute(
            update(AIWorkflowStep)
            .where(
                AIWorkflowStep.id == stale.id,
                AIWorkflowStep.status == "running",
                AIWorkflowStep.lease_token == stale.lease_token,
            )
            .values(
                status=next_status,
                error_code="worker_lease_expired",
                error_detail=None,
                finished_at=now if next_status == "failed" else None,
                lease_owner=None,
                lease_expires_at=None,
                lease_token=None,
                crash_count=func.coalesce(AIWorkflowStep.crash_count, 0) + 1,
            )
        )
        if result.rowcount == 0:
            continue
        reclaimed += 1
        # 核心 UPDATE 不经过 ORM；refresh 让后续状态归并读到最新值，
        # 同时也避免把陈旧属性再 flush 回数据库覆盖别人的接管。
        await session.refresh(stale)
    if reclaimed:
        task.crash_count = (task.crash_count or 0) + reclaimed
        # 单源计数：execute_next_step 与 recover_startup 都走这里，调用方
        # 不再各自累加，避免同一次回收被计两次。
        obs.incr(obs.LEASE_RECLAIMED, delta=reclaimed)
        obs.log_event(
            "lease_reclaimed", task_id=task.id,
            conversation_id=task.conversation_id, count=reclaimed,
        )
    return reclaimed


_DEBT_EFFECT_STATES = ("dispatched", "ambiguous")
_DEBT_STEP_STATUSES = frozenset({"pending", "running"})


def _has_live_step_lease(
    steps: Sequence[AIWorkflowStep], now: datetime,
) -> bool:
    """是否还有活 worker：running 且租约尚未过期的步骤。"""
    return any(
        step.status == "running"
        and step.lease_expires_at is not None
        and step.lease_expires_at > now
        for step in steps
    )


async def _converge_effect_debt_for_task(
    session: AsyncSession, *, task: AIWorkflowTask,
    steps: list[AIWorkflowStep], now: datetime,
) -> int:
    """把「已发出但结果未知」的 effect 债务收敛到待对账。

        覆盖 ``running`` / ``queued`` 任务：上一进程崩溃后 effect 已经
        ``dispatched``（或超时转 ``ambiguous``），而步骤/任务还停在可执行状态；
        不收敛的话下一次执行会把「结果未知的外部副作用」当普通步骤重跑。
        只改步骤/任务的状态与租约，**绝不改 effect 行**——未知结果必须保留
        原 token 供对账。

        ``prepared`` 不在此清理：identity 唯一，同代重跑时 ``prepare_effect``
        会复用原行；只有任务确定终态（取消）才由 ``abandon_prepared_for_task``
        废弃。带债务但步骤已 completed/failed/blocked 的不擅自翻状态，只记
        告警，留给对账入口处理。

        有 running 且租约未过期的步骤 → 有活 worker，整任务跳过（不得抢）。
        每次改写都是条件 UPDATE，二次扫描/多实例并发均幂等。
    """
    outstanding = list((await session.execute(
        select(AIWorkflowEffect)
        .where(
            AIWorkflowEffect.task_id == task.id,
            AIWorkflowEffect.state.in_(_DEBT_EFFECT_STATES),
        )
        .order_by(AIWorkflowEffect.id)
    )).scalars().all())
    if not outstanding:
        return 0
    effect_ids = [effect.id for effect in outstanding]
    if _has_live_step_lease(steps, now):
        obs.log_event(
            "effect_debt_deferred", task_id=task.id,
            conversation_id=task.conversation_id,
            effect_ids=effect_ids, reason="active_worker",
        )
        return 0

    debt_keys = {effect.step_key for effect in outstanding}
    converged_keys: set[str] = set()
    waiting_keys: set[str] = set()
    for step in steps:
        if step.step_key not in debt_keys:
            continue
        if step.status == "awaiting_reconciliation":
            waiting_keys.add(step.step_key)
            continue
        if step.status not in _DEBT_STEP_STATUSES:
            continue
        conditions = [
            AIWorkflowStep.id == step.id,
            AIWorkflowStep.status == step.status,
        ]
        if step.status == "running":
            # 只接管已过期（或从未设过期时间）的租约，并钉住观察到的
            # token：新 worker 已接手/续租时必须 0 行。
            conditions.append(AIWorkflowStep.lease_token == step.lease_token)
            conditions.append(or_(
                AIWorkflowStep.lease_expires_at.is_(None),
                AIWorkflowStep.lease_expires_at <= now,
            ))
        result = await session.execute(
            update(AIWorkflowStep)
            .where(*conditions)
            .values(
                status="awaiting_reconciliation",
                error_code="effect_outcome_unknown",
                error_detail=None,
                finished_at=now,
                lease_owner=None,
                lease_expires_at=None,
                lease_token=None,
            )
        )
        if result.rowcount == 0:
            continue
        converged_keys.add(step.step_key)
        await session.refresh(step)

    # 任务级收敛也在谓词里复核两件事：债务仍然存在、且没有并发接管的
    # 活租约。只按 id+status 更新的话，扫描读完之后 worker 刚好领走步骤
    # （或对账刚好收口债务）都会被误改。
    still_outstanding = exists().where(
        AIWorkflowEffect.task_id == AIWorkflowTask.id,
        AIWorkflowEffect.state.in_(_DEBT_EFFECT_STATES),
    )
    live_lease = exists().where(
        AIWorkflowStep.task_id == AIWorkflowTask.id,
        AIWorkflowStep.status == "running",
        AIWorkflowStep.lease_expires_at.is_not(None),
        AIWorkflowStep.lease_expires_at > now,
    )
    result = await session.execute(
        update(AIWorkflowTask)
        .where(
            AIWorkflowTask.id == task.id,
            AIWorkflowTask.status.in_(("running", "queued")),
            still_outstanding,
            ~live_lease,
        )
        .values(status="awaiting_reconciliation")
    )
    moved = int(result.rowcount or 0)
    if moved:
        obs.log_event(
            "effect_debt_converged", task_id=task.id,
            conversation_id=task.conversation_id,
            effect_ids=effect_ids, step_keys=sorted(converged_keys),
        )
    skipped_keys = sorted(debt_keys - converged_keys - waiting_keys)
    if skipped_keys:
        obs.log_event(
            "effect_debt_unconverged", level=logging.WARNING,
            task_id=task.id, conversation_id=task.conversation_id,
            effect_ids=effect_ids, step_keys=skipped_keys,
        )
    return moved


async def _converge_running_task(
    session: AsyncSession, *, task: AIWorkflowTask,
    steps: list[AIWorkflowStep], now: datetime,
) -> bool:
    """Recompute a crashed ``running`` task from its step rows (fenced by status)."""
    if any(step.status == "running" for step in steps):
        return False
    if any(step.status == "awaiting_approval" for step in steps):
        next_status = "awaiting_approval"
    elif any(step.status == "waiting_manual" for step in steps):
        next_status = "awaiting_checkpoint"
    elif any(step.status == "awaiting_reconciliation" for step in steps):
        # 外部结果未知：任务必须停在待对账，不能按 failed 收口（债务保留）。
        next_status = "awaiting_reconciliation"
    elif any(step.status == "pending" for step in steps):
        next_status = "queued"
    elif any(step.status == "failed" for step in steps):
        next_status = "failed"
    elif any(step.status == "blocked" for step in steps):
        next_status = "blocked"
    elif steps and all(step.status in _DONE_STEP_STATUSES for step in steps):
        next_status = "completed"
    else:
        next_status = "queued"
    values: dict[str, Any] = {"status": next_status}
    if next_status == "completed":
        values["completed_at"] = now
    result = await session.execute(
        update(AIWorkflowTask)
        .where(
            AIWorkflowTask.id == task.id,
            AIWorkflowTask.status == "running",
        )
        .values(**values)
    )
    return result.rowcount == 1


async def recover_startup(session: AsyncSession) -> dict[str, int]:
    """Converge tasks left mid-flight by a previous process.

    Covers ``running`` / ``cancelling`` / ``replanning`` and the effect
    reconciliation queue: a ``dispatched`` effect whose
    ``external_deadline_at + grace`` has passed becomes ``ambiguous``.
    **绝不自动重发**——重发只可能由用户 approve / confirm_retry 触发。

    ``running`` / ``queued`` 任务上的未决 effect（``dispatched`` /
    ``ambiguous``）同样在此收敛为待对账：步骤与任务不得停在可执行状态被
    重跑（见 ``_converge_effect_debt_for_task``）。``prepared`` 不清理——
    同代重跑复用原行；有活租约的任务整任务跳过。

    Every convergence is a conditional UPDATE, so a second scan (or a second
    instance) changes nothing — ``cancelling`` in particular converges once.
    """
    now = _utcnow()
    stats = {
        "running": 0, "cancelling": 0, "replanning": 0,
        "reclaimed_steps": 0, "debt_converged": 0, "effects_ambiguous": 0,
    }

    running_tasks = list((await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.status == "running")
    )).scalars().all())
    for task in running_tasks:
        steps = await task_steps(session, task_id=task.id)
        stats["reclaimed_steps"] += await _reclaim_expired_step_leases(
            session, task=task, steps=steps, now=now,
        )
        # 必须排在租约回收之后：过期的 running 已变 pending，债务归并才能
        # 接上；活租约在归并内部整任务跳过。
        stats["debt_converged"] += await _converge_effect_debt_for_task(
            session, task=task, steps=steps, now=now,
        )
        if await _converge_running_task(
            session, task=task, steps=steps, now=now,
        ):
            stats["running"] += 1

    queued_tasks = list((await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.status == "queued")
    )).scalars().all())
    for task in queued_tasks:
        steps = await task_steps(session, task_id=task.id)
        stats["debt_converged"] += await _converge_effect_debt_for_task(
            session, task=task, steps=steps, now=now,
        )

    cancelling_tasks = list((await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.status == "cancelling")
    )).scalars().all())
    for task in cancelling_tasks:
        # 收敛前先按 effect 状态选终态：有 dispatched/ambiguous 说明取消时
        # 请求已发出（债务保留 → cancelled_with_effect），prepared 则废弃。
        terminal = await _cancel_effect_outcome(session, task_id=task.id)
        result = await session.execute(
            update(AIWorkflowTask)
            .where(
                AIWorkflowTask.id == task.id,
                AIWorkflowTask.status == "cancelling",
            )
            .values(
                status=terminal, cancel_requested=1, completed_at=now,
            )
        )
        if result.rowcount == 0:
            continue
        if terminal == "cancelled_with_effect":
            _record_cancel_debt(task=task)
        await session.execute(
            update(AIWorkflowStep)
            .where(
                AIWorkflowStep.task_id == task.id,
                AIWorkflowStep.status.in_({
                    "pending", "awaiting_approval", "failed", "blocked", "running",
                }),
            )
            .values(
                status="cancelled",
                error_code=None,
                error_detail=None,
                finished_at=now,
                lease_owner=None,
                lease_expires_at=None,
                lease_token=None,
            )
        )
        stats["cancelling"] += 1

    replanning_tasks = list((await session.execute(
        select(AIWorkflowTask).where(
            AIWorkflowTask.status == "replanning",
            AIWorkflowTask.lease_owner.is_not(None),
            or_(
                AIWorkflowTask.lease_expires_at.is_(None),
                AIWorkflowTask.lease_expires_at <= now,
            ),
        )
    )).scalars().all())
    for task in replanning_tasks:
        if await release_task_lease(
            session, task_id=task.id, lease_token=task.lease_token,
        ):
            stats["replanning"] += 1

    # 第二队列：effect 对账扫描（与任务恢复互不阻塞）。
    stats["effects_ambiguous"] = await mark_timed_out_dispatched_as_ambiguous(
        session, now=now,
    )

    await session.commit()
    return stats


def split_plan_bodies(payload: dict[str, Any]) -> dict[str, str]:
    """Replace each step input with its inline-safe form; return full bodies.

    The plan is what 3s polling sends to the browser, so a 1 MB template body
    must not live there. The full text is stored on the step row instead.
    """
    bodies: dict[str, str] = {}
    for item in payload.get("steps") or []:
        if not isinstance(item, dict):
            continue
        summary, body = split_body(str(item.get("tool") or ""), item.get("input"))
        item["input"] = summary
        step_id = item.get("step_id")
        if isinstance(step_id, str) and body is not None:
            bodies[step_id] = body
    return bodies


def _resolve_refs(value: Any, outputs: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if value.get("$ref") == "step_output":
            step_id = value.get("step_id")
            if step_id not in outputs:
                raise WorkflowError("dependency_output_missing")
            current = outputs[step_id]
            for segment in value.get("path", "").lstrip("/").split("/"):
                if isinstance(current, dict) and segment in current:
                    current = current[segment]
                elif isinstance(current, list) and segment.isdigit() and int(segment) < len(current):
                    current = current[int(segment)]
                else:
                    raise WorkflowError("dependency_output_path_missing")
            return current
        return {key: _resolve_refs(child, outputs) for key, child in value.items()}
    if isinstance(value, list):
        return [_resolve_refs(child, outputs) for child in value]
    return value


async def reset_dependents(
    session: AsyncSession, *, task: AIWorkflowTask, changed_step_key: str,
) -> int:
    """Invalidate approvals of every step that (transitively) depends on a change.

    v1 relied on the digest alone, but the digest lives on the *dependent*
    step; editing upstream A left B's old approval valid even though B will
    now execute with a different A output. Completed steps keep their output
    and their approval state; only not-yet-executed dependents are reset.
    Returns how many steps were reset.
    """
    steps = await task_steps(session, task_id=task.id)
    changed: dict[str, list[str]] = {}
    for step in steps:
        for dependency in step.dependency_keys or []:
            changed.setdefault(dependency, []).append(step.step_key)

    reset = 0
    queue = list(changed.get(changed_step_key, []))
    seen: set[str] = set()
    while queue:
        key = queue.pop(0)
        if key in seen:
            continue
        seen.add(key)
        step = next((item for item in steps if item.step_key == key), None)
        if step is None:
            continue
        if step.status not in {"completed", "skipped", "running", "cancelled"}:
            step.approval_digest = None
            step.approved_at = None
            step.impact_digest = None
            step.status = "awaiting_approval"
            _set_step_error(step, None)
            reset += 1
        # 继续沿链向下：即使中间步骤已完成，它的下游仍可能未执行。
        queue.extend(changed.get(key, []))
    return reset


def _iter_step_refs(value: Any, path: tuple[str | int, ...] = ()):
    if isinstance(value, dict):
        if value.get("$ref") == "step_output":
            yield value, path
            return
        for key, child in value.items():
            yield from _iter_step_refs(child, path + (str(key),))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _iter_step_refs(child, path + (index,))


def _issue_detail(issue: ToolValidationIssue) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "code": issue.code,
        "message": issue.message,
        "path": list(issue.path),
        "severity": issue.severity,
    }
    if issue.detail:
        detail["message_en"] = issue.detail
    return detail


def preflight_step_refs(
    task: AIWorkflowTask, steps: list[AIWorkflowStep], registry: ToolRegistry,
) -> list[ToolValidationIssue]:
    """Reject $ref paths the target tool never produces, before running anything.

    The plan validator knows the graph but not each executor's output shape.
    Checking ``output_fields`` up front turns a mid-plan ``KeyError`` (half
    the plan executed, the rest stuck) into a blocked step with a reason.
    """
    plan = TaskPlan.model_validate(task.plan_json)
    plan_tools = {step.step_id: step.tool for step in plan.steps}
    issues: list[ToolValidationIssue] = []
    for step in steps:
        if step.status in {"completed", "skipped", "cancelled"}:
            continue
        source = restore_body(step.input_json, step.body_text)
        issues.extend(typed_ref_step_issues(
            step.step_key, step.tool_name, source, plan_tools, prefix=("input",),
        ))
        for ref, path in _iter_step_refs(source):
            target_key = ref.get("step_id")
            target_tool = plan_tools.get(target_key) if isinstance(target_key, str) else None
            if target_tool is None:
                issues.append(ToolValidationIssue(
                    step_id=step.step_key, code="step_ref_target_missing",
                    path=("input",) + path,
                    message="步骤输出引用的目标步骤不存在。",
                    detail="The referenced step does not exist in this plan.",
                ))
                continue
            definition = registry.get(target_tool)
            output_fields = tuple(definition.output_fields) if definition else ()
            if not output_fields:
                continue  # 未声明输出的工具不做静态判断
            ref_path = ref.get("path")
            head = ref_path.lstrip("/").split("/")[0] if isinstance(ref_path, str) else ""
            if head not in output_fields:
                issues.append(ToolValidationIssue(
                    step_id=step.step_key, code="step_ref_field_missing",
                    path=("input",) + path + ("path",),
                    message="步骤输出引用指向目标步骤不会产生的字段。",
                    detail=(
                        f"{ref_path!r} is not in {target_tool} output_fields "
                        f"{list(output_fields)}"
                    ),
                ))
    return issues


def _step_initial_status(tool_name: str) -> str:
    """人工接力检查点无需二次点击批准，创建即置 pending 等前置完成自动停下。"""
    return "pending" if tool_name == MANUAL_CHECKPOINT_TOOL else "awaiting_approval"


def _activate_ready_checkpoint(
    task: AIWorkflowTask, steps: Sequence[AIWorkflowStep],
) -> bool:
    """若前置依赖已满足且无其他待审/在跑前置步骤，立即激活人工接力检查点。"""
    if any(step.status == "running" for step in steps):
        return False
    done_outputs = {
        step.step_key: step.output_json
        for step in steps
        if step.status in _DONE_STEP_STATUSES
    }
    # 若已有其它可执行/待审批的非检查点步骤已满足依赖，优先让用户完成它们。
    for step in steps:
        if step.tool_name == MANUAL_CHECKPOINT_TOOL:
            continue
        if step.status in {"pending", "awaiting_approval"} and all(
            dep in done_outputs for dep in (step.dependency_keys or [])
        ):
            return False
    for step in steps:
        if step.tool_name != MANUAL_CHECKPOINT_TOOL:
            continue
        if step.status == "waiting_manual":
            task.status = "awaiting_checkpoint"
            return True
        if step.status != "pending":
            continue
        if any(dep not in done_outputs for dep in (step.dependency_keys or [])):
            continue
        raw_input = dict(step.input_json or {})
        try:
            resolved = _resolve_refs(raw_input, done_outputs)
        except Exception:
            resolved = raw_input
        # 严禁从不可信的 manual_checkpoint 输入篡改 task.project_id 或伪造他人项目 ID：
        # 只认 task 已有项目或本任务已完成步骤实际创建/产出的 project_id。
        verified_pids: set[int] = set()
        if isinstance(task.project_id, int) and not isinstance(task.project_id, bool):
            verified_pids.add(task.project_id)
        created_project_id: int | None = None
        for done_step in steps:
            if done_step.status != "completed" or not isinstance(done_step.output_json, dict):
                continue
            out = done_step.output_json
            if done_step.tool_name == "project.create" and type(out.get("id")) is int:
                verified_pids.add(out["id"])
                created_project_id = created_project_id or out["id"]
            if type(out.get("project_id")) is int:
                verified_pids.add(out["project_id"])
        if task.project_id is None and created_project_id is not None:
            task.project_id = created_project_id
        raw_resolved_pid = resolved.get("project_id")
        if type(raw_resolved_pid) is int and raw_resolved_pid in verified_pids:
            resolved_pid: int | None = raw_resolved_pid
        else:
            resolved_pid = task.project_id if isinstance(task.project_id, int) else created_project_id
        step.output_json = {
            "checkpoint": True,
            "title": str(resolved.get("title") or ""),
            "instruction": str(resolved.get("instruction") or ""),
            "action_kind": str(resolved.get("action_kind") or "other"),
            "project_id": resolved_pid,
            "resume_goal": str(resolved.get("resume_goal") or ""),
            "skippable": bool(resolved.get("skippable", True)),
            "resolution": "waiting_manual",
        }
        step.status = "waiting_manual"
        step.started_at = step.started_at or _utcnow()
        task.status = "awaiting_checkpoint"
        return True
    return False


async def create_outline_task(
    session: AsyncSession, *, user_id: int, conversation_id: int | None,
    project_id: int | None, outline: dict[str, Any],
    request_text: str, context: dict[str, Any] | None = None,
    discovered_facts: dict[str, Any] | None = None,
) -> AIWorkflowTask:
    """两段式编排第一段：落库待确认方案大纲（尚无写步骤，等待用户二次确认）。"""
    goal = str(outline.get("goal") or request_text)[:1000]
    summary = str(outline.get("summary") or goal)[:2000]
    plan_payload: dict[str, Any] = {
        "plan_version": "2",
        "goal": goal,
        "summary": summary,
        "steps": [],
        "clarifications": [],
        "outline": outline,
    }
    if discovered_facts:
        plan_payload["discovered_facts"] = discovered_facts
    task = AIWorkflowTask(
        user_id=user_id,
        conversation_id=conversation_id,
        project_id=project_id,
        request_text=request_text,
        context_json=context or {},
        goal=goal,
        summary=summary,
        plan_json=plan_payload,
        status="awaiting_outline",
        protocol_version=CURRENT_PROTOCOL_VERSION,
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    return task


async def update_outline_task(
    session: AsyncSession, *, task_id: int, user_id: int,
    outline: dict[str, Any], expected_revision: int,
    project_id: int | None = None,
    discovered_facts: dict[str, Any] | None = None,
) -> AIWorkflowTask:
    """用户在方案大纲阶段提出修改意见后，原地更新待确认大纲并递增 revision。"""
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    require_action(task, "outline_revise")
    if expected_revision != (task.revision or 1):
        raise WorkflowError("revision_conflict")
    goal = str(outline.get("goal") or task.goal)[:1000]
    summary = str(outline.get("summary") or goal)[:2000]
    old_payload = dict(task.plan_json or {})
    plan_payload: dict[str, Any] = {
        "plan_version": "2",
        "goal": goal,
        "summary": summary,
        "steps": [],
        "clarifications": [],
        "outline": outline,
    }
    facts = discovered_facts if discovered_facts is not None else old_payload.get("discovered_facts")
    if facts:
        plan_payload["discovered_facts"] = facts
    task.plan_json = plan_payload
    task.goal = goal
    task.summary = summary
    if project_id is not None:
        task.project_id = project_id
    task.revision = (task.revision or 1) + 1
    task.status = "awaiting_outline"
    await session.commit()
    await session.refresh(task)
    return task


async def materialize_outline_plan(
    session: AsyncSession, *, task_id: int, user_id: int,
    plan: TaskPlan, expected_revision: int,
    project_id: int | None = None,
) -> AIWorkflowTask:
    """用户确认大纲后，将编译并复核通过的具体步骤写入该任务并推进到审批/检查点态。"""
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    require_action(task, "outline_confirm")
    if expected_revision != (task.revision or 1):
        raise WorkflowError("revision_conflict")
    payload = plan.model_dump(mode="json", by_alias=True)
    body_by_key = split_plan_bodies(payload)
    payload_by_key = {
        item["step_id"]: item for item in payload.get("steps") or []
        if isinstance(item, dict) and isinstance(item.get("step_id"), str)
    }
    await session.execute(delete(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id))
    task.plan_json = payload
    task.goal = plan.goal
    task.summary = plan.summary
    if project_id is not None:
        task.project_id = project_id
    task.plan_version = (task.plan_version or 1) + 1
    task.revision = (task.revision or 1) + 1
    task.status = "needs_clarification" if plan.needs_input else "awaiting_approval"
    task.pause_requested = 0
    task.cancel_requested = 0
    await session.flush()
    created_steps: list[AIWorkflowStep] = []
    for step in plan.steps:
        row = AIWorkflowStep(
            task_id=task.id, step_key=step.step_id, tool_name=step.tool,
            input_json=(payload_by_key.get(step.step_id) or {}).get("input", step.input),
            body_text=body_by_key.get(step.step_id),
            dependency_keys=step.depends_on,
            status=_step_initial_status(step.tool),
            idempotency_key=hashlib.sha256(
                f"ai-v2:{user_id}:{task.id}:{task.plan_version}:{step.step_id}".encode()
            ).hexdigest(),
        )
        session.add(row)
        created_steps.append(row)
    await session.flush()
    if task.status != "needs_clarification":
        _activate_ready_checkpoint(task, created_steps)
    session.add(AIWorkflowPlanHistory(
        task_id=task.id, plan_version=task.plan_version,
        revision=task.revision, plan_json=payload, reason="outline_confirmed",
    ))
    await session.commit()
    await session.refresh(task)
    return task


async def resolve_manual_checkpoint(
    session: AsyncSession, *, task_id: int, user_id: int,
    step_key: str, resolution: str, note: str | None = None,
    expected_revision: int | None = None,
    continuation_plan: TaskPlan | None = None,
    continuation_reason: str | None = None,
    effective_project_id: int | None = None,
    verify_datasource_project_id: int | None = None,
) -> tuple[AIWorkflowTask, AIWorkflowStep]:
    """处理用户对人工接力检查点的裁决（完成继续 / 跳过继续），并在同一行锁事务内可选合入续编计划。"""
    if resolution not in {"completed", "skipped"}:
        raise WorkflowError("invalid_checkpoint_resolution")
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    require_action(
        task,
        "checkpoint_continue" if resolution == "completed" else "checkpoint_skip",
    )
    if expected_revision is not None and expected_revision != (task.revision or 1):
        raise WorkflowError("revision_conflict")
    steps = await task_steps(session, task_id=task.id)
    step = next((item for item in steps if item.step_key == step_key), None)
    if (
        step is None
        or step.tool_name != MANUAL_CHECKPOINT_TOOL
        or step.status != "waiting_manual"
    ):
        raise WorkflowError("checkpoint_not_ready")
    snapshot = dict(step.output_json or {})
    if resolution == "skipped" and snapshot.get("skippable") is False:
        raise WorkflowError("checkpoint_not_skippable")
    if resolution == "completed" and verify_datasource_project_id is not None:
        from app.models.data_source import DataSource

        ds_exists = (await session.execute(
            select(DataSource.id)
            .where(
                DataSource.project_id == verify_datasource_project_id,
                DataSource.is_enabled.is_(True),
            )
            .limit(1)
        )).scalar_one_or_none()
        if ds_exists is None:
            raise WorkflowError("checkpoint_datasource_missing")
    snapshot["resolution"] = resolution
    if note and note.strip():
        snapshot["user_note"] = note.strip()[:500]
    step.output_json = snapshot
    step.status = "completed" if resolution == "completed" else "skipped"
    step.finished_at = _utcnow()
    if continuation_plan is not None:
        from app.services.ai_assistant.v2.planner import normalize_apply_modes

        if effective_project_id is not None and task.project_id is None:
            task.project_id = effective_project_id
        await session.flush()
        done_step_ids = {
            item.step_key for item in steps if item.status in _DONE_STEP_STATUSES
        }
        plan = normalize_apply_modes(
            continuation_plan,
            task_page_state_hints(task),
            skip_step_ids=done_step_ids,
        )
        await apply_plan_preserving_completed(
            session, task, plan,
            reason=continuation_reason or (
                "checkpoint_skipped_continuation" if resolution == "skipped"
                else "checkpoint_continued"
            ),
        )
    else:
        task.revision = (task.revision or 1) + 1
        if all(item.status in _DONE_STEP_STATUSES for item in steps):
            task.status = "completed"
            task.completed_at = _utcnow()
        elif _activate_ready_checkpoint(task, steps):
            pass
        elif any(item.status == "awaiting_approval" for item in steps):
            task.status = "awaiting_approval"
        elif any(item.status == "pending" for item in steps):
            task.status = "queued"
        elif any(item.status in {"failed", "blocked"} for item in steps):
            task.status = "failed"
        else:
            task.status = "completed"
            task.completed_at = _utcnow()
    await session.commit()
    await session.refresh(task)
    await session.refresh(step)
    return task, step


async def create_task(
    session: AsyncSession, *, user_id: int, conversation_id: int | None,
    project_id: int | None, plan: TaskPlan, request_text: str,
    context: dict[str, Any] | None = None,
) -> AIWorkflowTask:
    payload = plan.model_dump(mode="json", by_alias=True)
    body_by_key = split_plan_bodies(payload)
    payload_by_key = {
        item["step_id"]: item for item in payload.get("steps") or []
        if isinstance(item, dict) and isinstance(item.get("step_id"), str)
    }
    task = AIWorkflowTask(
        user_id=user_id, conversation_id=conversation_id, project_id=project_id,
        request_text=request_text, context_json=context or {},
        goal=plan.goal, summary=plan.summary, plan_json=payload,
        status="needs_clarification" if plan.needs_input else "awaiting_approval",
        protocol_version=CURRENT_PROTOCOL_VERSION,
    )
    session.add(task)
    await session.flush()
    created_steps: list[AIWorkflowStep] = []
    for step in plan.steps:
        row = AIWorkflowStep(
            task_id=task.id, step_key=step.step_id, tool_name=step.tool,
            # plan_json 里存的是正文摘要；input_json 必须是同一份摘要，
            # 否则审批卡/轮询会把完整正文带出来（65k 上限与体积）。
            input_json=(payload_by_key.get(step.step_id) or {}).get("input", step.input),
            body_text=body_by_key.get(step.step_id),
            dependency_keys=step.depends_on,
            status=_step_initial_status(step.tool),
            idempotency_key=hashlib.sha256(
                f"ai-v2:{user_id}:{task.id}:{step.step_id}".encode()
            ).hexdigest(),
        )
        session.add(row)
        created_steps.append(row)
    await session.flush()
    if task.status != "needs_clarification":
        _activate_ready_checkpoint(task, created_steps)
    await session.commit()
    await session.refresh(task)
    return task


# 任务上下文里的内部键：只存 page_state 的路由 hints（id / readonly），
# 供 replan / 计划编辑重新规范化 apply_mode。_safe_assistant_context
# 不认识该键，因此它不会回流进提示词或任务响应。
PAGE_STATE_CONTEXT_KEY = "_page_state"


def task_page_state_hints(task: Any) -> dict[str, Any]:
    """读取建任务时保存的 page_state hints；脏值一律按「无页面」处理。"""
    context = getattr(task, "context_json", None)
    if not isinstance(context, dict):
        return {}
    hints = context.get(PAGE_STATE_CONTEXT_KEY)
    return dict(hints) if isinstance(hints, dict) else {}


async def replace_plan(
    session: AsyncSession, *, task_id: int, user_id: int, plan: TaskPlan,
    expected_revision: int | None = None,
) -> AIWorkflowTask:
    from app.services.ai_assistant.v2.planner import (
        clip_plan_copy, normalize_apply_modes,
    )

    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    if expected_revision is not None and expected_revision != (task.revision or 1):
        raise WorkflowError("revision_conflict")
    # 计划编辑 / 澄清补答生成的是「新计划」：与初始 /v2/plan 同一口径，
    # 在落库前由服务端重写 apply_mode（执行期不再二次改写）。
    plan = normalize_apply_modes(plan, task_page_state_hints(task))
    # 展示层兜底：这条路径要求没有 completed steps，截断不会影响已完成
    # 步骤的逐字保留语义。
    plan = clip_plan_copy(plan)
    require_action(task, "edit")
    existing = await task_steps(session, task_id=task.id)
    if any(step.status == "running" for step in existing):
        raise WorkflowError("plan_has_running_step")
    if any(step.status in _DONE_STEP_STATUSES for step in existing):
        raise WorkflowError("plan_has_completed_steps")
    payload = plan.model_dump(mode="json", by_alias=True)
    body_by_key = split_plan_bodies(payload)
    payload_by_key = {
        item["step_id"]: item for item in payload.get("steps") or []
        if isinstance(item, dict) and isinstance(item.get("step_id"), str)
    }
    await session.execute(delete(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id))
    task.plan_json = payload
    task.goal = plan.goal
    task.summary = plan.summary
    task.plan_version += 1
    # 计划整体变更也必须推进 revision：旧答案/旧审批 token 不能落到新计划上。
    task.revision = (getattr(task, "revision", 1) or 1) + 1
    # live plan 被整体替换后，未确认的重排提案已失效：不能继续展示/回答旧问题。
    task.proposed_plan_json = None
    task.proposed_revision = None
    task.status = "needs_clarification" if plan.needs_input else "awaiting_approval"
    task.pause_requested = 0
    task.cancel_requested = 0
    await session.flush()
    created_steps: list[AIWorkflowStep] = []
    for step in plan.steps:
        row = AIWorkflowStep(
            task_id=task.id, step_key=step.step_id, tool_name=step.tool,
            input_json=(payload_by_key.get(step.step_id) or {}).get("input", step.input),
            body_text=body_by_key.get(step.step_id),
            dependency_keys=step.depends_on,
            status=_step_initial_status(step.tool),
            idempotency_key=hashlib.sha256(
                f"ai-v2:{user_id}:{task.id}:{task.plan_version}:{step.step_id}".encode()
            ).hexdigest(),
        )
        session.add(row)
        created_steps.append(row)
    await session.flush()
    if task.status != "needs_clarification":
        _activate_ready_checkpoint(task, created_steps)
    await session.commit()
    await session.refresh(task)
    return task


async def apply_plan_preserving_completed(
    session: AsyncSession, task: AIWorkflowTask, new_plan: TaskPlan, *,
    reason: str | None = None,
) -> AIWorkflowTask:
    """Apply a replan proposal without touching already executed steps.

        与 ``replace_plan`` 的关键差别：已完成 step 行（id/output/attempts/审批）
        原样保留，只重建未完成步骤。整份计划被替换时：

        已完成步骤在提案里必须**逐字节不变**；模型改了就直接拒绝，而不是
        未完成步骤按 ``depends_on`` 的拓扑顺序插入，idempotency_key 带新的
          ``plan_version``，避免沿用旧步骤的执行幂等键。
        大正文只存在 step 行（``body_text``），提案/计划里是有界摘要。未改动
          的步骤必须把旧行全文接回去，否则确认一次就把 1MB 模板截成 2k。
        每次应用写一条只读 ``plan_history``，供与「为什么变成这样」。
    """
    existing = await task_steps(session, task_id=task.id)
    if any(step.status == "running" for step in existing):
        raise WorkflowError("plan_has_running_step")
    completed = {
        step.step_key: step for step in existing if step.status in _DONE_STEP_STATUSES
    }
    old_payload = dict(task.plan_json or {})
    old_by_key = {
        item.get("step_id"): item
        for item in old_payload.get("steps") or []
        if isinstance(item, dict) and isinstance(item.get("step_id"), str)
    }
    payload = new_plan.model_dump(mode="json", by_alias=True)
    new_by_key = {
        item["step_id"]: item for item in payload.get("steps") or []
        if isinstance(item, dict) and isinstance(item.get("step_id"), str)
    }
    missing = sorted(set(completed) - set(new_by_key))
    if missing:
        # 已完成步骤的副作用已经落地；提案把它删掉会让计划与真实世界脱节。
        raise WorkflowError("replan_invalid")
    if all(key in completed for key in new_by_key):
        # 整份计划只剩已完成步骤：重排没有产出任何可执行工作，任务会卡在
        # awaiting_approval 且没有下一步。拒绝，让用户补充说明后重试。
        raise WorkflowError("replan_invalid")
    for key in completed:
        entry = new_by_key[key]
        old_entry = old_by_key.get(key)
        if old_entry is None:
            raise WorkflowError("replan_invalid")
        # 大正文在计划里只存摘要，旧行的 body_text 才是执行时真正读到的值。
        # 比较要拿「还原后的旧输入」，否则未改动的长正文步骤会被误判为变更。
        old_input = restore_body(
            old_entry.get("input") or {}, completed[key].body_text,
        )
        if (
            entry.get("tool") != old_entry.get("tool")
            or entry.get("input") != old_input
            or entry.get("depends_on") != old_entry.get("depends_on")
        ):
            raise WorkflowError("replan_invalid")
    # 已完成步骤在计划里也沿用服务端原值（title/preview 的措辞变化可忽略，
    # 但输入/依赖/工具必须完全一致）。
    rebuilt_steps = []
    for entry in payload.get("steps") or []:
        key = entry.get("step_id")
        rebuilt_steps.append(
            dict(old_by_key[key]) if key in completed else entry
        )
    payload["steps"] = rebuilt_steps
    # 先按旧的 step 行摘要判断「未改动」，再拆分正文；顺序反了就永远相等不了。
    old_rows = {step.step_key: step for step in existing}
    carried_bodies: dict[str, str] = {}
    for entry in rebuilt_steps:
        key = entry.get("step_id")
        if key in completed:
            continue
        row = old_rows.get(key)
        if (
            row is not None
            and row.body_text
            and entry.get("input") == row.input_json
        ):
            carried_bodies[key] = row.body_text
    body_by_key = split_plan_bodies(payload)
    for key, body in carried_bodies.items():
        body_by_key.setdefault(key, body)

    if completed:
        await session.execute(
            delete(AIWorkflowStep).where(
                AIWorkflowStep.task_id == task.id,
                AIWorkflowStep.step_key.notin_(list(completed)),
            )
        )
    else:
        await session.execute(
            delete(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
        )

    task.plan_json = payload
    task.goal = new_plan.goal
    task.summary = new_plan.summary
    task.plan_version = (task.plan_version or 1) + 1
    task.revision = (task.revision or 1) + 1
    task.status = "needs_clarification" if new_plan.needs_input else "awaiting_approval"
    task.proposed_plan_json = None
    task.proposed_revision = None
    task.replan_feedback = None
    task.replan_target_key = None
    task.replan_error_json = None
    task.last_error_code = None
    task.lease_owner = None
    task.lease_expires_at = None
    await session.flush()

    payload_by_key = {
        item["step_id"]: item for item in payload.get("steps") or []
        if isinstance(item, dict) and isinstance(item.get("step_id"), str)
    }
    created_steps: list[AIWorkflowStep] = []
    for key in new_plan.topological_order():
        if key in completed:
            created_steps.append(completed[key])
            continue
        step = next(item for item in new_plan.steps if item.step_id == key)
        row = AIWorkflowStep(
            task_id=task.id, step_key=step.step_id, tool_name=step.tool,
            input_json=(payload_by_key.get(key) or {}).get("input", step.input),
            body_text=body_by_key.get(key),
            dependency_keys=step.depends_on,
            status=_step_initial_status(step.tool),
            idempotency_key=hashlib.sha256(
                f"ai-v2:{task.user_id}:{task.id}:{task.plan_version}:{step.step_id}".encode()
            ).hexdigest(),
        )
        session.add(row)
        created_steps.append(row)
    await session.flush()
    if task.status != "needs_clarification":
        _activate_ready_checkpoint(task, created_steps)
    session.add(AIWorkflowPlanHistory(
        task_id=task.id, plan_version=task.plan_version,
        revision=task.revision, plan_json=payload, reason=reason,
    ))
    return task


async def owned_task(session: AsyncSession, *, task_id: int, user_id: int,
                     lock: bool = False,
                     populate_existing: bool = False) -> AIWorkflowTask:
    """读当前用户的任务；``lock`` 取 Task X。

    ``populate_existing`` 只给“锁后必须读取锁生效时行值”的调用方使用：
    SQLAlchemy 对 identity map 中已存在的实例默认不覆盖属性，``FOR UPDATE``
    本身只锁行、不刷新 ORM 对象；默认 False 保持既有调用者行为不变。
    """
    query = select(AIWorkflowTask).where(
        AIWorkflowTask.id == task_id, AIWorkflowTask.user_id == user_id
    )
    if lock:
        query = query.with_for_update()
    if populate_existing:
        query = query.execution_options(populate_existing=True)
    task = (await session.execute(query)).scalar_one_or_none()
    if task is None:
        raise WorkflowError("task_not_found")
    return task


async def list_tasks(session: AsyncSession, *, user_id: int,
                     conversation_id: int | None = None,
                     limit: int = 50) -> list[AIWorkflowTask]:
    query = select(AIWorkflowTask).where(AIWorkflowTask.user_id == user_id)
    if conversation_id is not None:
        query = query.where(AIWorkflowTask.conversation_id == conversation_id)
    result = await session.execute(
        query.order_by(AIWorkflowTask.updated_at.desc()).limit(max(1, min(limit, 100)))
    )
    return list(result.scalars().all())


async def task_steps(
    session: AsyncSession, *, task_id: int, populate_existing: bool = False,
) -> list[AIWorkflowStep]:
    query = (
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task_id)
        .order_by(AIWorkflowStep.id)
    )
    if populate_existing:
        query = query.execution_options(populate_existing=True)
    result = await session.execute(query)
    return list(result.scalars().all())


async def _cancel_effect_outcome(
    session: AsyncSession, *, task_id: int, trace_id: str | None = None,
) -> str:
    """取消收口：先废弃未发出的 prepared，再按未决 effect 选终态。

        ``prepared`` 从未离开数据库，取消能真正阻止外呼；``dispatched`` /
        ``ambiguous`` 是已经发出的请求，**必须保留原行**——此时
        任务终态是 ``cancelled_with_effect``，取消不得承诺已阻止。
    """
    await abandon_prepared_for_task(
        session, task_id=task_id, trace_id=trace_id,
    )
    if await task_has_outstanding_effects(session, task_id=task_id):
        return "cancelled_with_effect"
    return "cancelled"


async def request_cancel(session: AsyncSession, *, task_id: int,
                         user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    require_action(task, "cancel")
    task.cancel_requested = 1
    steps = await task_steps(session, task_id=task.id)
    running = False
    for step in steps:
        if step.status == "running":
            running = True
        elif step.status in {"pending", "awaiting_approval", "waiting_manual", "failed", "blocked"}:
            step.status = "cancelled"
            _set_step_error(step, None)
            step.finished_at = _utcnow()
    # 取消与 dispatch 的线性化：本事务持任务行锁，``prepare_effect`` 在
    # 同一把锁上复核取消状态。先赢的结果只有两种——T1 前取消：prepared
    # 被废弃、外呼不会发生；T2 后取消：effect 行保留、任务落
    # ``cancelled_with_effect``（已发出的请求无法撤回）。
    terminal = await _cancel_effect_outcome(session, task_id=task.id)
    if terminal == "cancelled_with_effect" or not running:
        if terminal == "cancelled_with_effect":
            _record_cancel_debt(task=task)
        task.status = terminal
        task.completed_at = _utcnow()
    else:
        task.status = "cancelling"
    await session.commit()
    await session.refresh(task)
    return task


def _apply_step_patch(
    task: AIWorkflowTask, step: AIWorkflowStep,
    patch: dict[str, Any], registry: ToolRegistry,
) -> None:
    """Merge one step's user edit into memory; caller owns the transaction.

    Shared by PATCH and 「改完直接批准」so both paths enforce the same
    whitelist, merge and validation rules. Raises WorkflowError before any
    mutation when the patch is invalid, so a failed approve leaves nothing
    half-written.
    """
    form = TOOL_FORMS.get(step.tool_name)
    definition = registry.get(step.tool_name)
    if form is None or definition is None:
        # 没有业务表单的步骤（删除/笼统步骤）只能驳回后二次对话，不能直接改。
        raise WorkflowError("step_not_editable")
    if not patch:
        raise WorkflowError("empty_patch")
    if set(patch) - {field.name for field in form.fields}:
        raise WorkflowError("field_not_editable")

    # plan_json / input_json 只存正文前缀；先还原再合并，否则改个名字就会
    # 把完整模板正文截成 2k 存回去。
    current = restore_body(step.input_json, step.body_text)
    try:
        validated = definition.input_model.model_validate({**current, **patch})
    except ValidationError as exc:
        raise WorkflowError("invalid_step_input") from exc
    # exclude_unset：未提交字段保持「未设置」，执行器仍可对缺省字段做派生
    # （如 create 的可见性默认）；显式提交的值（含校验器归一化结果）照常物化。
    data = validated.model_dump(mode="python", by_alias=True, exclude_unset=True)
    summary, body = split_body(step.tool_name, data)

    # 整体赋值而不是原地改 dict/list：JSON 列的原地变更不一定被 flush 检出。
    plan_json = dict(task.plan_json or {})
    plan_steps = []
    for item in plan_json.get("steps") or []:
        item = dict(item) if isinstance(item, dict) else item
        if isinstance(item, dict) and item.get("step_id") == step.step_key:
            item["input"] = summary
        plan_steps.append(item)
    plan_json["steps"] = plan_steps
    task.plan_json = plan_json

    step.input_json = summary
    step.body_text = body
    step.approval_digest = None
    step.approved_at = None
    step.impact_digest = None
    step.status = "awaiting_approval"
    _set_step_error(step, None)
    task.revision = (task.revision or 1) + 1
    # 单步输入被改后，未确认的重排提案基于旧输入，必须作废。
    had_proposal = task.proposed_plan_json is not None
    task.proposed_plan_json = None
    task.proposed_revision = None
    if had_proposal and task.status == "needs_clarification":
        # 提案的问题已随提案作废；live plan 若本来不缺答案，必须离开
        # needs_clarification，否则会留下「无问题但只能取消」的死状态。
        try:
            live_plan = TaskPlan.model_validate(task.plan_json)
        except (ValidationError, ValueError, TypeError):
            live_plan = None
        if live_plan is None or not live_plan.needs_input:
            task.status = "awaiting_approval"
    # needs_clarification 不抬状态：任务还欠 required 澄清答案，批准/执行
    # 的 needs_input 门仍在。把它抬回 awaiting_approval 等于绕过回答前提。
    elif task.status not in {"paused", "needs_clarification"}:
        task.status = "awaiting_approval"


async def update_step_input(
    session: AsyncSession, *, task_id: int, user_id: int, step_key: str,
    patch: dict[str, Any], revision: int | None, registry: ToolRegistry,
) -> AIWorkflowTask:
    """Apply a user edit to one step's input and invalidate its approval.

    ``patch`` carries only the fields the user changed. The stored input is
    merged and re-validated against the tool's full input model, so the model
    contract—not the browser—stays the whitelist for what can be written.
    """
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    if revision is not None and revision != (task.revision or 1):
        raise WorkflowError("revision_conflict")
    # needs_clarification 也允许保存：改输入不等于执行，
    # approve/run 的 needs_input 检查照旧拦着；改完路由层会重跑 review。
    # 状态不抬回 awaiting_approval 的特判在 _apply_step_patch。
    # blocked 可以保存（改完由路由重跑 review），但不可执行/批准。
    require_action(task, "edit")
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == step_key,
        ).with_for_update()
    )).scalar_one_or_none()
    if step is None:
        raise WorkflowError("step_not_found")
    if step.status not in EDITABLE_STEP_STATUSES:
        raise WorkflowError("step_not_editable")

    _apply_step_patch(task, step, patch, registry)
    await reset_dependents(session, task=task, changed_step_key=step_key)
    await session.commit()
    await session.refresh(task)
    return task


async def _bind_delete_impact(
    session: AsyncSession, task: AIWorkflowTask, step: AIWorkflowStep,
) -> None:
    """删除步骤：把当前影响摘要写进行，供审批 digest 与执行前比对共用。"""
    from app.services.ai_assistant.v2.delete_tools import step_delete_impact

    user = await session.get(User, task.user_id)
    if user is None:
        raise WorkflowError("task_not_found")
    impact = await step_delete_impact(session, task=task, step=step)
    step.impact_digest = impact["impact_digest"]


def _canonical_digest(payload: Any) -> str:
    # 唯一实现移到 effects.canonical_digest：审批快照与 effect 输入摘要必须
    # 用同一份序列化选项，否则 T2 的 digest CAS 永远失配。
    return canonical_digest(payload)


async def _unconsumed_effect_ordinals(
    session: AsyncSession, step: AIWorkflowStep, definition: Any,
) -> tuple[int, ...]:
    """「未消费 ordinal」判定。

        已消费只看 **effect 行状态**（dispatched/ambiguous/终态）；effect 行不存在
        或仍 ``prepared`` 都算未消费。``platform_db_write`` 不入账本，但也不能再拿
        ``attempts > 0`` 当「已消费」代理——失败重试后的再次 approve 必须能产生
        新 record。
    """
    if definition is None:
        return (0,)
    if definition.approval_mode != "per_action":
        # auto/manual/rejected 没有用户批准事件：auto 的走 write_audit，
        # 不得伪造 approved_by。
        return ()
    if definition.effect_class == "none":
        return ()
    if definition.effect_class == "platform_db_write":
        if step.status in {"completed", "skipped", "cancelled"}:
            return ()
        return (0,)
    ordinals = tuple(getattr(definition, "effect_ordinals", (0,)) or (0,))
    pending: list[int] = []
    for ordinal in ordinals:
        gen = await current_generation(
            session, task_id=step.task_id, step_key=step.step_key,
            effect_ordinal=ordinal,
        )
        states = await effect_states_for_slot(
            session, task_id=step.task_id, step_key=step.step_key,
            effect_ordinal=ordinal, generation=gen,
        )
        # 仅考察当前代次：confirm_retry / retry_failed_step 推进新代后必须重新签批。
        if not states or "prepared" in states:
            pending.append(ordinal)
    return tuple(pending)


def _resolve_output_pointer(output: Any, pointer: str) -> Any:
    """Resolve the restricted JSON Pointer used by a typed step-output reference."""
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return None
    current = output
    for segment in pointer[1:].split("/"):
        if isinstance(current, dict):
            if segment not in current:
                return None
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            index = int(segment)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


async def resolve_step_grant_target(
    session: AsyncSession, *, step: AIWorkflowStep, steps: list[AIWorkflowStep],
) -> int | None:
    """解析步骤的授权目标项目。

    approve（批准即授权）与 ``/steps/{key}/grant`` 路由共用这一份实现：
    两边各写一份时，五元组的 project_id 会在「$ref 解析时机」上漂移，
    表现为「点完授权仍然执行不了」。
    """
    project_id = None
    raw = step.input_json or {}
    raw_project = raw.get("project_id")
    if isinstance(raw_project, int) and not isinstance(raw_project, bool):
        project_id = raw_project
    elif isinstance(raw_project, dict) and raw_project.get("$ref") == "step_output":
        prior = next(
            (item for item in steps if item.step_key == raw_project.get("step_id")),
            None,
        )
        if prior and isinstance(prior.output_json, (dict, list)):
            resolved_project = _resolve_output_pointer(
                prior.output_json, raw_project.get("path", "")
            )
            project_id = resolved_project if type(resolved_project) is int else None
    raw_api = raw.get("api_id")
    api_id = raw_api if isinstance(raw_api, int) and not isinstance(raw_api, bool) else None
    if isinstance(raw_api, dict) and raw_api.get("$ref") == "step_output":
        prior = next(
            (item for item in steps if item.step_key == raw_api.get("step_id")),
            None,
        )
        if prior and isinstance(prior.output_json, (dict, list)):
            resolved_api = _resolve_output_pointer(
                prior.output_json, raw_api.get("path", "")
            )
            api_id = resolved_api if type(resolved_api) is int else None
    if project_id is None and isinstance(api_id, int) and not isinstance(api_id, bool):
        from app.models.api import Api

        api = await session.get(Api, api_id)
        project_id = api.project_id if api else None
    raw_dir = raw.get("directory_id")
    dir_id = raw_dir if isinstance(raw_dir, int) and not isinstance(raw_dir, bool) else None
    if isinstance(raw_dir, dict) and raw_dir.get("$ref") == "step_output":
        prior = next(
            (item for item in steps if item.step_key == raw_dir.get("step_id")),
            None,
        )
        if prior and isinstance(prior.output_json, (dict, list)):
            resolved_dir = _resolve_output_pointer(
                prior.output_json, raw_dir.get("path", "")
            )
            dir_id = resolved_dir if type(resolved_dir) is int else None
    if project_id is None and isinstance(dir_id, int) and not isinstance(dir_id, bool):
        from app.models.directory import Directory

        directory = await session.get(Directory, dir_id)
        project_id = directory.project_id if directory else None
    return project_id


async def _grant_capability_for_approval(
    session: AsyncSession, *, task: AIWorkflowTask, step: AIWorkflowStep,
    steps: list[AIWorkflowStep], definition: Any, user_id: int,
) -> int | None:
    """批准即授权：与 approve 同一事务，返回解析出的项目。

        只作用于 ``per_action`` 的 conversation_grant 工具；
        ``requires_project`` 且 $ref 尚未解析时**不落授权**——写成
          project_id=NULL 会在执行时五元组失配。spec 的 ``pending_grant`` 属
          ，本任务只报告不复用（b301-defer）。
        唯一键冲突翻译成 typed error：并发 approve 的输家拿到
          ``grant_conflict``，不静默吞掉。
    """
    if (
        definition is None
        or task.conversation_id is None
        or definition.approval_mode != "per_action"
        or definition.grant_mode != "conversation_grant"
        or not definition.capability
        or definition.grant_action not in ("create", "update")
    ):
        return None
    project_id = await resolve_step_grant_target(
        session, step=step, steps=steps,
    )
    if definition.requires_project and project_id is None:
        return None
    try:
        await authorize_grant(
            session, user_id=user_id,
            conversation_id=task.conversation_id,
            project_id=project_id, capability=definition.capability,
            action=definition.grant_action,
        )
    except IntegrityError as exc:
        await session.rollback()
        raise WorkflowError("grant_conflict") from exc
    return project_id


def _approval_record_snapshots(
    *, task: AIWorkflowTask, step: AIWorkflowStep, ordinal: int,
    approval_digest: str, title: str, granted_project_id: int | None,
    definition: Any, approved_by: int,
) -> dict[str, str]:
    """审批快照摘要。

        ``approval_stale`` 的五快照**比较**依赖 effect 行；本任务先把
        五个摘要按可复算的保守口径固化进 record，比较逻辑不提前实现。
    """
    input_json = step.input_json if isinstance(step.input_json, dict) else {}
    target_keys = ("project_id", "api_id", "op_ids", "target", "id")
    return {
        "approval_digest": approval_digest,
        "input_digest": _canonical_digest({
            "tool": step.tool_name,
            "schema_version": step.schema_version,
            "input": input_json,
            "effect_ordinal": ordinal,
        }),
        "preview_digest": _canonical_digest({
            "title": title,
            "tool": step.tool_name,
            "schema_version": step.schema_version,
        }),
        "target_snapshot_digest": _canonical_digest({
            "project_id": granted_project_id,
            "target": {
                key: input_json[key] for key in target_keys if key in input_json
            },
        }),
        "permission_snapshot_digest": _canonical_digest({
            "user_id": task.user_id,
            "approved_by": approved_by,
            "capability": (
                definition.capability if definition is not None else None
            ),
            "action": (
                definition.grant_action if definition is not None else None
            ),
            "project_id": granted_project_id,
        }),
    }


@asynccontextmanager
async def _effect_scope_guard(
    session: AsyncSession, *, user_id: int | None, scope_key: str | None,
):
    """approve 与 dispatch 共用同一把 scope 锁（锁序 task→step→scope→effect）。"""
    if scope_key is None:
        yield
        return
    async with lock_effect_scope(
        session, user_id=user_id, scope_key=scope_key,
    ):
        yield


async def approve_step(
    session: AsyncSession, *, task_id: int, step_key: str, user_id: int,
    digest: str | None = None, input_patch: dict[str, Any] | None = None,
    revision: int | None = None, registry: ToolRegistry | None = None,
) -> AIWorkflowStep:
    """Approve one step; optionally apply the user's unsaved form edits first.

    ``digest`` is the snapshot the user saw. When ``input_patch`` is present
    the patch is validated and applied in this same transaction, the digest
    is recomputed over the new values, and only then does the step become
    ``pending``—a failed edit rolls the whole approval back.
    """
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    if revision is not None and revision != (task.revision or 1):
        raise WorkflowError("revision_conflict")
    if task.cancel_requested:
        raise WorkflowError("task_cancelled")
    plan = TaskPlan.model_validate(task.plan_json)
    if plan.needs_input:
        raise WorkflowError("task_needs_clarification")
    require_action(task, "approve")
    # step 锁同样要取锁生效时的行值：路由已用普通读预读 steps，并发执行方
    # 提交 failed/completed/cancelled 后，旧实例仍是 awaiting_approval，
    # 会把终态步骤重新置 pending（同一路由的第三个面）。
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == step_key,
        ).with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if step is None:
        raise WorkflowError("step_not_found")
    if (
        step.tool_name == MANUAL_CHECKPOINT_TOOL
        or step.status not in {"awaiting_approval", "pending"}
    ):
        raise WorkflowError("step_not_approvable")
    definition = registry.get(step.tool_name) if registry is not None else None
    # 删除步骤的「所见即所批」必须包含影响范围：先把当前影响算出来写进
    if definition is not None and definition.requires_impact:
        await _bind_delete_impact(session, task, step)
    # 「所见即所批」的凭据（改动本身还要过 input model 校验）。
    if digest is not None:
        expected = step_digest(task, step)
        if not hmac.compare_digest(expected, digest):
            raise WorkflowError("approval_digest_mismatch")
    if input_patch:
        if registry is None:
            raise WorkflowError("step_not_editable")
        _apply_step_patch(task, step, input_patch, registry)
        await reset_dependents(session, task=task, changed_step_key=step_key)
        if definition is not None and definition.requires_impact:
            # 目标被改过：影响摘要必须按新目标重算，不能沿用旧目标的。
            await _bind_delete_impact(session, task, step)
    elif digest is None:
        raise WorkflowError("approval_digest_required")
    # 应用改动后按新值重算：execute_next_step 会再次比对，防止批准后
    # 计划又被改写（revision/plan_version/depends_on 都在 digest 里）。
    expected = step_digest(task, step)
    # 锁序 task→step→record：record 区间先占住，并发的同 step approve 在
    # 这里排队；record 是 append-only，插入本身不需要行锁。
    await session.execute(
        select(AIWorkflowApprovalRecord.id).where(
            AIWorkflowApprovalRecord.task_id == task.id,
            AIWorkflowApprovalRecord.step_key == step_key,
        ).with_for_update()
    )
    steps = await task_steps(session, task_id=task.id)
    granted_project_id = await _grant_capability_for_approval(
        session, task=task, step=step, steps=steps,
        definition=definition, user_id=user_id,
    )
    scope_key = None
    if definition is not None and definition.effect_class in LEDGER_EFFECT_CLASSES:
        scope_key = derive_effect_scope_key(
            user_id=task.user_id, effect_class=definition.effect_class,
            resolved_input=step.input_json if isinstance(step.input_json, dict) else {},
        )
    approved_at = _utcnow()
    async with _effect_scope_guard(
        session, user_id=task.user_id, scope_key=scope_key,
    ):
        pending_ordinals = await _unconsumed_effect_ordinals(
            session, step, definition,
        )
        new_records: list[tuple[int, AIWorkflowApprovalRecord]] = []
        if pending_ordinals:
            planned = next(
                (item for item in plan.steps if item.step_id == step_key), None,
            )
            title = planned.title if planned is not None else ""
            for ordinal in pending_ordinals:
                record = AIWorkflowApprovalRecord(
                    task_id=task.id,
                    step_key=step_key,
                    effect_ordinal=ordinal,
                    plan_revision=(task.revision or 1),
                    approved_by=user_id,
                    approved_at=approved_at,
                    **_approval_record_snapshots(
                        task=task, step=step, ordinal=ordinal,
                        approval_digest=expected, title=title,
                        granted_project_id=granted_project_id,
                        definition=definition, approved_by=user_id,
                    ),
                )
                session.add(record)
                new_records.append((ordinal, record))
            await session.flush()
            # 存在未消费 allocation 时逐 ordinal 换绑 prepared 行；scope 变了
            # 就不换绑。
            if scope_key is not None:
                for ordinal, record in new_records:
                    await session.execute(
                        update(AIWorkflowEffect).where(
                            AIWorkflowEffect.task_id == task.id,
                            AIWorkflowEffect.step_key == step_key,
                            AIWorkflowEffect.effect_ordinal == ordinal,
                            AIWorkflowEffect.state == "prepared",
                            AIWorkflowEffect.effect_scope_key == scope_key,
                        ).values(approval_record_id=record.id)
                    )
    step.approval_digest = expected
    step.approved_at = approved_at
    step.status = "pending"
    _set_step_error(step, None)
    task.status = "queued"
    await session.commit()
    await session.refresh(step)
    return step


async def confirm_retry(
    session: AsyncSession, *, task_id: int, step_key: str,
    effect_ordinal: int, effect_id: int, confirmation_token: str,
    reason: str, user_id: int, delegated: bool = False,
) -> AIWorkflowEffectGeneration:
    """generation 分配的唯一原子入口。

        只分配代次、**不插 effect 行**；分配行存在而 effect 行未创建是合法中间态
        （恢复扫描只把步骤拉回审批，不复用旧代）。``reconcile_not_executed`` 的
        对账事务本身禁止分配新代——那是另一个入口，不在这里。
    """
    if reason not in RECONCILE_KINDS:
        raise WorkflowError(
            "confirm_retry_reason_invalid",
            f"reason 必须是 {', '.join(RECONCILE_KINDS)}",
        )
    if not isinstance(confirmation_token, str) or not confirmation_token.strip():
        raise WorkflowError("confirmation_token_required")

    # 锁序遵守 User → Task → Step → Scope → Effect（避免先 Task X 再 User S 逆序）：
    # 非委派入口通过 refresh_actor_current 拦截已删除/已禁用账号；
    # 委派入口已由 reconcile._authorize 持有 Project S 并刷新放行真实操作人 actor，此处仅确认主体存在。
    user_row = (await session.execute(
        select(User).where(User.id == user_id)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if delegated:
        user = user_row
    elif user_row is not None:
        from app.deps import refresh_actor_current

        user = await refresh_actor_current(session, user_row)
    else:
        user = None
    if user is None:
        raise WorkflowError(PERMISSION_DENIED_ERROR_CODE)

    # 步骤 2：按锁序 task → step → scope → effect 加锁（加 populate_existing 避开预载旧快照）。
    task = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if task is None:
        raise WorkflowError("task_not_found")
    if task.user_id != user_id and not bool(getattr(user, "is_admin", False)):
        raise WorkflowError(PERMISSION_DENIED_ERROR_CODE)
    require_action(task, "confirm_retry")
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == step_key,
        ).with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if step is None:
        raise WorkflowError("step_not_found")
    effect = (await session.execute(
        select(AIWorkflowEffect).where(AIWorkflowEffect.id == effect_id)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if (
        effect is None
        or effect.task_id != task_id
        or effect.step_key != step_key
        or effect.effect_ordinal != effect_ordinal
    ):
        raise WorkflowError("effect_not_found")

    # 步骤 1：reason 前置状态 + token 未消费。
    allowed_states = {
        "reconcile_not_executed": {"reconciled_not_executed"},
        "scope_changed": {"abandoned", "reconciled_not_executed"},
        "abandoned_retry": {"abandoned", "failed_known"},
    }[reason]
    if effect.state not in allowed_states:
        raise WorkflowError(
            "confirm_retry_invalid_state",
            f"{reason} 不能用于 {effect.state} 的 effect",
        )
    consumed = (await session.execute(
        select(AIWorkflowEffectGeneration.id).where(
            AIWorkflowEffectGeneration.token == confirmation_token,
        )
    )).first()
    if consumed is not None:
        raise WorkflowError("confirmation_token_consumed")

    async with lock_effect_scope(
        session, user_id=task.user_id, scope_key=effect.effect_scope_key,
    ):
        await lock_effect_row(session, effect.id)
        effect = (await session.execute(
            select(AIWorkflowEffect).where(AIWorkflowEffect.id == effect_id)
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        if effect is None:
            raise WorkflowError("effect_not_found")
        if effect.state not in allowed_states:
            raise WorkflowError(
                "confirm_retry_invalid_state",
                f"{reason} 不能用于 {effect.state} 的 effect",
            )
        # 步骤 3：scope 有 dispatched/ambiguous → 拒绝。
        blocking = (await session.execute(
            select(AIWorkflowEffect.id).where(
                AIWorkflowEffect.user_id == task.user_id,
                AIWorkflowEffect.effect_scope_key == effect.effect_scope_key,
                AIWorkflowEffect.state.in_(("dispatched", "ambiguous")),
            ).limit(1)
        )).first()
        if blocking is not None:
            raise WorkflowError("scope_busy", "scope 仍有未对账的 effect")
        # 步骤 4：该 slot 所有 prepared CAS 成 abandoned；rowcount 不符 → 回滚。
        expected, actual = await abandon_prepared_in_slot(
            session, task_id=task_id, step_key=step_key,
            effect_ordinal=effect_ordinal, reconcile_kind="abandoned_retry",
        )
        if expected != actual:
            await session.rollback()
            raise WorkflowError("scope_busy", "废弃 prepared 时被并发改写")
        # 步骤 5：按 active 条件清 scope、epoch+1。
        await session.execute(
            update(AIWorkflowEffectScope).where(
                AIWorkflowEffectScope.user_id == task.user_id,
                AIWorkflowEffectScope.effect_scope_key == effect.effect_scope_key,
                AIWorkflowEffectScope.active_effect_id == effect.id,
            ).values(
                active_effect_id=None,
                epoch=AIWorkflowEffectScope.epoch + 1,
                state_version=AIWorkflowEffectScope.state_version + 1,
            )
        )
        # 步骤 6：校验 MAX(generation)==from_generation，再写分配行。
        generation = await current_generation(
            session, task_id=task_id, step_key=step_key,
            effect_ordinal=effect_ordinal,
        )
        if generation != effect.generation:
            await session.rollback()
            raise WorkflowError(
                "generation_superseded",
                f"当前代次 {generation}，该 effect 属于 {effect.generation}",
            )
        row = await allocate_generation(
            session, task_id=task_id, step_key=step_key,
            effect_ordinal=effect_ordinal, token=confirmation_token.strip(),
            approval_record_id=effect.approval_record_id,
            confirmation_digest=canonical_digest({
                "effect_id": effect.id,
                "token": confirmation_token.strip(),
                "reason": reason,
                "effect_ordinal": effect_ordinal,
            }),
            reason=reason,
        )
        # 步骤 7：步骤回审批 + ；旧 approval_digest 必须清掉，否则不经
        # 重新 approve 就能执行。
        step.status = "awaiting_approval"
        step.approval_digest = None
        step.approved_at = None
        step.finished_at = None
        _set_step_error(step, None)
        task.status = "awaiting_approval"
        session.add(AuditLog(
            project_id=task.project_id,
            user_id=user_id,
            username=getattr(user, "username", "") or str(user_id),
            action="confirm_retry",
            resource_type="ai_effect",
            resource_id=effect.id,
            resource_name=(effect.effect_identity or "")[:200],
            snapshot_before={
                "reason": reason,
                "effect_state": effect.state,
                "from_generation": generation,
                "step_key": step_key,
                "effect_ordinal": effect_ordinal,
            },
        ))
    await session.commit()
    await session.refresh(row)
    return row


async def pause_task(session: AsyncSession, *, task_id: int,
                     user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    require_action(task, "pause")
    task.pause_requested = 1
    task.status = "paused"
    await session.commit()
    await session.refresh(task)
    return task


async def resume_task(session: AsyncSession, *, task_id: int,
                      user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    require_action(task, "resume")
    task.pause_requested = 0
    steps = await task_steps(session, task_id=task.id)
    # 恢复不是「回到审批」：待补充信息的任务即使被暂停过，恢复后仍要等
    # 用户回答问题，否则 plan_json 不完整却被放行去批准/执行。
    if TaskPlan.model_validate(task.plan_json).needs_input:
        task.status = "needs_clarification"
    else:
        task.status = "awaiting_approval" if any(
            step.status == "awaiting_approval" for step in steps
        ) else "queued"
    await session.commit()
    await session.refresh(task)
    return task


async def retry_failed_step(session: AsyncSession, *, task_id: int,
                            step_key: str, user_id: int) -> AIWorkflowTask:
    task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
    require_action(task, "retry")
    if task.cancel_requested:
        raise WorkflowError("task_not_retryable")
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == step_key,
        ).with_for_update()
    )).scalar_one_or_none()
    if step is None:
        raise WorkflowError("step_not_found")
    # P1-6：权限被拒是「外部开关挡住」，不是执行失败。开启后必须允许重试，
    # 否则用户永远卡在 blocked；其它 blocked 错误码仍不可被 retry 吞掉。
    permission_blocked = (
        step.status == "blocked"
        and step.error_code == PERMISSION_DENIED_ERROR_CODE
    )
    if (step.status != "failed" and not permission_blocked) or step.attempts >= MAX_ATTEMPTS:
        raise WorkflowError("step_not_retryable")
    # 账本步骤 failed_known 重试时必须按 task -> step -> scope -> effect 顺序推进新代次，
    # 否则同 generation 再次 prepare_effect 会撞 uk_ai_effect_identity 唯一键。
    slot_effects = list((await session.execute(
        select(AIWorkflowEffect)
        .where(
            AIWorkflowEffect.task_id == task.id,
            AIWorkflowEffect.step_key == step.step_key,
        )
        .order_by(AIWorkflowEffect.effect_ordinal.asc(), AIWorkflowEffect.id.asc())
    )).scalars().all())
    for ordinal in sorted({int(e.effect_ordinal) for e in slot_effects}):
        gen = await current_generation(
            session, task_id=task.id, step_key=step.step_key,
            effect_ordinal=ordinal,
        )
        latest = next(
            (
                e for e in reversed(slot_effects)
                if int(e.effect_ordinal) == ordinal and int(e.generation or 0) == gen
            ),
            None,
        )
        if latest is None:
            continue
        if latest.state in ("dispatched", "ambiguous"):
            raise WorkflowError("scope_busy", "effect 仍有未对账项")
        if latest.state in ("failed_known", "abandoned", "reconciled_not_executed"):
            async with lock_effect_scope(
                session, user_id=task.user_id, scope_key=latest.effect_scope_key,
            ):
                await lock_effect_row(session, latest.id)
                fresh = (await session.execute(
                    select(AIWorkflowEffect).where(AIWorkflowEffect.id == latest.id)
                    .execution_options(populate_existing=True)
                )).scalar_one()
                if fresh.state in ("dispatched", "ambiguous"):
                    raise WorkflowError("scope_busy", "effect 仍有未对账项")
                cur_gen = await current_generation(
                    session, task_id=task.id, step_key=step.step_key,
                    effect_ordinal=ordinal,
                )
                if cur_gen == int(fresh.generation or 0):
                    await session.execute(
                        update(AIWorkflowEffectScope).where(
                            AIWorkflowEffectScope.user_id == task.user_id,
                            AIWorkflowEffectScope.effect_scope_key == fresh.effect_scope_key,
                            AIWorkflowEffectScope.active_effect_id == fresh.id,
                        ).values(
                            active_effect_id=None,
                            epoch=AIWorkflowEffectScope.epoch + 1,
                            state_version=AIWorkflowEffectScope.state_version + 1,
                        )
                    )
                    await allocate_generation(
                        session,
                        task_id=task.id,
                        step_key=step.step_key,
                        effect_ordinal=ordinal,
                        token=f"retry-failed-{uuid.uuid4().hex}",
                        approval_record_id=fresh.approval_record_id,
                        confirmation_digest=canonical_digest({
                            "effect_id": fresh.id,
                            "step_key": step.step_key,
                            "effect_ordinal": ordinal,
                            "from_generation": cur_gen,
                        }),
                        reason="abandoned_retry",
                    )
    step.status = "awaiting_approval"
    _set_step_error(step, None)
    step.approval_digest = None
    step.approved_at = None
    step.impact_digest = None
    step.started_at = None
    step.finished_at = None
    task.status = "awaiting_approval"
    await session.commit()
    await session.refresh(task)
    return task

def _definition_effect_ordinals(definition: Any) -> tuple[int, ...]:
    ordinals = tuple(getattr(definition, "effect_ordinals", (0,)) or (0,))
    return ordinals


async def _latest_approval_record_id(
    session: AsyncSession, *, task_id: int | None, step_key: str,
    effect_ordinal: int,
) -> int | None:
    return (await session.execute(
        select(AIWorkflowApprovalRecord.id).where(
            AIWorkflowApprovalRecord.task_id == task_id,
            AIWorkflowApprovalRecord.step_key == step_key,
            AIWorkflowApprovalRecord.effect_ordinal == effect_ordinal,
        ).order_by(AIWorkflowApprovalRecord.id.desc()).limit(1)
    )).scalar()


async def _prepare_dispatch_handles(
    session: AsyncSession, *, task: AIWorkflowTask, step: AIWorkflowStep,
    definition: Any, trace_id: str | None = None,
) -> list[tuple[int, str]]:
    """T1 prepare + T2 dispatch（同一事务）；返回 (effect_id, 新 owner token)。

    每个 ordinal 独立 generation 与 digest；approval record 取该 slot 最新
    一条（approve append-only，不按 ordinal 去重）。T2 0 行必须走 loser 分支，
    不能把「没派发出去」当成功。
    """
    resolved_input = step.input_json if isinstance(step.input_json, dict) else {}
    scope_key = derive_effect_scope_key(
        user_id=task.user_id, effect_class=definition.effect_class,
        resolved_input=resolved_input,
    )
    handles: list[tuple[int, str]] = []
    for ordinal in _definition_effect_ordinals(definition):
        record_id = None
        if definition.approval_mode == "per_action":
            record_id = await _latest_approval_record_id(
                session, task_id=task.id, step_key=step.step_key,
                effect_ordinal=ordinal,
            )
            if record_id is None:
                raise WorkflowError("approval_required")
        generation = await current_generation(
            session, task_id=task.id, step_key=step.step_key,
            effect_ordinal=ordinal,
        )
        digest = effect_input_digest(
            tool=definition.name, schema_version=definition.schema_version,
            resolved_input=resolved_input, effect_ordinal=ordinal,
        )
        effect = await prepare_effect(
            session, task=task, step=step, definition=definition,
            effect_ordinal=ordinal, generation=generation,
            scope_key=scope_key, input_digest=digest,
            approval_record_id=record_id, trace_id=trace_id,
        )
        token = await dispatch_effect(
            session, effect_id=effect.id,
            owner_token=effect.dispatch_owner_token,
            attempt_no=effect.attempt_no, scope_epoch=effect.scope_epoch,
            input_digest=digest, approval_record_id=record_id,
            trace_id=trace_id,
        )
        if token is None:
            branch = await classify_dispatch_loss(
                session, effect_id=effect.id, input_digest=digest,
                approval_record_id=record_id,
            )
            code = {
                "reconcile": "scope_busy",
                "effect_input_changed": "effect_input_changed",
                "approval_stale": "approval_stale",
                "generation_superseded": "generation_superseded",
                "confirm_retry": "confirm_retry_required",
                "replay": "effect_already_succeeded",
            }.get(branch, "scope_busy")
            raise WorkflowError(code)
        handles.append((effect.id, token))
    return handles


#: effect 账本状态分组：迟到结果与账本冲突时，用主库权威读归并步骤终态。
#: **只列白名单**——未知/未来新增状态一律 fail-closed，绝不默认成功。
_EFFECT_SUCCESS_STATES = frozenset({"succeeded", "reconciled_succeeded"})
_EFFECT_KNOWN_FAILURE_STATES = frozenset({
    "failed_known", "reconciled_not_executed",
})


async def _authoritative_outcome_status(
    session: AsyncSession, *, effect_ids: Sequence[int],
) -> tuple[str, str | None]:
    """``mark_effect_outcome`` CAS 0 行后的权威归并。

        迟到结果**不得覆盖账本**：以主库状态决定步骤终态。

        全部 ``succeeded`` / ``reconciled_succeeded`` → ``completed``；
        全部是已知终态且含失败/未执行 → ``failed``；
        其余（``dispatched`` / ``ambiguous`` / ``abandoned`` / 未知状态 /
          权威读失败）→ ``awaiting_reconciliation``。

        ``abandoned`` 语义是「未执行」，**不得默认成功**；任何未列名的状态
        （含未来新增）都走 fail-closed 分支，必须显式加入白名单才可能 completed。
    """
    states = await authoritative_effect_states(session, effect_ids)
    if states is None or any(
        state not in _EFFECT_SUCCESS_STATES
        and state not in _EFFECT_KNOWN_FAILURE_STATES
        for state in states
    ):
        return "awaiting_reconciliation", "effect_outcome_unknown"
    if any(state in _EFFECT_KNOWN_FAILURE_STATES for state in states):
        return "failed", "effect_failed_known"
    return "completed", None


async def _task_has_ledger_rows(session: AsyncSession, task_id: int) -> bool:
    return (await session.execute(
        select(AIWorkflowEffect.id)
        .where(AIWorkflowEffect.task_id == task_id)
        .limit(1)
    )).first() is not None


async def _assert_protocol_supported(
    session: AsyncSession, *, task: AIWorkflowTask,
    supported_protocol_version: int,
) -> None:
    """拒绝对当前 worker 不兼容的任务，且发生在任何写操作之前。

    ``claim_step`` 的 SQL 谓词是真正的围栏；这里负责在 pause/cancel/状态
    落库等副作用之前给出可诊断的稳定码，而不是走完流程只拿到
    ``step_already_leased``。两处判据共用同一组常量。
    """
    version = task.protocol_version
    if version is not None and version > supported_protocol_version:
        raise WorkflowError("protocol_version_unsupported")
    if supported_protocol_version >= CURRENT_PROTOCOL_VERSION:
        return
    if task.status in PROTOCOL_V2_STATUSES:
        raise WorkflowError("protocol_version_unsupported")
    if await _task_has_ledger_rows(session, task.id):
        raise WorkflowError("protocol_version_unsupported")


async def execute_next_step(
    session: AsyncSession, *, task_id: int, user_id: int, worker_id: str,
    registry: ToolRegistry,
    authorize: Callable[[AIWorkflowTask, AIWorkflowStep, Any], Awaitable[None]],
    permissions: UserAIPermissions | None = None,
    supported_protocol_version: int = CURRENT_PROTOCOL_VERSION,
) -> AIWorkflowTask:
    """Execute one ready step. Authorization is rechecked immediately before call.

    ``permissions`` must be the caller's fresh server-side snapshot. ``None`` is
    fail-closed (every write action is denied) and logs a warning so a missed
    call site is visible instead of silently skipping the gate.

    ``supported_protocol_version`` lets a rollback-era binary declare what it
    understands; the same value is passed to ``claim_step`` so the fence is
    enforced in SQL, not only by this early typed refusal.
    """
    trace_id = obs.new_trace_id()
    # 锁后读 status/plan/pause/cancel：/run 路由先用普通读预载过实例，
    # 并发 cancel/pause 在预读与锁读之间提交时必须读锁生效时的行值，
    # 否则取消门失守后会继续 claim/外呼。
    task = await owned_task(
        session, task_id=task_id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    try:
        await _assert_protocol_supported(
            session, task=task,
            supported_protocol_version=supported_protocol_version,
        )
    except WorkflowError as exc:
        if exc.code == "protocol_version_unsupported":
            # 协议拒绝与普通失败分开落日志：重试这类任务只会继续被拒。
            obs.log_event(
                "protocol_rejected", level=logging.WARNING,
                task_id=task.id, conversation_id=task.conversation_id,
                trace_id=trace_id, error_code=exc.code,
                worker_supported=supported_protocol_version,
            )
        raise
    require_action(task, "run")
    if TaskPlan.model_validate(task.plan_json).needs_input:
        raise WorkflowError("task_needs_clarification")
    if task.pause_requested:
        task.status = "paused"
        await session.commit()
        return task
    if task.cancel_requested:
        for pending in (await task_steps(session, task_id=task.id)):
            if pending.status in {"pending", "awaiting_approval", "waiting_manual"}:
                pending.status = "cancelled"
        terminal = await _cancel_effect_outcome(
            session, task_id=task.id, trace_id=trace_id,
        )
        if task.status != "cancelled_with_effect":
            if terminal == "cancelled_with_effect":
                _record_cancel_debt(task=task)
            task.status = terminal
        task.completed_at = task.completed_at or _utcnow()
        await session.commit()
        return task

    steps = await task_steps(session, task_id=task.id)
    ref_issues = preflight_step_refs(task, steps, registry)
    if ref_issues:
        by_step: dict[str, ToolValidationIssue] = {}
        for issue in ref_issues:
            by_step.setdefault(issue.step_id, issue)
        for item in steps:
            issue = by_step.get(item.step_key)
            if issue is not None and item.status in {"pending", "awaiting_approval"}:
                item.status = "blocked"
                item.error_code = issue.code
                item.error_detail = _issue_detail(issue)
        task.status = "blocked"
        await session.commit()
        await session.refresh(task)
        return task
    # A worker may disappear after claiming a step. Since all current V2 executors
    # perform their writes in this same DB transaction, an expired lease can be
    # safely reclaimed: an uncommitted tool write is rolled back with the worker.
    # The reclaim only bumps crash_count; semantic attempts are untouched.
    now = _utcnow()
    await _reclaim_expired_step_leases(session, task=task, steps=steps, now=now)
    outputs = {step.step_key: step.output_json for step in steps
               if step.status in _DONE_STEP_STATUSES}
    if _activate_ready_checkpoint(task, steps):
        await session.commit()
        await session.refresh(task)
        return task
    plan = TaskPlan.model_validate(task.plan_json)
    definitions = {step.step_id: step for step in plan.steps}
    ready = None
    for step in steps:
        if step.tool_name == MANUAL_CHECKPOINT_TOOL:
            # 人工接力检查点只能由 _activate_ready_checkpoint 激活并由用户显式裁决，
            # 绝不允许被自动 worker 当作普通 read 步骤直接执行并标为 completed。
            continue
        if step.attempts >= MAX_ATTEMPTS:
            continue
        planned = definitions.get(step.step_key)
        if planned is None or any(dep not in outputs for dep in (step.dependency_keys or [])):
            continue
        if step.status == "pending":
            definition = registry.get(step.tool_name)
            if definition is None or not definition.available:
                step.status = "blocked"
                _set_step_error(step, "tool_unavailable")
                _record_step_outcome(
                    task=task, step_key=step.step_key, tool=step.tool_name,
                    status="blocked", error_code="tool_unavailable",
                    effect_ids=[], trace_id=trace_id,
                )
                continue
        elif step.status == "awaiting_approval":
            # 分档：auto 平台写没有用户批准事件（approve_step 只服务
            # per_action），create_task 之后步骤永远停在 awaiting_approval；
            # 必须允许它从这里直接进入执行，否则 auto 档永远跑不起来。
            definition = registry.get(step.tool_name)
            if definition is None or not definition.available:
                # 旧行为：非 pending 的步骤不因工具缺失改状态，留给任务卡展示。
                continue
            if (
                definition.action == "read"
                or definition.approval_mode != "auto"
            ):
                continue
            # 视同已放行；claim_step 的 CAS 只认 pending，这里翻转后由
            # 下面的执行路径统一领取（失败也会走同一条 commit_step 归并）。
            step.status = "pending"
        else:
            continue
        auto_write = (
            definition.action != "read"
            and definition.approval_mode == "auto"
        )
        if definition.action != "read" and not auto_write:
            # pending 却没有任何审批证据只可能是绕过 approve 的脏状态：
            # 宁可 typed 拒绝，也不把「未批准」静默当成可执行。
            if not step.approved_at or not step.approval_digest:
                raise WorkflowError("approval_required")
            # 与 approve_step / 任务卡共用同一个 digest 函数（v2）：
            # 两处各写一份是「批准了却执行不了」的经典漂移源。
            expected = step_digest(task, step)
            if not hmac.compare_digest(expected, step.approval_digest):
                step.status = "awaiting_approval"
                continue
        if definition.action != "read":
            # 权限预检必须早于 lease 与 attempts += 1：命中时步骤里什么都
            # 不能留下执行痕迹，开启开关后用户可以原样 retry。auto 档只跳过
            # 审批，不跳过这条。
            snapshot = (
                permissions
                if isinstance(permissions, UserAIPermissions)
                else None
            )
            if snapshot is None:
                logger.warning(
                    "execute_next_step called without permissions snapshot; "
                    "denying action %s for task %s step %s",
                    definition.action, task.id, step.step_key,
                )
            if snapshot is None or not action_allowed(
                snapshot, definition.action,
            ):
                _record_grant_denied(
                    task=task, step_key=step.step_key,
                    capability=definition.capability,
                    action=definition.action,
                    reason=(
                        "snapshot_missing" if snapshot is None
                        else "action_not_allowed"
                    ),
                    trace_id=trace_id,
                )
                step.status = "blocked"
                _set_step_error(step, PERMISSION_DENIED_ERROR_CODE)
                _record_step_outcome(
                    task=task, step_key=step.step_key, tool=definition.name,
                    status="blocked",
                    error_code=PERMISSION_DENIED_ERROR_CODE,
                    effect_ids=[], trace_id=trace_id,
                )
                task.status = "blocked"
                await session.commit()
                await session.refresh(task)
                return task
        ready = (step, definition)
        break

    if ready is None:
        previous_status = task.status
        if any(s.status == "awaiting_approval" for s in steps):
            task.status = "awaiting_approval"
        elif any(s.status == "waiting_manual" for s in steps):
            task.status = "awaiting_checkpoint"
        elif any(s.status == "awaiting_reconciliation" for s in steps):
            task.status = "awaiting_reconciliation"
        elif any(s.status == "failed" for s in steps):
            task.status = "failed"
        elif all(s.status in _DONE_STEP_STATUSES for s in steps):
            task.status = "completed"
            task.completed_at = _utcnow()
            _record_task_success(
                task=task, previous_status=previous_status, trace_id=trace_id,
            )
        elif any(s.status == "running" for s in steps):
            task.status = "running"
        elif any(s.status in {"pending", "blocked"} for s in steps):
            task.status = "blocked"
        await session.commit()
        await session.refresh(task)
        return task

    step, definition = ready
    lease_token = await claim_step(
        session, task_id=task.id, step_key=step.step_key, worker_id=worker_id,
        supported_protocol_version=supported_protocol_version,
    )
    task.status = "running"
    await session.commit()
    # 领取是核心 UPDATE（不走 ORM），refresh 后再用 step 做后续归并。
    await session.refresh(step)

    current_step_key = step.step_key
    dispatch_handles: list[tuple[int, str]] = []
    try:
        validated = definition.input_model.model_validate(
            _resolve_refs(restore_body(step.input_json, step.body_text), outputs)
        )
        await authorize(task, step, validated)
        if definition.effect_class in LEDGER_EFFECT_CLASSES:
            # T1/T2 必须先 commit 成功，才允许外呼。commit 结果
            # 未知时绝不调用 executor：转对账、保留债务。
            dispatch_handles = await _prepare_dispatch_handles(
                session, task=task, step=step, definition=definition,
                trace_id=trace_id,
            )
            outcome = await commit_effect(
                session, effect_ids=[effect_id for effect_id, _ in dispatch_handles],
            )
            if outcome == "commit_rolled_back":
                # 权威读已确认全部仍在 prepared（未派发）；清空句柄避免异常分支对 prepared 做 CAS 误判为对账。
                dispatch_handles = []
                raise WorkflowError("effect_dispatch_rolled_back")
            if outcome == "commit_outcome_unknown":
                task = await owned_task(
                    session, task_id=task_id, user_id=user_id, lock=True,
                    populate_existing=True,
                )
                committed = await commit_step(
                    session, task_id=task.id, step_key=current_step_key,
                    lease_token=lease_token, status="awaiting_reconciliation",
                    error_code="effect_outcome_unknown",
                )
                if task.cancel_requested or task.status == "cancelled_with_effect":
                    if task.status != "cancelled_with_effect":
                        _record_cancel_debt(task=task)
                    task.status = "cancelled_with_effect"
                    task.completed_at = task.completed_at or _utcnow()
                else:
                    task.status = "awaiting_reconciliation"
                await session.commit()
                if committed != 1:
                    logger.warning(
                        "step commit fenced (lease lost): task=%s step=%s",
                        task.id, current_step_key,
                    )
                    _record_step_commit_fenced(
                        task=task, step_key=current_step_key,
                        tool=definition.name, stage="commit_outcome_unknown",
                        trace_id=trace_id,
                    )
                else:
                    _record_step_outcome(
                        task=task, step_key=current_step_key,
                        tool=definition.name, status="awaiting_reconciliation",
                        error_code="effect_outcome_unknown",
                        effect_ids=_effect_ids(dispatch_handles),
                        trace_id=trace_id,
                    )
                await session.refresh(task)
                return task
        if definition.requires_impact:
            # 删除没有通用 executor：执行前重算影响并比对审批时的摘要，
            # 再由 C7 票据 + 重读 + 对账完成实际删除。
            from app.services.ai_assistant.v2.delete_tools import (
                execute_delete_step,
            )

            executor_user = await session.get(User, task.user_id)
            if executor_user is None:
                raise WorkflowError("task_not_found")
            with bind_step_context(step, user_id=task.user_id):
                result = await execute_delete_step(
                    session, task=task, user=executor_user, step=step,
                    input=validated,
                )
        else:
            # 执行上下文只包住 executor 调用 —— 平台写工具的
            # write_audit 靠它把行挂到 ai_step_id 上。
            with bind_step_context(step, user_id=task.user_id):
                result = await definition.executor(validated)
        if not isinstance(result, dict):
            raise WorkflowError("invalid_tool_result")
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except WorkflowError as exc:
        await session.rollback()
        task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
        # typed 失败是「已知未成功」：effect 落 failed_known（可重试同一
        # identity），绝不标 ambiguous。CAS 0 行说明账本已被别处改写
        # （例如多 worker 下恢复扫描已把在途 effect 转 ambiguous）——
        # 此时必须按权威状态归并，不能把 failed_known 的失败冒充普通 failed。
        cas_results = [
            await mark_effect_outcome(
                session, effect_id=effect_id, owner_token=owner_token,
                state="failed_known",
            )
            for effect_id, owner_token in dispatch_handles
        ]
        conflict = bool(dispatch_handles) and not all(
            result == 1 for result in cas_results
        )
        if conflict:
            final_status, authoritative_error = await _authoritative_outcome_status(
                session,
                effect_ids=[effect_id for effect_id, _ in dispatch_handles],
            )
            logger.warning(
                "effect failed_known CAS fenced: task=%s step=%s result=%s final=%s",
                task.id, current_step_key, cas_results, final_status,
            )
            obs.log_event(
                "effect_outcome_fenced", level=logging.WARNING,
                task_id=task.id, conversation_id=task.conversation_id,
                step_key=current_step_key, trace_id=trace_id,
                outcome="failed_known", cas_results=cas_results,
                final=final_status,
            )
            if final_status == "completed":
                # 与 reconcile.py 同口径：账本确认成功但本路径
                # 没有捕获输出 → completed + completed_unverified。
                final_error = "completed_unverified"
                final_detail = {
                    "code": "completed_unverified",
                    "message": (
                        "外部结果已人工确认，但平台没有捕获输出；"
                        "依赖此步骤输出的后续步骤不可用。"
                    ),
                    "message_en": (
                        "The external result was confirmed manually, but no "
                        "output was captured, so downstream steps cannot "
                        "reference it."
                    ),
                }
            elif final_status == "failed":
                # 账本也确认未成功：保留更具体的 typed 原因。
                final_error = exc.code
                final_detail = (
                    {"message": exc.detail} if exc.detail else None
                )
            else:
                final_error = authoritative_error
                final_detail = None
        else:
            final_status, final_error = "failed", exc.code
            final_detail = {"message": exc.detail} if exc.detail else None
        committed = await commit_step(
            session, task_id=task.id, step_key=current_step_key,
            lease_token=lease_token, status=final_status,
            error_code=final_error, error_detail=final_detail,
        )
        if committed != 1:
            logger.warning(
                "step commit fenced (lease lost): task=%s step=%s",
                task.id, current_step_key,
            )
            _record_step_commit_fenced(
                task=task, step_key=current_step_key, tool=definition.name,
                stage="typed_failure", trace_id=trace_id,
            )
        else:
            _record_step_outcome(
                task=task, step_key=current_step_key, tool=definition.name,
                status=final_status, error_code=final_error,
                effect_ids=_effect_ids(dispatch_handles), trace_id=trace_id,
            )
        await session.commit()
        if committed != 1:
            await session.refresh(task)
            return task
    except Exception:
        await session.rollback()
        task = await owned_task(session, task_id=task_id, user_id=user_id, lock=True)
        # 已派发后出现未分类异常：外部结果未知，按 ambiguous 处理并停止推进。
        ambiguous = bool(dispatch_handles)
        for effect_id, owner_token in dispatch_handles:
            await mark_effect_outcome(
                session, effect_id=effect_id, owner_token=owner_token,
                state="ambiguous", reconcile_kind="unknown_result",
            )
        final_status = (
            "awaiting_reconciliation" if ambiguous else "failed"
        )
        final_error = (
            "effect_outcome_unknown" if ambiguous else "tool_execution_failed"
        )
        committed = await commit_step(
            session, task_id=task.id, step_key=current_step_key,
            lease_token=lease_token,
            status=final_status,
            error_code=final_error,
        )
        if committed != 1:
            logger.warning(
                "step commit fenced (lease lost): task=%s step=%s",
                task.id, current_step_key,
            )
            _record_step_commit_fenced(
                task=task, step_key=current_step_key, tool=definition.name,
                stage="unexpected_error", trace_id=trace_id,
            )
        else:
            _record_step_outcome(
                task=task, step_key=current_step_key, tool=definition.name,
                status=final_status, error_code=final_error,
                effect_ids=_effect_ids(dispatch_handles), trace_id=trace_id,
            )
        await session.commit()
        if committed != 1:
            await session.refresh(task)
            return task
    else:
        # 成功分支同样必须消费 CAS：多 worker 下恢复扫描可能已把在途
        # effect 转 ambiguous，迟到成功不得把步骤写成 completed（假成功），
        # 否则任务一旦 completed 就再也进不了对账入口。
        cas_results = [
            await mark_effect_outcome(
                session, effect_id=effect_id, owner_token=owner_token,
                state="succeeded",
            )
            for effect_id, owner_token in dispatch_handles
        ]
        conflict = bool(dispatch_handles) and not all(
            result == 1 for result in cas_results
        )
        if conflict:
            final_status, final_error = await _authoritative_outcome_status(
                session,
                effect_ids=[effect_id for effect_id, _ in dispatch_handles],
            )
            logger.warning(
                "effect succeeded CAS fenced: task=%s step=%s result=%s final=%s",
                task.id, current_step_key, cas_results, final_status,
            )
            obs.log_event(
                "effect_outcome_fenced", level=logging.WARNING,
                task_id=task.id, conversation_id=task.conversation_id,
                step_key=current_step_key, trace_id=trace_id,
                outcome="succeeded", cas_results=cas_results,
                final=final_status,
            )
        else:
            final_status, final_error = "completed", None
        # conflict→completed 时本次调用有 result，输出已捕获，不需要
        # completed_unverified（那个标记只用于「账本确认成功但无输出」）。
        committed = await commit_step(
            session, task_id=task.id, step_key=current_step_key,
            lease_token=lease_token, status=final_status,
            output_json=result if final_status == "completed" else None,
            error_code=final_error,
        )
        if committed != 1:
            logger.warning(
                "step commit fenced (lease lost): task=%s step=%s",
                task.id, current_step_key,
            )
            _record_step_commit_fenced(
                task=task, step_key=current_step_key, tool=definition.name,
                stage="success_cas", trace_id=trace_id,
            )
            if not dispatch_handles:
                # 平台 DB 写工具与会话共享事务：失租围栏失败时必须先回滚工具写入，
                # 绝不能让已被抢占的 Worker 把重复写入提交进库。
                await session.rollback()
                await session.refresh(task)
                return task
        else:
            _record_step_outcome(
                task=task, step_key=current_step_key, tool=definition.name,
                status=final_status, error_code=final_error,
                effect_ids=_effect_ids(dispatch_handles), trace_id=trace_id,
            )
        await session.commit()
        if committed != 1:
            await session.refresh(task)
            return task
        await session.refresh(step)

    task = await owned_task(
        session, task_id=task.id, user_id=user_id, lock=True,
        populate_existing=True,
    )
    refreshed_steps = await task_steps(
        session, task_id=task.id, populate_existing=True,
    )
    previous_status = task.status
    if task.cancel_requested:
        for item in refreshed_steps:
            if item.status in {"pending", "awaiting_approval", "waiting_manual", "failed", "blocked"}:
                item.status = "cancelled"
                _set_step_error(item, None)
                item.finished_at = _utcnow()
        terminal = await _cancel_effect_outcome(
            session, task_id=task.id, trace_id=trace_id,
        )
        # 取消请求已经落 cwe 时不得降级：effect 行即使此刻已成功，
        # 「取消时请求已发出」这个事实仍要保留。
        if task.status != "cancelled_with_effect":
            if terminal == "cancelled_with_effect":
                _record_cancel_debt(task=task)
            task.status = terminal
        task.completed_at = task.completed_at or _utcnow()
    elif task.status in {"cancelled", "cancelled_with_effect", "rejected"}:
        pass
    elif task.pause_requested:
        task.status = "paused"
    elif all(item.status in _DONE_STEP_STATUSES for item in refreshed_steps):
        task.status = "completed"
        task.completed_at = _utcnow()
        _record_task_success(
            task=task, previous_status=previous_status, trace_id=trace_id,
        )
    elif _activate_ready_checkpoint(task, refreshed_steps):
        pass
    elif any(item.status == "awaiting_approval" for item in refreshed_steps):
        task.status = "awaiting_approval"
    elif any(item.status == "awaiting_reconciliation" for item in refreshed_steps):
        task.status = "awaiting_reconciliation"
    elif any(item.status in {"failed", "blocked"} for item in refreshed_steps):
        task.status = "failed"
    else:
        task.status = "queued"
    await session.commit()
    await session.refresh(task)
    return task


DIGEST_VERSION = 3

_IMPACT_UNSET = object()


def step_digest(
    task: AIWorkflowTask, step: AIWorkflowStep, *, impact_digest: Any = _IMPACT_UNSET,
) -> str:
    """Bind an approval to everything the executor will read.

    v1 covered only (task, step, tool, input, schema). It missed dependency
    changes and concurrent plan edits: approving step B, then replanning its
    upstream A, left B's approval valid against a plan it never saw. v2 adds
    ``depends_on`` and both version tokens; ``revision`` also bumps on every
    step-input edit, so an old digest dies with the old values. v3 binds the
    delete impact digest: the card's "12 examples" is what the user approved.

    ``impact_digest`` lets the response layer sign the *live* impact it is
    about to show, before that value is persisted on approve.
    """
    impact = (
        step.impact_digest if impact_digest is _IMPACT_UNSET else impact_digest
    )
    return _digest({
        "v": DIGEST_VERSION,
        "task_id": task.id,
        "step_key": step.step_key,
        "tool": step.tool_name,
        "schema_version": step.schema_version,
        "input": restore_body(step.input_json, step.body_text),
        "depends_on": list(step.dependency_keys or []),
        "plan_version": task.plan_version,
        "revision": task.revision or 1,
        "impact": impact,
    })
