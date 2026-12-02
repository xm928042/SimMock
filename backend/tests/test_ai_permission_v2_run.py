"""Task 5：V2 run / approve / grant 权限预检与 blocked 重试（真 HTTP + 真 DB）。

口径：
- run 的权限预检必须在 ready 选择阶段、租约与 attempts 自增之前；被拒步骤
  ``blocked + ai_permission_denied``，任务 blocked，目标表零写入。
- 重新开启后 retry 可恢复；其它 blocked 错误码不得被 retry 吞掉。
- approve / grant 在路由层显式读服务端快照；管理员不豁免；项目 RBAC 与
  操作权限是两层门，开关全开也不能越权写别人的项目。
- ``permissions=None`` 等价全关，并留下不含请求体的 warning。
"""
from __future__ import annotations

import logging

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIConversation
from app.models.ai_workflow import AIWorkflowStep
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.authorize import authorize_grant
from app.services.ai_assistant.permissions import UserAIPermissions, set_permissions
from app.services.ai_assistant.v2.contracts import StrictContract, TaskPlan
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    approve_step,
    create_task,
    execute_next_step,
    retry_failed_step,
    step_digest,
)

ALL_OPEN = UserAIPermissions(True, True, True, True)
ALL_CLOSED = UserAIPermissions(False, False, False, False)


def _perms(**flags: bool) -> UserAIPermissions:
    return UserAIPermissions(**flags)


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def _plan(tool: str, step_input: dict, *, step_id: str = "s1") -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "权限预检", "summary": "权限预检",
        "steps": [{
            "step_id": step_id, "tool": tool, "title": "执行一步",
            "input": step_input, "depends_on": [],
        }],
        "clarifications": [],
    })


async def _user(session, username: str = "perm-run", *, is_admin: bool = True) -> User:
    user = User(username=username, password_hash="x", is_admin=is_admin)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _conversation(session, user: User) -> AIConversation:
    conversation = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="权限任务",
    )
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return conversation


async def step_row(session, task_id: int, key: str = "s1") -> AIWorkflowStep:
    return (await session.execute(select(AIWorkflowStep).where(
        AIWorkflowStep.task_id == task_id, AIWorkflowStep.step_key == key,
    ))).scalar_one()


async def project_count(session, code: str) -> int:
    return len((await session.execute(
        select(Project.id).where(Project.code == code))).scalars().all())


async def _task(
    session, user: User, tool: str, step_input: dict, *,
    project_id: int | None = None, conversation_id: int | None = None,
) -> object:
    return await create_task(
        session, user_id=user.id, conversation_id=conversation_id,
        project_id=project_id, plan=_plan(tool, step_input),
        request_text="权限预检",
    )


async def _approve(session, user: User, task, *, registry=None, key: str = "s1"):
    registry = registry or build_registry(session, user)
    step = await step_row(session, task.id, key)
    digest_kwargs = {}
    definition = registry.get(step.tool_name)
    if definition is not None and definition.requires_impact:
        from app.services.ai_assistant.v2.delete_tools import step_delete_impact

        impact = await step_delete_impact(session, task=task, step=step)
        digest_kwargs["impact_digest"] = impact["impact_digest"]
    await approve_step(
        session, task_id=task.id, step_key=key, user_id=user.id,
        digest=step_digest(task, step, **digest_kwargs),
        input_patch=None, revision=None, registry=registry,
    )


async def _run_direct(session, user: User, task, permissions):
    registry = build_registry(session, user)

    async def _allow(*_args) -> None:
        return None

    return await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="t5-worker",
        registry=registry, authorize=_allow, permissions=permissions,
    )


async def _seed_task(session, user: User, conversation: AIConversation):
    """已批准、可执行的 project.create 任务；会话授权与开关都就位。"""
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    task = await _task(
        session, user, "project.create",
        {"code": "probe", "name": "probe"},
        conversation_id=conversation.id,
    )
    await authorize_grant(
        session, user_id=user.id, conversation_id=conversation.id,
        project_id=None, capability="project", action="create",
    )
    await session.commit()
    await _approve(session, user, task)
    return task


