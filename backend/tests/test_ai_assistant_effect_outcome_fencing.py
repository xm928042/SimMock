"""P0（外部审计 Round 1）：effect 结果 CAS 失败后不得冒充步骤终态。

场景（多 worker）：worker A 的外呼超过 deadline；worker B 启动扫描把仍在
``dispatched`` 的 effect 置为 ``ambiguous``。A 迟到返回后
``mark_effect_outcome`` 的 CAS 必然 0 行——旧代码不看 rowcount，直接把步骤
标 ``completed``/``failed``，任务若因此 completed 就再也进不了对账入口
（``ALLOWED_ACTIONS["completed"] == frozenset()``），债务被永久锁死。

本文件钉住：

1. 迟到成功 + 账本 ambiguous → 步骤 ``awaiting_reconciliation`` /
   ``effect_outcome_unknown``，任务可对账，账本不得被迟到结果覆盖；
2. 迟到 typed 失败 + 账本 ambiguous → 同上，不得提交普通 ``failed``；
3. 无竞争的普通成功仍 ``completed``（防修成「永不完成」）。
"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.ai_effect import AIWorkflowEffect
from app.models.ai_workflow import AIWorkflowStep
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import effects as fx
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.state import require_action
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    _authoritative_outcome_status,
    approve_step,
    create_task,
    execute_next_step,
    step_digest,
)


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


async def _ok(payload):
    return {"ok": True, "code": payload.code}


def _tool(name: str, *, executor=_ok) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description="迟到结果归并测试工具",
        input_model=_Input,
        action="create",
        required_rbac="project.write",
        capability="variables",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        effect_class="external_http",
        executor=executor,
    )


def _plan(tool: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "测试迟到结果归并",
        "summary": "一步",
        "steps": [{
            "step_id": "s1",
            "tool": tool,
            "title": "测试步骤",
            "input": {"code": "c1"},
            "depends_on": [],
        }],
    })


async def _seed(session, *, executor=_ok):
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"p0eff_{tag}", password_hash="x", is_admin=False)
    session.add(user)
    await session.flush()
    definition = _tool("test.late_ext", executor=executor)
    registry = ToolRegistry()
    registry.register(definition)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan("test.late_ext"), request_text="跑一步",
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
    return user, task, step, registry


async def _effects(session, task_id: int) -> list[AIWorkflowEffect]:
    return list((await session.execute(
        select(AIWorkflowEffect)
        .where(AIWorkflowEffect.task_id == task_id)
        .order_by(AIWorkflowEffect.id)
    )).scalars().all())


async def _allow(_task, _step, _validated):
    return None


def _perms() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


@asynccontextmanager
async def _separate_session():
    """模拟另一个进程（启动恢复扫描）的独立连接。"""
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as other:
            yield other
    finally:
        await engine.dispose()


async def _force_ambiguous(other) -> int:
    # now 拨到 deadline 之后：只靠账本状态，不依赖真实等待。
    return await fx.mark_timed_out_dispatched_as_ambiguous(
        other, now=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


async def test_late_success_after_ambiguous_does_not_complete_step(session):
    started = asyncio.Event()
    release = asyncio.Event()

    async def _late(payload):
        started.set()
        await release.wait()
        return {"ok": True, "code": payload.code}

    user, task, step, registry = await _seed(session, executor=_late)
    task_id, step_id, user_id = task.id, step.id, user.id

    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="p0-a",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with _separate_session() as other:
            moved = await _force_ambiguous(other)
        assert moved == 1, "扫描必须先把在途 effect 置 ambiguous"
        release.set()
        task = await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    await session.refresh(task)
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    effects = await _effects(session, task_id)
    assert [row.state for row in effects] == ["ambiguous"], (
        "迟到成功不得覆盖账本"
    )
    assert step.status == "awaiting_reconciliation", (
        "CAS 失败仍标 completed = 假成功"
    )
    assert step.error_code == "effect_outcome_unknown"
    assert step.output_json is None
    assert task.status == "awaiting_reconciliation"
    # 对账入口必须可用：这正是旧行为被锁死的地方。
    require_action(task, "reconcile_succeeded")


async def test_late_typed_error_after_ambiguous_does_not_fail_step(session):
    started = asyncio.Event()
    release = asyncio.Event()

    async def _late_typed(payload):
        started.set()
        await release.wait()
        raise WorkflowError("external_call_failed", "外部系统拒绝")

    user, task, step, registry = await _seed(session, executor=_late_typed)
    task_id, step_id, user_id = task.id, step.id, user.id

    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="p0-b",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with _separate_session() as other:
            moved = await _force_ambiguous(other)
        assert moved == 1
        release.set()
        task = await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    await session.refresh(task)
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    effects = await _effects(session, task_id)
    assert [row.state for row in effects] == ["ambiguous"]
    assert step.status == "awaiting_reconciliation", (
        "failed_known 的 CAS 失败不得提交普通 failed"
    )
    assert step.error_code == "effect_outcome_unknown"
    assert step.status != "failed"
    assert task.status == "awaiting_reconciliation"
    require_action(task, "reconcile_succeeded")


async def test_uncontended_success_still_completes_step(session):
    user, task, step, registry = await _seed(session)
    task_id, step_id, user_id = task.id, step.id, user.id

    task = await execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="p0-c",
        registry=registry, authorize=_allow, permissions=_perms(),
    )

    await session.refresh(task)
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    effects = await _effects(session, task_id)
    assert [row.state for row in effects] == ["succeeded"]
    assert step.status == "completed", "无竞争路径不得被修成永不完成"
    assert step.error_code is None
    assert step.output_json == {"ok": True, "code": "c1"}
    assert task.status == "completed"


# ---------------------------------------------------------------------------
# P2-a：未知/abandoned 状态必须 fail-closed，绝不默认成功
# ---------------------------------------------------------------------------


async def test_abandoned_or_unknown_effect_state_never_maps_to_completed(session):
    user, task, step, registry = await _seed(session)
    definition = registry.get("test.late_ext")
    effect = await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=0, generation=0, scope_key="p2-a",
    )
    effect_id = effect.id

    for state in ("abandoned", "some_future_state"):
        await session.execute(
            update(AIWorkflowEffect).where(AIWorkflowEffect.id == effect_id)
            .values(state=state)
        )
        status, code = await _authoritative_outcome_status(
            session, effect_ids=[effect_id],
        )
        assert (status, code) == (
            "awaiting_reconciliation", "effect_outcome_unknown",
        ), f"{state} 不得被归并成 {status}"

    # 权威读失败/行缺失同样 fail-closed。
    status, code = await _authoritative_outcome_status(
        session, effect_ids=[999999999],
    )
    assert (status, code) == (
        "awaiting_reconciliation", "effect_outcome_unknown",
    )


# ---------------------------------------------------------------------------
# P2-b：账本确认成功但本路径无输出 → completed_unverified（对齐 reconcile.py）
# ---------------------------------------------------------------------------


async def test_late_typed_error_with_confirmed_success_is_completed_unverified(
    session,
):
    started = asyncio.Event()
    release = asyncio.Event()

    async def _late_typed(payload):
        started.set()
        await release.wait()
        raise WorkflowError("external_call_failed", "外部系统拒绝")

    user, task, step, registry = await _seed(session, executor=_late_typed)
    task_id, step_id, user_id = task.id, step.id, user.id

    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="p2-b",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with _separate_session() as other:
            await other.execute(
                update(AIWorkflowEffect)
                .where(AIWorkflowEffect.task_id == task_id)
                .values(state="reconciled_succeeded")
            )
            await other.commit()
        release.set()
        task = await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    await session.refresh(task)
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    effects = await _effects(session, task_id)
    assert [row.state for row in effects] == ["reconciled_succeeded"]
    assert step.status == "completed"
    assert step.error_code == "completed_unverified", (
        "账本确认成功但无捕获输出，必须与 reconcile.py 同口径标记"
    )
    assert step.error_detail["code"] == "completed_unverified"
    assert step.output_json is None
    assert task.status == "completed"


async def test_late_success_with_confirmed_success_keeps_output_without_marker(
    session,
):
    started = asyncio.Event()
    release = asyncio.Event()

    async def _late(payload):
        started.set()
        await release.wait()
        return {"ok": True, "code": payload.code}

    user, task, step, registry = await _seed(session, executor=_late)
    task_id, step_id, user_id = task.id, step.id, user.id

    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="p2-b2",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with _separate_session() as other:
            await other.execute(
                update(AIWorkflowEffect)
                .where(AIWorkflowEffect.task_id == task_id)
                .values(state="reconciled_succeeded")
            )
            await other.commit()
        release.set()
        task = await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    await session.refresh(task)
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    assert step.status == "completed"
    assert step.error_code is None, "成功分支有 result，不需要 completed_unverified"
    assert step.error_detail is None
    assert step.output_json == {"ok": True, "code": "c1"}
    assert task.status == "completed"
