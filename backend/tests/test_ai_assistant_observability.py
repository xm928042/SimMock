"""B7-01 / 验收 65：可观测性最小集。

Step 1 先钉住 ``observability`` 的契约（模块尚未实现时本文件必须红）：

1. 结构化日志一行 JSON，**五个关联键固定存在**（缺失为 ``null``，不得省略键）；
2. 进程内计数：``incr`` 支持标签、标签顺序无关，``snapshot`` 可整体读取；
3. ``new_trace_id`` 形状稳定（32 位小写十六进制）。

与 workflow/effect 的场景级断言（失败步骤 + ambiguous → 计数 +1）在接线
B7-01 打点后补入本文件。
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.ai_effect import AIWorkflowEffect
from app.models.ai_workflow import AIWorkflowStep
from app.models.user import User
from app.services.ai_assistant import observability as obs
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import effects as fx
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    execute_next_step,
    request_cancel,
    step_digest,
)

CORRELATION_KEYS = (
    "conversation_id", "task_id", "step_key", "effect_id", "trace_id",
)


@pytest.fixture(autouse=True)
def _clean_counters():
    """计数器是进程内全局量：每个用例前后都清空，避免顺序耦合。"""
    obs.reset_counters()
    yield
    obs.reset_counters()


def _json_lines(caplog) -> list[dict]:
    return [json.loads(record.getMessage()) for record in caplog.records]


def test_log_event_contains_all_correlation_keys(caplog):
    caplog.set_level(logging.INFO, logger=obs.logger.name)
    payload = obs.log_event(
        "step_failure",
        task_id=7, step_key="s1", error_code="external_call_failed",
    )
    lines = _json_lines(caplog)
    assert len(lines) == 1
    line = lines[0]
    assert line["event"] == "step_failure"
    # 五个键必须固定存在：缺失与「没打」不能混为一谈。
    for key in CORRELATION_KEYS:
        assert key in line, f"关联键 {key} 缺失"
    assert line["task_id"] == 7
    assert line["step_key"] == "s1"
    assert line["conversation_id"] is None
    assert line["effect_id"] is None
    assert line["trace_id"] is None
    assert line["error_code"] == "external_call_failed"
    assert payload == line


def test_log_event_serializes_non_json_values(caplog):
    from datetime import datetime, timezone

    caplog.set_level(logging.WARNING, logger=obs.logger.name)
    obs.log_event(
        "effect_ambiguous",
        level=logging.WARNING,
        effect_id=3,
        at=datetime(2026, 11, 19, tzinfo=timezone.utc),
    )
    line = _json_lines(caplog)[0]
    assert line["effect_id"] == 3
    assert isinstance(line["at"], str)


def test_incr_labels_are_order_insensitive_and_snapshot_reads_all():
    obs.reset_counters()
    obs.incr("step_failure", labels={"tool": "bank.operation", "error_code": "x"})
    obs.incr("step_failure", labels={"error_code": "x", "tool": "bank.operation"})
    obs.incr("ambiguous_count")
    assert obs.get_counter(
        "step_failure", labels={"error_code": "x", "tool": "bank.operation"},
    ) == 2
    assert obs.get_counter("ambiguous_count") == 1
    snap = obs.snapshot()
    assert snap["step_failure{error_code=x,tool=bank.operation}"] == 2
    assert snap["ambiguous_count"] == 1
    obs.reset_counters()
    assert obs.snapshot() == {}


def test_counter_key_validates_but_incr_never_raises():
    """B7-01 决策：观测失败绝不阻断业务。校验由纯函数承担，incr 自身吞掉。"""
    obs.reset_counters()
    try:
        obs.counter_key("")
    except ValueError:
        pass
    else:  # pragma: no cover - 明确失败信息
        raise AssertionError("空指标名必须由 counter_key 报错")

    assert obs.incr("") == 0
    assert obs.get_counter("") == 0
    assert obs.snapshot()[obs.OBSERVABILITY_ERRORS] == 2


def test_log_event_never_raises_on_broken_payload(caplog):
    class _Boom:
        def __str__(self) -> str:  # json default=str 也会炸
            raise RuntimeError("boom")

    caplog.set_level(logging.INFO, logger=obs.logger.name)
    obs.reset_counters()
    payload = obs.log_event("broken", task_id=1, bad=_Boom())
    assert payload["event"] == "broken"
    assert obs.snapshot()[obs.OBSERVABILITY_ERRORS] == 1


def test_new_trace_id_shape():
    trace_id = obs.new_trace_id()
    assert len(trace_id) == 32
    assert all(ch in "0123456789abcdef" for ch in trace_id)
    assert trace_id != obs.new_trace_id()


# ---------------------------------------------------------------------------
# 场景级（B7-01 接线）：走真实执行路径，不 mock 观测层
# ---------------------------------------------------------------------------


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


async def _ok(payload):
    return {"ok": True, "code": payload.code}


def _tool(name: str, *, executor=_ok) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description="可观测性场景测试工具",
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
        "goal": "可观测性场景",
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
    user = User(username=f"obs_{tag}", password_hash="x", is_admin=False)
    session.add(user)
    await session.flush()
    definition = _tool("test.obs_ext", executor=executor)
    registry = ToolRegistry()
    registry.register(definition)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan("test.obs_ext"), request_text="跑一步",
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
    engine = create_async_engine(
        get_settings().db_url, isolation_level="AUTOCOMMIT",
    )
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as other:
            yield other
    finally:
        await engine.dispose()


def _events(caplog, name: str) -> list[dict]:
    rows: list[dict] = []
    for record in caplog.records:
        try:
            payload = json.loads(record.getMessage())
        except (TypeError, ValueError):
            continue
        if payload.get("event") == name:
            rows.append(payload)
    return rows


async def test_failed_step_emits_step_failure(session, caplog):
    caplog.set_level(logging.INFO, logger=obs.logger.name)

    async def _boom(payload):
        raise WorkflowError("external_call_failed", "外部系统拒绝")

    user, task, step, registry = await _seed(session, executor=_boom)
    task_id, step_id, user_id = task.id, step.id, user.id
    task = await execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="obs-a",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    await session.refresh(task)
    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    assert step.status == "failed"
    assert obs.get_counter(
        obs.STEP_FAILURE,
        labels={"error_code": "external_call_failed", "tool": "test.obs_ext"},
    ) == 1

    events = _events(caplog, "step_failure")
    assert len(events) == 1
    event = events[0]
    for key in CORRELATION_KEYS:
        assert key in event, f"关联键 {key} 缺失"
    assert event["task_id"] == task_id
    assert event["step_key"] == "s1"
    assert event["conversation_id"] is None
    assert event["effect_id"] is None
    assert isinstance(event["trace_id"], str) and event["trace_id"]
    # 整步级事件用 effect_ids 列表，不拿第一个 id 冒充 effect_id。
    effects = await _effects(session, task_id)
    assert event["effect_ids"] == [effects[0].id]


async def test_conflict_step_emits_step_failure_awaiting(session):
    started = asyncio.Event()
    release = asyncio.Event()

    async def _late(payload):
        started.set()
        await release.wait()
        return {"ok": True, "code": payload.code}

    user, task, step, registry = await _seed(session, executor=_late)
    task_id, step_id, user_id = task.id, step.id, user.id
    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="obs-b",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with _separate_session() as other:
            moved = await fx.mark_timed_out_dispatched_as_ambiguous(
                other, now=datetime.now(timezone.utc) + timedelta(minutes=5),
            )
        assert moved == 1
        release.set()
        task = await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    step = await session.get(AIWorkflowStep, step_id)
    await session.refresh(step)
    assert step.status == "awaiting_reconciliation"
    assert obs.get_counter(
        obs.STEP_FAILURE,
        labels={"error_code": "effect_outcome_unknown", "tool": "test.obs_ext"},
    ) == 1


async def test_success_path_counts_task_success_once(session):
    user, task, step, registry = await _seed(session)
    task_id, user_id = task.id, user.id
    task = await execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="obs-c",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    assert task.status == "completed"
    assert obs.get_counter(obs.TASK_SUCCESS) == 1
    assert all(
        not key.startswith(obs.STEP_FAILURE) for key in obs.snapshot()
    ), "成功路径不得计 step_failure"

    # 已 completed 的任务不能再执行：对账入口之外的动作矩阵是空集。
    with pytest.raises(WorkflowError) as info:
        await execute_next_step(
            session, task_id=task_id, user_id=user_id, worker_id="obs-c2",
            registry=registry, authorize=_allow, permissions=_perms(),
        )
    assert info.value.code == "action_not_allowed"
    assert obs.get_counter(obs.TASK_SUCCESS) == 1


async def test_timeout_scan_counts_ambiguous_with_reason(session):
    started = asyncio.Event()
    release = asyncio.Event()

    async def _late(payload):
        started.set()
        await release.wait()
        return {"ok": True, "code": payload.code}

    user, task, step, registry = await _seed(session, executor=_late)
    task_id, user_id = task.id, user.id
    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="obs-d",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with _separate_session() as other:
            moved = await fx.mark_timed_out_dispatched_as_ambiguous(
                other, now=datetime.now(timezone.utc) + timedelta(minutes=5),
            )
        assert moved == 1
        release.set()
        await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    assert obs.get_counter(
        obs.AMBIGUOUS_COUNT, labels={"reason": "timeout"},
    ) == 1
    assert obs.get_counter(
        obs.AMBIGUOUS_COUNT, labels={"reason": "cancel_debt"},
    ) == 0


async def test_cancel_debt_counts_ambiguous_with_reason(session):
    started = asyncio.Event()
    release = asyncio.Event()

    async def _late(payload):
        started.set()
        await release.wait()
        return {"ok": True, "code": payload.code}

    user, task, step, registry = await _seed(session, executor=_late)
    task_id, user_id = task.id, user.id
    runner = asyncio.create_task(execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="obs-e",
        registry=registry, authorize=_allow, permissions=_perms(),
    ))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with _separate_session() as other:
            await request_cancel(other, task_id=task_id, user_id=user_id)
            await other.commit()
        release.set()
        task = await asyncio.wait_for(runner, 10)
    finally:
        release.set()
        if not runner.done():
            runner.cancel()

    await session.refresh(task)
    assert task.status == "cancelled_with_effect"
    assert obs.get_counter(
        obs.AMBIGUOUS_COUNT, labels={"reason": "cancel_debt"},
    ) == 1
    assert obs.get_counter(
        obs.AMBIGUOUS_COUNT, labels={"reason": "timeout"},
    ) == 0


async def test_trace_id_threaded_through_effect_events(session, caplog):
    caplog.set_level(logging.INFO, logger=obs.logger.name)
    user, task, step, registry = await _seed(session)
    task_id, user_id = task.id, user.id
    task = await execute_next_step(
        session, task_id=task_id, user_id=user_id, worker_id="obs-f",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    await session.refresh(task)

    events = []
    for record in caplog.records:
        try:
            payload = json.loads(record.getMessage())
        except (TypeError, ValueError):
            continue
        if payload.get("task_id") == task_id:
            events.append(payload)
    prepared = [e for e in events if e["event"] == "effect_prepared"]
    dispatched = [e for e in events if e["event"] == "effect_dispatched"]
    success = [e for e in events if e["event"] == "task_success"]
    assert prepared and dispatched and success
    # trace_id 入口生成一次，effects 层与收尾日志必须同一个值。
    trace_ids = {e["trace_id"] for e in events}
    assert len(trace_ids) == 1
    assert None not in trace_ids
    assert prepared[0]["effect_id"] == dispatched[0]["effect_id"]