# ---------------------------------------------------------------------------
# 主路径：拒绝 → 重新开启 → retry → 恰好写入 1 行
# ---------------------------------------------------------------------------


async def test_run_denied_then_reenabled_retry_writes_once(session):
    user = await _user(session)
    conversation = await _conversation(session, user)
    task = await _seed_task(session, user, conversation)
    task_id = task.id
    await set_permissions(
        session, user.id, allow_create=False, allow_update=False,
        allow_delete=False, allow_datasource_query=False,
    )
    before = await step_row(session, task_id)
    before_attempts = before.attempts

    async with _client() as client:
        r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run",
            headers=_bearer(user.username),
        )
        assert r.status_code == 200, r.text[:500]
        body = r.json()
        assert body["status"] == "blocked", body

    # 测试 session 与 HTTP 请求是两套 session；不 expire 会读到身份映射里的
    # 旧 step（跨 session 提交后属性不会自动刷新）。
    session.expire(before)
    after = await step_row(session, task_id)
    assert after.status == "blocked" and after.error_code == "ai_permission_denied"
    assert after.attempts == before_attempts and after.lease_owner is None
    assert after.started_at is None and after.finished_at is None
    assert await project_count(session, "probe") == 0

    # 重新开启 create；retry 把步骤恢复到待审批，重新批准后才允许执行。
    await set_permissions(
        session, user.id, allow_create=True, allow_update=False,
        allow_delete=False, allow_datasource_query=False,
    )
    async with _client() as client:
        retry = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s1/retry",
            headers=_bearer(user.username),
        )
        assert retry.status_code == 200, retry.text[:500]

        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}",
            headers=_bearer(user.username),
        )
        assert detail.status_code == 200, detail.text[:500]
        refreshed = detail.json()["steps"][0]
        assert refreshed["status"] == "awaiting_approval", refreshed
        assert refreshed["error_code"] is None
        assert refreshed["approval_digest"]

        approved = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s1/approve",
            headers=_bearer(user.username),
            json={"digest": refreshed["approval_digest"]},
        )
        assert approved.status_code == 200, approved.text[:500]

        rerun = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run",
            headers=_bearer(user.username),
        )
        assert rerun.status_code == 200, rerun.text[:500]
        assert rerun.json()["steps"][0]["status"] == "completed", rerun.text[:500]

    assert await project_count(session, "probe") == 1
    session.expire_all()
    final = await step_row(session, task_id)
    assert final.status == "completed" and final.attempts == 1
    assert final.error_code is None


# ---------------------------------------------------------------------------
# create / update / delete 三类动作分别被拦，且目标表零写入
# ---------------------------------------------------------------------------


