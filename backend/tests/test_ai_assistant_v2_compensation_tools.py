"""补偿 update 工具（Task 10）。

用户 2026-11-07 裁决：project.update 只允许 owner 或全局管理员；
项目管理员（ProjectMember.role == "admin"）不放开。update 工具只对重排
prompt 暴露，初始 planner manifest 不得出现删除/修改类工具。

审计口径：bank_variable 只记「值是否变过」，绝不落密钥值。
"""
from __future__ import annotations

import json
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text

from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.v2 import tools as tools_module
from app.services.ai_assistant.v2.planner import build_replan_messages
from app.services.ai_assistant.v2.tool_forms import build_step_form
from app.services.ai_assistant.v2.tools import (
    ApiUpdateInput,
    ProjectCreateInput,
    ProjectUpdateInput,
    TemplateUpdateInput,
    build_registry,
)
from app.services.ai_assistant.v2.workflow import WorkflowError


async def _user(session, username: str, *, is_admin: bool = False) -> User:
    user = User(username=username, password_hash="x", is_admin=is_admin)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _project(session, owner: User) -> Project:
    project = Project(
        code=f"cmp-{uuid.uuid4().hex[:8]}", name="补偿项目", owner_id=owner.id,
    )
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def _api(session, project: Project, *, path: str = "/ping") -> Api:
    api = Api(project_id=project.id, method="GET", path=path, name="Ping")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _example(session, api: Api) -> ApiExample:
    example = ApiExample(
        api_id=api.id, name="默认响应", status_code=200,
        response_format="json", response_body='{"ok": true}',
    )
    session.add(example)
    await session.commit()
    await session.refresh(example)
    return example


async def test_member_cannot_update_project(session):
    owner = await _user(session, "cmp-owner")
    member = await _user(session, "cmp-member")
    project = await _project(session, owner)
    session.add(ProjectMember(project_id=project.id, user_id=member.id, role="member"))
    await session.commit()
    registry = build_registry(session, member)

    with pytest.raises(WorkflowError) as exc:
        await registry.get("project.update").executor(
            ProjectUpdateInput(project_id=project.id, name="改名"),
        )
    assert exc.value.code == "project_write_forbidden"
    await session.refresh(project)
    assert project.name == "补偿项目"


async def test_project_admin_member_cannot_update(session):
    owner = await _user(session, "cmp-owner2")
    admin_member = await _user(session, "cmp-admin-member")
    project = await _project(session, owner)
    session.add(ProjectMember(
        project_id=project.id, user_id=admin_member.id, role="admin",
    ))
    await session.commit()
    registry = build_registry(session, admin_member)

    with pytest.raises(WorkflowError) as exc:
        await registry.get("project.update").executor(
            ProjectUpdateInput(project_id=project.id, description="项目管理员改"),
        )
    assert exc.value.code == "project_write_forbidden"


async def test_owner_can_update_project(session):
    owner = await _user(session, "cmp-owner3")
    project = await _project(session, owner)
    registry = build_registry(session, owner)

    result = await registry.get("project.update").executor(
        ProjectUpdateInput(
            project_id=project.id, name="新名字", is_public=True,
        ),
    )

    await session.refresh(project)
    assert project.name == "新名字"
    assert project.is_public is True
    assert result["id"] == project.id


async def test_global_admin_can_update_project(session):
    owner = await _user(session, "cmp-owner4")
    admin = await _user(session, "cmp-global-admin", is_admin=True)
    project = await _project(session, owner)
    registry = build_registry(session, admin)

    await registry.get("project.update").executor(
        ProjectUpdateInput(project_id=project.id, name="管理员改名"),
    )

    await session.refresh(project)
    assert project.name == "管理员改名"


async def test_project_update_cannot_change_code():
    with pytest.raises(ValidationError):
        ProjectUpdateInput(project_id=1, code="new-code")


async def test_project_update_ignores_legacy_base_path(session):
    """base_path 已下线：旧任务 plan 里残留的值不报错、不落库、不影响其他字段。"""
    owner = await _user(session, "cmp-bp-legacy")
    project = await _project(session, owner)
    registry = build_registry(session, owner)

    data = ProjectUpdateInput(
        project_id=project.id, name="改名", base_path="/legacy",
    )
    assert "base_path" not in data.model_fields_set
    await registry.get("project.update").executor(data)

    await session.refresh(project)
    assert project.name == "改名"


async def test_project_create_ignores_legacy_base_path(session):
    owner = await _user(session, "cmp-bp-legacy-create")
    registry = build_registry(session, owner)

    data = ProjectCreateInput(
        code="cmp-bp-new", name="New", base_path="/legacy",
    )
    assert "base_path" not in data.model_fields_set
    result = await registry.get("project.create").executor(data)
    assert result["code"] == "cmp-bp-new"


