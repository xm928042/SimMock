"""B3-01：ApprovalRecord 与 grant scope_key（迁移 0092）。

口径来源：spec §5.5 / §6.4 / §7.5。

测试库是 MySQL 8（``tests/conftest.py``）。注意 ``session`` 夹具跑在
AUTOCOMMIT 引擎上：每条语句立即可见，这样才能读到 app 请求提交的数据。
代价是**无法观测 flush 之后的 rollback**，因此「approve 与 grant 同事务」
在这里钉的是执行顺序——grant 先于 record；grant 失败时库里不得出现
record。生产引擎仍是默认事务隔离，approve_step 只有末尾一次 commit。

本任务明确不做（计划缺陷，需要 B5-01 的 effect/scope/generation 表）：
- ``confirm_retry`` 七步（spec §7.5）与 ``approval_stale`` 五快照比较；
- ``ToolDefinition.effect_ordinals`` 字段与 catalog 启动校验
  （registry.py / catalog.py 不在 B3-01 白名单）。本文件用
  ``object.__setattr__`` 注入该属性，只钉 approve 的 per-ordinal 行为。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.ai_capability_grant import AICapabilityGrant, grant_scope_key
from app.models.ai_conversation import AIConversation
from app.models.ai_workflow import (
    AIWorkflowApprovalRecord,
    AIWorkflowStep,
    AIWorkflowTask,
)
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services.ai_assistant.authorize import authorize_grant
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    execute_next_step,
    step_digest,
)


class _NoopInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


async def _noop_executor(payload):
    return {"ok": True, "code": payload.code}


def _tool(
    name: str, *,
    effect_class: str = "platform_db_write",
    ordinals: tuple[int, ...] | None = None,
    approval_mode: str = "per_action",
) -> ToolDefinition:
    definition = ToolDefinition(
        name=name,
        description="测试工具",
        input_model=_NoopInput,
        action="create",
        required_rbac="project.write",
        capability="variables",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        effect_class=effect_class,
        executor=_noop_executor,
    )
    # approval_mode=auto 的写工具在 B3-02 才出现；这里绕过启动校验只为钉
    # 「auto 不写 approval record」这一条分支。
    object.__setattr__(definition, "approval_mode", approval_mode)
    if ordinals is not None:
        object.__setattr__(definition, "effect_ordinals", ordinals)
    return definition


def _registry(*definitions: ToolDefinition) -> ToolRegistry:
    registry = ToolRegistry()
    for definition in definitions:
        registry.register(definition)
    return registry


def _plan(tool: str, code: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "测试审批记录",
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
    user = User(username=f"b301_{tag}", password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _conversation(session, user: User) -> AIConversation:
    conv = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return conv


async def _seed(
    session, *, tool: str = "test.noop", conversation: AIConversation | None = None,
    user: User | None = None,
):
    tag = uuid.uuid4().hex[:8]
    if user is None:
        user = await _user(session)
    task = await create_task(
        session, user_id=user.id,
        conversation_id=conversation.id if conversation is not None else None,
        project_id=None, plan=_plan(tool, f"c-{tag}"), request_text="跑一步",
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().one()
    return user, task, step


async def _records(session, task_id: int) -> list[AIWorkflowApprovalRecord]:
    return list((await session.execute(
        select(AIWorkflowApprovalRecord)
        .where(AIWorkflowApprovalRecord.task_id == task_id)
        .order_by(AIWorkflowApprovalRecord.id)
    )).scalars().all())


async def _reload(session, task_id: int, step_id: int):
    session.expire_all()
    return (
        await session.get(AIWorkflowTask, task_id),
        await session.get(AIWorkflowStep, step_id),
    )


# ---------------------------------------------------------------------------
# schema 形状（计划 Interfaces）
# ---------------------------------------------------------------------------


def test_approval_record_table_shape():
    table = AIWorkflowApprovalRecord.__table__
    for name in (
        "task_id", "step_key", "effect_ordinal", "approval_digest",
        "input_digest", "preview_digest", "target_snapshot_digest",
        "permission_snapshot_digest", "plan_revision", "approved_by",
        "approved_at",
    ):
        assert name in table.c, name
    assert table.c.task_id.nullable is True
    assert not table.c.task_id.foreign_keys, "task_id 必须无外键（零外键契约）"
    index = next(
        item for item in table.indexes
        if item.name == "ix_ai_approval_record_slot"
    )
    assert index.unique is False, "同 ordinal 多次 approve 各留一条，索引必须非唯一"
    assert [column.name for column in index.columns] == [
        "task_id", "step_key", "effect_ordinal",
    ]


def test_audit_log_ai_step_id_shape():
    column = AuditLog.__table__.c.ai_step_id
    assert column.nullable is True, "迁移期历史行为 NULL"
    assert not column.foreign_keys, "ai_step_id 无外键（零外键契约）"


def test_grant_scope_key_column_is_unique():
    column = AICapabilityGrant.__table__.c.scope_key
    assert column.nullable is False
    indexes = [
        item for item in AICapabilityGrant.__table__.indexes
        if item.name == "uk_ai_capability_grant_scope"
    ]
    assert len(indexes) == 1 and indexes[0].unique is True


# ---------------------------------------------------------------------------
# ① / ② record 创建：per 未消费 ordinal、重复 approve 不去重
# ---------------------------------------------------------------------------


async def test_approve_creates_one_record_per_unconsumed_ordinal(session):
    definition = _tool("test.external", effect_class="external_http",
                       ordinals=(0, 1))
    registry = _registry(definition)
    user, task, step = await _seed(session, tool="test.external")

    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )

    records = await _records(session, task.id)
    user_id = user.id
    # 先把 ORM 实例读成标量：下面的 _reload 会 expire_all，再访问属性会
    # 在 greenlet 之外触发 IO（B2-02 已踩过的 MissingGreenlet）。
    summary = [
        (record.effect_ordinal, record.approved_by, record.approval_digest,
         record.plan_revision, record.approved_at, len(record.input_digest))
        for record in records
    ]
    _task, step = await _reload(session, task.id, step.id)
    assert [item[0] for item in summary] == [0, 1]
    for _ordinal, approved_by, approval_digest, plan_revision, approved_at, digest_len in summary:
        assert approved_by == user_id
        assert approval_digest == step.approval_digest
        assert plan_revision == (_task.revision or 1)
        assert approved_at is not None
        assert digest_len == 64


async def test_repeated_approve_keeps_both_records(session):
    definition = _tool("test.platform")
    registry = _registry(definition)
    user, task, step = await _seed(session, tool="test.platform")
    user_id = user.id

    for _ in range(2):
        _task, step = await _reload(session, task.id, step.id)
        await approve_step(
            session, task_id=task.id, step_key=step.step_key, user_id=user_id,
            digest=step_digest(_task, step), registry=registry,
        )

    records = await _records(session, task.id)
    assert len(records) == 2, "同 ordinal 多次 approve 必须各留一条（索引非唯一）"
    assert [record.effect_ordinal for record in records] == [0, 0]


async def test_auto_tier_approve_creates_no_record(session):
    definition = _tool("test.auto", approval_mode="auto")
    registry = _registry(definition)
    user, task, step = await _seed(session, tool="test.auto")

    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )

    assert await _records(session, task.id) == [], "auto 档不得伪造 approved_by"


# ---------------------------------------------------------------------------
# grant scope_key 与 approve/grant 同事务
# ---------------------------------------------------------------------------


async def test_scope_key_derivation_and_unique_constraint(session):
    user = await _user(session)
    conv = await _conversation(session, user)
    grant = await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="variables", action="create",
    )
    assert grant.scope_key == grant_scope_key(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="variables", action="create",
    )
    assert len(grant.scope_key) == 64

    # 不同五元组、相同 scope_key：模拟并发/脏行占位，数据库必须拒绝。
    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="assets", action="create", scope_key=grant.scope_key,
    ))
    with pytest.raises(IntegrityError):
        await session.flush()
    await session.rollback()


async def test_approve_creates_grant_in_same_call(session):
    definition = _tool("test.platform")
    registry = _registry(definition)
    user = await _user(session)
    conv = await _conversation(session, user)
    _user_row, task, step = await _seed(
        session, tool="test.platform", conversation=conv, user=user,
    )

    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )

    grants = (await session.execute(
        select(AICapabilityGrant).where(
            AICapabilityGrant.conversation_id == conv.id
        )
    )).scalars().all()
    assert len(grants) == 1
    assert (grants[0].capability, grants[0].action) == ("variables", "create")
    assert grants[0].project_id is None
    assert grants[0].scope_key == grant_scope_key(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="variables", action="create",
    )


async def test_scope_key_conflict_in_approve_is_typed(session):
    definition = _tool("test.platform")
    registry = _registry(definition)
    user = await _user(session)
    conv = await _conversation(session, user)
    _user_row, task, step = await _seed(
        session, tool="test.platform", conversation=conv, user=user,
    )
    # 占位行：五元组不同，但 scope_key 已等于目标五元组的哈希。
    # authorize_grant 的 select 看不到它，INSERT 会撞唯一键。
    target_key = grant_scope_key(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="variables", action="create",
    )
    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="assets", action="create", scope_key=target_key,
    ))
    await session.flush()
    task_id, user_id = task.id, user.id
    step_key = step.step_key
    digest = step_digest(task, step)

    with pytest.raises(WorkflowError) as exc:
        await approve_step(
            session, task_id=task_id, step_key=step_key, user_id=user_id,
            digest=digest, registry=registry,
        )
    assert exc.value.code == "grant_conflict"
    assert await _records(session, task_id) == [], (
        "grant 失败时 approval record 不得落库"
    )


async def test_grant_failure_leaves_no_approval_record(session, monkeypatch):
    definition = _tool("test.platform")
    registry = _registry(definition)
    user = await _user(session)
    conv = await _conversation(session, user)
    _user_row, task, step = await _seed(
        session, tool="test.platform", conversation=conv, user=user,
    )

    async def _boom(*_args, **_kwargs):
        raise RuntimeError("grant backend down")

    task_id, step_id, user_id = task.id, step.id, user.id
    step_key = step.step_key
    digest = step_digest(task, step)
    # grant 必须先于 record：AUTOCOMMIT 夹具下，若实现先写 record 再 grant，
    # 这里的断言会看到已落库的 record 而变红。
    monkeypatch.setattr(
        "app.services.ai_assistant.v2.workflow.authorize_grant", _boom,
    )
    with pytest.raises(RuntimeError):
        await approve_step(
            session, task_id=task_id, step_key=step_key, user_id=user_id,
            digest=digest, registry=registry,
        )
    await session.rollback()

    assert await _records(session, task_id) == []
    _task, step = await _reload(session, task_id, step_id)
    assert step.status == "awaiting_approval"
    assert step.approved_at is None
    assert _task.status == "awaiting_approval"


# ---------------------------------------------------------------------------
# ⑤ 绕过 approve 的执行路径不产生 record
# ---------------------------------------------------------------------------


async def test_execute_without_approve_creates_no_record(session):
    definition = _tool("test.platform")
    registry = _registry(definition)
    user, task, step = await _seed(session, tool="test.platform")

    # 手工伪造「已批准」执行前状态，绕过 approve_step。
    step.status = "pending"
    step.approved_at = datetime.now(timezone.utc)
    step.approval_digest = step_digest(task, step)
    task.status = "queued"
    await session.commit()

    async def _allow(_task, _step, _validated):
        return None

    await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="b301-worker",
        registry=registry, authorize=_allow,
        permissions=UserAIPermissions(True, True, True, True),
    )

    _task, step = await _reload(session, task.id, step.id)
    assert step.status == "completed"
    assert await _records(session, task.id) == [], (
        "approval record 的唯一创建点是 approve 事务"
    )
