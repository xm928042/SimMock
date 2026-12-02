"""B3-02：执行器分档与审计归因（验收 68）。

口径来源：spec §5.5 / §6.4 / §6.5。

钉住的四件事：

1. ``auto`` + ``platform_db_write``：不要求 ``approved_at`` 仍可执行，
   approval record 恒为 0；审计行由工具在同一事务内写入并带 ``ai_step_id``；
2. 同一步 retry 不得在执行路径补写 record（record 的唯一创建点是 approve）；
3. ``per_action`` 仍以 approve 为前置，approve 后恰 1 条 ``effect_ordinal=0``
   的 record，执行本身不再新增；
4. 绕过 approve（step 处于 pending 却没有任何审批证据）直接执行
   ``per_action`` → ``approval_required``；且执行路径全表计数不变。

写工具在 ``ToolDefinition.__post_init__`` 里被限制为 ``approval="per_step"``，
``auto`` 只能像 B3-01 一样用 ``object.__setattr__`` 注入；生产档位由 catalog
决定，本任务不碰 catalog。
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.models.ai_workflow import (
    AIWorkflowApprovalRecord,
    AIWorkflowStep,
    AIWorkflowTask,
)
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services.ai_assistant.permissions import (
    PERMISSION_DENIED_ERROR_CODE,
    UserAIPermissions,
)
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.execution_context import (
    bind_step_context,
    current_step_context,
)
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    execute_next_step,
    retry_failed_step,
    step_digest,
)
from app.services.audit_writer import write_audit


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


def _auditing_executor(session, user_id: int, calls: list[str]):
    """平台写执行器：写业务审计（不传 ai_step_id，靠 contextvar 归因）。

    executor 内部自己取 user：``retry_failed_step`` 等 commit 会过期 ORM 对象，
    在 async 代码里越过 await 读 ``user.id`` 会触发 MissingGreenlet。
    """

    async def _executor(payload: _Input) -> dict[str, Any]:
        calls.append(payload.code)
        user = await session.get(User, user_id)
        await write_audit(
            session, project_id=None, user=user, action="create",
            resource_type="project", resource_id=None,
            resource_name="b302-audit", snapshot_before=None,
            snapshot_after={"code": payload.code},
        )
        return {"ok": True, "code": payload.code}

    return _executor


def _tool(
    name: str, *, approval_mode: str = "per_action",
    effect_class: str = "platform_db_write", executor,
) -> ToolDefinition:
    definition = ToolDefinition(
        name=name,
        description="审计归因测试工具",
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
    if approval_mode == "auto":
        # 与 B3-01 同法：写工具的 approval="per_step" 是硬校验，测试里绕过它
        # 只钉「auto 不写 record」这一条分支（生产档位由 catalog 决定）。
        object.__setattr__(definition, "approval_mode", "auto")
    return definition


def _registry(*definitions: ToolDefinition) -> ToolRegistry:
    registry = ToolRegistry()
    for definition in definitions:
        registry.register(definition)
    return registry


def _plan(tool: str, code: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "测试审计归因",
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
    user = User(username=f"b302_{tag}", password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _seed(session, user_id: int, tool: str) -> tuple[AIWorkflowTask, AIWorkflowStep]:
    task = await create_task(
        session, user_id=user_id, conversation_id=None, project_id=None,
        plan=_plan(tool, f"c-{uuid.uuid4().hex[:6]}"), request_text="跑一步",
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().one()
    return task, step


async def _allow(*_args) -> None:
    return None


async def _run(
    session, user_id: int, task: AIWorkflowTask, registry: ToolRegistry,
    *, permissions: UserAIPermissions | None = None, authorize=_allow,
) -> AIWorkflowTask:
    return await execute_next_step(
        session, task_id=task.id, user_id=user_id, worker_id="b302-worker",
        registry=registry, authorize=authorize,
        permissions=permissions or UserAIPermissions(True, True, True, True),
    )


async def _records(session, task_id: int) -> list[AIWorkflowApprovalRecord]:
    return list((await session.execute(
        select(AIWorkflowApprovalRecord)
        .where(AIWorkflowApprovalRecord.task_id == task_id)
        .order_by(AIWorkflowApprovalRecord.id)
    )).scalars().all())


async def _record_count(session) -> int:
    return (await session.execute(
        select(func.count()).select_from(AIWorkflowApprovalRecord)
    )).scalar_one()


async def _audits_for_step(session, step_id: int) -> list[AuditLog]:
    return list((await session.execute(
        select(AuditLog)
        .where(AuditLog.ai_step_id == step_id)
        .order_by(AuditLog.id)
    )).scalars().all())


async def _reload(session, task: AIWorkflowTask, step: AIWorkflowStep):
    # 只刷新这两行：expire_all 会把 user 等对象也一起过期，之后在 sync 生成器
    # 里读 user.id 会触发 MissingGreenlet（B2-02 踩过）。
    await session.refresh(task)
    await session.refresh(step)
    return task, step


# ---------------------------------------------------------------------------
# execution_context / write_audit 归因原语
# ---------------------------------------------------------------------------


async def test_write_audit_falls_back_to_bound_step_and_resets(session):
    user = await _user(session)
    step = SimpleNamespace(task_id=1, id=4242, step_key="s1")
    kwargs = dict(
        project_id=None, user=user, action="create",
        resource_type="project", resource_id=None,
        resource_name="b302-ctx", snapshot_before=None, snapshot_after=None,
    )

    assert current_step_context() is None
    with bind_step_context(step, user_id=user.id):
        ctx = current_step_context()
        assert (ctx.task_id, ctx.step_id, ctx.step_key, ctx.user_id) == (
            1, 4242, "s1", user.id,
        )
        bound = await write_audit(session, **kwargs)
        assert bound.ai_step_id == 4242
        explicit = await write_audit(session, ai_step_id=777, **kwargs)
        assert explicit.ai_step_id == 777, "显式参数优先于 contextvar"
    assert current_step_context() is None, "离开 with 后必须复位"

    unbound = await write_audit(session, **kwargs)
    assert unbound.ai_step_id is None


# ---------------------------------------------------------------------------
# ① auto + platform_db_write：执行、审计归因、0 条 record
# ---------------------------------------------------------------------------


async def test_auto_platform_write_runs_without_approval_and_audits_step(session):
    user = await _user(session)
    user_id = user.id
    calls: list[str] = []
    definition = _tool(
        "test.auto_write", approval_mode="auto",
        executor=_auditing_executor(session, user_id, calls),
    )
    registry = _registry(definition)
    task, step = await _seed(session, user_id, "test.auto_write")
    step_id, user_id = step.id, user.id
    before = await _record_count(session)

    await _run(session, user_id, task, registry)

    task, step = await _reload(session, task, step)
    assert step.status == "completed", step.error_code
    assert step.approved_at is None, "auto 不伪造用户批准事件"
    assert calls, "auto 档必须直接执行 executor"
    assert await _record_count(session) == before, "auto 执行不得创建 record"
    audits = await _audits_for_step(session, step_id)
    assert len(audits) >= 1, "平台写必须在同一事务内写审计"
    assert all(row.user_id == user_id and row.ai_step_id == step_id for row in audits)


async def test_auto_still_requires_action_permission(session):
    """auto 只跳过审批，不跳过全局动作权限（spec §6.5）。"""
    user = await _user(session)
    user_id = user.id
    calls: list[str] = []
    definition = _tool(
        "test.auto_write", approval_mode="auto",
        executor=_auditing_executor(session, user_id, calls),
    )
    registry = _registry(definition)
    task, step = await _seed(session, user_id, "test.auto_write")

    await _run(
        session, user_id, task, registry,
        permissions=UserAIPermissions(False, False, False, False),
    )

    task, step = await _reload(session, task, step)
    assert step.status == "blocked"
    assert step.error_code == PERMISSION_DENIED_ERROR_CODE
    assert calls == [] and step.attempts == 0


# ---------------------------------------------------------------------------
# ② 同一步 retry：record 仍为 0
# ---------------------------------------------------------------------------


async def test_auto_retry_never_creates_approval_record(session):
    user = await _user(session)
    user_id = user.id
    calls: list[str] = []
    auditing = _auditing_executor(session, user_id, calls)

    async def _flaky(payload: _Input):
        if not calls:
            calls.append(payload.code)
            raise RuntimeError("first attempt fails")
        return await auditing(payload)

    definition = _tool("test.auto_write", approval_mode="auto", executor=_flaky)
    registry = _registry(definition)
    task, step = await _seed(session, user_id, "test.auto_write")
    before = await _record_count(session)

    await _run(session, user_id, task, registry)
    task, step = await _reload(session, task, step)
    assert step.status == "failed", step.status
    assert await _record_count(session) == before

    step_key = step.step_key
    await retry_failed_step(
        session, task_id=task.id, step_key=step_key, user_id=user_id,
    )
    await _run(session, user_id, task, registry)

    task, step = await _reload(session, task, step)
    assert step.status == "completed", step.error_code
    assert len(calls) == 2
    assert await _records(session, task.id) == [], "retry 不得补写 record"
    assert await _record_count(session) == before


# ---------------------------------------------------------------------------
# ③ per_action：approve 后恰 1 条 ordinal=0；执行不再新增
# ---------------------------------------------------------------------------


async def test_per_action_approve_creates_one_record_then_execution_audits(session):
    user = await _user(session)
    user_id = user.id
    calls: list[str] = []
    definition = _tool(
        "test.per_action_write",
        executor=_auditing_executor(session, user_id, calls),
    )
    registry = _registry(definition)
    task, step = await _seed(session, user_id, "test.per_action_write")
    step_id = step.id

    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )
    records = await _records(session, task.id)
    assert [(row.effect_ordinal, row.approved_by) for row in records] == [
        (0, user.id),
    ]
    after_approve = await _record_count(session)

    await _run(session, user_id, task, registry)

    task, step = await _reload(session, task, step)
    assert step.status == "completed", step.error_code
    assert len(calls) == 1
    assert await _record_count(session) == after_approve, (
        "record 的唯一创建点是 approve 事务"
    )
    audits = await _audits_for_step(session, step_id)
    assert len(audits) >= 1
    assert all(row.ai_step_id == step_id for row in audits)


# ---------------------------------------------------------------------------
# ④ 绕过 approve 直接执行 per_action → approval_required
# ---------------------------------------------------------------------------


async def test_bypassing_approve_for_per_action_is_rejected(session):
    user = await _user(session)
    user_id = user.id
    calls: list[str] = []
    definition = _tool(
        "test.per_action_write",
        executor=_auditing_executor(session, user_id, calls),
    )
    registry = _registry(definition)
    task, step = await _seed(session, user_id, "test.per_action_write")
    task_id = task.id
    # 模拟「绕过 approve」：pending 但没有任何审批证据（正常路径不会出现，
    # 这里直接构造脏状态）。
    step.status = "pending"
    await session.commit()
    before = await _record_count(session)

    with pytest.raises(WorkflowError) as exc:
        await _run(session, user_id, task, registry)

    assert exc.value.code == "approval_required"
    assert calls == [], "没有审批证据时 executor 不得被调用"
    assert await _record_count(session) == before
    assert await _records(session, task_id) == []
    step = await session.get(AIWorkflowStep, step.id)
    assert step.status == "pending"
    assert step.attempts == 0, "拒绝必须早于 lease/attempts 递增"


# ---------------------------------------------------------------------------
# ⑤ 执行路径全表计数：record 只在 approve 时增加
# ---------------------------------------------------------------------------


async def test_execution_path_never_inserts_approval_records(session):
    user = await _user(session)
    user_id = user.id
    calls: list[str] = []

    auto_registry = _registry(_tool(
        "test.auto_write", approval_mode="auto",
        executor=_auditing_executor(session, user_id, calls),
    ))
    auto_task, auto_step = await _seed(session, user_id, "test.auto_write")
    baseline = await _record_count(session)

    await _run(session, user_id, auto_task, auto_registry)
    assert await _record_count(session) == baseline

    per_registry = _registry(_tool(
        "test.per_action_write",
        executor=_auditing_executor(session, user_id, calls),
    ))
    per_task, per_step = await _seed(session, user_id, "test.per_action_write")
    await approve_step(
        session, task_id=per_task.id, step_key=per_step.step_key,
        user_id=user.id, digest=step_digest(per_task, per_step),
        registry=per_registry,
    )
    after_approve = await _record_count(session)
    assert after_approve == baseline + 1

    await _run(session, user_id, per_task, per_registry)
    assert await _record_count(session) == after_approve