async def test_project_create_rejects_actor_deleted_mid_request(session):
    """project.create 的 requires_project=False：Authorize 不刷新身份。

    请求开始后被删除的用户不能用旧快照写出 owner 指向不存在用户的孤儿
    项目（零外键库不报错，Round 6 P1-1 同族）。
    """
    user = await _user(session, "cmp-created-by-gone")
    registry = build_registry(session, user)
    await session.execute(
        text("DELETE FROM simmock_users WHERE id = :uid"), {"uid": user.id},
    )

    with pytest.raises(WorkflowError) as excinfo:
        await registry.get("project.create").executor(
            ProjectCreateInput(code="cmp-gone", name="Gone"),
        )
    assert excinfo.value.code == "project_write_forbidden"


async def test_project_create_rejects_duplicate_code_without_side_effects(session):
    owner = await _user(session, "cmp-duplicate-create")
    existing = Project(
        code="cmp-duplicate", name="Existing", owner_id=owner.id,
    )
    session.add(existing)
    await session.flush()
    session.add(AuditLog(
        project_id=existing.id, user_id=owner.id, username=owner.username,
        action="create", resource_type="project", resource_id=existing.id,
        resource_name=existing.name,
        snapshot_after={"code": existing.code, "name": existing.name},
    ))
    await session.commit()

    # 读取列快照，避免复用 identity map 中的旧项目对象。
    project_rows = select(Project.__table__)
    audit_rows = select(AuditLog.__table__)
    project_before = (await session.execute(project_rows)).one()
    assert (project_before.id, project_before.code, project_before.name,
            project_before.owner_id) == (existing.id, "cmp-duplicate", "Existing", owner.id)
    audit_before = (await session.execute(audit_rows)).one()

    registry = build_registry(session, owner)
    with pytest.raises(ValueError, match=r"^project_code_exists$"):
        await registry.get("project.create").executor(
            ProjectCreateInput(code="cmp-duplicate", name="Second"),
        )

    assert (await session.execute(project_rows)).all() == [project_before]
    assert (await session.execute(audit_rows)).all() == [audit_before]


async def test_update_inputs_require_a_changed_field():
    with pytest.raises(ValidationError):
        ProjectUpdateInput(project_id=1)
    with pytest.raises(ValidationError):
        ApiUpdateInput(api_id=1)
    with pytest.raises(ValidationError):
        TemplateUpdateInput(api_id=1, example_id=2)


async def test_update_form_only_exposes_editable_fields():
    project_fields = [
        item["name"] for item in
        build_step_form("project.update", {"project_id": 1})["fields"]
    ]
    assert "code" not in project_fields
    assert project_fields == ["name", "description", "is_public"]

    api_fields = [
        item["name"] for item in
        build_step_form("api.update", {"api_id": 1})["fields"]
    ]
    assert set(api_fields) == {
        "method", "path", "name", "description", "match_type",
    }

    example_fields = [
        item["name"] for item in
        build_step_form("api_example.update", {"api_id": 1, "example_id": 2})["fields"]
    ]
    assert set(example_fields) == {
        "name", "status_code", "response_format", "response_body",
    }


async def test_update_tools_are_in_initial_planner(session):
    """2026-11-07 裁决反转：update 三兄弟进初始 manifest。

    「把这个 error 响应改具体一点」此前只能规划成 api_example.create，
    planner 还被迫编一个澄清问题（task 15 实例）。修改类意图必须一开始
    就有对应工具。删除两兄弟维持 replan-only：初始计划带删除体验与
    安全都差，走重排评估才给。
    """
    user = await _user(session, "cmp-manifest")
    registry = build_registry(session, user)

    initial = {tool["name"] for tool in registry.model_manifest()}
    assert {"project.update", "api.update", "api_example.update"} <= initial
    # 删除工具不在初始 manifest：补偿删除仍只对重排暴露。
    deletes = {item["name"] for item in registry.model_manifest()}
    assert "project.delete" not in deletes
    assert "api.delete" not in deletes
    replan = {
        tool["name"] for tool in registry.model_manifest(include_replan_only=True)
    }
    assert {"project.delete", "api.delete"} <= replan


async def test_replan_prompt_exposes_compensation_tools(session):
    user = await _user(session, "cmp-replan-prompt")
    registry = build_registry(session, user)

    messages = build_replan_messages(
        context={
            "mode": "single",
            "feedback": "项目名写错了，改成 test02",
            "goal": "建项目",
            "current_plan": [],
            "target": {"step_id": "a"},
            "completed_steps": [],
            "downstream_steps": [],
        },
        registry=registry,
    )

    payload = json.loads(messages[-1]["content"].split("\n", 1)[1])
    names = {item["name"] for item in payload["available_tools"]}
    assert {"project.update", "api.update", "api_example.update"} <= names