async def test_denied_create_blocks_before_write(session):
    user = await _user(session, "perm-create")
    task = await _task(
        session, user, "project.create", {"code": "probe", "name": "probe"},
    )
    await _approve(session, user, task)

    await _run_direct(session, user, task, ALL_CLOSED)

    step = await step_row(session, task.id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"
    assert step.attempts == 0 and step.lease_owner is None
    assert await project_count(session, "probe") == 0


async def test_denied_update_keeps_project_row_unchanged(session):
    user = await _user(session, "perm-update")
    project = Project(code="perm-update", name="before", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    task = await _task(
        session, user, "project.update",
        {"project_id": project.id, "name": "after"},
    )
    await _approve(session, user, task)

    await _run_direct(
        session, user, task,
        _perms(allow_create=True, allow_update=False,
               allow_delete=True, allow_datasource_query=True),
    )

    await session.refresh(project)
    assert project.name == "before"
    step = await step_row(session, task.id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"
    assert step.attempts == 0


async def test_denied_delete_keeps_project_row(session):
    user = await _user(session, "perm-delete")
    project = Project(code="perm-delete", name="keep", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    project_id = project.id
    # 任务不挂目标项目，避免 delete impact 的 workflow-task 引用检查抢先。
    task = await _task(
        session, user, "project.delete", {"project_id": project_id},
    )
    await _approve(session, user, task)

    await _run_direct(
        session, user, task,
        _perms(allow_create=True, allow_update=True,
               allow_delete=False, allow_datasource_query=True),
    )

    assert await session.get(Project, project_id) is not None
    step = await step_row(session, task.id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"
    assert step.attempts == 0


async def test_admin_is_not_exempt_from_permissions(session):
    admin = await _user(session, "perm-admin", is_admin=True)
    task = await _task(
        session, admin, "project.create", {"code": "probe", "name": "probe"},
    )
    await _approve(session, admin, task)

    await _run_direct(session, admin, task, ALL_CLOSED)

    step = await step_row(session, task.id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"
    assert await project_count(session, "probe") == 0


async def test_retry_permission_blocked_keeps_completed_steps(session):
    """P1-6：retry 只恢复被权限挡住的那一步，已完成步骤不回滚。"""
    user = await _user(session, "perm-retry-kept")
    plan = TaskPlan.model_validate({
        "plan_version": "2", "goal": "两步", "summary": "两步",
        "steps": [
            {"step_id": "s1", "tool": "project.create", "title": "第一个",
             "input": {"code": "probe-one", "name": "one"}, "depends_on": []},
            {"step_id": "s2", "tool": "project.create", "title": "第二个",
             "input": {"code": "probe-two", "name": "two"}, "depends_on": []},
        ],
        "clarifications": [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan, request_text="建两个项目",
    )
    await _approve(session, user, task, key="s1")
    await _approve(session, user, task, key="s2")

    await _run_direct(session, user, task, ALL_OPEN)
    s1 = await step_row(session, task.id, "s1")
    assert s1.status == "completed"
    s1_output, s1_attempts = dict(s1.output_json), s1.attempts

    # 关开关后 run 只命中 s2；s1 保持完成态。
    await _run_direct(session, user, task, ALL_CLOSED)
    s2 = await step_row(session, task.id, "s2")
    assert s2.status == "blocked" and s2.error_code == "ai_permission_denied"
    assert s1.status == "completed" and s1.output_json == s1_output

    await retry_failed_step(
        session, task_id=task.id, step_key="s2", user_id=user.id,
    )
    s1 = await step_row(session, task.id, "s1")
    s2 = await step_row(session, task.id, "s2")
    assert s2.status == "awaiting_approval" and s2.error_code is None
    assert s1.status == "completed" and s1.output_json == s1_output
    assert s1.attempts == s1_attempts

    await _approve(session, user, task, key="s2")
    await _run_direct(session, user, task, ALL_OPEN)
    assert await project_count(session, "probe-one") == 1
    assert await project_count(session, "probe-two") == 1
    s1 = await step_row(session, task.id, "s1")
    assert s1.attempts == s1_attempts and s1.output_json == s1_output


# ---------------------------------------------------------------------------
# read 不受限；permissions=None fail closed 且 warning 不含请求体
# ---------------------------------------------------------------------------


class _ReadProbeInput(StrictContract):
    value: str


def _read_registry() -> ToolRegistry:
    async def _echo(data: _ReadProbeInput) -> dict:
        return {"echo": data.value}

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="probe.read", description="read-only probe",
        input_model=_ReadProbeInput, action="read", required_rbac="project.read",
        capability=None, grant_mode="none", approval="none", executor=_echo,
    ))
    return registry.freeze()


async def test_read_step_executes_without_any_permission(session):
    user = await _user(session, "perm-read")
    registry = _read_registry()
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan("probe.read", {"value": "ok"}), request_text="只读探测",
    )
    await _approve(session, user, task, registry=registry)

    async def _allow(*_args) -> None:
        return None

    finished = await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="t5-read",
        registry=registry, authorize=_allow, permissions=ALL_CLOSED,
    )

    step = await step_row(session, task.id)
    assert step.status == "completed" and step.output_json == {"echo": "ok"}
    assert finished.status == "completed"


async def test_missing_permissions_snapshot_fails_closed_and_warns(
    session, caplog,
):
    user = await _user(session, "perm-none")
    task = await _task(
        session, user, "project.create",
        {"code": "probe", "name": "建项目"},
    )
    await _approve(session, user, task)

    async def _allow(*_args) -> None:
        return None

    registry = build_registry(session, user)
    with caplog.at_level(
        logging.WARNING, logger="app.services.ai_assistant.v2.workflow",
    ):
        await execute_next_step(
            session, task_id=task.id, user_id=user.id, worker_id="t5-none",
            registry=registry, authorize=_allow,
        )

    step = await step_row(session, task.id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"
    assert step.attempts == 0
    assert await project_count(session, "probe") == 0
    warnings = [
        record for record in caplog.records
        if record.name == "app.services.ai_assistant.v2.workflow"
        and record.levelno == logging.WARNING
        and "permission" in record.getMessage().lower()
    ]
    assert warnings, "漏传 permissions 必须有 warning 便于发现调用点"
    message = "\n".join(record.getMessage() for record in warnings)
    assert "probe" not in message and "建项目" not in message


# ---------------------------------------------------------------------------
# approve / grant 路由拒绝；grant 动作取 grant_action 而非 action
# ---------------------------------------------------------------------------


async def test_approve_denied_returns_403_and_keeps_step(session):
    user = await _user(session, "perm-approve")
    task = await _task(
        session, user, "project.create", {"code": "probe", "name": "probe"},
    )
    await set_permissions(
        session, user.id, allow_create=False, allow_update=False,
        allow_delete=False, allow_datasource_query=False,
    )
    async with _client() as client:
        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer(user.username),
        )
        digest = detail.json()["steps"][0]["approval_digest"]
        assert digest

        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/approve",
            headers=_bearer(user.username), json={"digest": digest},
        )
        assert denied.status_code == 403, denied.text[:500]
        body = denied.json()
        assert body["message_key"] == "errors.aiAssistant.permissionDenied"
        assert body["params"]["p1"] == "新增数据"

        step = await step_row(session, task.id)
        assert step.status == "awaiting_approval" and step.approved_at is None

        await set_permissions(
            session, user.id, allow_create=True, allow_update=False,
            allow_delete=False, allow_datasource_query=False,
        )
        allowed = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/approve",
            headers=_bearer(user.username), json={"digest": digest},
        )
        assert allowed.status_code == 200, allowed.text[:500]


async def test_approve_gate_uses_update_action_not_create(session):
    """approve 门必须用步骤定义的 update 动作，而不是字面量 create。

    反向守卫：把路由预检的 ``definition.action`` 换成 ``"create"``，
    create=True/update=False 时本用例会从 403 变 200，必须变红。
    """
    user = await _user(session, "perm-approve-update")
    project = Project(
        code="perm-approve-update", name="before", owner_id=user.id,
    )
    session.add(project)
    await session.commit()
    await session.refresh(project)
    task = await _task(
        session, user, "project.update",
        {"project_id": project.id, "name": "after"}, project_id=project.id,
    )
    await set_permissions(
        session, user.id, allow_create=True, allow_update=False,
        allow_delete=False, allow_datasource_query=False,
    )
    async with _client() as client:
        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer(user.username),
        )
        digest = detail.json()["steps"][0]["approval_digest"]
        assert digest

        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/approve",
            headers=_bearer(user.username), json={"digest": digest},
        )
        assert denied.status_code == 403, denied.text[:500]
        assert denied.json()["params"]["p1"] == "修改数据"

        step = await step_row(session, task.id)
        assert step.status == "awaiting_approval" and step.approved_at is None

        await set_permissions(
            session, user.id, allow_create=False, allow_update=True,
            allow_delete=False, allow_datasource_query=False,
        )
        allowed = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/approve",
            headers=_bearer(user.username), json={"digest": digest},
        )
        assert allowed.status_code == 200, allowed.text[:500]


