"""Task 2：prefill 协议、计划规范化与任务列表体积。

覆盖：
- bank_operation.create 的 prefill 分支只校验不落库（行数 / 审计都不变）；
- prefill 仍走同一道只读 SQL / 捕获规则 / 跨项目数据源校验；
- normalize_apply_modes 按 page_state 与计划形状重写 apply_mode；
- registry.review 拒绝「prefill 被下游 $ref 依赖」与「同资源多步」；
- 任务列表不下发 step.output，详情仍下发；
- 提示词解释 page_state 而不是已删除的 page_context.page/overlay。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.routers import ai_assistant as router
from app.services.ai_assistant.v2.contracts import (
    TaskPlan, iter_step_output_references,
)
from app.services.ai_assistant.v2.planner import (
    _PLANNER_SYSTEM, normalize_apply_modes,
)
from app.services.ai_assistant.v2.tools import (
    BankOperationCreateInput, build_registry,
)
from app.services.ai_assistant.v2.workflow import WorkflowError


async def _seed(session, *, code: str = "v2prefill"):
    user = User(username=f"u-{code}", password_hash="x", is_admin=True)
    session.add(user)
    await session.flush()
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.flush()
    ds = DataSource(
        project_id=project.id, name="本地开发库", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    session.add(ds)
    await session.flush()
    return user, project, ds


def _definition(registry, name: str):
    definition = registry.get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


async def test_create_bank_operation_prefill_writes_nothing(session):
    user, project, ds = await _seed(session)
    definition = _definition(build_registry(session, user), "bank_operation.create")

    before_ops = await session.scalar(select(func.count(BankOperation.id)))
    before_audits = await session.scalar(select(func.count(AuditLog.id)))

    result = await definition.executor(BankOperationCreateInput(
        project_id=project.id, name="查询最近登录用户名", datasource_id=ds.id,
        sql_text="SELECT username FROM users ORDER BY last_login_at DESC LIMIT 1",
        capture_rules=[{"var": "last_login_username", "path": "$.username",
                        "scope": "interface"}],
        apply_mode="prefill",
    ))

    after_ops = await session.scalar(select(func.count(BankOperation.id)))
    after_audits = await session.scalar(select(func.count(AuditLog.id)))
    assert after_ops == before_ops
    assert after_audits == before_audits
    assert result["prefill"]["kind"] == "bank_op"
    assert result["prefill"]["identity"] == {
        "project_id": project.id, "operation_id": None,
    }
    assert result["prefill"]["display"] == {
        "name": "查询最近登录用户名", "datasource": ds.name,
    }
    fields = result["prefill"]["fields"]
    assert fields["name"] == "查询最近登录用户名"
    assert fields["datasource_id"] == ds.id
    assert fields["sql_text"].startswith("SELECT username")
    assert fields["timeout_ms"] == 5000
    assert fields["max_rows"] == 100
    assert fields["description"] is None
    assert fields["capture_rules"] == [{
        "var": "last_login_username", "path": "$.username",
        "scope": "interface",
    }]


async def test_create_bank_operation_prefill_still_validates(session):
    user, project, ds = await _seed(session, code="v2prefillbad")
    definition = _definition(build_registry(session, user), "bank_operation.create")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationCreateInput(
            project_id=project.id, name="写库", datasource_id=ds.id,
            sql_text="UPDATE users SET name = 'x'", apply_mode="prefill",
        ))
    assert exc.value.code == "invalid_operation"

    other = Project(code="prefillother", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    other_ds = DataSource(
        project_id=other.id, name="other-ds", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    session.add(other_ds)
    await session.flush()
    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationCreateInput(
            project_id=project.id, name="跨项目", datasource_id=other_ds.id,
            sql_text="SELECT 1", apply_mode="prefill",
        ))
    assert exc.value.code == "datasource_not_in_project"

    before = await session.scalar(select(func.count(BankOperation.id)))
    assert before == 0


# ---------------------------------------------------------------------------
# 计划规范化：服务端按 page_state + 计划形状决定 apply_mode
# ---------------------------------------------------------------------------


def make_plan(steps: list[tuple[str, dict]]) -> TaskPlan:
    built = []
    for index, (tool, data) in enumerate(steps, start=1):
        input_payload = dict(data)
        refs = sorted({
            ref.step_id for ref in iter_step_output_references(input_payload)
        })
        built.append({
            "step_id": f"s{index}",
            "tool": tool,
            "title": f"步骤 {index}",
            "preview": "",
            "rationale": "",
            "input": input_payload,
            "depends_on": refs,
        })
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "goal",
        "summary": "summary",
        "steps": built,
        "clarifications": [],
    })


def test_normalize_sets_direct_when_no_overlay():
    plan = make_plan([("bank_operation.create", {"apply_mode": "prefill"})])
    out = normalize_apply_modes(plan, page_state=None)
    assert out.steps[0].input["apply_mode"] == "direct"


def test_normalize_promotes_single_bank_op_on_bank_op_page():
    plan = make_plan([("bank_operation.create", {"project_id": 7})])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert out.steps[0].input["apply_mode"] == "prefill"


def test_normalize_keeps_direct_when_multiple_writes_share_resource():
    plan = make_plan([
        ("bank_operation.create", {"project_id": 7}),
        ("bank_operation.create", {"project_id": 7}),
    ])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert [step.input["apply_mode"] for step in out.steps] == [
        "direct", "direct",
    ]


def test_normalize_keeps_direct_when_step_has_downstream_reference():
    plan = make_plan([
        ("bank_operation.create", {"project_id": 7, "apply_mode": "prefill"}),
        ("api_steps.update", {
            "project_id": 7,
            "op_ids": [{
                "$ref": "step_output", "step_id": "s1", "path": "/id",
            }],
        }),
    ])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert out.steps[0].input["apply_mode"] == "direct"
    assert "apply_mode" not in out.steps[1].input


def test_normalize_removes_apply_mode_from_non_whitelisted_tools():
    plan = make_plan([("api.create", {"project_id": 7, "apply_mode": "prefill"})])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
    )
    assert "apply_mode" not in out.steps[0].input


# ---------------------------------------------------------------------------
# 计划校验：prefill 不得被下游 $ref 依赖，也不得同资源多步
# ---------------------------------------------------------------------------


def test_review_rejects_prefill_with_downstream_ref():
    registry = build_registry(None, None)
    plan = make_plan([
        ("bank_operation.create", {"apply_mode": "prefill"}),
        ("api_steps.update", {
            "op_ids": [{
                "$ref": "step_output", "step_id": "s1", "path": "/id",
            }],
        }),
    ])
    review = registry.review(plan)
    issues = [
        issue for issue in review.issues if issue.code == "prefill_not_allowed"
    ]
    assert issues
    assert issues[0].severity == "error"


def test_review_rejects_prefill_when_multiple_steps_share_resource():
    registry = build_registry(None, None)
    plan = make_plan([
        ("bank_operation.create", {"project_id": 7, "apply_mode": "prefill"}),
        ("bank_operation.create", {"project_id": 7, "apply_mode": "prefill"}),
    ])
    review = registry.review(plan)
    codes = [issue.code for issue in review.issues]
    assert codes.count("prefill_not_allowed") == 2


def test_review_rejects_prefill_outside_whitelist():
    registry = build_registry(None, None)
    plan = make_plan([("api.create", {"apply_mode": "prefill"})])
    review = registry.review(plan)
    assert any(issue.code == "prefill_not_allowed" for issue in review.issues)


def test_review_allows_single_prefill_step():
    registry = build_registry(None, None)
    plan = make_plan([
        ("bank_operation.create", {"project_id": 7, "apply_mode": "prefill"}),
    ])
    review = registry.review(plan)
    assert not any(
        issue.code == "prefill_not_allowed" for issue in review.issues
    )


# ---------------------------------------------------------------------------
# 任务列表不下发 steps[].output（3s 轮询不反复下发 20k SQL）
# ---------------------------------------------------------------------------


class _FakeSession:
    async def get(self, model, pk):
        return SimpleNamespace(id=pk, is_admin=False)


def _fake_task():
    return SimpleNamespace(
        id=1, request_text="r", plan_json={"clarifications": [], "steps": []},
        goal="g", summary="s", status="awaiting_approval", project_id=None,
        user_id=1,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        plan_version=2, revision=1, proposed_plan_json=None,
        replan_feedback=None,
    )


def _fake_step():
    return SimpleNamespace(
        step_key="s1", tool_name="project.create", status="completed",
        input_json={"code": "abc", "name": "ABC"}, dependency_keys=[],
        output_json={"id": 42, "sql_text": "SELECT 1"},
        error_code=None, error_detail=None, attempts=1,
    )


def test_task_list_omits_step_output_but_detail_keeps_it(monkeypatch):
    async def fake_steps(session, *, task_id):
        return [_fake_step()]

    monkeypatch.setattr(router, "v2_task_steps", fake_steps)
    listed = asyncio.run(router._v2_task_response(
        _FakeSession(), _fake_task(), include_plan=False, include_output=False,
    ))
    detail = asyncio.run(router._v2_task_response(_FakeSession(), _fake_task()))
    assert listed.steps[0].output is None
    assert detail.steps[0].output == {"id": 42, "sql_text": "SELECT 1"}


def test_list_route_passes_include_output_false(monkeypatch):
    calls: list[dict] = []

    async def fake_list(session, *, user_id, conversation_id=None):
        return [_fake_task()]

    async def fake_response(session, task, **kwargs):
        calls.append(kwargs)
        return "sentinel"

    monkeypatch.setattr(router, "v2_list_tasks", fake_list)
    monkeypatch.setattr(router, "_v2_task_response", fake_response)
    out = asyncio.run(
        router.list_v2_tasks(_FakeSession(), SimpleNamespace(id=1), None)
    )
    assert out == ["sentinel"]
    assert calls == [{"include_plan": False, "include_output": False}]


async def test_task_http_list_omits_output_but_detail_keeps_it(session):
    """真实走 GET /v2/tasks 与 /v2/tasks/{id}，而不是只测替身函数。"""
    import uuid

    from httpx import ASGITransport, AsyncClient

    from app.main import app
    from app.models.ai_workflow import AIWorkflowStep
    from app.security import create_access_token
    from app.services.ai_assistant.v2.workflow import create_task

    user, project, _ = await _seed(
        session, code=f"httplist-{uuid.uuid4().hex[:8]}",
    )
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "列表体积测试",
        "summary": "建一个项目",
        "steps": [{
            "step_id": "create_project",
            "tool": "project.create",
            "title": "创建项目",
            "input": {
                "code": f"list-{uuid.uuid4().hex[:8]}",
                "name": "列表体积测试",
            },
            "depends_on": [],
        }],
        "clarifications": [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None,
        project_id=project.id, plan=plan, request_text="列表体积测试",
    )
    step = await session.scalar(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )
    assert step is not None
    output = {"id": 42, "sql_text": "SELECT " + "x" * 4000}
    step.status = "completed"
    step.output_json = output
    await session.commit()

    headers = {
        "Authorization": f"Bearer {create_access_token(user.username)}",
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        listed_response = await client.get(
            "/api/v1/ai/assistant/v2/tasks", headers=headers,
        )
        detail_response = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )

    assert listed_response.status_code == 200, listed_response.text[:800]
    listed = next(
        item for item in listed_response.json() if item["id"] == task.id
    )
    assert listed["plan"] == {}
    assert listed["steps"][0]["output"] is None

    assert detail_response.status_code == 200, detail_response.text[:800]
    detail = detail_response.json()
    assert detail["plan"]["steps"][0]["step_id"] == "create_project"
    assert detail["steps"][0]["output"] == output


# ---------------------------------------------------------------------------
# 提示词：page_state 是当前页面，page/overlay 已从契约删除
# ---------------------------------------------------------------------------


def test_planner_system_explains_page_state_not_legacy_overlay():
    assert "page_context.page_state" in _PLANNER_SYSTEM
    assert "page_context.page names" not in _PLANNER_SYSTEM
    assert "page_context.overlay" not in _PLANNER_SYSTEM
    assert "never grants" in _PLANNER_SYSTEM


# ---------------------------------------------------------------------------
# /v2/plan 把 page_state hints 存进任务上下文，供 replan / 计划编辑复用
# ---------------------------------------------------------------------------


def _bank_op_plan_json(project_id: int, datasource_id: int) -> str:
    import json

    return json.dumps({
        "plan_version": "2",
        "goal": "新建数据银行查询",
        "summary": "新建一条只读查询",
        "steps": [{
            "step_id": "create_op",
            "tool": "bank_operation.create",
            "title": "新建查询",
            "preview": "查询用户",
            "input": {
                "project_id": project_id,
                "name": "查用户",
                "datasource_id": datasource_id,
                "sql_text": "SELECT id FROM users LIMIT 1",
            },
            "depends_on": [],
        }],
        "clarifications": [],
    })


async def test_plan_endpoint_persists_page_state_hints(session, monkeypatch):
    """初始 /v2/plan 落库的任务必须带 _page_state，且步骤已规范化。"""
    from httpx import ASGITransport, AsyncClient

    import app.services.ai_assist as ai_assist_mod
    from app.main import app
    from app.models.ai_config import AIConfig
    from app.models.ai_workflow import AIWorkflowTask
    from app.security import create_access_token
    from app.services.ai_assistant.permissions import set_permissions
    from app.services.secret_box import encrypt_secret

    user, project, ds = await _seed(session, code="v2planprefill")
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    session.add(AIConfig(
        name="prefill-cfg", scope="personal", owner_user_id=user.id,
        base_url="https://ai.example.com/v1", model="m1",
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    ))
    await session.commit()

    async def fake_llm(settings, messages):
        return _bank_op_plan_json(project.id, ds.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "新建一个只读查询操作",
                "locale": "zh-CN",
                "project_id": project.id,
                "page_state": {
                    "kind": "bank_op",
                    "project_id": project.id,
                },
            },
            headers={
                "Authorization": f"Bearer {create_access_token(user.username)}",
            },
        )

    assert response.status_code == 200, response.text[:800]
    data = response.json()
    assert data["task"] is not None, data
    step = data["task"]["steps"][0]
    assert step["input"]["apply_mode"] == "prefill"

    row = await session.get(AIWorkflowTask, data["task"]["id"])
    assert row is not None
    assert row.context_json["_page_state"] == {
        "page_kind": "bank_op",
        "project_id": project.id,
        "api_id": None,
        "example_id": None,
        "operation_id": None,
        "datasource_id": None,
        "readonly": False,
    }


def test_normalize_skips_completed_steps():
    """已完成步骤在 replan 里必须逐字保留，不能被补上 apply_mode。"""
    plan = make_plan([
        ("bank_operation.create", {"project_id": 7, "apply_mode": "direct"}),
    ])
    out = normalize_apply_modes(
        plan,
        {"page_kind": "bank_op", "project_id": 7, "operation_id": None},
        skip_step_ids={"s1"},
    )
    assert out.steps[0].input == {"project_id": 7, "apply_mode": "direct"}
