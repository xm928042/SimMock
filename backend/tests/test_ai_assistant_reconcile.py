"""B5-02：对账服务 + confirm_retry 包装（验收 14/15/36/37/38/47）。

口径来源：spec §7.5 / §7.5.1；计划 Task B5-02 Step 1。

测试库只认 ``SIMMOCK_TEST_DB_URL``（专用库 simmock_test_b502）；``session``
夹具跑在 AUTOCOMMIT 引擎上，对账/代次分配靠行 CAS + 唯一键而不是行锁——
并发语义由 B5-01 的 GET_LOCK 测试钉住，这里只钉状态机与授权。
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.ai_effect import AIWorkflowEffect, AIWorkflowEffectGeneration
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2 import reconcile as reconcile_module
from app.services.ai_assistant.v2.reconcile import (
    confirm_retry,
    reconcile_not_executed,
    reconcile_succeeded,
)
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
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


def _tool(
    name: str, *, ordinals: tuple[int, ...] = (0,), executor=_ok,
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
        effect_class="external_http",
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
        "goal": "测试对账",
        "summary": "一步",
        "steps": [{
            "step_id": "s1",
            "tool": tool,
            "title": "测试步骤",
            "input": {"code": code},
            "depends_on": [],
        }],
    })


async def _user(session, *, is_admin: bool = False) -> User:
    user = User(
        username=f"b502_{uuid.uuid4().hex[:8]}", password_hash="x",
        is_admin=is_admin,
    )
    session.add(user)
    await session.flush()
    return user


async def _seed(session, *, tool: str = "test.ext", user=None, project_id=None):
    if user is None:
        user = await _user(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None,
        project_id=project_id, plan=_plan(tool), request_text="跑一步",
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


async def _audits(session, effect_id: int) -> list[AuditLog]:
    return list((await session.execute(
        select(AuditLog)
        .where(
            AuditLog.resource_type == "ai_effect",
            AuditLog.resource_id == effect_id,
        )
        .order_by(AuditLog.id)
    )).scalars().all())


async def _allow(_task, _step, _validated):
    return None


def _perms() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


def _timeout_executor(calls: list[str]):
    async def _timeout(payload):
        calls.append(payload.code)
        raise asyncio.TimeoutError()

    return _timeout


def _timeout_then_ok(calls: list[str]):
    """第一次结果未知；confirm_retry 后的新代调用成功。"""
    async def _run(payload):
        calls.append(payload.code)
        if len(calls) == 1:
            raise asyncio.TimeoutError()
        return {"ok": True, "code": payload.code}

    return _run


async def _drive_ambiguous(session, *, definition, calls, user=None):
    """执行一次结果未知的外呼，返回 (registry, user, task, step, effects)。"""
    registry = _registry(definition)
    user, task, step = await _seed(session, tool=definition.name, user=user)
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )
    await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="b502-w",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    await session.refresh(task)
    await session.refresh(step)
    effects = await _effects(session, task.id)
    assert [effect.state for effect in effects] == [
        "ambiguous"
    ] * len(definition.effect_ordinals)
    assert calls == ["c1"]
    return registry, user, task, step, effects


# ---------------------------------------------------------------------------
# ① reconcile_succeeded 落终态；重放被屏障拒绝
# ---------------------------------------------------------------------------


async def test_reconcile_succeeded_then_replay_is_blocked(session):
    calls: list[str] = []
    definition = _tool("test.ext", executor=_timeout_executor(calls))
    registry, user, task, step, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    effect = effects[0]

    result = await reconcile_succeeded(
        session, effect=effect, actor=user,
        evidence="人工确认：外部系统已有单号 A-1，状态 201",
    )
    assert result.state == "reconciled_succeeded"
    assert result.reconcile_kind == "unknown_result"

    await session.refresh(step)
    await session.refresh(task)
    assert step.status == "completed"
    # 没有捕获输出：明确标「已完成但未验证」，下游不能把它当可信输出。
    assert step.error_code == "completed_unverified"
    assert task.status == "completed"

    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task.id, user_id=user.id, worker_id="b502-w",
            registry=registry, authorize=_allow, permissions=_perms(),
        )
    assert exc.value.code == "action_not_allowed"
    assert calls == ["c1"], "确认成功之后绝不重放"
    await session.refresh(effect)
    assert effect.state == "reconciled_succeeded"


# ---------------------------------------------------------------------------
# ② not_executed：只记录结论；confirm_retry 分到新代才可再发
# ---------------------------------------------------------------------------


async def test_not_executed_then_confirm_retry_new_generation(session):
    calls: list[str] = []
    definition = _tool("test.ext", executor=_timeout_then_ok(calls))
    registry, user, task, step, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    effect = effects[0]

    await reconcile_not_executed(
        session, effect=effect, actor=user,
        evidence="外部系统按幂等键查无记录，确认未执行",
    )
    await session.refresh(effect)
    await session.refresh(step)
    await session.refresh(task)
    assert effect.state == "reconciled_not_executed"
    assert effect.reconcile_kind == "unknown_result"
    assert step.status == "awaiting_reconciliation", "只记录结论，步骤仍待对账"
    assert task.status == "awaiting_reconciliation"

    # 未走 confirm_retry 时没有新的执行入口。
    with pytest.raises(WorkflowError) as exc:
        await execute_next_step(
            session, task_id=task.id, user_id=user.id, worker_id="b502-w",
            registry=registry, authorize=_allow, permissions=_perms(),
        )
    assert exc.value.code == "action_not_allowed"
    assert calls == ["c1"]

    generation = await confirm_retry(
        session, task_id=task.id, effect_id=effect.id, actor=user,
        confirmation_token="b502-token-1", reason="reconcile_not_executed",
    )
    assert generation.from_generation == 0
    await session.refresh(step)
    await session.refresh(task)
    assert step.status == "awaiting_approval"
    assert task.status == "awaiting_approval"

    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step), registry=registry,
    )
    await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="b502-w",
        registry=registry, authorize=_allow, permissions=_perms(),
    )
    refreshed = await _effects(session, task.id)
    assert [item.state for item in refreshed] == [
        "reconciled_not_executed", "succeeded",
    ]
    assert refreshed[1].generation == 1, "新代 effect 才能再发"
    assert calls == ["c1", "c1"], "确认未执行后经新代再发一次"


# ---------------------------------------------------------------------------
# ③ 授权三选一：跨用户 / 项目 viewer 拒绝并审计；项目写角色放行
# ---------------------------------------------------------------------------


async def test_reconcile_denied_for_outsider_and_viewer(session):
    calls: list[str] = []
    definition = _tool("test.ext", executor=_timeout_executor(calls))
    _, user, task, _, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    effect = effects[0]

    outsider = await _user(session)
    with pytest.raises(WorkflowError) as exc:
        await reconcile_succeeded(
            session, effect=effect, actor=outsider, evidence="越权尝试",
        )
    assert exc.value.code == "ai_permission_denied"
    denied = await _audits(session, effect.id)
    assert [row.action for row in denied] == ["reconcile_denied"]
    assert denied[0].user_id == outsider.id
    assert (denied[0].snapshot_before or {}).get("conclusion") == "succeeded"
    await session.refresh(effect)
    assert effect.state == "ambiguous", "拒绝不得改 effect 状态"

    project = Project(
        code=f"b502-{uuid.uuid4().hex[:8]}", name="对账项目",
        owner_id=user.id,
    )
    session.add(project)
    await session.flush()
    task.project_id = project.id
    viewer = await _user(session)
    session.add(ProjectMember(
        project_id=project.id, user_id=viewer.id, role="viewer",
    ))
    await session.commit()

    with pytest.raises(WorkflowError) as exc2:
        await reconcile_succeeded(
            session, effect=effect, actor=viewer, evidence="只读成员尝试",
        )
    assert exc2.value.code == "ai_permission_denied"

    writer = await _user(session)
    session.add(ProjectMember(
        project_id=project.id, user_id=writer.id, role="member",
    ))
    await session.commit()
    done = await reconcile_succeeded(
        session, effect=effect, actor=writer, evidence="项目写角色确认已执行",
    )
    assert done.state == "reconciled_succeeded"
    actions = [row.action for row in await _audits(session, effect.id)]
    assert actions.count("reconcile_denied") == 2
    assert actions[-1] == "reconcile_succeeded"


# ---------------------------------------------------------------------------
# ④ 证据必填且落审计
# ---------------------------------------------------------------------------


async def test_reconcile_requires_and_records_evidence(session):
    calls: list[str] = []
    definition = _tool("test.ext", executor=_timeout_executor(calls))
    _, user, _, _, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    effect = effects[0]

    with pytest.raises(WorkflowError) as exc:
        await reconcile_succeeded(
            session, effect=effect, actor=user, evidence="   ",
        )
    assert exc.value.code == "reconcile_evidence_required"
    await session.refresh(effect)
    assert effect.state == "ambiguous"
    assert await _audits(session, effect.id) == [], "校验失败不写结论审计"

    evidence = "外部工单 #42 已创建；响应摘要 201，捕获值 order_id=42"
    await reconcile_succeeded(
        session, effect=effect, actor=user, evidence=evidence,
    )
    audits = await _audits(session, effect.id)
    assert [row.action for row in audits] == ["reconcile_succeeded"]
    assert audits[0].user_id == user.id
    payload = json.dumps(audits[0].snapshot_after, ensure_ascii=False)
    assert evidence in payload


# ---------------------------------------------------------------------------
# ⑤ 同一 effect 二次 reconcile → typed error
# ---------------------------------------------------------------------------


async def test_second_reconcile_is_typed_error(session):
    calls: list[str] = []
    definition = _tool("test.ext", executor=_timeout_executor(calls))
    _, user, _, _, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    effect = effects[0]

    await reconcile_succeeded(
        session, effect=effect, actor=user, evidence="已确认执行",
    )
    with pytest.raises(WorkflowError) as exc:
        await reconcile_not_executed(
            session, effect=effect, actor=user, evidence="试图改判",
        )
    assert exc.value.code == "effect_already_reconciled"
    assert [row.action for row in await _audits(session, effect.id)] == [
        "reconcile_succeeded"
    ]


# ---------------------------------------------------------------------------
# ⑦ 任务响应下发 effect 事实（对账卡的数据源）
# ---------------------------------------------------------------------------


async def test_task_response_exposes_effects_for_reconciliation(session):
    calls: list[str] = []
    definition = _tool("test.ext", executor=_timeout_executor(calls))
    _, _, task, _, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )

    from app.routers.ai_assistant import _v2_task_response

    payload = await _v2_task_response(session, task)
    step_payload = payload.steps[0]
    assert len(step_payload.effects) == 1
    item = step_payload.effects[0]
    assert item.id == effects[0].id
    assert item.state == "ambiguous"
    assert item.effect_ordinal == 0
    assert item.generation == 0
    assert item.input_digest == effects[0].input_digest


# ---------------------------------------------------------------------------
# ⑥ 多 ordinal：全部 known 才完成步骤（部分成功保留风险）
# ---------------------------------------------------------------------------


async def test_multi_ordinal_step_completes_only_after_all_known(session):
    calls: list[str] = []
    definition = _tool(
        "test.ext", ordinals=(0, 1), executor=_timeout_executor(calls),
    )
    _, user, task, step, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    assert len(effects) == 2

    await reconcile_succeeded(
        session, effect=effects[0], actor=user, evidence="第一路已确认执行",
    )
    await session.refresh(step)
    assert step.status == "awaiting_reconciliation", "还有一路结果未知"

    await reconcile_succeeded(
        session, effect=effects[1], actor=user, evidence="第二路已确认执行",
    )
    await session.refresh(step)
    await session.refresh(task)
    assert step.status == "completed"
    assert task.status == "completed"


# ---------------------------------------------------------------------------
# ⑧ confirm_retry 委托双向：项目外拒绝且不分配代次；写角色委托 + 真实处理人审计
# ---------------------------------------------------------------------------


async def test_confirm_retry_delegation_requires_project_write(session):
    calls: list[str] = []
    definition = _tool("test.ext", executor=_timeout_then_ok(calls))
    _, owner, task, _, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    effect = effects[0]
    await reconcile_not_executed(
        session, effect=effect, actor=owner, evidence="外部查无记录，确认未执行",
    )

    project = Project(
        code=f"b502-{uuid.uuid4().hex[:8]}", name="委托项目",
        owner_id=owner.id,
    )
    session.add(project)
    await session.flush()
    task.project_id = project.id
    writer = await _user(session)
    session.add(ProjectMember(
        project_id=project.id, user_id=writer.id, role="member",
    ))
    outsider = await _user(session)
    await session.commit()

    async def generations() -> list[AIWorkflowEffectGeneration]:
        return list((await session.execute(
            select(AIWorkflowEffectGeneration)
            .where(AIWorkflowEffectGeneration.task_id == task.id)
        )).scalars().all())

    assert await generations() == []

    with pytest.raises(WorkflowError) as exc:
        await confirm_retry(
            session, task_id=task.id, effect_id=effect.id, actor=outsider,
            confirmation_token="b502-delegated-denied",
            reason="reconcile_not_executed",
        )
    assert exc.value.code == "ai_permission_denied"
    assert await generations() == [], "项目外拒绝不得分配新代"
    denied = await _audits(session, effect.id)
    assert [row.action for row in denied] == [
        "reconcile_not_exec", "reconcile_denied",
    ]
    assert denied[-1].user_id == outsider.id
    assert denied[-1].snapshot_before["requested_action"] == "confirm_retry"

    generation = await confirm_retry(
        session, task_id=task.id, effect_id=effect.id, actor=writer,
        confirmation_token="b502-delegated-ok",
        reason="reconcile_not_executed",
    )
    assert generation.from_generation == 0
    rows = await generations()
    assert [(row.task_id, row.step_key, row.from_generation) for row in rows] == [
        (task.id, effect.step_key, 0)
    ], "项目写角色委托后只分配一代"
    audits = await _audits(session, effect.id)
    assert [row.action for row in audits] == [
        "reconcile_not_exec", "reconcile_denied", "confirm_retry",
        "confirm_retry_actor",
    ]
    # workflow 层那条按被委托主体（owner）落审计；真实处理人由本层补记。
    assert audits[-2].user_id == owner.id
    delegation = audits[-1]
    assert delegation.resource_id == effect.id
    assert delegation.user_id == writer.id, "审计记录真实处理人而非被委托主体"
    assert delegation.snapshot_before["from_generation"] == 0
    assert delegation.snapshot_before["principal_user_id"] == owner.id
    assert delegation.snapshot_after["delegated_to_authorizing_user"] is True


# ---------------------------------------------------------------------------
# ⑧ cancelled_with_effect 的债务收口（Round 2 外部审计 P1-1）
# ---------------------------------------------------------------------------
#
# 取消时请求已发出 → 任务保留 ``cancelled_with_effect`` 与 ambiguous effect
# （spec §7.6「需对账」）。对账两动作是债务的**收口**而不是推进：必须允许，
# 但绝不能顺手把任务/步骤复活成可继续执行的状态。


async def _cancel_with_effect(session, *, definition, calls):
    """跑出 ambiguous effect，再把任务/步骤置成取消后的终态。"""
    _registry_, user, task, step, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    task.status = "cancelled_with_effect"
    task.completed_at = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    step.status = "cancelled"
    await session.commit()
    await session.refresh(task)
    await session.refresh(step)
    return user, task, step, effects[0]


async def test_cancelled_with_effect_reconcile_succeeded_concludes_debt(session):
    """P1-1：取消后的债务必须能对账收口，且不复活任务/步骤。"""
    calls: list[str] = []
    definition = _tool("test.cancel_ext", executor=_timeout_executor(calls))
    user, task, step, effect = await _cancel_with_effect(
        session, definition=definition, calls=calls,
    )
    completed_before = task.completed_at

    result = await reconcile_succeeded(
        session, effect=effect, actor=user, evidence="外部确认已执行，单号 C-1",
    )

    assert result.state == "reconciled_succeeded"
    await session.refresh(task)
    await session.refresh(step)
    assert task.status == "cancelled_with_effect", "对账不得复活已取消任务"
    assert task.completed_at == completed_before
    assert step.status == "cancelled", "对账不得推进已取消步骤"
    audits = await _audits(session, effect.id)
    assert [row.action for row in audits] == ["reconcile_succeeded"]
    assert audits[0].snapshot_after["conclusion"] == "succeeded"


async def test_cancelled_with_effect_reconcile_not_executed_concludes_debt(session):
    """not_executed 同形：只记录结论，任务/步骤一动不动。"""
    calls: list[str] = []
    definition = _tool("test.cancel_ext2", executor=_timeout_executor(calls))
    user, task, step, effect = await _cancel_with_effect(
        session, definition=definition, calls=calls,
    )
    completed_before = task.completed_at

    result = await reconcile_not_executed(
        session, effect=effect, actor=user, evidence="外部确认未执行",
    )

    assert result.state == "reconciled_not_executed"
    await session.refresh(task)
    await session.refresh(step)
    assert task.status == "cancelled_with_effect"
    assert task.completed_at == completed_before
    assert step.status == "cancelled"
    audits = await _audits(session, effect.id)
    assert [row.action for row in audits] == ["reconcile_not_exec"]
    assert audits[0].snapshot_after["conclusion"] == "not_executed"


async def test_cancelled_with_effect_confirm_retry_stays_denied(session):
    """取消后 confirm_retry 仍是推进动作：必须 action_not_allowed。"""
    calls: list[str] = []
    definition = _tool("test.cancel_ext3", executor=_timeout_executor(calls))
    user, task, step, effect = await _cancel_with_effect(
        session, definition=definition, calls=calls,
    )

    with pytest.raises(WorkflowError) as exc:
        await confirm_retry(
            session, task_id=task.id, effect_id=effect.id, actor=user,
            confirmation_token="r2-p11-retry", reason="reconcile_not_executed",
        )
    assert exc.value.code == "action_not_allowed"
    assert await _audits(session, effect.id) == [], (
        "必须是状态机拒绝，不得在更早的授权门落 reconcile_denied"
    )
    await session.refresh(effect)
    assert effect.state == "ambiguous", "拒绝不得改 effect 状态"


async def test_workflow_confirm_retry_denies_cancelled_task_under_lock(session):
    """锁内坏路径：绕过服务包装直调 workflow.confirm_retry 也必须被状态机拒。

    workflow.confirm_retry 在 FOR UPDATE 拿到任务行之后调 require_action；
    这里钉住那条锁内判据本身（服务包装层在前置 require_action 就拒绝了，
    端到端用例测不到第二道）。
    """
    from app.services.ai_assistant.v2.workflow import (
        confirm_retry as workflow_confirm_retry,
    )

    calls: list[str] = []
    definition = _tool("test.cancel_ext6", executor=_timeout_executor(calls))
    user, task, step, effect = await _cancel_with_effect(
        session, definition=definition, calls=calls,
    )

    with pytest.raises(WorkflowError) as exc:
        await workflow_confirm_retry(
            session, task_id=task.id, step_key=step.step_key,
            effect_ordinal=effect.effect_ordinal, effect_id=effect.id,
            confirmation_token="r2-p11-workflow",
            reason="reconcile_not_executed", user_id=user.id,
        )
    assert exc.value.code == "action_not_allowed"
    await session.refresh(effect)
    assert effect.state == "ambiguous"


async def test_awaiting_reconciliation_original_path_still_completes(session):
    """非取消任务保持原语义：对账成功 → 步骤完成、任务完成（回归）。"""
    calls: list[str] = []
    definition = _tool("test.cancel_ext4", executor=_timeout_executor(calls))
    _registry_, user, task, step, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )

    await reconcile_succeeded(
        session, effect=effects[0], actor=user, evidence="确认已执行",
    )

    await session.refresh(task)
    await session.refresh(step)
    assert step.status == "completed"
    assert step.error_code == "completed_unverified"
    assert task.status == "completed"


async def test_cancel_between_check_and_lock_does_not_resurrect(
    session, monkeypatch,
):
    """锁内重读：预检查之后才落库的取消，也不能让对账复活任务。

    用另一个会话在 ``lock_task_row`` 之前提交取消，模拟 B5-03 的并发
    线性化窗口。任务已在预检查时按 awaiting_reconciliation 通过。
    """
    calls: list[str] = []
    definition = _tool("test.cancel_ext5", executor=_timeout_executor(calls))
    _registry_, user, task, step, effects = await _drive_ambiguous(
        session, definition=definition, calls=calls,
    )
    effect = effects[0]
    task_id, step_key = task.id, step.step_key
    original_lock = reconcile_module.lock_task_row

    async def _cancel_then_lock(session_arg, locked_task_id):
        engine = create_async_engine(
            get_settings().db_url, isolation_level="AUTOCOMMIT",
        )
        try:
            async with async_sessionmaker(
                engine, expire_on_commit=False,
            )() as other:
                await other.execute(
                    update(AIWorkflowTask)
                    .where(AIWorkflowTask.id == task_id)
                    .values(status="cancelled_with_effect")
                )
                await other.execute(
                    update(AIWorkflowStep)
                    .where(
                        AIWorkflowStep.task_id == task_id,
                        AIWorkflowStep.step_key == step_key,
                    )
                    .values(status="cancelled")
                )
                await other.commit()
        finally:
            await engine.dispose()
        await original_lock(session_arg, locked_task_id)

    monkeypatch.setattr(
        reconcile_module, "lock_task_row", _cancel_then_lock,
    )
    result = await reconcile_succeeded(
        session, effect=effect, actor=user, evidence="确认已执行",
    )

    assert result.state == "reconciled_succeeded"
    await session.refresh(task)
    await session.refresh(step)
    assert task.status == "cancelled_with_effect"
    assert step.status == "cancelled"