async def test_approve_gate_uses_delete_action_not_create(session):
    """approve 门必须用步骤定义的 delete 动作，而不是 create/update。"""
    user = await _user(session, "perm-approve-delete")
    project = Project(
        code="perm-approve-delete", name="delete", owner_id=user.id,
    )
    session.add(project)
    await session.commit()
    await session.refresh(project)
    task = await _task(
        session, user, "project.delete", {"project_id": project.id},
        project_id=project.id,
    )
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=False, allow_datasource_query=False,
    )
    async with _client() as client:
        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer(user.username),
        )
        digest = detail.json()["steps"][0]["approval_digest"]
        assert digest

        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/approve",
            headers=_bearer(user.username), json={"digest": digest},
        )
        assert denied.status_code == 403, denied.text[:500]
        assert denied.json()["params"]["p1"] == "删除数据"

        step = await step_row(session, task.id)
        assert step.status == "awaiting_approval" and step.approved_at is None


async def _grant_fixture(session, user: User):
    project = Project(code="perm-grant", name="grant", owner_id=user.id)
    session.add(project)
    await session.flush()
    api = Api(project_id=project.id, method="GET", path="/g", name="g")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", is_default=True, response_body="{}",
    )
    session.add(example)
    await session.flush()
    op = BankOperation(
        project_id=project.id, name="查一条", op_type="db_query",
        sql_text="SELECT 1", is_write=False,
    )
    session.add(op)
    await session.flush()
    conversation = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="挂步骤",
    )
    session.add(conversation)
    await session.commit()
    task = await _task(
        session, user, "api_steps.update",
        {
            "project_id": project.id, "api_id": api.id,
            "op_ids": [op.id], "target": "example_pre", "mode": "append",
        },
        project_id=project.id, conversation_id=conversation.id,
    )
    return task, conversation, op


