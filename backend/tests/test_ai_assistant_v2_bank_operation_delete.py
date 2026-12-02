"""V2 数据银行操作删除工具：bank_operation.delete（B6-02 域 6）。

三选一裁决（9d4c674a）：步骤引用**报告不清理、不阻断**。本文件的契约：
- impact 六栏报告 ``step_reference_count`` 与引用位置（api/example/phase/effective）；
- 引用随 impact 进 digest：审批后引用增减 → ``delete_impact_changed`` 零删除；
- 执行删除操作行 + 绑定会话链，但**不改写** Api/ApiExample 的 pre_steps JSON。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.models.ai_conversation import AIConversation, AIMessage
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.v2.catalog import CATALOG
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.delete_tools import (
    _DELETE_INPUT_MODELS,
    _V2_DELETE_TOOL_NAMES,
    IMPACT_TOOL_NAMES,
    BankOperationDeleteInput,
    execute_delete_step,
    step_delete_impact,
)
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    step_digest,
    task_steps,
)


async def _user(session, tag: str) -> User:
    user = User(username=f"bop-{tag}-{uuid.uuid4().hex[:6]}", password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _project(session, owner: User) -> Project:
    project = Project(
        code=f"bop-{uuid.uuid4().hex[:8]}", name="操作项目",
        owner_id=owner.id,
    )
    session.add(project)
    await session.flush()
    return project


async def _operation(session, project: Project, *, name: str = "op") -> BankOperation:
    op = BankOperation(
        project_id=project.id, name=name, op_type="db_query",
        sql_text="SELECT 1",
    )
    session.add(op)
    await session.flush()
    return op


async def _api(session, project: Project, *, pre_steps=None) -> Api:
    api = Api(
        project_id=project.id, directory_id=0,
        method="GET", path=f"/bop-{uuid.uuid4().hex[:6]}", name="B",
        pre_steps=pre_steps,
    )
    session.add(api)
    await session.flush()
    return api


async def _example(session, api: Api, *, pre_steps=None) -> ApiExample:
    row = ApiExample(
        api_id=api.id, name="ex", status_code=200,
        response_format="json", response_body='{"ok": true}',
        pre_steps=pre_steps,
    )
    session.add(row)
    await session.flush()
    return row


def _delete_plan(op_id: int) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "删除银行操作",
        "summary": "删除一条操作",
        "steps": [{
            "step_id": "del", "tool": "bank_operation.delete",
            "title": "删除操作", "input": {"op_id": op_id}, "depends_on": [],
        }],
    })


async def _task_with_delete(session, user: User, op_id: int, project_id: int):
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=project_id,
        plan=_delete_plan(op_id), request_text="删掉这条操作",
    )
    steps = await task_steps(session, task_id=task.id)
    return task, steps[0]


async def _approve_delete(session, user: User, task, step):
    impact = await step_delete_impact(session, task=task, step=step)
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step, impact_digest=impact["impact_digest"]),
        registry=build_registry(session, user),
    )
    await session.refresh(step)
    return impact


# ---------------------------------------------------------------------------
# 注册面 / catalog
# ---------------------------------------------------------------------------


def test_impact_tool_lists_share_one_source() -> None:
    """注册清单、输入模型、执行分派三处必须是同一集合（防第二份手写清单）。"""
    assert set(_DELETE_INPUT_MODELS) == set(IMPACT_TOOL_NAMES)
    assert _V2_DELETE_TOOL_NAMES | {"project.delete", "api.delete"} == (
        set(IMPACT_TOOL_NAMES)
    )


async def test_bank_operation_delete_registered_for_replan_not_initial(session):
    user = await _user(session, "manifest")
    registry = build_registry(session, user)
    initial = {item["name"] for item in registry.model_manifest()}
    assert "bank_operation.delete" not in initial
    replan = {
        item["name"] for item in
        registry.model_manifest(include_replan_only=True)
    }
    assert "bank_operation.delete" in replan
    definition = registry.get("bank_operation.delete")
    assert definition is not None and definition.requires_impact is True

    spec = next(
        item for item in CATALOG
        if item.capability == "bank.operation" and item.action == "delete"
    )
    assert spec.implementation_status == "implemented"
    assert spec.is_write is True


# ---------------------------------------------------------------------------
# 影响：六栏 + 引用位置
# ---------------------------------------------------------------------------


async def test_impact_reports_step_references_with_effective_scope(session):
    user = await _user(session, "impact")
    project = await _project(session, user)
    op = await _operation(session, project)
    # Api 级引用（effective）；模板级引用且 Api 级为空（effective）；
    # 同一 Api 上 Api 级非空时模板级引用当前不执行（effective=False）。
    api_level = await _api(session, project, pre_steps=[{"op_id": op.id}])
    ex_only_api = await _api(session, project)
    await _example(session, ex_only_api, pre_steps=[{"op_id": op.id}])
    shadowed_api = await _api(session, project, pre_steps=[{"op_id": op.id}])
    await _example(session, shadowed_api, pre_steps=[{"op_id": op.id}])

    task, step = await _task_with_delete(
        session, user, op.id, project_id=project.id)
    impact = await step_delete_impact(session, task=task, step=step)

    assert impact["target_type"] == "bank_operation"
    assert impact["target_ids"] == [op.id]
    assert impact["names"] == ["op"]
    assert impact["summary"]["bank_operation_count"] == 1
    assert impact["summary"]["step_reference_count"] == 4

    refs = impact["references"]
    assert len(refs) == 4
    by_key = {(r["api_id"], r["example_id"]): r for r in refs}
    assert by_key[(api_level.id, None)]["effective"] is True
    ex_ref = next(r for r in refs if r["example_id"] is not None
                  and r["api_id"] == ex_only_api.id)
    assert ex_ref["effective"] is True and ex_ref["phase"] == "pre"
    shadowed = next(r for r in refs if r["example_id"] is not None
                    and r["api_id"] == shadowed_api.id)
    assert shadowed["effective"] is False
    assert all(r["op_id"] == op.id and r["name"] for r in refs)


async def test_impact_has_zero_references_when_unused(session):
    user = await _user(session, "no-ref")
    project = await _project(session, user)
    op = await _operation(session, project)
    task, step = await _task_with_delete(
        session, user, op.id, project_id=project.id)
    impact = await step_delete_impact(session, task=task, step=step)
    assert impact["references"] == []
    assert impact["summary"]["step_reference_count"] == 0


# ---------------------------------------------------------------------------
# 执行：删操作 + 会话链 + 审计；不清理引用
# ---------------------------------------------------------------------------


async def test_execute_deletes_operation_and_conversation_chain(session):
    user = await _user(session, "exec")
    project = await _project(session, user)
    op = await _operation(session, project)
    api = await _api(session, project, pre_steps=[{"op_id": op.id}])
    conv = AIConversation(
        project_id=project.id, user_id=user.id, scope="project", kind="sql",
        title="t", op_id=op.id,
    )
    session.add(conv)
    await session.flush()
    message = AIMessage(conversation_id=conv.id, role="user", content="hi")
    session.add(message)
    await session.flush()

    task, step = await _task_with_delete(
        session, user, op.id, project_id=project.id)
    await _approve_delete(session, user, task, step)
    result = await execute_delete_step(
        session, task=task, user=user, step=step,
        input=BankOperationDeleteInput(op_id=op.id),
    )

    assert result["deleted"] is True
    assert result["target_type"] == "bank_operation"
    assert result["deleted_ids"] == [op.id]
    assert await session.get(BankOperation, op.id) is None
    assert await session.get(AIConversation, conv.id) is None
    assert await session.get(AIMessage, message.id) is None
    # 三选一裁决：引用保留在 Api.pre_steps 里（不清理）。
    await session.refresh(api)
    assert api.pre_steps == [{"op_id": op.id}]
    log = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "bank_operation",
            AuditLog.action == "delete",
        )
    )).scalars().first()
    assert log is not None and log.project_id == project.id


async def test_execute_rejects_new_reference_after_approval(session):
    """审批后新增引用 → digest 变化 → 零删除（引用进 impact 摘要）。"""
    user = await _user(session, "ref-drift")
    project = await _project(session, user)
    op = await _operation(session, project)
    task, step = await _task_with_delete(
        session, user, op.id, project_id=project.id)
    await _approve_delete(session, user, task, step)
    await _api(session, project, pre_steps=[{"op_id": op.id}])

    with pytest.raises(WorkflowError) as exc:
        await execute_delete_step(
            session, task=task, user=user, step=step,
            input=BankOperationDeleteInput(op_id=op.id),
        )
    assert exc.value.code == "delete_impact_changed"
    assert await session.get(BankOperation, op.id) is not None


async def test_execute_rejects_relocated_reference_after_approval(session):
    """引用计数不变、位置变了也算影响变化（references 明细进 digest）。

    只靠 ``step_reference_count`` 会漏掉「从 A 接口换到 B 接口」——计数仍是
    1，但用户确认的影响面已经不同，必须重新确认。
    """
    user = await _user(session, "ref-move")
    project = await _project(session, user)
    op = await _operation(session, project)
    first = await _api(session, project, pre_steps=[{"op_id": op.id}])
    task, step = await _task_with_delete(
        session, user, op.id, project_id=project.id)
    await _approve_delete(session, user, task, step)

    first.pre_steps = None
    await session.flush()
    await _api(session, project, pre_steps=[{"op_id": op.id}])

    with pytest.raises(WorkflowError) as exc:
        await execute_delete_step(
            session, task=task, user=user, step=step,
            input=BankOperationDeleteInput(op_id=op.id),
        )
    assert exc.value.code == "delete_impact_changed"
    assert await session.get(BankOperation, op.id) is not None


async def test_execute_rejects_target_already_gone(session):
    user = await _user(session, "gone")
    project = await _project(session, user)
    op = await _operation(session, project)
    task, step = await _task_with_delete(
        session, user, op.id, project_id=project.id)
    await _approve_delete(session, user, task, step)
    await session.delete(op)
    await session.flush()

    with pytest.raises(WorkflowError) as exc:
        await execute_delete_step(
            session, task=task, user=user, step=step,
            input=BankOperationDeleteInput(op_id=op.id),
        )
    assert exc.value.code == "delete_target_not_found"


# ---------------------------------------------------------------------------
# 权限负向：viewer / 跨项目同码 not_found
# ---------------------------------------------------------------------------


async def test_viewer_member_rejected_at_impact(session):
    owner = await _user(session, "view-owner")
    project = await _project(session, owner)
    op = await _operation(session, project)
    viewer = await _user(session, "viewer")
    session.add(ProjectMember(
        project_id=project.id, user_id=viewer.id, role="viewer",
    ))
    await session.flush()
    task, step = await _task_with_delete(
        session, viewer, op.id, project_id=project.id)

    with pytest.raises(WorkflowError) as exc:
        await step_delete_impact(session, task=task, step=step)
    assert exc.value.code == "delete_target_not_found"
    assert await session.get(BankOperation, op.id) is not None


async def test_foreign_project_operation_rejected_at_impact(session):
    user = await _user(session, "foreign")
    project = await _project(session, user)
    # 另一个 owner 的项目：本用户对它没有任何成员身份。
    other_owner = await _user(session, "foreign-owner")
    other = await _project(session, other_owner)
    foreign_op = await _operation(session, other, name="foreign")
    # task 属于 project，但 op 属于 other：归属按 op 的真实项目判。
    task, step = await _task_with_delete(
        session, user, foreign_op.id, project_id=project.id)

    with pytest.raises(WorkflowError) as exc:
        await step_delete_impact(session, task=task, step=step)
    assert exc.value.code == "delete_target_not_found"
    assert await session.get(BankOperation, foreign_op.id) is not None
