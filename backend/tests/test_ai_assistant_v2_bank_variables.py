"""V2 数据银行变量工具：bank_variable.create / update / delete。

对应 2026-11-04 需求：全局变量应能由 AI 新增/修改/删除。

对抗性要点：
- scope↔api_id 与槽位查重走 services/bank_variables（与 UI 同一道闸）：
  interface 必须带本项目 api；global 不得带 api；同槽同名才冲突。
- 变量值可能含 token/口令：返回值不回显、审计快照不落值、planner 清单不含值。
- 删除是 per_action：授权端点拒绝预授权，执行端点不查会话级授权，只认
  逐步 approval digest（D8：删除授权永不落库）。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select

from app.main import app
from app.models.ai_conversation import AIConversation
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.planner import build_planner_messages
from app.services.ai_assistant.v2.tools import (
    BankVariableCreateInput,
    BankVariableDeleteInput,
    BankVariableUpdateInput,
    build_registry,
)
from app.services.ai_assistant.v2.workflow import (
    WorkflowError, create_task, task_steps,
)


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _open_permissions(session, user: User) -> None:
    """Task 5 基线保护：默认四项全关后，执行成功类用例需显式开启开关。"""
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )


async def _seed(session, *, code: str = "v2vars"):
    user = User(username=f"u-{code}", password_hash="x", is_admin=True)
    session.add(user)
    await session.flush()
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.flush()
    api = Api(project_id=project.id, method="GET", path="/hello", name="hello")
    session.add(api)
    await session.flush()
    return user, project, api


def _definition(registry, name: str):
    definition = registry.get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


async def _make_var(session, project, name, *, scope="global", api_id=None,
                    value="v") -> BankVariable:
    row = BankVariable(
        project_id=project.id, name=name, value=value,
        scope=scope, api_id=api_id,
    )
    session.add(row)
    await session.flush()
    return row


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------


async def test_create_global_variable_persists_and_hides_value_from_audit(session):
    user, project, api = await _seed(session)
    definition = _definition(build_registry(session, user), "bank_variable.create")

    out = await definition.executor(BankVariableCreateInput(
        project_id=project.id, name="api_token", value="s3cret-token",
        description="调用用",
    ))

    assert out["scope"] == "global"
    assert out["api_id"] is None
    row = await session.get(BankVariable, out["id"])
    assert row is not None
    assert row.value == "s3cret-token"
    assert row.source == "手动"
    audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "bank_variable",
            AuditLog.resource_id == row.id,
            AuditLog.action == "create",
        )
    )).scalars().first()
    assert audit is not None
    snapshot = json.dumps(
        {"before": audit.snapshot_before, "after": audit.snapshot_after},
        ensure_ascii=False,
    )
    assert "s3cret-token" not in snapshot


async def test_create_interface_variable_requires_project_api(session):
    user, project, api = await _seed(session)
    other = Project(code="v2vars-other", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    foreign_api = Api(project_id=other.id, method="GET", path="/foreign", name="f")
    session.add(foreign_api)
    await session.flush()
    definition = _definition(build_registry(session, user), "bank_variable.create")

    ok = await definition.executor(BankVariableCreateInput(
        project_id=project.id, name="itok", value="v",
        scope="interface", api_id=api.id,
    ))
    assert ok["scope"] == "interface"
    assert ok["api_id"] == api.id

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableCreateInput(
            project_id=project.id, name="itok2", value="v",
            scope="interface", api_id=foreign_api.id,
        ))
    assert exc.value.code == "api_not_in_project"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableCreateInput(
            project_id=project.id, name="itok3", value="v",
            scope="interface",
        ))
    assert exc.value.code == "interface_needs_api"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableCreateInput(
            project_id=project.id, name="gtok", value="v",
            scope="global", api_id=api.id,
        ))
    assert exc.value.code == "scope_rejects_api"


async def test_create_variable_slot_conflict_only_within_same_slot(session):
    user, project, api = await _seed(session)
    definition = _definition(build_registry(session, user), "bank_variable.create")

    await definition.executor(BankVariableCreateInput(
        project_id=project.id, name="tok", value="global-value",
    ))
    # 同名不同槽（接口级）合法
    await definition.executor(BankVariableCreateInput(
        project_id=project.id, name="tok", value="iface-value",
        scope="interface", api_id=api.id,
    ))
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableCreateInput(
            project_id=project.id, name="tok", value="dup",
        ))
    assert exc.value.code == "variable_exists"


async def test_create_variable_rejects_oversize_and_unencodable_values(session):
    user, project, api = await _seed(session)
    definition = _definition(build_registry(session, user), "bank_variable.create")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableCreateInput(
            project_id=project.id, name="big", value="汉" * 30_000,
        ))
    assert exc.value.code == "value_too_large"

    with pytest.raises(ValidationError):
        # 孤立代理在 V2 输入契约就被 pydantic 拒掉（值类型是纯 str，不经
        # step_output 解析）；工具里的 value_unencodable 是纵深防御。
        BankVariableCreateInput(
            project_id=project.id, name="bad", value="\ud800",
        )


def test_variable_input_contracts_forbid_unknown_fields_and_bad_names():
    with pytest.raises(ValidationError):
        BankVariableCreateInput(
            project_id=1, name="bad name", value="v",
        )
    with pytest.raises(ValidationError):
        BankVariableCreateInput(
            project_id=1, name="ok", value="v", source="手动",
        )


# ---------------------------------------------------------------------------
# update
# ---------------------------------------------------------------------------


async def test_update_variable_value_and_rename(session):
    user, project, api = await _seed(session)
    var = await _make_var(session, project, "old", value="v1")
    definition = _definition(build_registry(session, user), "bank_variable.update")

    out = await definition.executor(BankVariableUpdateInput(
        project_id=project.id, var_id=var.id,
        name="new", value="v2", description="改了",
    ))

    assert out["name"] == "new"
    await session.refresh(var)
    assert var.name == "new"
    assert var.value == "v2"
    assert var.description == "改了"


async def test_update_variable_scope_transitions(session):
    user, project, api = await _seed(session)
    var = await _make_var(session, project, "tok", value="v")
    definition = _definition(build_registry(session, user), "bank_variable.update")

    # global → interface（带本项目 api）
    out = await definition.executor(BankVariableUpdateInput(
        project_id=project.id, var_id=var.id,
        scope="interface", api_id=api.id,
    ))
    assert out["scope"] == "interface"
    assert out["api_id"] == api.id

    # interface → global（不传 api_id，槽位自动搬回 0）
    out = await definition.executor(BankVariableUpdateInput(
        project_id=project.id, var_id=var.id, scope="global",
    ))
    assert out["scope"] == "global"
    assert out["api_id"] is None
    await session.refresh(var)
    assert var.api_id is None

    # global 显式带 api_id → 非法
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableUpdateInput(
            project_id=project.id, var_id=var.id, api_id=api.id,
        ))
    assert exc.value.code == "scope_rejects_api"


async def test_update_variable_rejects_cross_project_and_slot_conflict(session):
    user, project, api = await _seed(session)
    other = Project(code="v2vars-o2", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    foreign = await _make_var(session, other, "tok", value="x")
    definition = _definition(build_registry(session, user), "bank_variable.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableUpdateInput(
            project_id=project.id, var_id=foreign.id, value="y",
        ))
    assert exc.value.code == "variable_not_found"

    await _make_var(session, project, "taken", value="a")
    mine = await _make_var(session, project, "mine", value="b")
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankVariableUpdateInput(
            project_id=project.id, var_id=mine.id, name="taken",
        ))
    assert exc.value.code == "variable_exists"


# ---------------------------------------------------------------------------
# delete（per_action：不落授权）
# ---------------------------------------------------------------------------


async def test_delete_variable_removes_row_and_audits_metadata_only(session):
    user, project, api = await _seed(session)
    var = await _make_var(session, project, "gone", value="s3cret")
    var_id = var.id
    definition = _definition(build_registry(session, user), "bank_variable.delete")

    out = await definition.executor(BankVariableDeleteInput(
        project_id=project.id, var_id=var_id,
    ))

    assert out == {"id": var_id, "deleted": True}
    # Core 查询绕开 identity map：持有 var 强引用时 session.get() 会回缓存对象。
    assert (await session.execute(
        select(BankVariable.id).where(BankVariable.id == var_id)
    )).first() is None
    audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "bank_variable",
            AuditLog.resource_id == var_id,
            AuditLog.action == "delete",
        )
    )).scalars().first()
    assert audit is not None
    assert "s3cret" not in json.dumps(audit.snapshot_before, ensure_ascii=False)


def test_registry_delete_tool_uses_per_action_not_conversation_grant():
    registry = build_registry(None, None)
    delete = _definition(registry, "bank_variable.delete")
    assert delete.action == "delete"
    assert delete.grant_mode == "per_action"
    assert delete.grant_action is None
    assert delete.capability == "delete"
    create = _definition(registry, "bank_variable.create")
    update = _definition(registry, "bank_variable.update")
    assert create.capability == "variables"
    assert create.grant_action == "create"
    assert update.capability == "variables"
    assert update.grant_action == "update"


async def test_v2_delete_task_runs_with_per_step_approval_only(session):
    """删除任务：grant 端点拒绝预授权，approve 后 run 才真正删除。"""
    user, project, api = await _seed(session)
    await _open_permissions(session, user)
    var = await _make_var(session, project, "gone", value="v")
    var_id = var.id
    conversation = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="删变量",
    )
    session.add(conversation)
    await session.flush()
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "删除无用变量",
        "summary": "删除变量 gone",
        "steps": [{
            "step_id": "delete_var",
            "tool": "bank_variable.delete",
            "title": "删除变量",
            "preview": "删除变量 gone（值不再可用）",
            "input": {"project_id": project.id, "var_id": var_id},
        }],
        "clarifications": [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=conversation.id,
        project_id=project.id, plan=plan, request_text="把 gone 变量删掉",
    )
    headers = _bearer(user.username)
    async with _client() as client:
        detail = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        digest = detail["steps"][0]["approval_digest"]
        assert digest

        # 未授权、未确认时 run 不执行删除
        ran = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/run", headers=headers,
        )
        assert ran.status_code == 200, ran.text
        assert ran.json()["steps"][0]["status"] == "awaiting_approval"
        assert await session.get(BankVariable, var_id) is not None

        # 删除不接受会话级预授权
        granted = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/delete_var/grant",
            headers=headers,
        )
        assert granted.status_code == 400, granted.text

        approved = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/delete_var/approve",
            headers=headers, json={"digest": digest},
        )
        assert approved.status_code == 200, approved.text
        ran = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/run", headers=headers,
        )
        assert ran.status_code == 200, ran.text
        assert ran.json()["steps"][0]["status"] == "completed", ran.text

    # Core 查询绕开 identity map：持有 var 强引用时 session.get() 会回缓存对象。
    assert (await session.execute(
        select(BankVariable.id).where(BankVariable.id == var_id)
    )).first() is None


async def test_v2_create_variable_task_uses_variables_grant(session):
    user, project, api = await _seed(session)
    await _open_permissions(session, user)
    conversation = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="建变量",
    )
    session.add(conversation)
    await session.flush()
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "新建全局变量",
        "summary": "新建全局变量 token",
        "steps": [{
            "step_id": "create_var",
            "tool": "bank_variable.create",
            "title": "新建全局变量",
            "preview": "新建项目级变量 token",
            "input": {
                "project_id": project.id, "name": "token", "value": "u-value",
            },
        }],
        "clarifications": [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=conversation.id,
        project_id=project.id, plan=plan, request_text="新建全局变量 token",
    )
    headers = _bearer(user.username)
    async with _client() as client:
        detail = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        digest = detail["steps"][0]["approval_digest"]
        granted = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/create_var/grant",
            headers=headers,
        )
        assert granted.status_code == 200, granted.text
        approved = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/create_var/approve",
            headers=headers, json={"digest": digest},
        )
        assert approved.status_code == 200, approved.text
        ran = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/run", headers=headers,
        )
        assert ran.status_code == 200, ran.text
        assert ran.json()["steps"][0]["status"] == "completed", ran.text

    steps = {s.step_key: s for s in await task_steps(session, task_id=task.id)}
    var_id = steps["create_var"].output_json["id"]
    row = await session.get(BankVariable, var_id)
    assert row is not None
    assert row.value == "u-value"


# ---------------------------------------------------------------------------
# planner 资源清单
# ---------------------------------------------------------------------------


def _planner_context(messages) -> dict:
    return json.loads(messages[1]["content"].split("\n", 1)[1])["page_context"]


def test_planner_receives_variable_metadata_without_values():
    messages = build_planner_messages(
        request="把全局变量 token 改个值",
        context={"project_id": 2},
        registry=build_registry(None, None),
        resources={"variables": [
            {"id": 7, "name": "token", "scope": "global", "api_id": None},
        ]},
    )
    variables = _planner_context(messages)["project_resources"]["variables"]
    assert variables == [
        {"id": 7, "name": "token", "scope": "global", "api_id": None},
    ]
    assert "value" not in variables[0]


async def test_update_interface_variable_keeps_api_when_not_provided(session):
    """只改值的编辑不能把接口级变量误判成「摘掉接口」。

    判据是 model_fields_set（用户真传了什么），不是字段默认值：把所有
    未传字段都当改动，会让 api_id 的默认 None 触发 interface_needs_api。
    """
    user, project, api = await _seed(session)
    var = await _make_var(
        session, project, "itok", scope="interface", api_id=api.id, value="v1",
    )
    definition = _definition(build_registry(session, user), "bank_variable.update")

    out = await definition.executor(BankVariableUpdateInput(
        project_id=project.id, var_id=var.id, value="v2",
    ))

    assert out["scope"] == "interface"
    assert out["api_id"] == api.id
    await session.refresh(var)
    assert var.value == "v2"
    assert var.api_id == api.id