async def test_grant_denied_and_uses_update_action_not_create(session):
    user = await _user(session, "perm-grant-user")
    task, conversation, _op = await _grant_fixture(session, user)

    # create 开关打开、update 关闭：grant 的动作必须是 update，因此 403。
    await set_permissions(
        session, user.id, allow_create=True, allow_update=False,
        allow_delete=False, allow_datasource_query=False,
    )
    async with _client() as client:
        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/grant",
            headers=_bearer(user.username),
        )
        assert denied.status_code == 403, denied.text[:500]
        assert denied.json()["message_key"] == "errors.aiAssistant.permissionDenied"
        assert denied.json()["params"]["p1"] == "修改数据"

    grants = (await session.execute(select(AICapabilityGrant))).scalars().all()
    assert grants == []

    # update 打开、create 关闭：grant 成功且落库 action=update。
    await set_permissions(
        session, user.id, allow_create=False, allow_update=True,
        allow_delete=False, allow_datasource_query=False,
    )
    async with _client() as client:
        allowed = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/grant",
            headers=_bearer(user.username),
        )
        assert allowed.status_code == 200, allowed.text[:500]

    grants = (await session.execute(select(AICapabilityGrant))).scalars().all()
    assert len(grants) == 1
    assert grants[0].conversation_id == conversation.id
    assert grants[0].capability == "pre_steps"
    assert grants[0].action == "update"


# ---------------------------------------------------------------------------
# 项目 RBAC 是第二层门：开关全开也不能写别人的项目
# ---------------------------------------------------------------------------


