"""删除工具复用 C7（Task 11）。

口径：
- 删除必须复用 C7 preview + confirm_token，不新增弱删除链；
- 审批时计算影响范围并写 step.impact_digest，纳入 approval digest；
- 执行前重算，影响变化 → delete_impact_changed，零删除；
- project.delete 只允许 owner 或全局管理员（项目管理员不放开）；
- 目标项目仍有工作流任务时拒绝（cascade 不清理 workflow task，会留悬空行）。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import delete_tools
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.delete_tools import (
    ApiDeleteInput,
    ProjectDeleteInput,
    execute_delete_step,
    step_delete_impact,
)
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError, approve_step, create_task, step_digest, task_steps,
)


async def _user(session, username: str, *, is_admin: bool = False) -> User:
    user = User(username=username, password_hash="x", is_admin=is_admin)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _project(session, owner: User, *, name: str = "删除项目") -> Project:
    project = Project(
        code=f"del-{uuid.uuid4().hex[:8]}", name=name, owner_id=owner.id,
    )
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def _api(session, project: Project, *, path: str = "/gone") -> Api:
    api = Api(project_id=project.id, method="GET", path=path, name="Gone")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _example(session, api: Api, *, name: str = "默认响应") -> ApiExample:
    example = ApiExample(
        api_id=api.id, name=name, status_code=200,
        response_format="json", response_body='{"ok": true}',
    )
    session.add(example)
    await session.commit()
    await session.refresh(example)
    return example


def _delete_plan(tool: str, input: dict) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "删除目标",
        "summary": "删除一个目标",
        "steps": [{
            "step_id": "del", "tool": tool, "title": "删除",
            "input": input, "depends_on": [],
        }],
    })


async def _task_with_delete(
    session, user: User, *, tool: str, input: dict,
    project_id: int | None = None,
) -> tuple[AIWorkflowTask, AIWorkflowStep]:
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=project_id,
        plan=_delete_plan(tool, input), request_text="删掉它",
    )
    steps = await task_steps(session, task_id=task.id)
    return task, steps[0]


async def _approve_delete(session, user: User, task, step) -> AIWorkflowStep:
    impact = await step_delete_impact(session, task=task, step=step)
    await approve_step(
        session, task_id=task.id, step_key=step.step_key, user_id=user.id,
        digest=step_digest(task, step, impact_digest=impact["impact_digest"]),
        registry=build_registry(session, user),
    )
    await session.refresh(step)
    return step


async def test_approve_binds_impact_digest(session):
    user = await _user(session, "del-owner")
    project = await _project(session, user)
    api = await _api(session, project)
    task, step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )

    impact = await step_delete_impact(session, task=task, step=step)
    assert impact["target_type"] == "api"
    assert impact["target_ids"] == [api.id]
    assert impact["names"] == ["/gone"]
    assert impact["summary"]["example_count"] == 0

    approved = await _approve_delete(session, user, task, step)
    assert approved.status == "pending"
    assert approved.impact_digest == impact["impact_digest"]
    assert approved.approval_digest == step_digest(task, approved)
    # 影响摘要确实参与审批摘要：去掉它摘要就变。
    assert step_digest(task, approved, impact_digest=None) != approved.approval_digest


async def test_delete_impact_change_after_approval_is_rejected(session):
    user = await _user(session, "del-owner2")
    project = await _project(session, user)
    api = await _api(session, project)
    task, step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )
    await _approve_delete(session, user, task, step)
    await _example(session, api, name="审批后新增")

    with pytest.raises(WorkflowError) as exc:
        await execute_delete_step(
            session, task=task, user=user, step=step,
            input=ApiDeleteInput(api_id=api.id),
        )
    assert exc.value.code == "delete_impact_changed"
    assert (await session.execute(
        select(Api.id).where(Api.id == api.id)
    )).first() is not None
    assert (await session.execute(
        select(ApiExample.id).where(ApiExample.api_id == api.id)
    )).first() is not None


async def test_delete_uses_c7_token_and_removes_target(session, monkeypatch):
    user = await _user(session, "del-owner3")
    project = await _project(session, user)
    api = await _api(session, project)
    await _example(session, api)
    task, step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )
    await _approve_delete(session, user, task, step)
    captured: dict = {}

    async def fake_confirm(session_arg, **kwargs):
        captured.update(kwargs)
        return True, None, 1

    monkeypatch.setattr(delete_tools, "confirm_and_delete_targets", fake_confirm)

    result = await execute_delete_step(
        session, task=task, user=user, step=step,
        input=ApiDeleteInput(api_id=api.id),
    )

    assert captured["token"]
    assert captured["payload"]["target_type"] == "api"
    assert captured["payload"]["target_ids"] == [api.id]
    assert captured["conversation_id"] is None
    assert result["deleted"] is True
    assert result["deleted_ids"] == [api.id]


async def test_api_delete_cascades_examples(session):
    user = await _user(session, "del-owner4")
    project = await _project(session, user)
    api = await _api(session, project)
    example = await _example(session, api)
    task, step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )
    await _approve_delete(session, user, task, step)

    await execute_delete_step(
        session, task=task, user=user, step=step,
        input=ApiDeleteInput(api_id=api.id),
    )

    assert (await session.execute(
        select(Api.id).where(Api.id == api.id)
    )).first() is None
    assert (await session.execute(
        select(ApiExample.id).where(ApiExample.id == example.id)
    )).first() is None


async def test_execute_next_step_runs_delete_through_c7(session):
    from app.services.ai_assistant.v2.workflow import execute_next_step

    user = await _user(session, "del-workflow")
    project = await _project(session, user)
    api = await _api(session, project)
    await _example(session, api)
    task, step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )
    registry = build_registry(session, user)
    await _approve_delete(session, user, task, step)

    async def authorize(task_row, step_row, validated):
        return None

    finished = await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="test-worker",
        registry=registry, authorize=authorize,
        permissions=UserAIPermissions(True, True, True, True),
    )

    steps = await task_steps(session, task_id=task.id)
    assert steps[0].status == "completed"
    assert steps[0].output_json["deleted"] is True
    assert finished.status == "completed"
    assert (await session.execute(
        select(Api.id).where(Api.id == api.id)
    )).first() is None


async def test_execute_next_step_marks_failed_when_impact_changed(session):
    from app.services.ai_assistant.v2.workflow import execute_next_step

    user = await _user(session, "del-workflow2")
    project = await _project(session, user)
    api = await _api(session, project)
    # 失败路径会 rollback，实例属性随之过期；先取出主键，避免断言里同步 IO。
    api_id = api.id
    task, step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )
    registry = build_registry(session, user)
    await _approve_delete(session, user, task, step)
    await _example(session, api, name="执行前新增")

    async def authorize(task_row, step_row, validated):
        return None

    await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="test-worker",
        registry=registry, authorize=authorize,
        permissions=UserAIPermissions(True, True, True, True),
    )

    steps = await task_steps(session, task_id=task.id)
    assert steps[0].status == "failed"
    assert steps[0].error_code == "delete_impact_changed"
    assert (await session.execute(
        select(Api.id).where(Api.id == api_id)
    )).first() is not None


async def test_project_admin_member_cannot_delete_project(session):
    owner = await _user(session, "del-owner5")
    admin_member = await _user(session, "del-project-admin")
    project = await _project(session, owner)
    session.add(ProjectMember(
        project_id=project.id, user_id=admin_member.id, role="admin",
    ))
    await session.commit()
    task, step = await _task_with_delete(
        session, admin_member, tool="project.delete",
        input={"project_id": project.id},
    )

    with pytest.raises(WorkflowError) as exc:
        await step_delete_impact(session, task=task, step=step)
    assert exc.value.code == "delete_target_not_found"


async def test_global_admin_can_delete_other_users_project(session):
    owner = await _user(session, "del-owner6")
    admin = await _user(session, "del-global-admin", is_admin=True)
    project = await _project(session, owner, name="别人的项目")
    task, step = await _task_with_delete(
        session, admin, tool="project.delete",
        input={"project_id": project.id},
    )
    await _approve_delete(session, admin, task, step)

    result = await execute_delete_step(
        session, task=task, user=admin, step=step,
        input=ProjectDeleteInput(project_id=project.id),
    )

    assert result["deleted"] is True
    assert (await session.execute(
        select(Project.id).where(Project.id == project.id)
    )).first() is None


async def test_project_delete_refused_when_workflow_tasks_exist(session):
    user = await _user(session, "del-owner7")
    project = await _project(session, user)
    task, step = await _task_with_delete(
        session, user, tool="project.delete",
        input={"project_id": project.id}, project_id=project.id,
    )

    with pytest.raises(WorkflowError) as exc:
        await step_delete_impact(session, task=task, step=step)
    assert exc.value.code == "delete_target_has_workflow_tasks"
    assert (await session.execute(
        select(Project.id).where(Project.id == project.id)
    )).first() is not None


async def test_delete_tools_hidden_from_initial_planner(session):
    user = await _user(session, "del-manifest")
    registry = build_registry(session, user)
    initial = {item["name"] for item in registry.model_manifest()}
    assert "project.delete" not in initial
    assert "api.delete" not in initial
    replan = {
        item["name"] for item in
        registry.model_manifest(include_replan_only=True)
    }
    assert {"project.delete", "api.delete"} <= replan
    for name in ("project.delete", "api.delete"):
        definition = registry.get(name)
        assert definition.action == "delete"
        assert definition.grant_mode == "per_action"
        assert definition.grant_action is None
        assert definition.requires_impact is True
        assert definition.enabled_for_initial_plan is False


async def test_step_read_exposes_impact_and_digest(session):
    from app.routers.ai_assistant import _v2_step_read

    user = await _user(session, "del-read")
    project = await _project(session, user)
    api = await _api(session, project)
    task, step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )

    read = await _v2_step_read(session, task, step)

    assert read.impact is not None
    assert read.impact["target_ids"] == [api.id]
    assert read.approval_digest == step_digest(
        task, step, impact_digest=read.impact["impact_digest"],
    )


async def test_step_read_exposes_grant_mode(session):
    """前端据 grant_mode 决定是否先调 grant：per_action 调了必 400。"""
    from app.routers.ai_assistant import _v2_task_response

    user = await _user(session, "del-grant")
    project = await _project(session, user)
    api = await _api(session, project)
    task, _step = await _task_with_delete(
        session, user, tool="api.delete", input={"api_id": api.id},
        project_id=project.id,
    )

    read = await _v2_task_response(session, task)
    assert read.steps[0].grant_mode == "per_action"

    normal = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=TaskPlan.model_validate({
            "plan_version": "2",
            "goal": "建项目",
            "summary": "建项目",
            "steps": [{
                "step_id": "create_project",
                "tool": "project.create",
                "title": "建项目",
                "input": {
                    "code": f"grant-{uuid.uuid4().hex[:8]}",
                    "name": "授权",
                },
                "depends_on": [],
            }],
        }),
        request_text="建项目",
    )
    normal_read = await _v2_task_response(session, normal)
    assert normal_read.steps[0].grant_mode == "conversation_grant"