async def test_update_api_changes_fields(session):
    owner = await _user(session, "cmp-api-owner")
    project = await _project(session, owner)
    api = await _api(session, project)
    registry = build_registry(session, owner)

    result = await registry.get("api.update").executor(
        ApiUpdateInput(api_id=api.id, name="Ping V2", match_type="contains"),
    )

    await session.refresh(api)
    assert api.name == "Ping V2"
    assert api.match_type == "contains"
    assert result["id"] == api.id


async def test_update_example_records_version(session):
    owner = await _user(session, "cmp-example-owner")
    project = await _project(session, owner)
    api = await _api(session, project)
    example = await _example(session, api)
    registry = build_registry(session, owner)

    await registry.get("api_example.update").executor(
        TemplateUpdateInput(
            api_id=api.id, example_id=example.id,
            response_body='{"ok": false}',
        ),
    )

    await session.refresh(example)
    assert example.response_body == '{"ok": false}'
    versions = (await session.execute(
        select(ExampleVersion).where(ExampleVersion.example_id == example.id)
    )).scalars().all()
    assert any(item.source == "ai_apply" for item in versions)


async def test_update_example_rejects_foreign_api(session):
    owner = await _user(session, "cmp-example-foreign")
    project = await _project(session, owner)
    api_a = await _api(session, project, path="/a")
    api_b = await _api(session, project, path="/b")
    example = await _example(session, api_a)
    registry = build_registry(session, owner)

    with pytest.raises(WorkflowError) as exc:
        await registry.get("api_example.update").executor(
            TemplateUpdateInput(api_id=api_b.id, example_id=example.id, name="x"),
        )
    assert exc.value.code == "example_not_in_api"


async def test_update_example_rejects_oversized_body(session):
    from app.schemas.example import MAX_RESPONSE_BODY_CHARS

    owner = await _user(session, "cmp-example-large")
    project = await _project(session, owner)
    api = await _api(session, project)
    example = await _example(session, api)
    registry = build_registry(session, owner)

    with pytest.raises(WorkflowError) as exc:
        await registry.get("api_example.update").executor(
            TemplateUpdateInput(
                api_id=api.id, example_id=example.id,
                response_body="x" * (MAX_RESPONSE_BODY_CHARS + 1),
            ),
        )
    assert exc.value.code == "response_body_too_large"


async def test_update_example_rejects_invalid_json_body(session):
    owner = await _user(session, "cmp-example-badjson")
    project = await _project(session, owner)
    api = await _api(session, project)
    example = await _example(session, api)
    registry = build_registry(session, owner)

    with pytest.raises(WorkflowError) as exc:
        await registry.get("api_example.update").executor(
            TemplateUpdateInput(
                api_id=api.id, example_id=example.id,
                response_body="{not json",
            ),
        )
    assert exc.value.code == "invalid_response_body"


async def test_audit_does_not_store_secret_value(session, monkeypatch):
    owner = await _user(session, "cmp-audit-owner")
    project = await _project(session, owner)
    var = BankVariable(project_id=project.id, name="secret_var", value="old-secret")
    session.add(var)
    await session.commit()
    await session.refresh(var)
    captured: list[dict] = []

    async def fake_audit(session_arg, **kwargs):
        captured.append(kwargs)

    monkeypatch.setattr(tools_module, "write_audit", fake_audit)
    registry = build_registry(session, owner)

    await registry.get("bank_variable.update").executor(
        tools_module.BankVariableUpdateInput(
            project_id=project.id, var_id=var.id, value="new-secret-value",
        ),
    )

    assert captured
    payload = captured[-1]
    assert payload["snapshot_after"]["value_changed"] is True
    assert "value" not in payload["snapshot_after"]
    assert "new-secret-value" not in repr(payload)
    assert "old-secret" not in repr(payload)


async def test_initial_plan_with_update_tool_passes_review(session):
    """review 不按 enabled_for_initial_plan 过滤：update 步骤在初始计划
    里就是一等公民（2026-11-07 裁决）。manifest 放开后若 review 层另有
    一份 replan-only 白名单，本测试会红。"""
    owner = await _user(session, "cmp-review-update")
    project = await _project(session, owner)
    api = await _api(session, project)
    from app.services.ai_assistant.v2.contracts import TaskPlan

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "改接口名",
        "summary": "把 /ping 的显示名改掉",
        "steps": [{
            "step_id": "rename_api",
            "tool": "api.update",
            "title": "改接口名",
            "input": {"api_id": api.id, "name": "Pong"},
            "depends_on": [],
        }],
    })
    registry = build_registry(session, owner)
    review = registry.review(plan)
    assert not review.blocking_errors, review.blocking_errors
