"""恢复扫描收敛「已发出但结果未知」的 effect 债务（spec §7.8 覆盖缺口）。

钉住的口径：

1. ``running`` / ``queued`` 任务存在 task_id 匹配的 ``dispatched`` /
   ``ambiguous`` effect 时，未决 effect 对应的 ``pending`` / ``running``
   步骤必须收敛为 ``awaiting_reconciliation``（error_code=
   ``effect_outcome_unknown``，清租约、写 finished_at），任务收敛为
   ``awaiting_reconciliation``；
2. **有活 worker 的任务不得抢**：仍有 running 且租约未过期的步骤时，
   任务/步骤/effect 一行都不改；``running`` 任务先回收过期租约再归并；
3. **绝不改 effect 行**（不改 state / token / attempt，也绝不自动重发）；
4. **绝不 abandon ``prepared``**：identity 唯一 + 同代复用语义，恢复扫描
   若废弃 prepared，同代重跑 ``prepare_effect`` 会撞 ``uk_ai_effect_identity``。
   prepared 的正确处理是「验证可复用」——崩溃后再次执行同代，复用原行并
   正常 dispatch；
5. 幂等：第二遍扫描零改动（updated_at 不变，stats 归零）。

测试库：``SIMMOCK_TEST_DB_URL=…/simmock_test_b503``。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update

from app.models.ai_effect import AIWorkflowEffect
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import effects as fx
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.workflow import (
    approve_step,
    create_task,
    execute_next_step,
    recover_startup,
    step_digest,
)


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


async def _ok(payload):
    return {"ok": True, "code": payload.code}


def _tool(name: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description="恢复债务收敛测试工具",
        input_model=_Input,
        action="create",
        required_rbac="project.write",
        capability="variables",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        effect_class="external_http",
        executor=_ok,
    )


def _plan(tool: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "测试恢复债务收敛",
        "summary": "一步",
        "steps": [{
            "step_id": "s1",
            "tool": tool,
            "title": "测试步骤",
            "input": {"code": "c1"},
            "depends_on": [],
        }],
    })


def _perms() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


async def _allow(_task, _step, _validated):
    return None


async def _seed(session):
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"debt_{tag}", password_hash="x", is_admin=False)
    session.add(user)
    await session.flush()
    definition = _tool("test.debt_ext")
    registry = ToolRegistry()
    registry.register(definition)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan("test.debt_ext"), request_text="跑一步",
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().one()
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )
    await session.refresh(task)
    await session.refresh(step)
    assert task.status == "queued" and step.status == "pending"
    return user, task, step, definition, registry


async def _dispatch(session, task, step, definition) -> AIWorkflowEffect:
    """走真实 T1/T2：prepared → dispatched（到期时间在将来，扫描不会超时改状态）。"""
    effect = await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=0, generation=0,
    )
    effect_id = effect.id
    token = await fx.dispatch_effect(
        session, effect_id=effect_id,
        owner_token=effect.dispatch_owner_token,
    )
    assert token is not None
    await session.commit()
    await _reload(session, task.id, step.id)
    effect = await session.get(AIWorkflowEffect, effect_id)
    assert effect.state == "dispatched"
    return effect


async def _reload(session, task_id: int, step_id: int):
    """绕过 identity map 读最新行（核心 UPDATE 不经过 ORM）。"""
    session.expire_all()
    task = await session.get(AIWorkflowTask, task_id)
    step = await session.get(AIWorkflowStep, step_id)
    return task, step


async def _crash_worker(
    session, *, task_id: int, step_id: int, lease_seconds: int,
) -> None:
    """模拟进程崩溃：任务/步骤停在 running，步骤租约已过期（或仍有效）。"""
    now = datetime.now(timezone.utc)
    token = uuid.uuid4().hex
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task_id)
        .values(
            status="running", lease_owner="dead-worker",
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            lease_token=token,
        )
    )
    await session.execute(
        update(AIWorkflowStep).where(AIWorkflowStep.id == step_id)
        .values(
            status="running", attempts=1, lease_owner="dead-worker",
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            lease_token=token,
        )
    )
    await session.commit()


def _effect_snapshot(effect: AIWorkflowEffect) -> tuple:
    return (
        effect.state, effect.attempt_no, effect.dispatch_owner_token,
        effect.external_deadline_at, effect.updated_at,
    )


# ---------------------------------------------------------------------------
# T1：queued 任务 + dispatched effect → 步骤/任务收敛为待对账
# ---------------------------------------------------------------------------


async def test_queued_task_with_dispatched_effect_converges_to_reconciliation(
    session,
):
    _user, task, step, definition, _registry_ = await _seed(session)
    effect = await _dispatch(session, task, step, definition)
    effect_id = effect.id
    before = _effect_snapshot(effect)

    stats = await recover_startup(session)
    assert stats["debt_converged"] == 1
    assert stats["running"] == 0

    task, step = await _reload(session, task.id, step.id)
    assert task.status == "awaiting_reconciliation", "债务不得留在 queued 被重跑"
    assert step.status == "awaiting_reconciliation"
    assert step.error_code == "effect_outcome_unknown"
    assert step.error_detail is None
    assert step.finished_at is not None
    assert step.lease_owner is None
    assert step.lease_expires_at is None
    assert step.lease_token is None

    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    assert _effect_snapshot(effect) == before, "恢复扫描绝不改 effect 行"


async def test_queued_task_with_ambiguous_effect_converges(session):
    _user, task, step, definition, _registry_ = await _seed(session)
    effect = await _dispatch(session, task, step, definition)
    effect_id = effect.id
    # 上一轮超时扫描已把该行置 ambiguous：仍属未决债务。
    await session.execute(
        update(AIWorkflowEffect).where(AIWorkflowEffect.id == effect_id)
        .values(state="ambiguous", reconcile_kind="unknown_result")
    )
    await session.commit()
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    before = _effect_snapshot(effect)

    stats = await recover_startup(session)
    assert stats["debt_converged"] == 1

    task, step = await _reload(session, task.id, step.id)
    assert task.status == "awaiting_reconciliation"
    assert step.status == "awaiting_reconciliation"
    assert step.error_code == "effect_outcome_unknown"
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    assert _effect_snapshot(effect) == before, "ambiguous 债务行原样保留"


# ---------------------------------------------------------------------------
# T2：running + 过期租约 → 先回收（crash_count++）再债务归并
# ---------------------------------------------------------------------------


async def test_running_task_expired_lease_converges_after_reclaim(session):
    _user, task, step, definition, _registry_ = await _seed(session)
    effect = await _dispatch(session, task, step, definition)
    effect_id = effect.id
    before = _effect_snapshot(effect)
    await _crash_worker(
        session, task_id=task.id, step_id=step.id, lease_seconds=-60,
    )

    stats = await recover_startup(session)
    assert stats["reclaimed_steps"] == 1, "过期租约必须先回收"
    assert stats["debt_converged"] == 1, "回收后步骤为 pending，债务归并必须接上"
    assert stats["running"] == 0, "债务归并已改写任务，不再按 running 计"

    task, step = await _reload(session, task.id, step.id)
    assert task.status == "awaiting_reconciliation"
    assert task.crash_count == 1
    assert step.status == "awaiting_reconciliation"
    assert step.error_code == "effect_outcome_unknown"
    assert step.crash_count == 1, "租约回收计数必须保留"
    assert step.lease_owner is None and step.lease_token is None
    assert step.finished_at is not None

    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    assert _effect_snapshot(effect) == before, "先回收后归并都不得动 effect 行"


# ---------------------------------------------------------------------------
# T3：running + 活租约 → 有活 worker，一行都不改
# ---------------------------------------------------------------------------


async def test_running_task_with_live_lease_is_untouched(session):
    _user, task, step, definition, _registry_ = await _seed(session)
    effect = await _dispatch(session, task, step, definition)
    effect_id = effect.id
    await _crash_worker(
        session, task_id=task.id, step_id=step.id, lease_seconds=60,
    )
    task, step = await _reload(session, task.id, step.id)
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    task_before = (task.status, task.updated_at, task.lease_token)
    step_before = (
        step.status, step.updated_at, step.lease_token, step.error_code,
        step.finished_at,
    )
    effect_before = _effect_snapshot(effect)

    stats = await recover_startup(session)
    assert stats["reclaimed_steps"] == 0
    assert stats["debt_converged"] == 0
    assert stats["running"] == 0

    task, step = await _reload(session, task.id, step.id)
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    assert (task.status, task.updated_at, task.lease_token) == task_before
    assert (
        step.status, step.updated_at, step.lease_token, step.error_code,
        step.finished_at,
    ) == step_before
    assert _effect_snapshot(effect) == effect_before, "有活 worker 时不得抢"


# ---------------------------------------------------------------------------
# T4：幂等 —— 第二遍扫描零改动
# ---------------------------------------------------------------------------


async def test_second_scan_is_idempotent(session):
    _user, task, step, definition, _registry_ = await _seed(session)
    effect = await _dispatch(session, task, step, definition)
    effect_id = effect.id

    first = await recover_startup(session)
    assert first["debt_converged"] == 1
    task, step = await _reload(session, task.id, step.id)
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    task_snapshot = (task.status, task.updated_at)
    step_snapshot = (step.status, step.updated_at, step.error_code)
    effect_snapshot = _effect_snapshot(effect)

    second = await recover_startup(session)
    assert second["debt_converged"] == 0
    task, step = await _reload(session, task.id, step.id)
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    assert (task.status, task.updated_at) == task_snapshot
    assert (step.status, step.updated_at, step.error_code) == step_snapshot
    assert _effect_snapshot(effect) == effect_snapshot


# ---------------------------------------------------------------------------
# T5：无债务的任务不被牵连（queued 保持 queued；running 仍按步骤归并）
# ---------------------------------------------------------------------------


async def test_queued_task_without_debt_is_untouched(session):
    _user, task, step, _definition, _registry_ = await _seed(session)
    task, step = await _reload(session, task.id, step.id)
    task_snapshot = (task.status, task.updated_at)
    step_snapshot = (step.status, step.updated_at, step.error_code)

    stats = await recover_startup(session)
    assert stats["debt_converged"] == 0
    task, step = await _reload(session, task.id, step.id)
    assert (task.status, task.updated_at) == task_snapshot
    assert (step.status, step.updated_at, step.error_code) == step_snapshot


async def test_running_task_without_debt_still_converges_to_queued(session):
    _user, task, step, _definition, _registry_ = await _seed(session)
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(status="running")
    )
    await session.commit()

    stats = await recover_startup(session)
    assert stats["debt_converged"] == 0
    assert stats["running"] == 1, "无债务的 running 任务仍按既有逻辑归并为 queued"
    task, step = await _reload(session, task.id, step.id)
    assert task.status == "queued"
    assert step.status == "pending"


# ---------------------------------------------------------------------------
# T6：prepared 不在恢复扫描清理 —— 同代重跑必须复用原行
# ---------------------------------------------------------------------------


async def test_prepared_effect_survives_recovery_and_is_reused(session):
    user, task, step, definition, registry = await _seed(session)
    # expire_all 之后访问 user.id 会触发同步 lazy load（MissingGreenlet），
    # 先把主键取成普通整数。
    user_id, task_id, step_id = user.id, task.id, step.id
    effect = await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=0, generation=0,
    )
    effect_id = effect.id
    await session.commit()
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    assert effect.state == "prepared" and effect.attempt_no == 0
    before = _effect_snapshot(effect)

    # 进程在 T1 之后、T2 之前崩溃：步骤被回收为 pending，任务回 queued。
    await _crash_worker(
        session, task_id=task_id, step_id=step_id, lease_seconds=-60,
    )

    stats = await recover_startup(session)
    assert stats["reclaimed_steps"] == 1
    assert stats["debt_converged"] == 0, "prepared 不是债务，不得触发归并"

    task, step = await _reload(session, task_id, step_id)
    assert task.status == "queued" and step.status == "pending"
    effect = await session.get(AIWorkflowEffect, effect_id)
    await session.refresh(effect)
    assert effect.state == "prepared", (
        "恢复扫描绝不 abandon prepared：identity 唯一，同代重跑需要复用"
    )
    assert _effect_snapshot(effect) == before, "扫描不得改动 prepared 行"

    # 同代重跑：prepare_effect 复用原行，dispatch 成功（不撞唯一键）。
    task = await execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="revive-worker",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    await session.refresh(task)
    assert task.status == "completed"
    rows = list((await session.execute(
        select(AIWorkflowEffect)
        .where(AIWorkflowEffect.task_id == task_id)
        .order_by(AIWorkflowEffect.id)
    )).scalars().all())
    assert len(rows) == 1, "同代复用不得产生第二行（uk_ai_effect_identity）"
    assert rows[0].id == effect_id, "必须复用崩溃前那条 prepared 行"
    assert rows[0].state == "succeeded"
