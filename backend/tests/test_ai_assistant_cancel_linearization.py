"""B5-03：取消线性化 + 恢复扫描（验收 33/34/63）。

口径来源：spec §7.6 / §7.8。

钉住的四件事：

1. **取消与 dispatch 只有一个赢**：二者在同一任务行锁上线性化。
   T2 之前取消 → executor 不执行、effect 行不出现；T2 之后取消 →
   已发出的请求照常执行（无法撤回），任务必须 ``cancelled_with_effect``。
2. **取消后 dispatch 不得发生**：``prepare_effect`` 在任务行锁内复核
   ``cancel_requested``/终态，typed 拒绝（``task_cancelled``），不落 effect 行。
3. **dispatched 后取消**：``cancelled_with_effect`` 是终态，effect 行保留、
   不接受任何推进动作；取消只废弃仍 ``prepared`` 的行。
4. **恢复扫描**：``dispatched`` 超时 → ``ambiguous``，绝不动 owner token /
   attempt，也绝不自动重发；``cancelling`` 任务按未决 effect 收敛到
   ``cancelled_with_effect``（且幂等）。

测试库：``SIMMOCK_TEST_DB_URL=…/simmock_test_b503``。
"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.ai_effect import AIWorkflowEffect
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import effects as fx
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    execute_next_step,
    recover_startup,
    request_cancel,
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
        description="取消线性化测试工具",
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


def _registry(definition: ToolDefinition) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(definition)
    return registry


def _plan(tool: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "测试取消线性化",
        "summary": "一步",
        "steps": [{
            "step_id": "s1",
            "tool": tool,
            "title": "测试步骤",
            "input": {"code": "c1"},
            "depends_on": [],
        }],
    })


async def _user(session) -> User:
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"b503_{tag}", password_hash="x", is_admin=False)
    session.add(user)
    await session.flush()
    return user


async def _seed(session, *, executor=_ok, name: str = "test.cancel_ext"):
    user = await _user(session)
    definition = _tool(name, executor=executor)
    registry = _registry(definition)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(name), request_text="跑一步",
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().one()
    return user, task, step, definition, registry


async def _approve(session, user, task, step, registry) -> None:
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )
    await session.refresh(task)
    await session.refresh(step)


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
    """模拟另一个 HTTP 请求：独立引擎/连接（AUTOCOMMIT 与测试夹具同口径）。"""
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as other:
            yield other
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# ② 取消后不得 dispatch：prepare 在任务行锁内复核取消状态
# ---------------------------------------------------------------------------


async def test_prepare_effect_after_cancel_is_rejected(session):
    user, task, step, definition, _registry_ = await _seed(session)
    await request_cancel(session, task_id=task.id, user_id=user.id)
    assert task.status == "cancelled"

    with pytest.raises(WorkflowError) as exc:
        await fx.prepare_effect(
            session, task=task, step=step, definition=definition,
            effect_ordinal=0, generation=0, scope_key="b503-s1",
        )
    assert exc.value.code == "task_cancelled"
    assert await _effects(session, task.id) == [], "被拒绝时不得落 effect 行"

    # 状态分支独立于 cancel_requested：worker 已把任务翻成 cancelling、
    # 但 flag 尚未被读到（例如旧进程快照）时也必须拒绝。
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(status="cancelling", cancel_requested=0)
    )
    with pytest.raises(WorkflowError) as exc:
        await fx.prepare_effect(
            session, task=task, step=step, definition=definition,
            effect_ordinal=0, generation=0, scope_key="b503-s1",
        )
    assert exc.value.code == "task_cancelled"
    assert await _effects(session, task.id) == []


async def test_cancel_between_claim_and_dispatch_blocks_executor(session):
    """取消先赢：authorize 是 claim commit 与 T1 之间的真实窗口。"""
    calls: list[str] = []

    async def _executor(payload):
        calls.append(payload.code)
        return {"ok": True}

    user, task, step, _definition, registry = await _seed(
        session, executor=_executor,
    )
    await _approve(session, user, task, step, registry)
    task_id, step_id, user_id = task.id, step.id, user.id

    async def _cancel_inside_authorize(_task, _step, _validated):
        async with _separate_session() as other:
            cancelled = await request_cancel(
                other, task_id=task_id, user_id=user_id,
            )
        # 当前 worker 仍持有 running 步骤：取消只能停在 cancelling，
        # 由 worker 自己收敛（不得越权把 running 步骤改成 cancelled）。
        assert cancelled.status == "cancelling"

    task = await execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="b503-w",
        registry=registry, authorize=_cancel_inside_authorize,
        permissions=_perms(),
    )

    assert calls == [], "取消先赢：executor 绝不能被调用"
    assert await _effects(session, task_id) == [], "T1 都不得落行"
    assert task.status == "cancelled"
    assert task.completed_at is not None
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    assert step.status == "cancelled"

    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task_id, user_id=user_id, worker_id="b503-w2",
            registry=registry, authorize=_allow, permissions=_perms(),
        )
    assert exc.value.code == "action_not_allowed"


# ---------------------------------------------------------------------------
# ①③ dispatch 已赢：取消不得承诺已阻止，债务保留
# ---------------------------------------------------------------------------


async def test_cancel_after_dispatch_converges_cancelled_with_effect(session):
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def _slow(payload):
        calls.append(payload.code)
        started.set()
        await release.wait()
        return {"ok": True, "code": payload.code}

    user, task, step, _definition, registry = await _seed(session, executor=_slow)
    await _approve(session, user, task, step, registry)
    task_id, step_id, user_id = task.id, step.id, user.id

    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="b503-w",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        # T2 已 commit、外呼进行中：此刻取消就是「dispatch 先赢」。
        in_flight = await _effects(session, task_id)
        assert [row.state for row in in_flight] == ["dispatched"]

        async with _separate_session() as other:
            cancelled = await request_cancel(
                other, task_id=task_id, user_id=user_id,
            )
        assert cancelled.status == "cancelled_with_effect", (
            "T2 之后的取消不得承诺已阻止"
        )
        assert cancelled.cancel_requested == 1
        assert cancelled.completed_at is not None

        release.set()
        task = await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    await session.refresh(task)
    # 已发出的请求无法撤回：照常执行完，但任务终态必须保留债务标记。
    assert calls == ["c1"]
    assert task.status == "cancelled_with_effect"
    effects = await _effects(session, task_id)
    assert len(effects) == 1, "effect 行必须保留"
    assert effects[0].state == "succeeded", "结果已知也要留在行上供查看"
    assert effects[0].dispatched_at is not None
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    assert step.status == "completed"
    # P1-1：取消后的 ambiguous 债务必须能对账收口（spec §7.6），但只放开
    # 对账两动作；推进动作（run/retry/approve/confirm_retry）仍全部关闭。
    assert ALLOWED_ACTIONS["cancelled_with_effect"] == frozenset({
        "reconcile_succeeded", "reconcile_not_executed",
    })

    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task_id, user_id=user_id, worker_id="b503-w2",
            registry=registry, authorize=_allow, permissions=_perms(),
        )
    assert exc.value.code == "action_not_allowed"


# ---------------------------------------------------------------------------
# 取消只废弃 prepared：从未外呼的行转 abandoned
# ---------------------------------------------------------------------------


async def test_cancel_abandons_prepared_effects_without_dispatch(session):
    user, task, step, definition, _registry_ = await _seed(session)
    effect = await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=0, generation=0, scope_key="b503-s5",
    )
    await session.commit()
    effect_id = effect.id
    stale_token = effect.dispatch_owner_token

    cancelled = await request_cancel(session, task_id=task.id, user_id=user.id)
    assert cancelled.status == "cancelled", "无未决 effect 时仍是普通取消"

    await session.refresh(effect)
    assert effect.state == "abandoned"
    assert effect.attempt_no == 0, "prepared 从未派发"

    with pytest.raises(WorkflowError) as exc:
        await fx.dispatch_effect(
            session, effect_id=effect_id, owner_token=stale_token,
        )
    assert exc.value.code == "task_cancelled", "取消后 dispatch 必须 typed 拒绝"
    await session.refresh(effect)
    assert effect.state == "abandoned" and effect.attempt_no == 0


# ---------------------------------------------------------------------------
# ④ 恢复扫描：超时 dispatched → ambiguous，绝不重发
# ---------------------------------------------------------------------------


async def test_recover_startup_dispatched_timeout_is_ambiguous_and_keeps_debt(
    session,
):
    user, task, step, definition, _registry_ = await _seed(session)
    effect = await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=0, generation=0, scope_key="b503-s6",
    )
    token = await fx.dispatch_effect(
        session, effect_id=effect.id, owner_token=effect.dispatch_owner_token,
    )
    assert token is not None
    effect_id = effect.id
    await session.execute(
        update(AIWorkflowEffect).where(AIWorkflowEffect.id == effect_id)
        .values(external_deadline_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    )
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(status="cancelling", cancel_requested=1)
    )
    await session.refresh(effect)
    attempts_before = effect.attempt_no
    token_before = effect.dispatch_owner_token

    stats = await recover_startup(session)
    assert stats["cancelling"] == 1
    assert stats["effects_ambiguous"] == 1

    await session.refresh(task)
    await session.refresh(step)
    await session.refresh(effect)
    assert effect.state == "ambiguous"
    assert effect.reconcile_kind == "unknown_result"
    assert effect.finished_at is None, "结果未知不设完成时间"
    assert effect.attempt_no == attempts_before, "恢复扫描绝不自动重发"
    assert effect.dispatch_owner_token == token_before, "token 不得轮换"
    assert task.status == "cancelled_with_effect", "未决债务决定取消终态"
    assert step.status == "cancelled"
    rows = await _effects(session, task.id)
    assert len(rows) == 1 and rows[0].id == effect_id, "债务行必须保留"

    second = await recover_startup(session)
    assert second["cancelling"] == 0, "cancelling 收敛必须幂等"
    assert second["effects_ambiguous"] == 0, "ambiguous 不再扫描"
    await session.refresh(effect)
    assert effect.state == "ambiguous"
    assert effect.dispatch_owner_token == token_before
    assert len(await _effects(session, task.id)) == 1
