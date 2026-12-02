"""V2 工作台目录/示例工具：directory.create/update/delete + api_example.delete。

B6-02 域 3 的工具面补齐（catalog manual_only → implemented）。删除不扩
V1 C7 ``_DELETE_TYPES``：目录/示例走本文件对齐的 V2 影响快照 +
``resource_delete`` 执行；审批后影响变化必须零删除。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.comment import Comment
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.delete_tools import (
    DirectoryDeleteInput,
    ExampleDeleteInput,
    execute_delete_step,
    step_delete_impact,
)
from app.services.ai_assistant.v2.tools import (
    DirectoryCreateInput,
    DirectoryUpdateInput,
    build_registry,
)
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    step_digest,
    task_steps,
)


async def _user(session, tag: str) -> User:
    user = User(username=f"dir-{tag}-{uuid.uuid4().hex[:6]}", password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _project(session, owner: User) -> Project:
    project = Project(
        code=f"dir-{uuid.uuid4().hex[:8]}", name="目录项目",
        owner_id=owner.id,
    )
    session.add(project)
    await session.flush()
    return project


async def _directory(
    session, project: Project, *, name: str = "d", parent_id: int = 0,
) -> Directory:
    row = Directory(project_id=project.id, parent_id=parent_id, name=name)
    session.add(row)
    await session.flush()
    return row


async def _api(session, project: Project, *, directory_id: int = 0) -> Api:
    row = Api(
        project_id=project.id, directory_id=directory_id,
        method="GET", path=f"/d-{uuid.uuid4().hex[:6]}", name="D",
    )
    session.add(row)
    await session.flush()
    return row


async def _example(session, api: Api) -> ApiExample:
    row = ApiExample(
        api_id=api.id, name="ex", status_code=200,
        response_format="json", response_body='{"ok": true}',
    )
    session.add(row)
    await session.flush()
    return row


def _definition(registry, name: str):
    definition = registry.get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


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
    session, user: User, *, tool: str, input: dict, project_id: int,
):
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=project_id,
        plan=_delete_plan(tool, input), request_text="删掉它",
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
# directory.create / update
# ---------------------------------------------------------------------------


async def test_directory_create_persists_and_audits(session):
    user = await _user(session, "create")
    project = await _project(session, user)
    definition = _definition(build_registry(session, user), "directory.create")

    out = await definition.executor(DirectoryCreateInput(
        project_id=project.id, parent_id=0, name="接口",
    ))

    row = await session.get(Directory, out["id"])
    assert row is not None and row.name == "接口"
    assert row.project_id == project.id and row.parent_id == 0
    log = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "directory",
            AuditLog.action == "create",
            AuditLog.resource_id == row.id,
        )
    )).scalars().first()
    assert log is not None and log.resource_name == "接口"


async def test_directory_create_rejects_duplicate_and_foreign_parent(session):
    user = await _user(session, "conflict")
    project = await _project(session, user)
    other = await _project(session, user)
    definition = _definition(build_registry(session, user), "directory.create")
    parent = await _directory(session, project, name="p")

    await definition.executor(DirectoryCreateInput(
        project_id=project.id, parent_id=parent.id, name="同名",
    ))
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(DirectoryCreateInput(
            project_id=project.id, parent_id=parent.id, name="同名",
        ))
    assert exc.value.code == "directory_name_taken"

    foreign = await _directory(session, other, name="foreign")
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(DirectoryCreateInput(
            project_id=project.id, parent_id=foreign.id, name="x",
        ))
    assert exc.value.code == "invalid_directory_parent"


async def test_directory_update_renames_moves_and_audits(session):
    user = await _user(session, "update")
    project = await _project(session, user)
    directory = await _directory(session, project, name="old")
    parent = await _directory(session, project, name="parent")
    definition = _definition(build_registry(session, user), "directory.update")

    out = await definition.executor(DirectoryUpdateInput(
        directory_id=directory.id, name="new", parent_id=parent.id,
    ))

    await session.refresh(directory)
    assert out["name"] == "new" and out["parent_id"] == parent.id
    assert directory.name == "new" and directory.parent_id == parent.id
    log = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "directory",
            AuditLog.action == "update",
            AuditLog.resource_id == directory.id,
        )
    )).scalars().first()
    assert log is not None


async def test_directory_update_rejects_cycle_and_sibling_duplicate(session):
    user = await _user(session, "cycle")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    child = await _directory(session, project, name="child", parent_id=root.id)
    definition = _definition(build_registry(session, user), "directory.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(DirectoryUpdateInput(
            directory_id=root.id, parent_id=child.id,
        ))
    assert exc.value.code == "invalid_directory_parent"

    sibling = await _directory(session, project, name="sibling")
    await _directory(session, project, name="taken", parent_id=root.id)
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(DirectoryUpdateInput(
            directory_id=sibling.id, parent_id=root.id, name="taken",
        ))
    assert exc.value.code == "directory_name_taken"


# ---------------------------------------------------------------------------
# directory.delete：影响快照 + 执行
# ---------------------------------------------------------------------------


async def test_directory_delete_executes_tree_and_audits(session):
    user = await _user(session, "del")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    child = await _directory(session, project, name="child", parent_id=root.id)
    api = await _api(session, project, directory_id=child.id)
    example = await _example(session, api)
    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )

    impact = await _approve_delete(session, user, task, step)
    assert impact["target_type"] == "directory"
    assert impact["target_ids"] == [root.id]
    assert impact["summary"]["directory_count"] == 2
    assert impact["summary"]["api_count"] == 1
    assert impact["summary"]["example_count"] == 1

    result = await execute_delete_step(
        session, task=task, user=user, step=step,
        input=DirectoryDeleteInput(directory_id=root.id),
    )

    assert result["deleted"] is True
    for model, pk in ((Directory, root.id), (Directory, child.id),
                      (Api, api.id), (ApiExample, example.id)):
        assert await session.get(model, pk) is None
    log = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "directory",
            AuditLog.action == "delete",
        )
    )).scalars().first()
    assert log is not None and log.project_id == project.id


async def test_directory_delete_rejects_changed_impact_with_zero_delete(session):
    user = await _user(session, "del-drift")
    project = await _project(session, user)
    root = await _directory(session, project, name="root")
    task, step = await _task_with_delete(
        session, user, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)
    await _api(session, project, directory_id=root.id)

    with pytest.raises(WorkflowError) as exc:
        await execute_delete_step(
            session, task=task, user=user, step=step,
            input=DirectoryDeleteInput(directory_id=root.id),
        )
    assert exc.value.code == "delete_impact_changed"
    assert await session.get(Directory, root.id) is not None


# ---------------------------------------------------------------------------
# api_example.delete：影响快照 + 执行
# ---------------------------------------------------------------------------


async def test_example_delete_executes_and_audits(session):
    user = await _user(session, "exdel")
    project = await _project(session, user)
    api = await _api(session, project)
    example = await _example(session, api)
    task, step = await _task_with_delete(
        session, user, tool="api_example.delete",
        input={"example_id": example.id}, project_id=project.id,
    )

    impact = await _approve_delete(session, user, task, step)
    assert impact["target_type"] == "example"
    assert impact["summary"]["example_count"] == 1

    result = await execute_delete_step(
        session, task=task, user=user, step=step,
        input=ExampleDeleteInput(example_id=example.id),
    )

    assert result["deleted"] is True
    assert await session.get(ApiExample, example.id) is None
    assert await session.get(Api, api.id) is not None
    log = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "example",
            AuditLog.action == "delete",
        )
    )).scalars().first()
    assert log is not None and log.project_id == project.id


async def test_example_delete_rejects_new_comment_after_approval(session):
    user = await _user(session, "exdel-drift")
    project = await _project(session, user)
    api = await _api(session, project)
    example = await _example(session, api)
    task, step = await _task_with_delete(
        session, user, tool="api_example.delete",
        input={"example_id": example.id}, project_id=project.id,
    )
    await _approve_delete(session, user, task, step)
    session.add(Comment(
        project_id=project.id, example_id=example.id, body="审批后新增",
    ))
    await session.flush()

    with pytest.raises(WorkflowError) as exc:
        await execute_delete_step(
            session, task=task, user=user, step=step,
            input=ExampleDeleteInput(example_id=example.id),
        )
    assert exc.value.code == "delete_impact_changed"
    assert await session.get(ApiExample, example.id) is not None


# ---------------------------------------------------------------------------
# 注册面
# ---------------------------------------------------------------------------


async def test_directory_and_example_delete_hidden_from_initial_planner(session):
    user = await _user(session, "manifest")
    registry = build_registry(session, user)
    initial = {item["name"] for item in registry.model_manifest()}
    assert "directory.delete" not in initial
    assert "api_example.delete" not in initial
    replan = {
        item["name"] for item in
        registry.model_manifest(include_replan_only=True)
    }
    assert {"directory.delete", "api_example.delete"} <= replan
    assert {
        "directory.create", "directory.update",
    } <= {item["name"] for item in registry.model_manifest()}


# ---------------------------------------------------------------------------
# 权限负向：viewer 只读，四个工具都必须拒绝
# ---------------------------------------------------------------------------


async def _viewer(session, project: Project, tag: str) -> User:
    viewer = await _user(session, tag)
    session.add(ProjectMember(
        project_id=project.id, user_id=viewer.id, role="viewer",
    ))
    await session.flush()
    return viewer


async def test_directory_create_and_update_reject_viewer_member(session):
    owner = await _user(session, "view-owner")
    project = await _project(session, owner)
    root = await _directory(session, project, name="root")
    viewer = await _viewer(session, project, "view-write")
    registry = build_registry(session, viewer)

    with pytest.raises(WorkflowError) as exc:
        await registry.get("directory.create").executor(
            DirectoryCreateInput(project_id=project.id, name="越权目录"),
        )
    assert exc.value.code == "project_write_forbidden"
    with pytest.raises(WorkflowError) as exc:
        await registry.get("directory.update").executor(
            DirectoryUpdateInput(directory_id=root.id, name="越权改名"),
        )
    assert exc.value.code == "project_write_forbidden"
    # 零写入：目录名未变，也没有多出同项目目录。
    await session.refresh(root)
    assert root.name == "root"
    created = (await session.execute(
        select(Directory).where(
            Directory.project_id == project.id,
            Directory.name == "越权目录",
        )
    )).scalars().all()
    assert created == []


async def test_directory_delete_rejects_viewer_member(session):
    owner = await _user(session, "view-del-owner")
    project = await _project(session, owner)
    root = await _directory(session, project, name="root")
    viewer = await _viewer(session, project, "view-del")
    task, step = await _task_with_delete(
        session, viewer, tool="directory.delete",
        input={"directory_id": root.id}, project_id=project.id,
    )

    with pytest.raises(WorkflowError) as exc:
        await step_delete_impact(session, task=task, step=step)
    # 归属门对外不泄露存在性：不可写与不存在同码。
    assert exc.value.code == "delete_target_not_found"
    assert await session.get(Directory, root.id) is not None


async def test_example_delete_rejects_viewer_member(session):
    owner = await _user(session, "view-exdel-owner")
    project = await _project(session, owner)
    api = await _api(session, project)
    example = await _example(session, api)
    viewer = await _viewer(session, project, "view-exdel")
    task, step = await _task_with_delete(
        session, viewer, tool="api_example.delete",
        input={"example_id": example.id}, project_id=project.id,
    )

    with pytest.raises(WorkflowError) as exc:
        await step_delete_impact(session, task=task, step=step)
    assert exc.value.code == "delete_target_not_found"
    assert await session.get(ApiExample, example.id) is not None
