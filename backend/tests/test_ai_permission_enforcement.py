"""Task 7：AI 操作权限强制矩阵（真 HTTP / 真服务 + 真 DB）。

本文件只从外部观测强制点，不复制判定逻辑：

- 拒绝时目标表行数、stub 调用数、工作流行与历史 meta 必须不变；
- 部分开启时只放行对应动作（含只开 delete / 只开 datasource_query）；
- 管理员缺行 fail closed；项目 RBAC、数据源项目授权仍是第二层硬门；
- ``undo`` 永远不检查开关；中途关开关只影响后续步骤，不回滚已完成步骤。

运行：
    cd backend && SIMMOCK_TEST_DB_URL=mysql+aiomysql://root:root@127.0.0.1:13306/simmock_test_perm_t7 \
      .venv/bin/pytest tests/test_ai_permission_enforcement.py -q
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

import app.services.ai_assist as ai_assist_mod
import app.services.ai_assistant.runner as runner_mod
import app.services.ai_assistant.v2.replan as replan_service
from app.main import app
from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIMessage
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.example import ApiExample
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import (
    ACTION_LABELS,
    UserAIPermissions,
    set_permissions,
)
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.delete_tools import step_delete_impact
from app.services.ai_assistant.v2.replan import reject_step
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    approve_step,
    create_task,
    step_digest,
)
from tests.test_ai_assistant_c8_page_state import _bank_page, _fake_generate_sql
from tests.test_ai_assistant_c8_update import _seed as _seed_c8
from tests.test_ai_assistant_v2_replan import _chain_plan, _create as _replan_create
from tests.test_ai_permission_v2_plan import _user as _plan_user
from tests.test_ai_permission_v2_run import _grant_fixture

# B6-02 域 3：模块内钉的是迁移前 V1 的模板/删 api 写路径。
pytestmark = pytest.mark.pre_migration_v1(
    "bank_variable", "workbench", "bank_operation", "delete",
    "project",
)

PERMISSIONS_PATH = "/api/v1/ai/assistant/permissions"
ALL_CLOSED = UserAIPermissions(False, False, False, False)
ALL_OPEN = UserAIPermissions(True, True, True, True)


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    """不依赖 shell 里的 SIMMOCK_AI_*；/v2/plan、replan 只看用例种下的配置。"""
    import app.config as config_mod

    for key in ("SIMMOCK_AI_BASE_URL", "SIMMOCK_AI_API_KEY", "SIMMOCK_AI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()
    yield
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()


def _perms(**flags: bool) -> UserAIPermissions:
    base = {
        "allow_create": False, "allow_update": False,
        "allow_delete": False, "allow_datasource_query": False,
    }
    base.update(flags)
    return UserAIPermissions(**base)


async def _set_perms(session, user_id: int, **flags: bool) -> None:
    await set_permissions(session, user_id, **_perms(**flags).as_dict())


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def _user(session, username: str, *, is_admin: bool = False) -> User:
    user = User(
        username=username, password_hash=hash_password("p"), is_admin=is_admin,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _conversation(session, user: User, title: str = "权限矩阵"):
    conversation = await create_global_conversation(
        session, user_id=user.id, title=title,
    )
    return conversation


def _step_def(
    step_id: str, tool: str, value: dict[str, Any],
    depends_on: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "step_id": step_id, "tool": tool, "title": step_id,
        "input": value, "depends_on": list(depends_on),
    }


def _plan(*steps: dict[str, Any]) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "权限矩阵", "summary": "权限矩阵",
        "steps": list(steps), "clarifications": [],
    })


async def _task(
    session, user: User, plan: TaskPlan, *, project_id: int | None = None,
    conversation_id: int | None = None,
) -> AIWorkflowTask:
    return await create_task(
        session, user_id=user.id, conversation_id=conversation_id,
        project_id=project_id, plan=plan, request_text="权限矩阵",
    )


async def _step_row(
    session, task_id: int, key: str = "s1",
) -> AIWorkflowStep:
    return (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == key,
        ).execution_options(populate_existing=True)
    )).scalar_one()


async def _task_row(session, task_id: int) -> AIWorkflowTask:
    return (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == task_id)
        .execution_options(populate_existing=True)
    )).scalar_one()


async def _approve(
    session, user: User, task: AIWorkflowTask, *, key: str = "s1",
    registry=None,
) -> None:
    """服务层直批：审批门的 403 用例另测，这里只准备可执行步骤。"""
    registry = registry or build_registry(session, user)
    step = await _step_row(session, task.id, key)
    kwargs: dict[str, Any] = {}
    definition = registry.get(step.tool_name)
    if definition is not None and definition.requires_impact:
        impact = await step_delete_impact(session, task=task, step=step)
        kwargs["impact_digest"] = impact["impact_digest"]
    await approve_step(
        session, task_id=task.id, step_key=key, user_id=user.id,
        digest=step_digest(task, step, **kwargs),
        input_patch=None, revision=None, registry=registry,
    )


async def _grant(
    session, user: User, conversation_id: int, *, capability: str,
    action: str, project_id: int | None = None,
) -> None:
    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conversation_id,
        project_id=project_id, capability=capability, action=action,
    ))
    await session.commit()


async def _seed_approved_task(
    session, user: User, tool: str, value: dict[str, Any], *,
    project_id: int | None = None,
) -> tuple[AIWorkflowTask, Any]:
    """按工具定义补齐会话授权，再批准单步任务。"""
    conversation = await _conversation(session, user)
    task = await _task(
        session, user, _plan(_step_def("s1", tool, value)),
        project_id=project_id, conversation_id=conversation.id,
    )
    definition = build_registry(session, user).get(tool)
    if (
        definition is not None and definition.capability
        and definition.grant_mode != "per_action"
    ):
        await _grant(
            session, user, conversation.id,
            capability=definition.capability,
            action=definition.grant_action or "create",
            project_id=project_id,
        )
    await _approve(session, user, task)
    return task, conversation


async def _project_exists(session, project_id: int) -> bool:
    return (await session.execute(
        select(Project.id).where(Project.id == project_id)
    )).first() is not None


async def _api_exists(session, api_id: int) -> bool:
    return (await session.execute(
        select(Api.id).where(Api.id == api_id)
    )).first() is not None


async def _count(session, model) -> int:
    return (await session.execute(
        select(func.count()).select_from(model)
    )).scalar_one()


async def _project_count(session, code: str) -> int:
    return len((await session.execute(
        select(Project.id).where(Project.code == code)
    )).scalars().all())


async def _context_project(session, owner: User, code: str) -> Project:
    """请求上下文项目：让 P0-1 闸门看到 has_project_context=True。

    这两个权限用例要断言「权限裁剪前后的计划/任务」，mock 计划含
    project.create；没有项目上下文时会被闸门转成 0 步 + boundary，权限
    裁剪根本不会运行。项目只用顶层 ``project_id`` 参与 target 解析，
    context 同步带页面事实（与前端真实载荷一致）。
    """
    project = Project(code=code, name=code, owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def _persisted_meta(session, conversation_id: int) -> dict:
    row = (await session.execute(
        select(AIMessage).where(
            AIMessage.conversation_id == conversation_id,
        ).order_by(AIMessage.id.desc()).limit(1)
    )).scalar_one()
    return dict(row.meta or {})


async def _latest_project_name(session, project_id: int) -> str:
    return (await session.execute(
        select(Project.name).where(Project.id == project_id)
    )).scalar_one()


# ---------------------------------------------------------------------------
# 1. GET/PUT 契约：缺行全关、按用户隔离、写后读一致
# ---------------------------------------------------------------------------


async def test_permissions_get_put_roundtrip_missing_row_and_isolation(session):
    alice = await _user(session, "perm-t7-perm-alice")
    bob = await _user(session, "perm-t7-perm-bob", is_admin=True)
    async with _client() as client:
        missing = await client.get(
            PERMISSIONS_PATH, headers=_bearer(alice.username),
        )
        assert missing.status_code == 200, missing.text[:300]
        assert missing.json() == ALL_CLOSED.as_dict()
        assert await _count(session, UserAIPermission) == 0

        put = await client.put(
            PERMISSIONS_PATH, headers=_bearer(alice.username),
            json={**ALL_CLOSED.as_dict(), "allow_delete": True},
        )
        assert put.status_code == 200, put.text[:300]
        assert put.json() == {**ALL_CLOSED.as_dict(), "allow_delete": True}

        read_back = await client.get(
            PERMISSIONS_PATH, headers=_bearer(alice.username),
        )
        assert read_back.json() == put.json()
        # 管理员没有自己的行也仍是全关；按 user_id 隔离，不共享他人开关。
        other = await client.get(
            PERMISSIONS_PATH, headers=_bearer(bob.username),
        )
        assert other.json() == ALL_CLOSED.as_dict()

    assert await _count(session, UserAIPermission) == 1


# ---------------------------------------------------------------------------
# 2. 管理员缺行：run / approve 都必须 fail closed
# ---------------------------------------------------------------------------


async def test_admin_missing_permission_row_fails_closed(session):
    admin = await _user(session, "perm-t7-admin", is_admin=True)
    task, _conv = await _seed_approved_task(
        session, admin, "project.create",
        {"code": "perm-t7-admin-proj", "name": "admin"},
    )
    second_conv = await _conversation(session, admin, "approve-denied")
    second = await _task(
        session, admin,
        _plan(_step_def("s1", "project.create", {
            "code": "perm-t7-admin-proj-2", "name": "admin2",
        })),
        conversation_id=second_conv.id,
    )
    task_id, second_id = task.id, second.id

    async with _client() as client:
        headers = _bearer(admin.username)
        listed = await client.get(PERMISSIONS_PATH, headers=headers)
        assert listed.status_code == 200
        assert listed.json() == ALL_CLOSED.as_dict()

        ran = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run", headers=headers,
        )
        assert ran.status_code == 200, ran.text[:500]
        body = ran.json()
        assert body["status"] == "blocked"
        assert body["steps"][0]["error_code"] == "ai_permission_denied"

        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{second_id}", headers=headers,
        )
        digest = detail.json()["steps"][0]["approval_digest"]
        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{second_id}/steps/s1/approve",
            headers=headers, json={"digest": digest},
        )
        assert denied.status_code == 403, denied.text[:500]
        assert denied.json()["message_key"] == "errors.aiAssistant.permissionDenied"

    step = await _step_row(session, task_id)
    assert step.status == "blocked" and step.error_code == "ai_permission_denied"
    assert step.attempts == 0 and step.lease_owner is None
    pending = await _step_row(session, second_id)
    assert pending.status == "awaiting_approval" and pending.approved_at is None
    assert await _count(session, UserAIPermission) == 0
    assert await _project_count(session, "perm-t7-admin-proj") == 0
    assert await _project_count(session, "perm-t7-admin-proj-2") == 0


# ---------------------------------------------------------------------------
# 3. 只开 delete：删除放行，create/update 被拒且零写入、零 attempt
# ---------------------------------------------------------------------------


async def test_only_delete_enabled_runs_delete_but_blocks_create_and_update(
    session,
):
    user = await _user(session, "perm-t7-only-delete")
    victim = Project(code="perm-t7-victim", name="before", owner_id=user.id)
    doomed = Project(code="perm-t7-doomed", name="doomed", owner_id=user.id)
    session.add_all([victim, doomed])
    await session.commit()
    await session.refresh(victim)
    await session.refresh(doomed)
    victim_id, doomed_id = victim.id, doomed.id

    await _set_perms(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    create_task_row, _ = await _seed_approved_task(
        session, user, "project.create",
        {"code": "perm-t7-created", "name": "created"},
    )
    update_task_row, _ = await _seed_approved_task(
        session, user, "project.update",
        {"project_id": victim_id, "name": "after"},
        project_id=victim_id,
    )
    delete_task_row, _ = await _seed_approved_task(
        session, user, "project.delete", {"project_id": doomed_id},
    )
    create_id, update_id, delete_id = (
        create_task_row.id, update_task_row.id, delete_task_row.id,
    )

    await _set_perms(session, user.id, allow_delete=True)
    async with _client() as client:
        headers = _bearer(user.username)
        for task_id in (create_id, update_id):
            res = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task_id}/run",
                headers=headers,
            )
            assert res.status_code == 200, res.text[:500]
            body = res.json()
            assert body["status"] == "blocked", body
            assert body["steps"][0]["error_code"] == "ai_permission_denied"

        deleted = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{delete_id}/run",
            headers=headers,
        )
        assert deleted.status_code == 200, deleted.text[:500]
        assert deleted.json()["steps"][0]["status"] == "completed"

    denied_create = await _step_row(session, create_id)
    denied_update = await _step_row(session, update_id)
    allowed_delete = await _step_row(session, delete_id)
    assert denied_create.status == "blocked"
    assert denied_create.error_code == "ai_permission_denied"
    assert denied_create.attempts == 0 and denied_create.lease_owner is None
    assert denied_update.status == "blocked"
    assert denied_update.error_code == "ai_permission_denied"
    assert denied_update.attempts == 0
    assert allowed_delete.status == "completed" and allowed_delete.attempts == 1
    assert await _project_count(session, "perm-t7-created") == 0
    assert await _latest_project_name(session, victim_id) == "before"
    assert not await _project_exists(session, doomed_id)


# ---------------------------------------------------------------------------
# 4. 只开 datasource_query：C8 生成本身放行；写动作仍被拒
# ---------------------------------------------------------------------------


async def test_only_datasource_query_allows_sql_generation_and_blocks_writes(
    session, monkeypatch,
):
    user, proj, api, ex, ds, op = await _seed_c8(session, "perm-t7-only-dq")
    conv = await _conversation(session, user)
    calls = _fake_generate_sql(monkeypatch)
    await _set_perms(session, user.id, allow_datasource_query=True)

    turn = await run_assistant_turn(
        session, user, conversation_id=conv.id, message="生成 SQL 查订单",
        locale="zh-CN", context=None, page_state=_bank_page(proj, ds, op),
        permissions=_perms(allow_datasource_query=True),
    )
    assert calls["n"] == 1, turn
    assert turn.permission_denied == []
    assert turn.action is not None and turn.action["kind"] == "diff"

    write_task, _ = await _seed_approved_task(
        session, user, "project.create",
        {"code": "perm-t7-dq-created", "name": "dq"},
    )
    write_id = write_task.id
    async with _client() as client:
        res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{write_id}/run",
            headers=_bearer(user.username),
        )
        assert res.status_code == 200, res.text[:500]
        assert res.json()["status"] == "blocked"
        assert res.json()["steps"][0]["error_code"] == "ai_permission_denied"

    step = await _step_row(session, write_id)
    assert step.attempts == 0
    assert await _project_count(session, "perm-t7-dq-created") == 0


# ---------------------------------------------------------------------------
# 5. /v2/plan：混合请求只留允许步骤；全违规不建任务且历史可见
# ---------------------------------------------------------------------------


def _raw_plan(steps: list[dict[str, Any]]) -> str:
    return json.dumps({
        "plan_version": "2", "goal": "权限矩阵", "summary": "权限矩阵",
        "steps": steps, "clarifications": [], "denied_actions": [],
    })


async def test_v2_plan_mixed_keeps_allowed_step_and_reports_denied(
    session, monkeypatch,
):
    user = await _plan_user(session, "perm-t7-plan-mixed")
    await _set_perms(session, user.id, allow_create=True)
    context_project = await _context_project(
        session, user, "perm-t7-mixed-ctx")
    steps = [
        _step_def("a", "project.create", {"code": "perm-t7-mixed", "name": "m"}),
        _step_def("b", "project.update", {"project_id": 1, "name": "x"}),
    ]

    async def fake_llm(settings, messages):
        return _raw_plan(steps)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            headers=_bearer(user.username),
            json={
                # P1-02：闸门只认整句新建命令；这两条 mock 计划含
                # project.create，消息用显式命令（原「创建项目并改名/再删除」
                # 是复合句，会被当作擅自建项目整份拒绝）。
                "message": "新建项目", "locale": "zh-CN",
                "project_id": context_project.id,
                "context": {
                    "project_id": context_project.id,
                    "route": f"/projects/{context_project.id}/workbench",
                },
            },
        )
        assert res.status_code == 200, res.text[:500]
        body = res.json()
        assert body["permission_denied"] == ["update"], body
        assert body["task"] is not None
        assert [step["tool"] for step in body["plan"]["steps"]] == [
            "project.create",
        ]
        history = await client.get(
            f"/api/v1/ai/assistant/conversations/{body['conversation_id']}/messages",
            headers=_bearer(user.username),
        )
        assert history.status_code == 200, history.text[:300]
        rows = history.json()
        assert [row["role"] for row in rows] == ["user", "assistant"]
        assert rows[-1]["meta"]["permission_denied"] == ["update"]

    assert await _count(session, AIWorkflowTask) == 1
    task = (await session.execute(select(AIWorkflowTask))).scalar_one()
    assert [step["tool"] for step in task.plan_json["steps"]] == [
        "project.create",
    ]


async def test_v2_plan_all_denied_creates_no_task_and_keeps_history(
    session, monkeypatch,
):
    user = await _plan_user(session, "perm-t7-plan-denied")
    await _set_perms(session, user.id)
    context_project = await _context_project(
        session, user, "perm-t7-denied-ctx")
    steps = [
        _step_def("a", "project.create", {"code": "perm-t7-denied", "name": "d"}),
        _step_def("b", "project.delete", {"project_id": 1}),
    ]

    async def fake_llm(settings, messages):
        return _raw_plan(steps)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            headers=_bearer(user.username),
            json={
                "message": "新建项目", "locale": "zh-CN",
                "project_id": context_project.id,
                "context": {
                    "project_id": context_project.id,
                    "route": f"/projects/{context_project.id}/workbench",
                },
            },
        )
        assert res.status_code == 200, res.text[:500]
        body = res.json()
        assert body["task"] is None
        assert body["plan"] == {}
        assert body["permission_denied"] == ["create", "delete"]
        history = await client.get(
            f"/api/v1/ai/assistant/conversations/{body['conversation_id']}/messages",
            headers=_bearer(user.username),
        )
        rows = history.json()
        assert [row["role"] for row in rows] == ["user", "assistant"]
        assert rows[-1]["meta"]["permission_denied"] == ["create", "delete"]

    assert await _count(session, AIWorkflowTask) == 0
    assert await _project_count(session, "perm-t7-denied") == 0


# ---------------------------------------------------------------------------
# 6. 中途关开关：只拦后续步骤、不消耗 attempt；重开后可 retry 完成
# ---------------------------------------------------------------------------


async def test_toggle_off_mid_task_blocks_next_step_without_attempt(session):
    user = await _user(session, "perm-t7-mid-toggle")
    conversation = await _conversation(session, user)
    plan = _plan(
        _step_def("s1", "project.create", {"code": "perm-t7-one", "name": "one"}),
        _step_def("s2", "project.create", {"code": "perm-t7-two", "name": "two"}),
    )
    task = await _task(
        session, user, plan, conversation_id=conversation.id,
    )
    await _grant(
        session, user, conversation.id, capability="project", action="create",
    )
    await _approve(session, user, task, key="s1")
    await _approve(session, user, task, key="s2")
    task_id = task.id

    await _set_perms(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    async with _client() as client:
        headers = _bearer(user.username)
        first = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run", headers=headers,
        )
        assert first.status_code == 200, first.text[:500]
        assert first.json()["steps"][0]["status"] == "completed"

        await _set_perms(session, user.id)
        second = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run", headers=headers,
        )
        assert second.status_code == 200, second.text[:500]
        blocked = second.json()
        assert blocked["status"] == "blocked"
        assert blocked["steps"][1]["error_code"] == "ai_permission_denied"

        await _set_perms(session, user.id, allow_create=True)
        retried = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s2/retry",
            headers=headers,
        )
        assert retried.status_code == 200, retried.text[:500]
        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}", headers=headers,
        )
        refreshed = detail.json()["steps"][1]
        assert refreshed["status"] == "awaiting_approval"
        assert refreshed["error_code"] is None
        assert refreshed["attempts"] == 0

        approved = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s2/approve",
            headers=headers,
            json={"digest": refreshed["approval_digest"]},
        )
        assert approved.status_code == 200, approved.text[:500]
        final_run = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run", headers=headers,
        )
        assert final_run.status_code == 200, final_run.text[:500]
        assert final_run.json()["steps"][1]["status"] == "completed"

    s1 = await _step_row(session, task_id, "s1")
    s2 = await _step_row(session, task_id, "s2")
    assert s1.status == "completed" and s1.attempts == 1
    assert s2.status == "completed" and s2.attempts == 1
    assert await _project_count(session, "perm-t7-one") == 1
    assert await _project_count(session, "perm-t7-two") == 1


# ---------------------------------------------------------------------------
# 7. /stream 五类 C 动作：拒绝发生在动作层之前（stub 零调用）
# ---------------------------------------------------------------------------

_ACTION_STEP_FRAGMENT = {
    "create": "1. 新建项目：在项目列表页点「新建项目」。",
    "update": "1. 项目：在项目设置里修改后保存。",
    "delete": "1. 项目 / 接口：在对应列表或详情里点删除并确认。",
    "datasource_query": "3. 填写 SQL 后点「试运行」查看结果。",
}


@pytest.mark.parametrize(
    ("message", "expected", "needs_target"),
    [
        ("生成响应模板", "update", True),
        ("生成前置步骤", "update", True),
        ("新建一个项目", "create", False),
        ("删除变量 apivar", "delete", False),
        ("生成 SQL 查订单", "datasource_query", False),
    ],
)
async def test_stream_denied_capabilities_never_reach_action_layer(
    session, monkeypatch, message, expected, needs_target,
):
    counters = {"write": 0, "sql": 0, "llm": 0}

    async def boom_write(*args, **kwargs):
        counters["write"] += 1
        raise AssertionError("_write_action 不应被调用")

    async def boom_sql(*args, **kwargs):
        counters["sql"] += 1
        raise AssertionError("_sql_action 不应被调用")

    async def boom_llm(*args, **kwargs):
        counters["llm"] += 1
        raise AssertionError("_call_llm 不应被调用")

    monkeypatch.setattr(runner_mod, "_write_action", boom_write)
    monkeypatch.setattr(runner_mod, "_sql_action", boom_sql)
    monkeypatch.setattr(runner_mod, "_call_llm", boom_llm)
    user, proj, api, ex, ds, op = await _seed_c8(
        session, f"perm-t7-cap-{expected}-{needs_target}",
    )
    conversation = await _conversation(session, user)
    kwargs = {"target_api_id": api.id} if needs_target else {}
    turn = await run_assistant_turn(
        session, user, conversation_id=conversation.id, message=message,
        locale="zh-CN", context={"project_id": proj.id, "api_id": api.id},
        permissions=ALL_CLOSED, **kwargs,
    )
    assert counters == {"write": 0, "sql": 0, "llm": 0}
    assert turn.action is None
    assert turn.permission_denied == [expected]
    assert ACTION_LABELS[expected] in turn.answer
    assert _ACTION_STEP_FRAGMENT[expected] in turn.answer
    assert "我无法直接给你" in turn.answer
    assert await _persisted_meta(session, conversation.id) == {
        "permission_denied": [expected],
    }
    assert await _count(session, Project) == 1
    assert await _count(session, Api) == 1
    assert await _count(session, ApiExample) == 1
    assert await _count(session, BankOperation) == 1


# ---------------------------------------------------------------------------
# 8. /stream 路由：服务端快照 → done 帧 → 历史刷新同源
# ---------------------------------------------------------------------------


async def test_stream_route_denial_persists_to_history(session, monkeypatch):
    user = await _user(session, "perm-t7-stream-history")
    calls = {"n": 0}

    async def fake_generate_sql(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("generate_sql 不应被调用")

    monkeypatch.setattr(ai_assist_mod, "generate_sql", fake_generate_sql)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/stream",
            headers=_bearer(user.username),
            json={"message": "生成 SQL 查订单", "locale": "zh-CN"},
        )
        assert res.status_code == 200, res.text[:300]
        done = None
        for block in res.text.split("\n\n"):
            if block.startswith("event: done"):
                done = json.loads(block.split("data: ", 1)[1])
        assert done is not None
        assert done["permission_denied"] == ["datasource_query"]
        assert done["action"] is None
        conversation_id = done["conversation_id"]

        history = await client.get(
            f"/api/v1/ai/assistant/conversations/{conversation_id}/messages",
            headers=_bearer(user.username),
        )
        assert history.status_code == 200, history.text[:300]
        rows = history.json()
        assert [row["role"] for row in rows] == ["user", "assistant"]
        assert rows[-1]["meta"] == {"permission_denied": ["datasource_query"]}
    assert calls["n"] == 0


# ---------------------------------------------------------------------------
# 9. 四个 apply + grant：默认全关零副作用；单开时按动作放行
# ---------------------------------------------------------------------------


async def _apply_fixture(session, username: str):
    user, proj, api, ex, ds, op = await _seed_c8(session, username)
    conv = await _conversation(session, user)
    return user, proj, api, ex, ds, op, conv


def _apply_bodies(proj, ds, ex, op, conv) -> tuple[dict, dict]:
    base = {"conversation_id": conv.id, "project_id": proj.id}
    create_body = {
        **base, "name": "perm-t7-newop", "datasource_id": ds.id,
        "sql_text": "SELECT 1", "bind_example_id": ex.id,
    }
    update_body = {
        **base, "operation_id": op.id, "sql_text": "SELECT 2",
    }
    return create_body, update_body


async def test_apply_routes_all_closed_are_403_without_side_effects(session):
    user, proj, api, ex, ds, op, conv = await _apply_fixture(
        session, "perm-t7-apply-closed",
    )
    create_body, update_body = _apply_bodies(proj, ds, ex, op, conv)
    api_id = api.id
    async with _client() as client:
        headers = _bearer(user.username)
        grant = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=headers,
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "project", "action": "create"},
        )
        assert grant.status_code == 403, grant.text[:300]
        projects = await client.post(
            "/api/v1/ai/assistant/actions/projects/apply", headers=headers,
            json={"conversation_id": conv.id, "code": "perm-t7-applied",
                  "name": "applied"},
        )
        assert projects.status_code == 403, projects.text[:300]
        deleted = await client.post(
            "/api/v1/ai/assistant/actions/delete/apply", headers=headers,
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
        )
        assert deleted.status_code == 403, deleted.text[:300]
        for body in (create_body, update_body):
            sql = await client.post(
                "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
                json=body,
            )
            assert sql.status_code == 403, sql.text[:300]
        template = await client.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            headers=headers,
            json={"conversation_id": conv.id, "response_body": '{"b":2}'},
        )
        assert template.status_code == 403, template.text[:300]

    assert await _count(session, AICapabilityGrant) == 0
    assert await _project_count(session, "perm-t7-applied") == 0
    assert await _api_exists(session, api_id)
    assert await _count(session, BankOperation) == 1
    assert (await session.execute(
        select(BankOperation.sql_text).where(BankOperation.id == op.id)
    )).scalar_one() == "SELECT id FROM orders"
    assert (await session.execute(
        select(ApiExample.response_body).where(ApiExample.id == ex.id)
    )).scalar_one() == '{"a":1}'


async def test_apply_routes_gate_each_action_when_one_switch_open(session):
    user, proj, api, ex, ds, op, conv = await _apply_fixture(
        session, "perm-t7-apply-map",
    )
    create_body, update_body = _apply_bodies(proj, ds, ex, op, conv)
    api_id = api.id

    async with _client() as client:
        headers = _bearer(user.username)

        # 只开 create：projects/apply 与 sql create 穿过权限门（后续业务门 400），
        # update/delete/examples 仍 403；grant(create) 成功落库。
        await _set_perms(session, user.id, allow_create=True)
        grant = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=headers,
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "project", "action": "create"},
        )
        assert grant.status_code == 200, grant.text[:300]
        projects = await client.post(
            "/api/v1/ai/assistant/actions/projects/apply", headers=headers,
            json={"conversation_id": conv.id, "code": "perm-t7-create-open",
                  "name": "open"},
        )
        assert projects.status_code == 400, projects.text[:300]
        sql_create = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=create_body,
        )
        assert sql_create.status_code == 400, sql_create.text[:300]
        sql_update = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=update_body,
        )
        assert sql_update.status_code == 403, sql_update.text[:300]
        deleted = await client.post(
            "/api/v1/ai/assistant/actions/delete/apply", headers=headers,
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
        )
        assert deleted.status_code == 403, deleted.text[:300]
        template = await client.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            headers=headers,
            json={"conversation_id": conv.id, "response_body": '{"b":2}'},
        )
        assert template.status_code == 403, template.text[:300]

        # 只开 update：examples/sql update 穿过权限门，其余 403。
        await _set_perms(session, user.id, allow_update=True)
        grant_update = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=headers,
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "project", "action": "create"},
        )
        assert grant_update.status_code == 403, grant_update.text[:300]
        template = await client.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            headers=headers,
            json={"conversation_id": conv.id, "response_body": '{"b":2}'},
        )
        assert template.status_code == 400, template.text[:300]
        sql_update = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=update_body,
        )
        assert sql_update.status_code == 400, sql_update.text[:300]
        sql_create = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=create_body,
        )
        assert sql_create.status_code == 403, sql_create.text[:300]
        projects = await client.post(
            "/api/v1/ai/assistant/actions/projects/apply", headers=headers,
            json={"conversation_id": conv.id, "code": "perm-t7-update-open",
                  "name": "open"},
        )
        assert projects.status_code == 403, projects.text[:300]
        deleted = await client.post(
            "/api/v1/ai/assistant/actions/delete/apply", headers=headers,
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
        )
        assert deleted.status_code == 403, deleted.text[:300]

        # 只开 delete：delete/apply 穿过权限门，其余 403。
        await _set_perms(session, user.id, allow_delete=True)
        deleted = await client.post(
            "/api/v1/ai/assistant/actions/delete/apply", headers=headers,
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
        )
        assert deleted.status_code == 400, deleted.text[:300]
        projects = await client.post(
            "/api/v1/ai/assistant/actions/projects/apply", headers=headers,
            json={"conversation_id": conv.id, "code": "perm-t7-delete-open",
                  "name": "open"},
        )
        assert projects.status_code == 403, projects.text[:300]
        sql_create = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=create_body,
        )
        assert sql_create.status_code == 403, sql_create.text[:300]
        sql_update = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=update_body,
        )
        assert sql_update.status_code == 403, sql_update.text[:300]
        template = await client.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            headers=headers,
            json={"conversation_id": conv.id, "response_body": '{"b":2}'},
        )
        assert template.status_code == 403, template.text[:300]

    assert await _count(session, AICapabilityGrant) == 1
    # 穿过权限门但缺票据/授权：不得产生任何写副作用。
    assert await _project_count(session, "perm-t7-create-open") == 0
    assert await _project_count(session, "perm-t7-update-open") == 0
    assert await _project_count(session, "perm-t7-delete-open") == 0
    assert await _count(session, BankOperation) == 1
    assert (await session.execute(
        select(BankOperation.sql_text).where(BankOperation.id == op.id)
    )).scalar_one() == "SELECT id FROM orders"
    assert (await session.execute(
        select(ApiExample.response_body).where(ApiExample.id == ex.id)
    )).scalar_one() == '{"a":1}'
    assert await _api_exists(session, api_id)


# ---------------------------------------------------------------------------
# 10. undo：权限全关仍成功（补救动作永不检查）
# ---------------------------------------------------------------------------


async def test_classic_grant_update_action_is_gated_by_update(session):
    """classic grant 的 update 也必须查 update。

    反向守卫：把路由的 ``grant_action`` 硬编码成 "create"，create 开 /
    update 关时本用例第一段会从 403 变 200，必须变红。
    """
    user, proj, api, ex, ds, op, conv = await _apply_fixture(
        session, "perm-t7-grant-update",
    )
    body = {
        "conversation_id": conv.id, "project_id": proj.id,
        "capability": "project", "action": "update",
    }
    async with _client() as client:
        headers = _bearer(user.username)
        await _set_perms(session, user.id, allow_create=True)
        denied = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=headers,
            json=body,
        )
        assert denied.status_code == 403, denied.text[:300]
        assert denied.json()["params"]["p1"] == "修改数据"
        assert await _count(session, AICapabilityGrant) == 0

        await _set_perms(session, user.id, allow_update=True)
        allowed = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=headers,
            json=body,
        )
        assert allowed.status_code == 200, allowed.text[:300]
        assert await _count(session, AICapabilityGrant) == 1


async def test_undo_is_allowed_with_all_permissions_closed(session):
    user = await _user(session, "perm-t7-undo")
    project = Project(code="perm-t7-undo-proj", name="undo", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    project_id = project.id
    conversation = await _conversation(session, user)
    action = AIAction(
        user_id=user.id, conversation_id=conversation.id, project_id=None,
        capability="project", action_type="applied", status="applied",
        target_type="project", target_id=project_id, payload_digest="x",
        payload={}, snapshot_before=None,
        snapshot_after={"code": project.code, "name": project.name},
    )
    session.add(action)
    await session.commit()
    await session.refresh(action)
    assert await _count(session, UserAIPermission) == 0  # 缺行 = 全关

    async with _client() as client:
        res = await client.post(
            f"/api/v1/ai/assistant/actions/{action.id}/undo",
            headers=_bearer(user.username),
            json={"conversation_id": conversation.id},
        )
    assert res.status_code == 200, res.text[:300]
    assert res.json()["undone"] is True
    assert not await _project_exists(session, project_id)


# ---------------------------------------------------------------------------
# 11. replan confirm：生成后关开关必须 403，live plan/revision 不变
# ---------------------------------------------------------------------------


async def test_replan_confirm_denied_after_toggle_keeps_live_plan(session):
    user = await _user(session, "perm-t7-confirm")
    plan = _chain_plan()
    task = await _replan_create(session, user, plan)
    task.proposed_plan_json = plan.model_dump(mode="json", by_alias=True)
    task.proposed_revision = task.revision or 1
    task.status = "awaiting_plan_confirmation"
    await session.commit()
    await session.refresh(task)
    task_id = task.id
    live_before = dict(task.plan_json or {})
    revision_before = task.revision

    await _set_perms(session, user.id)
    async with _client() as client:
        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/replan/confirm",
            headers=_bearer(user.username),
            json={"revision": revision_before},
        )
        assert denied.status_code == 403, denied.text[:500]
        assert denied.json()["message_key"] == "errors.aiAssistant.permissionDenied"

    after = await _task_row(session, task_id)
    assert dict(after.plan_json or {}) == live_before
    assert after.revision == revision_before
    assert after.proposed_plan_json is not None

    await _set_perms(session, user.id, allow_create=True)
    async with _client() as client:
        allowed = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/replan/confirm",
            headers=_bearer(user.username),
            json={"revision": revision_before},
        )
        assert allowed.status_code == 200, allowed.text[:500]
        assert allowed.json()["proposed_plan"] is None
    confirmed = await _task_row(session, task_id)
    assert confirmed.proposed_plan_json is None
    assert confirmed.proposed_revision is None


# ---------------------------------------------------------------------------
# 12. PUT /plan 与 clarifications：同一 plan_permission_violations 判据
# ---------------------------------------------------------------------------


async def test_put_plan_and_clarifications_denied_keep_plan(session):
    user = await _user(session, "perm-t7-plan-edit")
    plan = _plan(
        _step_def("s1", "project.create", {"code": "perm-t7-edit", "name": "e"}),
    )
    task = await _task(session, user, plan)
    task_id = task.id
    task_revision = task.revision
    live_before = dict(task.plan_json or {})
    await _set_perms(session, user.id)

    async with _client() as client:
        headers = _bearer(user.username)
        denied = await client.put(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/plan",
            headers=headers,
            # 合同变更（2026-11-21）：PUT /plan 要求 revision If-Match；
            # 补版本后才能走到端点内的权限门，403 断言不变。
            json={
                "plan": plan.model_dump(mode="json", by_alias=True),
                "revision": task_revision,
            },
        )
        assert denied.status_code == 403, denied.text[:500]
        assert denied.json()["message_key"] == "errors.aiAssistant.permissionDenied"

        clarification_plan = TaskPlan.model_validate({
            "plan_version": "2", "goal": "权限矩阵", "summary": "权限矩阵",
            "steps": [_step_def(
                "s1", "project.create",
                {"code": "perm-t7-clar", "name": "clar"},
            )],
            "clarifications": [{
                "key": "name", "prompt": "项目名？", "required": True,
                "step_id": "s1", "field_path": "input.name",
            }],
        })
        clarification_task = await _task(
            session, user, clarification_plan,
        )
        clarification_task_id = clarification_task.id
        clarification_live = dict(clarification_task.plan_json or {})
        answers = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{clarification_task_id}/clarifications",
            headers=headers, json={"answers": {"name": "新名字"}},
        )
        assert answers.status_code == 403, answers.text[:500]
        assert answers.json()["message_key"] == "errors.aiAssistant.permissionDenied"

    after = await _task_row(session, task_id)
    assert dict(after.plan_json or {}) == live_before
    assert after.revision == task_revision
    clarification_after = await _task_row(session, clarification_task_id)
    assert dict(clarification_after.plan_json or {}) == clarification_live


# ---------------------------------------------------------------------------
# 13. replan/run：模型结果解析后、任何 proposal 写前拒绝
# ---------------------------------------------------------------------------


async def test_replan_run_denied_before_writing_proposal(session, monkeypatch):
    user = await _plan_user(session, "perm-t7-replan-run")
    plan = _plan(
        _step_def("s1", "project.create", {"code": "perm-t7-r1", "name": "r1"}),
        _step_def("s2", "project.create", {"code": "perm-t7-r2", "name": "r2"}),
    )
    task = await _task(session, user, plan)
    task_id = task.id
    await reject_step(
        session, task_id=task_id, user_id=user.id,
        step_key="s1", feedback="换个名字",
    )
    live_before = dict((await _task_row(session, task_id)).plan_json or {})
    revision_before = (await _task_row(session, task_id)).revision
    calls = {"n": 0}

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return plan.model_dump_json(by_alias=True)

    monkeypatch.setattr(replan_service, "_call_llm", fake_llm)
    await _set_perms(session, user.id)
    async with _client() as client:
        denied = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/replan/run",
            headers=_bearer(user.username),
        )
        assert denied.status_code == 403, denied.text[:500]
        assert denied.json()["message_key"] == "errors.aiAssistant.permissionDenied"

    assert calls["n"] == 1
    after = await _task_row(session, task_id)
    assert dict(after.plan_json or {}) == live_before
    assert after.revision == revision_before
    assert after.proposed_plan_json is None


# ---------------------------------------------------------------------------
# 14. approve / grant 用步骤工具定义的 action（update，不是字面量 create）
# ---------------------------------------------------------------------------


async def test_approve_and_grant_use_step_definition_action(session):
    user = await _user(session, "perm-t7-approve-grant")
    task, conversation, _op = await _grant_fixture(session, user)
    task_id = task.id
    await _set_perms(session, user.id, allow_create=True)

    async with _client() as client:
        headers = _bearer(user.username)
        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}", headers=headers,
        )
        digest = detail.json()["steps"][0]["approval_digest"]
        denied_approve = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s1/approve",
            headers=headers, json={"digest": digest},
        )
        assert denied_approve.status_code == 403, denied_approve.text[:500]
        assert denied_approve.json()["params"]["p1"] == "修改数据"
        denied_grant = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s1/grant",
            headers=headers,
        )
        assert denied_grant.status_code == 403, denied_grant.text[:500]
        assert denied_grant.json()["params"]["p1"] == "修改数据"

    assert await _count(session, AICapabilityGrant) == 0
    step = await _step_row(session, task_id)
    assert step.status == "awaiting_approval" and step.approved_at is None

    await _set_perms(session, user.id, allow_update=True)
    async with _client() as client:
        headers = _bearer(user.username)
        allowed_approve = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s1/approve",
            headers=headers, json={"digest": digest},
        )
        assert allowed_approve.status_code == 200, allowed_approve.text[:500]
        allowed_grant = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s1/grant",
            headers=headers,
        )
        assert allowed_grant.status_code == 200, allowed_grant.text[:500]

    grants = (await session.execute(select(AICapabilityGrant))).scalars().all()
    assert len(grants) == 1
    assert grants[0].capability == "pre_steps"
    assert grants[0].action == "update"


# ---------------------------------------------------------------------------
# 15. 项目 RBAC / 数据源项目授权：开关全开也不能越权
# ---------------------------------------------------------------------------


async def test_project_rbac_still_blocks_non_member_with_open_permissions(session):
    owner = await _user(session, "perm-t7-rbac-owner")
    outsider = await _user(session, "perm-t7-rbac-outsider")
    project = Project(code="perm-t7-rbac", name="rbac", owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    project_id = project.id
    task = await _task(
        session, outsider,
        _plan(_step_def("s1", "api.create", {
            "project_id": project_id, "method": "GET", "path": "/intruder",
        })),
        project_id=project_id,
    )
    await _approve(session, outsider, task)
    task_id = task.id
    await _set_perms(
        session, outsider.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )

    async with _client() as client:
        res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run",
            headers=_bearer(outsider.username),
        )
        assert res.status_code == 200, res.text[:500]
        assert res.json()["steps"][0]["error_code"] == "project_write_forbidden"

    step = await _step_row(session, task_id)
    assert step.status == "failed" and step.attempts == 1
    api_count = len((await session.execute(
        select(Api.id).where(Api.project_id == project_id)
    )).scalars().all())
    assert api_count == 0


async def test_datasource_project_authorization_still_blocks_c8(session, monkeypatch):
    user, proj, api, ex, ds, op = await _seed_c8(session, "perm-t7-ds-auth")
    conversation = await _conversation(session, user)
    preset = DataSourcePreset(
        name="未授权库", db_type="mysql", host="127.0.0.1", port=3306,
        database_name="demo", username="ro", is_enabled=True, last_test_ok=True,
    )
    session.add(preset)
    await session.commit()
    await session.refresh(preset)
    ds_row = await session.get(DataSource, ds.id)
    ds_row.preset_id = preset.id
    await session.commit()
    await _grant(
        session, user, conversation.id, capability="sql", action="create",
        project_id=proj.id,
    )
    calls = _fake_generate_sql(monkeypatch)
    context = {"project_id": proj.id, "api_id": api.id}

    first = await run_assistant_turn(
        session, user, conversation_id=conversation.id, message="生成 SQL 查订单",
        locale="zh-CN", context=context, permissions=ALL_OPEN,
    )
    assert first.action is None, "项目级未授权的预设源不得参与生成"
    assert calls["n"] == 0

    session.add(DataSourcePresetGrant(
        preset_id=preset.id, project_id=proj.id, is_enabled=True,
    ))
    await session.commit()
    second = await run_assistant_turn(
        session, user, conversation_id=conversation.id, message="生成 SQL 查订单",
        locale="zh-CN", context=context, permissions=ALL_OPEN,
    )
    assert second.action is not None and second.action["kind"] == "diff"
    assert calls["n"] == 1


# ---------------------------------------------------------------------------
# 16. Task 5 F1：review 恢复不得复活 ai_permission_denied 步骤
# ---------------------------------------------------------------------------


async def test_permission_blocked_step_survives_review_recovery(session):
    user = await _user(session, "perm-t7-f1-recovery")
    conversation = await _conversation(session, user)
    plan = _plan(
        _step_def("s1", "project.create", {"code": "perm-t7-f1-a", "name": "a"}),
        _step_def("s2", "project.create", {"code": "perm-t7-f1-b", "name": "b"}),
    )
    task = await _task(
        session, user, plan, conversation_id=conversation.id,
    )
    await _grant(
        session, user, conversation.id, capability="project", action="create",
    )
    await _approve(session, user, task, key="s1")
    await _approve(session, user, task, key="s2")
    task_id = task.id

    await _set_perms(session, user.id)
    async with _client() as client:
        headers = _bearer(user.username)
        ran = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/run", headers=headers,
        )
        assert ran.status_code == 200, ran.text[:500]
        blocked = ran.json()
        assert blocked["steps"][0]["error_code"] == "ai_permission_denied"
        assert blocked["steps"][1]["status"] == "pending"

        # 编辑另一步并让 review 通过：只应恢复 blocked_by_plan_validation 的
        # 连带封锁，权限拒绝步骤必须保持 blocked + 原 error_code。
        patched = await client.patch(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/s2/input",
            headers=headers,
            json={"input": {"name": "renamed"}, "revision": blocked["revision"]},
        )
        assert patched.status_code == 200, patched.text[:500]
        steps = {step["step_key"]: step for step in patched.json()["steps"]}
        assert steps["s1"]["status"] == "blocked"
        assert steps["s1"]["error_code"] == "ai_permission_denied"
        assert steps["s2"]["status"] == "awaiting_approval"

        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}", headers=headers,
        )
        persisted = {step["step_key"]: step for step in detail.json()["steps"]}
        assert persisted["s1"]["status"] == "blocked"
        assert persisted["s1"]["error_code"] == "ai_permission_denied"

    s1 = await _step_row(session, task_id, "s1")
    assert s1.status == "blocked"
    assert s1.error_code == "ai_permission_denied"
    assert await _project_count(session, "perm-t7-f1-a") == 0
