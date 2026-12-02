"""Effect Ledger：T1 prepare、T2 dispatch、commit 结果分类与代次分配。

口径来源：/ §7.4 / §7.5 / §7.8。

账本只覆盖 ``LEDGER_EFFECT_CLASSES``（external_* / file_write）；
  ``platform_db_write`` 与 ``none`` 不入账本（§5.5）。
T1 在 scope 的 advisory lock 内完成「跨任务屏障 → 废弃旧 prepared →
  同 identity 复用或插入」；锁序固定 **task → step → scope → effect**。
T2 的 CAS 谓词包含 owner token / attempt / scope_epoch / input_digest /
  approval_record_id；旧 token 的 commit 必须 0 行。
``commit_effect`` 区分 ``committed`` / ``commit_rolled_back`` /
  ``commit_outcome_unknown``。**结果未知时绝不重发**：只有权威读回
  ``prepared`` 才允许重试。
``scope`` 互斥用 MySQL ``GET_LOCK``（连接级，与 autocommit 无关），
  让 approve 与 dispatch 并发时串行化；锁名由 ``(user_id, scope_key)``
  派生并截断到 64 字节内。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Sequence

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_effect import (
    AIWorkflowEffect,
    AIWorkflowEffectGeneration,
    AIWorkflowEffectScope,
)
from app.services.ai_assistant import observability as obs
from app.services.ai_assistant.v2.enums import (
    CONSUMED_EFFECT_STATES,
    EFFECT_RECONCILE_KINDS,
    EFFECT_STATES,
    RECONCILE_KINDS,
)

SCOPE_LOCK_TIMEOUT_SECONDS = 10

_logger = logging.getLogger(__name__)

#: T2 默认外部调用时限；超时后由恢复扫描转 ambiguous（绝不重发）。
DEFAULT_DISPATCH_SECONDS = 60

_SCOPE_TARGET_KEYS = ("project_id", "api_id", "op_ids", "target", "id")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _workflow_error(code: str, detail: str | None = None):
    # 延迟导入：workflow 在模块级 import 本模块，反向只有在抛错时才需要。
    from app.services.ai_assistant.v2.workflow import WorkflowError

    return WorkflowError(code, detail)


def canonical_digest(payload: Any) -> str:
    """全仓统一的 canonical JSON sha256（审批快照与 effect 输入摘要共用）。

    ``workflow._canonical_digest`` 委托到这里：两处各写一份 JSON 序列化选项
    必然漂移，表现为「审批 digest 与 dispatch CAS 永远不相等」。
    """
    return hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def effect_identity(
    *, task_id: int | None, step_key: str, effect_ordinal: int,
    generation: int,
) -> str:
    return hashlib.sha256(
        f"task:{task_id}|step:{step_key}|ordinal:{effect_ordinal}"
        f"|gen:{generation}".encode("utf-8")
    ).hexdigest()


def effect_input_digest(
    *, tool: str, schema_version: str, resolved_input: Any, effect_ordinal: int,
) -> str:
    return canonical_digest({
        "tool": tool,
        "schema_version": schema_version,
        "resolved_input": resolved_input,
        "effect_ordinal": effect_ordinal,
    })


def effect_target(resolved_input: Any) -> dict[str, Any]:
    """从已解析输入抽取稳定目标；哈希输入含 user_id + 目标。"""
    if not isinstance(resolved_input, dict):
        return {"target": resolved_input}
    return {
        key: resolved_input[key] for key in _SCOPE_TARGET_KEYS
        if key in resolved_input
    }


def derive_effect_scope_key(
    *, user_id: int | None, effect_class: str, resolved_input: Any,
) -> str:
    return canonical_digest({
        "user_id": user_id,
        "effect_class": effect_class,
        "target": effect_target(resolved_input),
    })


def scope_lock_name(user_id: int | None, effect_scope_key: str) -> str:
    digest = hashlib.sha256(
        f"{user_id}|{effect_scope_key}".encode("utf-8")
    ).hexdigest()
    # MySQL GET_LOCK 名字上限 64 字节。
    return "ai_ef:" + digest[:48]


async def current_generation(
    session: AsyncSession, *, task_id: int | None, step_key: str,
    effect_ordinal: int,
) -> int:
    """当前代次：无分配行时为 0；每个 generation 行把代次推进 1。"""
    value = (await session.execute(
        select(func.max(AIWorkflowEffectGeneration.from_generation)).where(
            AIWorkflowEffectGeneration.task_id == task_id,
            AIWorkflowEffectGeneration.step_key == step_key,
            AIWorkflowEffectGeneration.effect_ordinal == effect_ordinal,
        )
    )).scalar()
    return int(value) + 1 if value is not None else 0


# ---------------------------------------------------------------------------
# 锁（单测可替换以钉住顺序；顺序必须是 task → step → scope → effect）
# ---------------------------------------------------------------------------


async def lock_task_row(session: AsyncSession, task_id: int) -> None:
    # 任务行本身由调用方（approve/execute）持锁；这里重复加锁是幂等的。
    from app.models.ai_workflow import AIWorkflowTask

    await session.execute(
        select(AIWorkflowTask.id).where(AIWorkflowTask.id == task_id)
        .with_for_update()
    )


async def lock_step_row(
    session: AsyncSession, task_id: int, step_key: str,
) -> None:
    from app.models.ai_workflow import AIWorkflowStep

    await session.execute(
        select(AIWorkflowStep.id).where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == step_key,
        ).with_for_update()
    )


async def lock_effect_row(
    session: AsyncSession, effect_id: int,
) -> None:
    await session.execute(
        select(AIWorkflowEffect.id).where(
            AIWorkflowEffect.id == effect_id,
        ).with_for_update()
    )


@asynccontextmanager
async def lock_effect_scope(
    session: AsyncSession, *, user_id: int | None, scope_key: str,
    timeout_seconds: int = SCOPE_LOCK_TIMEOUT_SECONDS,
) -> AsyncIterator[None]:
    """scope 级互斥（MySQL GET_LOCK，使用独立连接避免与业务 session 事务/回滚纠缠）。

    用 advisory lock 而不是空范围行锁：新 scope 的第一行不存在时，
    ``SELECT ... FOR UPDATE`` 在 REPEATABLE READ 下拿的是可共享的 gap lock，
    两个并发事务都能通过再一起 INSERT（死锁或重复 active）。独立连接持有
    GET_LOCK，即使业务 session 发生 flush 失败/回滚/CancelledError 也能在
    finally 中通过 shield 释放锁而不泄漏 300s 或掩盖原异常。
    """
    from app.db import engine as default_engine

    name = scope_lock_name(user_id, scope_key)
    bind = getattr(session, "bind", None)
    eng = (
        bind if (bind is not None and hasattr(bind, "connect"))
        else getattr(bind, "engine", None) or default_engine
    )
    async with eng.connect() as lock_conn:
        need_cleanup = False
        release_ok = False

        async def _release_lock_conn() -> None:
            nonlocal release_ok
            try:
                await lock_conn.execute(
                    text("SELECT RELEASE_LOCK(:name)"), {"name": name},
                )
                await lock_conn.commit()
                release_ok = True
            except Exception:  # noqa: BLE001 —— 失败时会 invalidate 连接强制断开释放连接级锁
                _logger.warning("释放 effect scope 锁失败：%s", name, exc_info=True)

        async def _invalidate_lock_conn() -> None:
            try:
                await lock_conn.invalidate()
            except Exception:  # noqa: BLE001
                pass

        try:
            # GET_LOCK 返回边缘若发生 CancelledError，仍保守清理并按需废弃连接，绝不带锁归还连接池。
            need_cleanup = True
            acquired = (await lock_conn.execute(
                text("SELECT GET_LOCK(:name, :timeout)"),
                {"name": name, "timeout": timeout_seconds},
            )).scalar()
            if int(acquired or 0) != 1:
                need_cleanup = False
                raise _workflow_error("scope_busy", "同一外部目标的另一个 effect 正在处理")
            yield
        finally:
            if need_cleanup:
                rel_task = asyncio.ensure_future(_release_lock_conn())
                try:
                    await asyncio.shield(rel_task)
                except asyncio.CancelledError:
                    try:
                        await rel_task
                    except BaseException:  # noqa: BLE001
                        pass
                    finally:
                        if not release_ok:
                            await _invalidate_lock_conn()
                    raise
                if not release_ok:
                    await _invalidate_lock_conn()


# ---------------------------------------------------------------------------
# T1：prepare
# ---------------------------------------------------------------------------


async def _get_or_create_scope(
    session: AsyncSession, *, user_id: int | None, scope_key: str,
) -> AIWorkflowEffectScope:
    scope = (await session.execute(
        select(AIWorkflowEffectScope).where(
            AIWorkflowEffectScope.user_id == user_id,
            AIWorkflowEffectScope.effect_scope_key == scope_key,
        ).with_for_update()
    )).scalar_one_or_none()
    if scope is None:
        scope = AIWorkflowEffectScope(
            user_id=user_id, effect_scope_key=scope_key, epoch=0,
            state_version=1,
        )
        session.add(scope)
        await session.flush()
    return scope


async def _activate_scope(
    session: AsyncSession, scope: AIWorkflowEffectScope, effect_id: int,
) -> None:
    scope.active_effect_id = effect_id
    scope.epoch = int(scope.epoch or 0) + 1
    scope.state_version = int(scope.state_version or 1) + 1
    # 清理必须带谓词，不能无条件 UPDATE 整张 scope 表。
    await session.execute(
        update(AIWorkflowEffectScope).where(
            AIWorkflowEffectScope.user_id == scope.user_id,
            AIWorkflowEffectScope.effect_scope_key == scope.effect_scope_key,
            AIWorkflowEffectScope.active_effect_id.is_not(None),
            AIWorkflowEffectScope.active_effect_id != effect_id,
        ).values(active_effect_id=None)
    )


async def _ensure_task_not_cancelled(
    session: AsyncSession, *, task_id: int,
) -> None:
    """取消与 dispatch 的栅栏。

        调用方必须已持任务行锁：``request_cancel`` 在同一把行锁上提交，
        因此这里读到的是线性化点之后的权威状态。取消一旦先赢，T1/T2 与
        外呼都不得再发生。
    """
    from app.models.ai_workflow import AIWorkflowTask

    row = (await session.execute(
        select(AIWorkflowTask.status, AIWorkflowTask.cancel_requested)
        .where(AIWorkflowTask.id == task_id)
    )).first()
    if row is None:
        return
    status, cancel_requested = row[0], row[1]
    if int(cancel_requested or 0) == 1 or status in (
        "cancelling", "cancelled", "cancelled_with_effect",
    ):
        raise _workflow_error("task_cancelled", "任务已取消，effect 不得派发")


async def abandon_prepared_for_task(
    session: AsyncSession, *, task_id: int, trace_id: str | None = None,
) -> int:
    """取消收口：把本任务所有仍 ``prepared`` 的 effect 原子置 ``abandoned``。

    只碰 ``prepared``（从未离开数据库，取消能真正阻止外呼）；
    ``dispatched/ambiguous`` 是已发出的外部债务，必须保留原行与原 token。
    ``reconcile_kind`` 留空——取消不属于任何一类重试/换 scope 的判定，
    原因由任务终态表达。
    """
    ids = list((await session.execute(
        select(AIWorkflowEffect.id).where(
            AIWorkflowEffect.task_id == task_id,
            AIWorkflowEffect.state == "prepared",
        )
    )).scalars().all())
    if not ids:
        return 0
    result = await session.execute(
        update(AIWorkflowEffect).where(
            AIWorkflowEffect.id.in_(ids),
            AIWorkflowEffect.state == "prepared",
        ).values(
            state="abandoned",
            finished_at=_utcnow(),
        )
    )
    moved = int(result.rowcount or 0)
    if moved:
        obs.log_event(
            "effect_abandoned", task_id=task_id, trace_id=trace_id,
            count=moved,
        )
    return moved


async def task_has_outstanding_effects(
    session: AsyncSession, *, task_id: int,
) -> bool:
    """是否仍有已发出但结果未知的 effect（``dispatched`` / ``ambiguous``）。"""
    found = (await session.execute(
        select(AIWorkflowEffect.id).where(
            AIWorkflowEffect.task_id == task_id,
            AIWorkflowEffect.state.in_(("dispatched", "ambiguous")),
        ).limit(1)
    )).first()
    return found is not None


async def prepare_effect(
    session: AsyncSession, *, task: Any, step: Any, definition: Any,
    effect_ordinal: int, generation: int,
    scope_key: str | None = None, input_digest: str | None = None,
    approval_record_id: int | None = None,
    trace_id: str | None = None,
) -> AIWorkflowEffect:
    """T1：在 scope 锁内建/复用一条 ``prepared`` effect。

    - 同 identity 且仍 ``prepared``：复用（换绑 approval_record_id）；
    - 同 slot 其他 ``prepared``：CAS 成 ``abandoned``（rowcount 不符 →
      ``scope_busy``）；
    - scope 中存在 ``dispatched/ambiguous``：跨任务屏障，直接 ``scope_busy``。
    """
    await lock_task_row(session, task.id)
    # 取消与 dispatch 的线性化点：取消路由持同一把任务行锁提交，先赢者
    # 决定这里看到的状态。
    await _ensure_task_not_cancelled(session, task_id=task.id)
    await lock_step_row(session, task.id, step.step_key)
    resolved_input = step.input_json if isinstance(step.input_json, dict) else {}
    if scope_key is None:
        scope_key = derive_effect_scope_key(
            user_id=task.user_id, effect_class=definition.effect_class,
            resolved_input=resolved_input,
        )
    if input_digest is None:
        input_digest = effect_input_digest(
            tool=definition.name, schema_version=definition.schema_version,
            resolved_input=resolved_input, effect_ordinal=effect_ordinal,
        )
    identity = effect_identity(
        task_id=task.id, step_key=step.step_key,
        effect_ordinal=effect_ordinal, generation=generation,
    )
    async with lock_effect_scope(
        session, user_id=task.user_id, scope_key=scope_key,
    ):
        scope = await _get_or_create_scope(
            session, user_id=task.user_id, scope_key=scope_key,
        )
        blocked = (await session.execute(
            select(AIWorkflowEffect.id).where(
                AIWorkflowEffect.user_id == task.user_id,
                AIWorkflowEffect.effect_scope_key == scope_key,
                AIWorkflowEffect.state.in_(("dispatched", "ambiguous")),
                # 同一 task+step 的多个 ordinal 是同一次调用的兄弟 effect：
                # 屏障只拦**跨任务/跨步骤**的未决副作用。
                or_(
                    AIWorkflowEffect.task_id.is_(None),
                    AIWorkflowEffect.task_id != task.id,
                    AIWorkflowEffect.step_key != step.step_key,
                ),
            ).limit(1)
        )).first()
        if blocked is not None:
            raise _workflow_error(
                "scope_busy", "同一外部目标存在已派发/结果未知的 effect，先对账",
            )

        existing = (await session.execute(
            select(AIWorkflowEffect).where(
                AIWorkflowEffect.effect_identity == identity,
            ).with_for_update()
        )).scalar_one_or_none()
        if existing is not None:
            await lock_effect_row(session, existing.id)
            if existing.state == "prepared":
                if approval_record_id is not None:
                    existing.approval_record_id = approval_record_id
                existing.scope_epoch = scope.epoch
                await _activate_scope(session, scope, existing.id)
                await session.flush()
                obs.log_event(
                    "effect_prepared", task_id=task.id,
                    conversation_id=getattr(task, "conversation_id", None),
                    step_key=step.step_key, effect_id=existing.id,
                    trace_id=trace_id, ordinal=effect_ordinal, reused=True,
                )
                return existing
            if existing.state in ("dispatched", "ambiguous"):
                raise _workflow_error("scope_busy", "effect 已派发，先对账")
            raise _workflow_error(
                "effect_generation_exhausted",
                f"当前代次 effect 状态为 {existing.state}，必须先重开新代次再执行",
            )

        old_rows = list((await session.execute(
            select(AIWorkflowEffect.id).where(
                AIWorkflowEffect.task_id == task.id,
                AIWorkflowEffect.step_key == step.step_key,
                AIWorkflowEffect.effect_ordinal == effect_ordinal,
                AIWorkflowEffect.state == "prepared",
            )
        )).scalars().all())
        if old_rows:
            result = await session.execute(
                update(AIWorkflowEffect).where(
                    AIWorkflowEffect.id.in_(old_rows),
                    AIWorkflowEffect.state == "prepared",
                ).values(
                    state="abandoned",
                    reconcile_kind="abandoned_retry",
                    finished_at=_utcnow(),
                )
            )
            if result.rowcount != len(old_rows):
                await session.rollback()
                raise _workflow_error("scope_busy", "废弃旧 prepared 时被并发改写")

        effect = AIWorkflowEffect(
            effect_identity=identity,
            task_id=task.id,
            step_key=step.step_key,
            effect_ordinal=effect_ordinal,
            generation=generation,
            tool_name=definition.name,
            input_digest=input_digest,
            state="prepared",
            attempt_no=0,
            scope_epoch=scope.epoch,
            dispatch_owner_token=uuid.uuid4().hex,
            approval_record_id=approval_record_id,
            effect_scope_key=scope_key,
            user_id=task.user_id,
            conversation_id=getattr(task, "conversation_id", None),
        )
        session.add(effect)
        await session.flush()
        await lock_effect_row(session, effect.id)
        await _activate_scope(session, scope, effect.id)
        obs.log_event(
            "effect_prepared", task_id=task.id,
            conversation_id=getattr(task, "conversation_id", None),
            step_key=step.step_key, effect_id=effect.id,
            trace_id=trace_id, ordinal=effect_ordinal, reused=False,
        )
        return effect


# ---------------------------------------------------------------------------
# T2：dispatch + 结果提交
# ---------------------------------------------------------------------------


async def dispatch_effect(
    session: AsyncSession, *, effect_id: int, owner_token: str,
    attempt_no: int | None = None, scope_epoch: int | None = None,
    input_digest: str | None = None,
    approval_record_id: int | None | object = ...,
    deadline_seconds: int = DEFAULT_DISPATCH_SECONDS,
    trace_id: str | None = None,
) -> str | None:
    """T2 CAS；成功返回**轮换后的** owner token，0 行返回 ``None``。

        谓词必须包含旧 token：租约被接管后旧 worker 的 CAS 必须 0 行
        。approval_record_id 用 NULL-safe 比较。
    """
    effect = await session.get(AIWorkflowEffect, effect_id)
    if effect is None:
        return None
    if effect.task_id is not None:
        # 锁序 task → scope：T1 同事务内重复加锁是幂等的；独立调用时这里
        # 是权威检查——取消后 dispatch 必须 typed 拒绝，而不是「CAS 0 行」
        # 那种可被误读成并发竞争的结果。
        await lock_task_row(session, effect.task_id)
        await _ensure_task_not_cancelled(session, task_id=effect.task_id)
    async with lock_effect_scope(
        session, user_id=effect.user_id,
        scope_key=effect.effect_scope_key,
    ):
        new_token = uuid.uuid4().hex
        now = _utcnow()
        conditions = [
            AIWorkflowEffect.id == effect_id,
            AIWorkflowEffect.state == "prepared",
            AIWorkflowEffect.dispatch_owner_token == owner_token,
        ]
        if attempt_no is not None:
            conditions.append(AIWorkflowEffect.attempt_no == attempt_no)
        if scope_epoch is not None:
            conditions.append(AIWorkflowEffect.scope_epoch == scope_epoch)
        if input_digest is not None:
            conditions.append(AIWorkflowEffect.input_digest == input_digest)
        if approval_record_id is not ...:
            if approval_record_id is None:
                conditions.append(AIWorkflowEffect.approval_record_id.is_(None))
            else:
                conditions.append(
                    AIWorkflowEffect.approval_record_id == approval_record_id
                )
        result = await session.execute(
            update(AIWorkflowEffect).where(*conditions).values(
                state="dispatched",
                attempt_no=AIWorkflowEffect.attempt_no + 1,
                dispatch_owner_token=new_token,
                dispatched_at=now,
                external_deadline_at=now + timedelta(seconds=deadline_seconds),
            )
        )
        if result.rowcount != 1:
            return None
        obs.log_event(
            "effect_dispatched", task_id=effect.task_id,
            conversation_id=effect.conversation_id, step_key=effect.step_key,
            effect_id=effect.id, trace_id=trace_id,
        )
        return new_token


async def mark_effect_outcome(
    session: AsyncSession, *, effect_id: int, owner_token: str,
    state: str, reconcile_kind: str | None = None,
) -> int:
    """dispatch 之后的 CAS；旧 owner token 必须 0 行。"""
    if state not in EFFECT_STATES or state == "prepared":
        raise ValueError(f"invalid effect outcome state: {state}")
    if reconcile_kind is not None and reconcile_kind not in EFFECT_RECONCILE_KINDS:
        raise ValueError(f"invalid reconcile kind: {reconcile_kind}")
    result = await session.execute(
        update(AIWorkflowEffect).where(
            AIWorkflowEffect.id == effect_id,
            AIWorkflowEffect.state == "dispatched",
            AIWorkflowEffect.dispatch_owner_token == owner_token,
        ).values(
            state=state,
            reconcile_kind=reconcile_kind,
            finished_at=_utcnow() if state != "ambiguous" else None,
        )
    )
    return int(result.rowcount or 0)


async def mark_timed_out_dispatched_as_ambiguous(
    session: AsyncSession, *, now: datetime | None = None,
    grace_seconds: int = 0,
) -> int:
    """恢复扫描：超过 ``external_deadline_at + grace`` 的 dispatched → ambiguous。

    **绝不重发**：只改状态与 reconcile_kind，不动 dispatch token/时间；
    下一次执行必须走对账。
    """
    now = now or _utcnow()
    threshold = now - timedelta(seconds=grace_seconds)
    result = await session.execute(
        update(AIWorkflowEffect).where(
            AIWorkflowEffect.state == "dispatched",
            AIWorkflowEffect.external_deadline_at.is_not(None),
            AIWorkflowEffect.external_deadline_at <= threshold,
        ).values(
            state="ambiguous",
            reconcile_kind="unknown_result",
            finished_at=None,
        )
    )
    moved = int(result.rowcount or 0)
    if moved:
        obs.incr(obs.AMBIGUOUS_COUNT, labels={"reason": "timeout"}, delta=moved)
        obs.log_event(
            "effect_ambiguous", level=logging.WARNING, reason="timeout",
            count=moved,
        )
    return moved


def _input_changed(effect: AIWorkflowEffect) -> str:
    """T2 loser 分支的单一口径：输入摘要与已派发快照不一致。"""
    obs.incr(obs.EFFECT_INPUT_CHANGED)
    obs.log_event(
        "effect_input_changed", task_id=effect.task_id,
        conversation_id=effect.conversation_id, step_key=effect.step_key,
        effect_id=effect.id,
    )
    return "effect_input_changed"


async def classify_dispatch_loss(
    session: AsyncSession, *, effect_id: int,
    input_digest: str, approval_record_id: int | None,
) -> str:
    """T2 rowcount=0 后的 loser 分支。"""
    effect = await session.get(AIWorkflowEffect, effect_id)
    if effect is None:
        return "unknown"
    if effect.state in ("succeeded", "reconciled_succeeded"):
        if effect.input_digest == input_digest:
            return "replay"
        return _input_changed(effect)
    if effect.state == "failed_known":
        return "retry"
    if effect.state in ("dispatched", "ambiguous"):
        return "reconcile"
    if effect.state == "abandoned":
        return "generation_superseded"
    if effect.state == "reconciled_not_executed":
        return "confirm_retry"
    if effect.input_digest != input_digest:
        return _input_changed(effect)
    if effect.approval_record_id != approval_record_id:
        return "approval_stale"
    return "retry"


# ---------------------------------------------------------------------------
# commit 结果分类（T2 commit 成功才是外呼许可）
# ---------------------------------------------------------------------------


async def authoritative_effect_states(
    session: AsyncSession, effect_ids: Sequence[int],
) -> list[str | None] | None:
    """主库权威读；读不到或任何一行缺失 → ``None``（fail-closed）。"""
    try:
        rows = (await session.execute(
            select(AIWorkflowEffect.id, AIWorkflowEffect.state).where(
                AIWorkflowEffect.id.in_(tuple(effect_ids)),
            ).execution_options(populate_existing=True)
        )).all()
    except Exception:  # noqa: BLE001 —— 权威读失败必须 fail-closed
        return None
    by_id = {int(row[0]): str(row[1]) for row in rows}
    states = [by_id.get(int(effect_id)) for effect_id in effect_ids]
    if any(state is None for state in states):
        return None
    return states


async def commit_effect(
    session: AsyncSession, *, effect_ids: Sequence[int],
) -> str:
    """提交 T2 事务并分类失败：

    - ``committed``：可以外呼；
    - ``commit_rolled_back``：权威读全部 ``prepared``，确定没派发，可重试；
    - ``commit_outcome_unknown``：**不得重发**，转对账。
    """
    try:
        await session.commit()
        return "committed"
    except Exception:  # noqa: BLE001 —— commit 结果必须分类，不能当回滚
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            return "commit_outcome_unknown"
        states = await authoritative_effect_states(session, effect_ids)
        if states is None:
            return "commit_outcome_unknown"
        if all(state == "prepared" for state in states):
            return "commit_rolled_back"
        return "commit_outcome_unknown"


# ---------------------------------------------------------------------------
# 未消费 ordinal / 代次分配（confirm_retry 七步的第 6 步）
# ---------------------------------------------------------------------------


async def effect_states_for_slot(
    session: AsyncSession, *, task_id: int | None, step_key: str,
    effect_ordinal: int, generation: int | None = None,
) -> set[str]:
    stmt = select(AIWorkflowEffect.state).where(
        AIWorkflowEffect.task_id == task_id,
        AIWorkflowEffect.step_key == step_key,
        AIWorkflowEffect.effect_ordinal == effect_ordinal,
    )
    if generation is not None:
        stmt = stmt.where(AIWorkflowEffect.generation == generation)
    return {
        str(state) for state in (await session.execute(stmt)).scalars().all()
    }


def is_consumed_effect_state(state: str) -> bool:
    return state in CONSUMED_EFFECT_STATES


async def abandon_prepared_in_slot(
    session: AsyncSession, *, task_id: int | None, step_key: str,
    effect_ordinal: int, reconcile_kind: str,
) -> tuple[int, int]:
    """把 slot 内所有 ``prepared`` CAS 成 ``abandoned``；返回 (预期数, 实际数)。"""
    if reconcile_kind not in EFFECT_RECONCILE_KINDS:
        raise ValueError(f"invalid reconcile kind: {reconcile_kind}")
    ids = list((await session.execute(
        select(AIWorkflowEffect.id).where(
            AIWorkflowEffect.task_id == task_id,
            AIWorkflowEffect.step_key == step_key,
            AIWorkflowEffect.effect_ordinal == effect_ordinal,
            AIWorkflowEffect.state == "prepared",
        )
    )).scalars().all())
    if not ids:
        return (0, 0)
    result = await session.execute(
        update(AIWorkflowEffect).where(
            AIWorkflowEffect.id.in_(ids),
            AIWorkflowEffect.state == "prepared",
        ).values(
            state="abandoned",
            reconcile_kind=reconcile_kind,
            finished_at=_utcnow(),
        )
    )
    return (len(ids), int(result.rowcount or 0))


async def allocate_generation(
    session: AsyncSession, *, task_id: int | None, step_key: str,
    effect_ordinal: int, token: str, approval_record_id: int | None,
    confirmation_digest: str, reason: str,
) -> AIWorkflowEffectGeneration:
    """第 6 步：只分配代次，不插 effect 行。

    ``UNIQUE(task,step,ordinal,from_generation)`` 让并发 confirm_retry 的
    输家撞唯一键，而不是写出两个新代。
    """
    if reason not in RECONCILE_KINDS:
        raise ValueError(f"invalid confirm_retry reason: {reason}")
    current = await current_generation(
        session, task_id=task_id, step_key=step_key,
        effect_ordinal=effect_ordinal,
    )
    row = AIWorkflowEffectGeneration(
        task_id=task_id,
        step_key=step_key,
        effect_ordinal=effect_ordinal,
        from_generation=current,
        token=token,
        approval_record_id=approval_record_id,
        confirmation_digest=confirmation_digest,
        reason=reason,
    )
    session.add(row)
    await session.flush()
    return row


__all__ = [
    "DEFAULT_DISPATCH_SECONDS",
    "SCOPE_LOCK_TIMEOUT_SECONDS",
    "abandon_prepared_for_task",
    "abandon_prepared_in_slot",
    "allocate_generation",
    "authoritative_effect_states",
    "canonical_digest",
    "classify_dispatch_loss",
    "commit_effect",
    "current_generation",
    "derive_effect_scope_key",
    "dispatch_effect",
    "effect_identity",
    "effect_input_digest",
    "effect_states_for_slot",
    "effect_target",
    "is_consumed_effect_state",
    "lock_effect_row",
    "lock_effect_scope",
    "lock_step_row",
    "lock_task_row",
    "mark_effect_outcome",
    "mark_timed_out_dispatched_as_ambiguous",
    "prepare_effect",
    "scope_lock_name",
    "task_has_outstanding_effects",
]
