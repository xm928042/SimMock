"""B5-01：Effect Ledger / Scope / Generation + T1/T2 栅栏（迁移 0093）。

口径来源：spec §7.3 / §7.4 / §7.5 / §7.8；计划 Task B5-01 Step 1。

测试库是 MySQL 8（``tests/conftest.py``）。``session`` 夹具跑在 AUTOCOMMIT
引擎上，因此「并发」只对连接级 ``GET_LOCK`` 有意义——scope 互斥正是用它
实现的；行锁顺序另用可替换的锁函数钉住。
"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.ai_effect import (
    AIWorkflowEffect,
    AIWorkflowEffectGeneration,
    AIWorkflowEffectScope,
)
from app.models.ai_workflow import AIWorkflowApprovalRecord, AIWorkflowStep
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import effects as fx
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.enums import (
    CONSUMED_EFFECT_STATES,
    EFFECT_STATES,
    RECONCILE_KINDS,
)
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    confirm_retry,
    create_task,
    execute_next_step,
    recover_startup,
    retry_failed_step,
    step_digest,
)


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


async def _ok(payload):
    return {"ok": True, "code": payload.code}


def _tool(
    name: str, *, effect_class: str = "external_http",
    ordinals: tuple[int, ...] = (0,), executor=_ok,
) -> ToolDefinition:
    definition = ToolDefinition(
        name=name,
        description="测试外部 effect",
        input_model=_Input,
        action="create",
        required_rbac="project.write",
        capability="variables",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        effect_class=effect_class,
        executor=executor,
    )
    object.__setattr__(definition, "effect_ordinals", ordinals)
    return definition


def _registry(*definitions: ToolDefinition) -> ToolRegistry:
    registry = ToolRegistry()
    for definition in definitions:
        registry.register(definition)
    return registry


def _plan(tool: str, code: str = "c1") -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "测试 effect ledger",
        "summary": "一步",
        "steps": [{
            "step_id": "s1",
            "tool": tool,
            "title": "测试步骤",
            "input": {"code": code},
            "depends_on": [],
        }],
    })


async def _user(session) -> User:
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"b501_{tag}", password_hash="x", is_admin=False)
    session.add(user)
    await session.flush()
    return user


async def _seed(session, *, tool: str = "test.ext", user=None):
    if user is None:
        user = await _user(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(tool), request_text="跑一步",
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().one()
    return user, task, step


async def _effects(session, task_id: int) -> list[AIWorkflowEffect]:
    return list((await session.execute(
        select(AIWorkflowEffect)
        .where(AIWorkflowEffect.task_id == task_id)
        .order_by(AIWorkflowEffect.id)
    )).scalars().all())


async def _records(session, task_id: int) -> list[AIWorkflowApprovalRecord]:
    return list((await session.execute(
        select(AIWorkflowApprovalRecord)
        .where(AIWorkflowApprovalRecord.task_id == task_id)
        .order_by(AIWorkflowApprovalRecord.id)
    )).scalars().all())


async def _allow(_task, _step, _validated):
    return None


def _perms() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


def _prepared_kwargs(task, step, definition, *, scope_key: str, ordinal: int = 0):
    return dict(
        task=task, step=step, definition=definition,
        effect_ordinal=ordinal, generation=0, scope_key=scope_key,
    )


# ---------------------------------------------------------------------------
# 模型/常量形状
# ---------------------------------------------------------------------------


def test_effect_tables_zero_fk_and_unique_keys():
    for model in (AIWorkflowEffect, AIWorkflowEffectScope,
                  AIWorkflowEffectGeneration):
        for column in model.__table__.columns:
            assert not column.foreign_keys, f"{model.__name__}.{column.name} 不得有外键"

    effect = AIWorkflowEffect.__table__
    for name in (
        "effect_identity", "task_id", "step_key", "effect_ordinal",
        "generation", "state", "attempt_no", "scope_epoch",
        "dispatch_owner_token", "external_deadline_at", "reconcile_kind",
        "approval_record_id", "effect_scope_key", "user_id", "conversation_id",
        "input_digest",
    ):
        assert name in effect.c, name
    assert effect.c.task_id.nullable is True, "删任务后债务保留：task_id 可空"
    assert next(
        item for item in effect.indexes if item.name == "uk_ai_effect_identity"
    ).unique is True
    assert next(
        item for item in AIWorkflowEffectScope.__table__.indexes
        if item.name == "uk_ai_effect_scope"
    ).unique is True
    generation = AIWorkflowEffectGeneration.__table__
    assert next(
        item for item in generation.indexes
        if item.name == "uk_ai_effect_generation_token"
    ).unique is True
    slot = next(
        item for item in generation.indexes
        if item.name == "uk_ai_effect_generation_slot"
    )
    assert slot.unique is True
    assert [column.name for column in slot.columns] == [
        "task_id", "step_key", "effect_ordinal", "from_generation",
    ]


def test_effect_state_constants_have_one_source():
    assert EFFECT_STATES == (
        "prepared", "dispatched", "succeeded", "failed_known", "ambiguous",
        "reconciled_succeeded", "reconciled_not_executed", "abandoned",
    )
    assert RECONCILE_KINDS == (
        "unknown_result", "abandoned_retry", "scope_changed",
        "reconcile_not_executed",
    )
    assert "prepared" not in CONSUMED_EFFECT_STATES
    assert {"dispatched", "ambiguous", "abandoned"} <= CONSUMED_EFFECT_STATES
    assert "confirm_retry" in ALLOWED_ACTIONS["awaiting_reconciliation"]


# ---------------------------------------------------------------------------
# ① 同身份重复 prepare 只一行
# ---------------------------------------------------------------------------


async def test_repeated_prepare_same_identity_returns_one_row(session):
    user, task, step = await _seed(session)
    definition = _tool("test.ext")
    first = await fx.prepare_effect(
        session, **_prepared_kwargs(task, step, definition, scope_key="s-1"),
    )
    await session.commit()
    second = await fx.prepare_effect(
        session, **_prepared_kwargs(task, step, definition, scope_key="s-1"),
    )
    await session.commit()
    assert second.id == first.id
    identity = fx.effect_identity(
        task_id=task.id, step_key=step.step_key, effect_ordinal=0, generation=0,
    )
    assert len((await session.execute(
        select(AIWorkflowEffect.id).where(
            AIWorkflowEffect.effect_identity == identity,
        )
    )).all()) == 1


# ---------------------------------------------------------------------------
# ② 旧 dispatch owner token 的 CAS 必须 0 行
# ---------------------------------------------------------------------------


async def test_stale_dispatch_owner_token_cas_zero_rows(session):
    _user_row, task, step = await _seed(session)
    definition = _tool("test.ext")
    effect = await fx.prepare_effect(
        session, **_prepared_kwargs(task, step, definition, scope_key="s-2"),
    )
    await session.commit()
    old_token = effect.dispatch_owner_token
    effect_id = effect.id
    new_token = await fx.dispatch_effect(
        session, effect_id=effect_id, owner_token=old_token,
        attempt_no=0, scope_epoch=effect.scope_epoch,
    )
    await session.commit()
    assert new_token is not None and new_token != old_token

    assert await fx.mark_effect_outcome(
        session, effect_id=effect_id, owner_token=old_token, state="succeeded",
    ) == 0, "旧 token 的 commit 必须 0 行"
    assert await fx.mark_effect_outcome(
        session, effect_id=effect_id, owner_token="bogus", state="succeeded",
    ) == 0
    await session.refresh(effect)
    assert effect.state == "dispatched"
    assert await fx.mark_effect_outcome(
        session, effect_id=effect_id, owner_token=new_token, state="succeeded",
    ) == 1
    await session.commit()


# ---------------------------------------------------------------------------
# ③ scope 并发只允许一个 active（跨任务屏障）
# ---------------------------------------------------------------------------


async def test_scope_barrier_blocks_second_active_effect(session):
    _u1, task, step = await _seed(session)
    definition = _tool("test.ext")
    first = await fx.prepare_effect(
        session, **_prepared_kwargs(task, step, definition, scope_key="s-3"),
    )
    token = await fx.dispatch_effect(
        session, effect_id=first.id, owner_token=first.dispatch_owner_token,
    )
    assert token is not None
    await session.commit()

    _u2, task2, step2 = await _seed(session, user=_u1)
    with pytest.raises(WorkflowError) as exc:
        await fx.prepare_effect(
            session, **_prepared_kwargs(task2, step2, definition, scope_key="s-3"),
        )
    assert exc.value.code == "scope_busy"


# ---------------------------------------------------------------------------
# ④ commit_outcome_unknown：读 prepared 才可重试，读 dispatched 绝不重发
# ---------------------------------------------------------------------------


async def test_commit_outcome_unknown_never_resends(session, monkeypatch):
    _user_row, task, step = await _seed(session)
    definition = _tool("test.ext")
    effect = await fx.prepare_effect(
        session, **_prepared_kwargs(task, step, definition, scope_key="s-4"),
    )
    await session.commit()
    effect_id = effect.id
    token = await fx.dispatch_effect(
        session, effect_id=effect_id, owner_token=effect.dispatch_owner_token,
    )
    assert token is not None

    real_commit = session.commit

    async def _commit_then_raise():
        await real_commit()
        raise RuntimeError("commit ack lost")

    monkeypatch.setattr(session, "commit", _commit_then_raise)
    outcome = await fx.commit_effect(session, effect_ids=[effect_id])
    assert outcome == "commit_outcome_unknown"
    await session.refresh(effect)
    assert effect.state == "dispatched"
    # 绝不重发：再次 dispatch 必须 0 行。
    assert await fx.dispatch_effect(
        session, effect_id=effect_id, owner_token=token,
    ) is None

    # 权威读全部 prepared 时才是可安全重试的 commit_rolled_back。
    monkeypatch.undo()
    second = await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=1, generation=0, scope_key="s-4b",
    )
    await session.commit()
    second_id = second.id

    async def _raise_before_commit():
        raise RuntimeError("commit refused")

    # 夹具 session 是 AUTOCOMMIT，无法观测 rollback；用默认隔离级别的
    # 独立 session 真做一次「UPDATE 在事务内、commit 拒绝」。
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as tx:
            token2 = await fx.dispatch_effect(
                tx, effect_id=second_id,
                owner_token=second.dispatch_owner_token,
            )
            assert token2 is not None

            async def _raise_before_commit():
                raise RuntimeError("commit refused")

            monkeypatch.setattr(tx, "commit", _raise_before_commit)
            outcome = await fx.commit_effect(tx, effect_ids=[second_id])
            assert outcome == "commit_rolled_back"
    finally:
        monkeypatch.undo()
        await engine.dispose()
    await session.refresh(second)
    assert second.state == "prepared", "回滚后仍可重试"


# ---------------------------------------------------------------------------
# ⑤ 锁序 task → step → scope → effect
# ---------------------------------------------------------------------------


async def test_lock_order_task_step_scope_effect(session, monkeypatch):
    _user_row, task, step = await _seed(session)
    definition = _tool("test.ext")
    order: list[str] = []

    async def _task(_session, _task_id):
        order.append("task")

    async def _step(_session, _task_id, _step_key):
        order.append("step")

    @asynccontextmanager
    async def _scope(_session, *, user_id, scope_key, **_kwargs):
        order.append("scope")
        yield

    async def _effect(_session, _effect_id):
        order.append("effect")

    monkeypatch.setattr(fx, "lock_task_row", _task)
    monkeypatch.setattr(fx, "lock_step_row", _step)
    monkeypatch.setattr(fx, "lock_effect_scope", _scope)
    monkeypatch.setattr(fx, "lock_effect_row", _effect)
    await fx.prepare_effect(
        session, **_prepared_kwargs(task, step, definition, scope_key="s-5"),
    )
    assert order == ["task", "step", "scope", "effect"]


# ---------------------------------------------------------------------------
# ⑥ 混合态只处理未消费 ordinal
# ---------------------------------------------------------------------------


async def test_approve_only_creates_record_for_unconsumed_ordinals(session):
    user, task, step = await _seed(session, tool="test.two")
    definition = _tool("test.two", ordinals=(0, 1))
    registry = _registry(definition)
    user_id = user.id
    task_id, step_key = task.id, step.step_key

    await approve_step(
        session, task_id=task_id, step_key=step_key, user_id=user_id,
        digest=step_digest(task, step), registry=registry,
    )
    effect0 = await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=0, generation=0, scope_key="s-6",
    )
    token0 = await fx.dispatch_effect(
        session, effect_id=effect0.id, owner_token=effect0.dispatch_owner_token,
    )
    assert token0 is not None
    await fx.prepare_effect(
        session, task=task, step=step, definition=definition,
        effect_ordinal=1, generation=0, scope_key="s-6",
    )
    await session.commit()

    await session.refresh(task)
    await session.refresh(step)
    await approve_step(
        session, task_id=task_id, step_key=step_key, user_id=user_id,
        digest=step_digest(task, step), registry=registry,
    )
    records = await _records(session, task_id)
    assert [record.effect_ordinal for record in records] == [0, 1, 1], (
        "ordinal0 已 dispatched 是已消费；只允许为 ordinal1 再写一条"
    )


# ---------------------------------------------------------------------------
# 复核缺口 2：失败重试后的再次 approve 必须产生新 record
# ---------------------------------------------------------------------------


async def test_reapprove_after_failed_platform_step_creates_new_record(session):
    async def _boom(_payload):
        raise WorkflowError("boom")

    definition = _tool(
        "test.platform", effect_class="platform_db_write", executor=_boom,
    )
    registry = _registry(definition)
    user, task, step = await _seed(session, tool="test.platform")
    user_id = user.id

    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user_id,
        digest=step_digest(task, step), registry=registry,
    )
    await execute_next_step(
        session, task_id=task.id, user_id=user_id, worker_id="b501-w",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    await session.refresh(task)
    await session.refresh(step)
    assert step.status == "failed"

    await retry_failed_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user_id,
    )
    await session.refresh(task)
    await session.refresh(step)
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user_id,
        digest=step_digest(task, step), registry=registry,
    )
    assert len(await _records(session, task.id)) == 2, (
        "attempts>0 不能再当已消费代理：失败后的再次 approve 必须新 record"
    )


# ---------------------------------------------------------------------------
# 复核缺口 4：confirm_retry 七步 + reason 枚举 + UNIQUE
# ---------------------------------------------------------------------------


async def test_confirm_retry_allocates_generation_and_returns_to_approval(session):
    user, task, step = await _seed(session)
    definition = _tool("test.ext")
    effect = await fx.prepare_effect(
        session, **_prepared_kwargs(task, step, definition, scope_key="s-7"),
    )
    await session.execute(
        update(AIWorkflowEffect).where(AIWorkflowEffect.id == effect.id)
        .values(state="reconciled_not_executed")
    )
    task.status = "awaiting_reconciliation"
    step.status = "awaiting_reconciliation"
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await confirm_retry(
            session, task_id=task.id, step_key=step.step_key,
            effect_ordinal=0, effect_id=effect.id,
            confirmation_token="tok-1", reason="not-a-reason", user_id=user.id,
        )
    assert exc.value.code == "confirm_retry_reason_invalid"

    row = await confirm_retry(
        session, task_id=task.id, step_key=step.step_key,
        effect_ordinal=0, effect_id=effect.id,
        confirmation_token="tok-1", reason="reconcile_not_executed",
        user_id=user.id,
    )
    assert row.from_generation == 0 and row.token == "tok-1"
    assert row.reason == "reconcile_not_executed"
    await session.refresh(task)
    await session.refresh(step)
    assert step.status == "awaiting_approval"
    assert step.approval_digest is None and step.approved_at is None
    assert task.status == "awaiting_approval"

    # token 一次性：把状态放回待对账后，同一 token 必须被拒绝。
    task.status = "awaiting_reconciliation"
    step.status = "awaiting_reconciliation"
    await session.commit()
    with pytest.raises(WorkflowError) as exc:
        await confirm_retry(
            session, task_id=task.id, step_key=step.step_key,
            effect_ordinal=0, effect_id=effect.id,
            confirmation_token="tok-1", reason="reconcile_not_executed",
            user_id=user.id,
        )
    assert exc.value.code == "confirmation_token_consumed"


# ---------------------------------------------------------------------------
# 复核缺口 1：recover_startup 的 dispatched 超时 → ambiguous（绝不重发）
# ---------------------------------------------------------------------------


def _effect_row(*, user_id, task_id, step_key, identity, state, deadline):
    return AIWorkflowEffect(
        effect_identity=identity, task_id=task_id, step_key=step_key,
        effect_ordinal=0, generation=0, input_digest="a" * 64,
        state=state, attempt_no=1, scope_epoch=1,
        dispatch_owner_token="owner", external_deadline_at=deadline,
        effect_scope_key="s-8", user_id=user_id,
    )


async def test_recover_startup_marks_timed_out_dispatched_ambiguous(session):
    user = await _user(session)
    now = datetime.now(timezone.utc)
    past = _effect_row(
        user_id=user.id, task_id=None, step_key="s1",
        identity="a" * 64, state="dispatched", deadline=now - timedelta(minutes=5),
    )
    future = _effect_row(
        user_id=user.id, task_id=None, step_key="s1",
        identity="b" * 64, state="dispatched", deadline=now + timedelta(minutes=5),
    )
    session.add_all([past, future])
    await session.commit()
    past_id, future_id = past.id, future.id

    stats = await recover_startup(session)
    assert stats["effects_ambiguous"] == 1
    past = await session.get(AIWorkflowEffect, past_id)
    future = await session.get(AIWorkflowEffect, future_id)
    await session.refresh(past)
    await session.refresh(future)
    assert past.state == "ambiguous"
    assert past.reconcile_kind == "unknown_result"
    assert future.state == "dispatched", "未到期的 dispatched 不处理"
    token_before = future.dispatch_owner_token

    stats = await recover_startup(session)
    assert stats["effects_ambiguous"] == 0, "二次扫描幂等"
    future = await session.get(AIWorkflowEffect, future_id)
    assert future.state == "dispatched"
    assert future.dispatch_owner_token == token_before, "恢复扫描绝不重发"


# ---------------------------------------------------------------------------
# 并发：approve/dispatch 共用 scope 锁（GET_LOCK）
# ---------------------------------------------------------------------------


async def test_prepare_blocks_on_scope_advisory_lock(session):
    user, task, _step = await _seed(session)
    definition = _tool("test.ext")
    _u2, task2, step2 = await _seed(session, user=user)
    lock_name = fx.scope_lock_name(user.id, "s-9")

    acquired = (await session.execute(
        text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name},
    )).scalar()
    assert int(acquired or 0) == 1

    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    runner = None
    try:
        async with maker() as other:
            runner = asyncio.create_task(fx.prepare_effect(
                other, **_prepared_kwargs(
                    task2, step2, definition, scope_key="s-9",
                ),
            ))
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(runner), 0.3)
            await session.execute(
                text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name},
            )
            await asyncio.wait_for(runner, 5)
            await other.commit()
    finally:
        if runner is not None and not runner.done():
            runner.cancel()
        await session.execute(
            text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name},
        )
        await engine.dispose()


async def test_approve_blocks_on_scope_advisory_lock(session):
    user, task, step = await _seed(session)
    definition = _tool("test.ext")
    registry = _registry(definition)
    user_id = user.id
    digest = step_digest(task, step)
    scope_key = fx.derive_effect_scope_key(
        user_id=user_id, effect_class=definition.effect_class,
        resolved_input=step.input_json,
    )
    lock_name = fx.scope_lock_name(user_id, scope_key)
    acquired = (await session.execute(
        text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name},
    )).scalar()
    assert int(acquired or 0) == 1

    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    runner = None
    try:
        async with maker() as other:
            runner = asyncio.create_task(approve_step(
                other, task_id=task.id, step_key=step.step_key,
                user_id=user_id, digest=digest, registry=registry,
            ))
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(runner), 0.3)
            await session.execute(
                text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name},
            )
            await asyncio.wait_for(runner, 5)
    finally:
        if runner is not None and not runner.done():
            runner.cancel()
        await session.execute(
            text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name},
        )
        await engine.dispose()


async def test_generation_slot_unique_constraint(session):
    user, task, step = await _seed(session)
    first = AIWorkflowEffectGeneration(
        task_id=task.id, step_key=step.step_key, effect_ordinal=0,
        from_generation=0, token="gen-token-1",
        confirmation_digest="a" * 64, reason="abandoned_retry",
    )
    session.add(first)
    await session.flush()
    session.add(AIWorkflowEffectGeneration(
        task_id=task.id, step_key=step.step_key, effect_ordinal=0,
        from_generation=0, token="gen-token-2",
        confirmation_digest="b" * 64, reason="scope_changed",
    ))
    with pytest.raises(IntegrityError):
        await session.flush()
    await session.rollback()


# ---------------------------------------------------------------------------
# workflow 接线：外呼一次、成功/未知两条分支
# ---------------------------------------------------------------------------


async def test_execute_external_tool_dispatches_once(session):
    calls: list[str] = []

    async def _counted(payload):
        calls.append(payload.code)
        return {"ok": True, "code": payload.code}

    definition = _tool("test.ext", executor=_counted)
    registry = _registry(definition)
    user, task, step = await _seed(session)
    user_id = user.id
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user_id,
        digest=step_digest(task, step), registry=registry,
    )
    await execute_next_step(
        session, task_id=task.id, user_id=user_id, worker_id="b501-w",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    await session.refresh(step)
    assert step.status == "completed"
    assert calls == ["c1"]
    effects = await _effects(session, task.id)
    assert [effect.state for effect in effects] == ["succeeded"]

    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task.id, user_id=user_id, worker_id="b501-w",
            registry=registry, authorize=_allow, permissions=_perms(),
        )
    assert exc.value.code == "action_not_allowed"
    assert calls == ["c1"], "已成功步骤绝不重发"


async def test_execute_external_unknown_marks_ambiguous(session):
    calls: list[str] = []

    async def _timeout(payload):
        calls.append(payload.code)
        raise asyncio.TimeoutError()

    definition = _tool("test.ext", executor=_timeout)
    registry = _registry(definition)
    user, task, step = await _seed(session)
    user_id = user.id
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user_id,
        digest=step_digest(task, step), registry=registry,
    )
    await execute_next_step(
        session, task_id=task.id, user_id=user_id, worker_id="b501-w",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    await session.refresh(task)
    await session.refresh(step)
    assert step.status == "awaiting_reconciliation"
    assert task.status == "awaiting_reconciliation"
    effects = await _effects(session, task.id)
    assert [effect.state for effect in effects] == ["ambiguous"]
    assert calls == ["c1"]

    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task.id, user_id=user_id, worker_id="b501-w",
            registry=registry, authorize=_allow, permissions=_perms(),
        )
    assert exc.value.code == "action_not_allowed"
    assert calls == ["c1"], "结果未知绝不重发"