async def test_open_permissions_do_not_bypass_project_rbac(session):
    owner = await _user(session, "perm-owner")
    outsider = await _user(session, "perm-outsider", is_admin=False)
    await set_permissions(
        session, outsider.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    project = Project(code="perm-rbac", name="rbac", owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    task = await _task(
        session, outsider, "api.create",
        {"project_id": project.id, "method": "GET", "path": "/intruder"},
    )
    await _approve(session, outsider, task)
    task_id, project_id = task.id, project.id

    async with _client() as client:
        ran = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run",
            headers=_bearer(outsider.username),
        )
        assert ran.status_code == 200, ran.text[:500]
        body = ran.json()
        assert body["steps"][0]["error_code"] == "project_write_forbidden", body

    session.expire_all()
    step = await step_row(session, task_id)
    assert step.status == "failed" and step.error_code == "project_write_forbidden"
    assert step.attempts == 1
    api_count = len((await session.execute(
        select(Api.id).where(Api.project_id == project_id))).scalars().all())
    assert api_count == 0


# ---------------------------------------------------------------------------
# retry 只放行 ai_permission_denied；其它 blocked 错误码不可吞
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("code", ["tool_unavailable", "step_ref_field_missing"])
async def test_other_blocked_error_codes_are_not_retryable(session, code):
    user = await _user(session, f"perm-retry-{code}")
    task = await _task(
        session, user, "project.create", {"code": "probe", "name": "probe"},
    )
    step = await step_row(session, task.id)
    step.status = "blocked"
    step.error_code = code
    await session.commit()

    async with _client() as client:
        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s1/retry",
            headers=_bearer(user.username),
        )
        assert denied.status_code == 400, denied.text[:500]

    await session.refresh(step)
    assert step.status == "blocked" and step.error_code == code


# ---------------------------------------------------------------------------
# api_steps.update append/remove 只查 allow_update
# ---------------------------------------------------------------------------


async def _steps_fixture(session, user: User, *, pre_steps=None):
    project = Project(code=f"steps-{user.id}", name="steps", owner_id=user.id)
    session.add(project)
    await session.flush()
    api = Api(project_id=project.id, method="GET", path="/s", name="s")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", is_default=True,
        response_body="{}", pre_steps=pre_steps,
    )
    session.add(example)
    await session.flush()
    op = BankOperation(
        project_id=project.id, name="查一条", op_type="db_query",
        sql_text="SELECT 1", is_write=False,
    )
    session.add(op)
    await session.commit()
    return project, api, example, op


async def _steps_task(session, user, project, api, op, mode: str):
    return await _task(
        session, user, "api_steps.update",
        {
            "project_id": project.id, "api_id": api.id,
            "op_ids": [op.id], "target": "example_pre", "mode": mode,
        },
        project_id=project.id,
    )


async def test_api_steps_append_checks_only_update(session):
    user = await _user(session, "perm-steps-append")
    project, api, example, op = await _steps_fixture(session, user)

    denied_task = await _steps_task(session, user, project, api, op, "append")
    await _approve(session, user, denied_task)
    await _run_direct(
        session, user, denied_task,
        _perms(allow_create=True, allow_update=False,
               allow_delete=False, allow_datasource_query=True),
    )
    await session.refresh(example)
    assert example.pre_steps is None
    step = await step_row(session, denied_task.id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"

    allowed_task = await _steps_task(session, user, project, api, op, "append")
    await _approve(session, user, allowed_task)
    await _run_direct(
        session, user, allowed_task,
        _perms(allow_create=False, allow_update=True,
               allow_delete=False, allow_datasource_query=True),
    )
    await session.refresh(example)
    assert example.pre_steps == [{"op_id": op.id}]
    step = await step_row(session, allowed_task.id)
    assert step.status == "completed"


async def test_api_steps_remove_checks_only_update(session):
    user = await _user(session, "perm-steps-remove")
    project, api, example, op = await _steps_fixture(session, user)
    example.pre_steps = [{"op_id": op.id}]
    await session.commit()

    denied_task = await _steps_task(session, user, project, api, op, "remove")
    await _approve(session, user, denied_task)
    await _run_direct(
        session, user, denied_task,
        _perms(allow_create=True, allow_update=False,
               allow_delete=False, allow_datasource_query=True),
    )
    await session.refresh(example)
    assert example.pre_steps == [{"op_id": op.id}]
    step = await step_row(session, denied_task.id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"

    allowed_task = await _steps_task(session, user, project, api, op, "remove")
    await _approve(session, user, allowed_task)
    await _run_direct(
        session, user, allowed_task,
        _perms(allow_create=False, allow_update=True,
               allow_delete=False, allow_datasource_query=True),
    )
    await session.refresh(example)
    assert example.pre_steps is None
    step = await step_row(session, allowed_task.id)
    assert step.status == "completed"
