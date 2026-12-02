"""V2 写工具：bank_operation.create / api_steps.update。

对应 2026-11-04 需求：前置条件、后置条件、全局变量、资源库都应能由 AI
新增/修改/删除。本文件覆盖阶段一——「新建数据银行操作并挂到前后置步骤」。

对抗性要点：
- 只读闸门：可写 SQL、坏 JSONPath/正则一律拒（与 UI 建操作同一道闸）。
- 跨项目 id：数据源/操作/接口一律按 project_id 过滤，不泄露存在性。
- 授权动作：api_steps.update 的 grant_action 是 update；授权端点与执行
  端点任何一处写死 create 都会让「点完授权仍执行不了」。
- 前端不能伪造 project_resources：数据源清单只由服务端查库注入。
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
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.authorize import AICapabilityGrant
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.planner import build_planner_messages
from app.services.ai_assistant.v2.tools import (
    MAX_API_STEPS,
    ApiStepsUpdateInput,
    BankOperationCreateInput,
    NewCaptureRule,
    _merge_steps,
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


async def _seed(session, *, code: str = "v2bank"):
    user = User(username=f"u-{code}", password_hash="x", is_admin=True)
    session.add(user)
    await session.flush()
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.flush()
    ds = DataSource(
        project_id=project.id, name="dev", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="demo", username="reader", password_enc="enc",
    )
    session.add(ds)
    await session.flush()
    api = Api(project_id=project.id, method="GET", path="/hello", name="hello")
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id, name="默认响应", is_default=True, response_body="{}",
    )
    session.add(example)
    await session.flush()
    return user, project, ds, api, example


async def _make_op(session, project, ds, *, name="查用户", sql="SELECT 1") -> BankOperation:
    op = BankOperation(
        project_id=project.id, name=name, op_type="db_query",
        datasource_id=ds.id, sql_text=sql, is_write=False,
    )
    session.add(op)
    await session.flush()
    return op


def _definition(registry, name: str):
    definition = registry.get(name)
    assert definition is not None, f"{name} 未注册"
    return definition


# ---------------------------------------------------------------------------
# bank_operation.create
# ---------------------------------------------------------------------------


async def test_create_bank_operation_persists_readonly_op_with_capture(session):
    user, project, ds, api, example = await _seed(session)
    registry = build_registry(session, user)
    definition = _definition(registry, "bank_operation.create")

    out = await definition.executor(BankOperationCreateInput(
        project_id=project.id,
        name="查用户",
        datasource_id=ds.id,
        sql_text="SELECT id, name FROM users LIMIT 1",
        capture_rules=[{
            "var": "user_id", "path": "$.rows[0].id", "scope": "interface",
        }],
    ))

    assert out["project_id"] == project.id
    assert out["op_type"] == "db_query"
    op = await session.get(BankOperation, out["id"])
    assert op is not None
    assert op.is_write is False
    assert op.datasource_id == ds.id
    assert op.capture_rules == [
        {"var": "user_id", "path": "$.rows[0].id", "scope": "interface"},
    ]


async def test_create_bank_operation_rejects_write_sql_and_bad_capture(session):
    user, project, ds, api, example = await _seed(session)
    definition = _definition(build_registry(session, user), "bank_operation.create")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationCreateInput(
            project_id=project.id, name="写库", datasource_id=ds.id,
            sql_text="UPDATE users SET name = 'x'",
        ))
    assert exc.value.code == "invalid_operation"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationCreateInput(
            project_id=project.id, name="坏路径", datasource_id=ds.id,
            sql_text="SELECT 1",
            capture_rules=[{"var": "x", "path": "$.["}],
        ))
    assert exc.value.code == "invalid_operation"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationCreateInput(
            project_id=project.id, name="坏正则", datasource_id=ds.id,
            sql_text="SELECT 1",
            capture_rules=[{"var": "x", "regex": "(["}],
        ))
    assert exc.value.code == "invalid_operation"


async def test_create_bank_operation_rejects_cross_project_datasource(session):
    user, project, ds, api, example = await _seed(session)
    other = Project(code="otherbank", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    ds2 = DataSource(
        project_id=other.id, name="other-ds", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="demo", username="reader", password_enc="enc",
    )
    session.add(ds2)
    await session.flush()
    definition = _definition(build_registry(session, user), "bank_operation.create")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(BankOperationCreateInput(
            project_id=project.id, name="跨项目", datasource_id=ds2.id,
            sql_text="SELECT 1",
        ))
    assert exc.value.code == "datasource_not_in_project"


def test_bank_operation_input_forbids_write_flag_and_bad_variable_names():
    """模型不能把 is_write 打开；捕获变量名必须是裸标识符。"""
    with pytest.raises(ValidationError):
        BankOperationCreateInput(
            project_id=1, name="x", datasource_id=1, sql_text="SELECT 1",
            is_write=True,
        )
    with pytest.raises(ValidationError):
        NewCaptureRule(var="1bad", path="$.x")
    with pytest.raises(ValidationError):
        NewCaptureRule(var="bad name", path="$.x")


# ---------------------------------------------------------------------------
# api_steps.update
# ---------------------------------------------------------------------------


def test_merge_steps_append_dedupes_and_replace_removes():
    before = [{"op_id": 1, "timeout_ms": 500}]
    assert _merge_steps(before, [1, 2], "append") == [
        {"op_id": 1, "timeout_ms": 500}, {"op_id": 2},
    ]
    assert _merge_steps(before, [3], "replace") == [{"op_id": 3}]
    assert _merge_steps([{"op_id": 1}, {"op_id": 2}], [1], "remove") == [
        {"op_id": 2},
    ]


def test_merge_steps_rejects_more_than_limit():
    with pytest.raises(WorkflowError) as exc:
        _merge_steps([], list(range(1, MAX_API_STEPS + 2)), "replace")
    assert exc.value.code == "too_many_steps"


async def test_update_api_steps_appends_to_default_example(session):
    user, project, ds, api, example = await _seed(session)
    op1 = await _make_op(session, project, ds, name="op1")
    op2 = await _make_op(session, project, ds, name="op2")
    # 非默认示例 id 更小，默认示例必须按 is_default 优先而不是 id
    older = ApiExample(
        api_id=api.id, name="旧示例", is_default=False, response_body="{}",
        pre_steps=[{"op_id": op1.id}],
    )
    session.add(older)
    await session.flush()
    definition = _definition(build_registry(session, user), "api_steps.update")

    out = await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, op_ids=[op1.id, op2.id],
    ))

    assert out["example_id"] == example.id
    assert out["before"] == []
    assert out["after"] == [{"op_id": op1.id}, {"op_id": op2.id}]
    await session.refresh(example)
    assert example.pre_steps == [{"op_id": op1.id}, {"op_id": op2.id}]
    await session.refresh(older)
    assert older.pre_steps == [{"op_id": op1.id}]


async def test_update_api_steps_replace_remove_and_clear(session):
    user, project, ds, api, example = await _seed(session)
    op1 = await _make_op(session, project, ds, name="op1")
    op2 = await _make_op(session, project, ds, name="op2")
    example.pre_steps = [{"op_id": op1.id}, {"op_id": op2.id}]
    session.add(example)
    await session.flush()
    definition = _definition(build_registry(session, user), "api_steps.update")

    out = await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, op_ids=[op2.id], mode="replace",
    ))
    assert out["after"] == [{"op_id": op2.id}]

    out = await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, op_ids=[op2.id], mode="remove",
    ))
    assert out["after"] == []
    await session.refresh(example)
    assert example.pre_steps is None


async def test_update_api_steps_writes_api_level_pre_and_post(session):
    user, project, ds, api, example = await _seed(session)
    op1 = await _make_op(session, project, ds, name="op1")
    definition = _definition(build_registry(session, user), "api_steps.update")

    await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, target="api_pre", op_ids=[op1.id],
    ))
    await definition.executor(ApiStepsUpdateInput(
        project_id=project.id, api_id=api.id, target="api_post", op_ids=[op1.id],
    ))

    await session.refresh(api)
    assert api.pre_steps == [{"op_id": op1.id}]
    assert api.post_steps == [{"op_id": op1.id}]


async def test_update_api_steps_rejects_cross_project_targets(session):
    user, project, ds, api, example = await _seed(session)
    other = Project(code="othersteps", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    other_ds = DataSource(
        project_id=other.id, name="other-ds", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="demo", username="reader", password_enc="enc",
    )
    session.add(other_ds)
    await session.flush()
    other_api = Api(project_id=other.id, method="GET", path="/other", name="other")
    session.add(other_api)
    await session.flush()
    other_op = await _make_op(session, other, other_ds, name="other-op")
    definition = _definition(build_registry(session, user), "api_steps.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ApiStepsUpdateInput(
            project_id=project.id, api_id=other_api.id, op_ids=[other_op.id],
        ))
    assert exc.value.code == "api_not_in_project"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ApiStepsUpdateInput(
            project_id=project.id, api_id=api.id, op_ids=[other_op.id],
        ))
    assert exc.value.code == "operation_not_in_project"

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ApiStepsUpdateInput(
            project_id=project.id, api_id=api.id, mode="append", op_ids=[],
        ))
    assert exc.value.code == "steps_required"


async def test_update_api_steps_rejects_unrelated_example(session):
    user, project, ds, api, example = await _seed(session)
    other_api = Api(project_id=project.id, method="GET", path="/other", name="other")
    session.add(other_api)
    await session.flush()
    other_example = ApiExample(api_id=other_api.id, name="别的模板", response_body="{}")
    session.add(other_example)
    await session.flush()
    op = await _make_op(session, project, ds)
    definition = _definition(build_registry(session, user), "api_steps.update")

    with pytest.raises(WorkflowError) as exc:
        await definition.executor(ApiStepsUpdateInput(
            project_id=project.id, api_id=api.id,
            example_id=other_example.id, op_ids=[op.id],
        ))
    assert exc.value.code == "example_not_in_api"


# ---------------------------------------------------------------------------
# 授权：grant_action 必须来自工具定义
# ---------------------------------------------------------------------------


def test_registry_declares_update_grant_for_api_steps():
    registry = build_registry(None, None)
    create_op = _definition(registry, "bank_operation.create")
    update_steps = _definition(registry, "api_steps.update")
    assert create_op.capability == "pre_steps"
    assert create_op.grant_action == "create"
    assert update_steps.capability == "pre_steps"
    assert update_steps.grant_action == "update"
    assert update_steps.action == "update"
    assert update_steps.approval == "per_step"
    assert update_steps.requires_project is True


async def test_grant_then_run_api_steps_uses_update_action(session):
    """端到端：授权端点写 update 授权，执行端点按 update 校验。

    任一端写死 create，run 都会以 capability_grant_required 失败。
    """
    user, project, ds, api, example = await _seed(session)
    await _open_permissions(session, user)
    op = await _make_op(session, project, ds)
    conversation = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="挂前置步骤",
    )
    session.add(conversation)
    await session.flush()
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "把数据银行操作挂到模板前置步骤",
        "summary": "把已有查询操作挂到默认模板的前置步骤",
        "steps": [{
            "step_id": "attach_steps",
            "tool": "api_steps.update",
            "title": "挂载前置步骤",
            "preview": "把“查用户”挂到默认模板的前置步骤",
            "rationale": "用户要求渲染前先查用户",
            "input": {
                "project_id": project.id, "api_id": api.id,
                "op_ids": [op.id], "target": "example_pre",
            },
            "depends_on": [],
        }],
        "clarifications": [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=conversation.id,
        project_id=project.id, plan=plan, request_text="给这个接口加前置条件",
    )
    headers = _bearer(user.username)
    async with _client() as client:
        detail = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        ))
        assert detail.status_code == 200, detail.text
        digest = detail.json()["steps"][0]["approval_digest"]
        assert digest

        granted = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/attach_steps/grant",
            headers=headers,
        )
        assert granted.status_code == 200, granted.text

        actions = (await session.execute(
            select(AICapabilityGrant.action).where(
                AICapabilityGrant.conversation_id == conversation.id,
            )
        )).scalars().all()
        assert list(actions) == ["update"]

        approved = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/attach_steps/approve",
            headers=headers, json={"digest": digest},
        )
        assert approved.status_code == 200, approved.text

        ran = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/run", headers=headers,
        )
        assert ran.status_code == 200, ran.text
        body = ran.json()
        assert body["steps"][0]["status"] == "completed", body
        assert body["steps"][0]["output"]["after"] == [{"op_id": op.id}]

    await session.refresh(example)
    assert example.pre_steps == [{"op_id": op.id}]


async def test_step_output_reference_resolves_before_execution(session):
    """两步计划：bank_operation.create → api_steps.update 的 /id 引用。"""
    user, project, ds, api, example = await _seed(session)
    await _open_permissions(session, user)
    conversation = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="建操作并挂载",
    )
    session.add(conversation)
    await session.flush()
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "新建只读查询并挂到模板",
        "summary": "先建操作，再把它的 id 挂到默认模板前置步骤",
        "steps": [
            {
                "step_id": "create_op",
                "tool": "bank_operation.create",
                "title": "新建查询操作",
                "preview": "新建一条只读查询，捕获 user_id",
                "input": {
                    "project_id": project.id, "name": "查用户",
                    "datasource_id": ds.id,
                    "sql_text": "SELECT id FROM users LIMIT 1",
                    "capture_rules": [{
                        "var": "user_id", "path": "$.rows[0].id",
                        "scope": "interface",
                    }],
                },
            },
            {
                "step_id": "attach_steps",
                "tool": "api_steps.update",
                "title": "挂载前置步骤",
                "preview": "把新建的查询挂到默认模板的前置步骤",
                "input": {
                    "project_id": project.id, "api_id": api.id,
                    "op_ids": [{
                        "$ref": "step_output", "step_id": "create_op",
                        "path": "/id",
                    }],
                },
                "depends_on": ["create_op"],
            },
        ],
        "clarifications": [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=conversation.id,
        project_id=project.id, plan=plan, request_text="先查库再渲染",
    )
    headers = _bearer(user.username)
    async with _client() as client:
        for _ in range(2):
            detail = (await client.get(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
            )).json()
            pending = next(
                step for step in detail["steps"]
                if step["status"] in {"awaiting_approval", "pending"}
            )
            granted = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/"
                f"{pending['step_key']}/grant",
                headers=headers,
            )
            assert granted.status_code == 200, granted.text
            approved = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/"
                f"{pending['step_key']}/approve",
                headers=headers, json={"digest": pending["approval_digest"]},
            )
            assert approved.status_code == 200, approved.text
            ran = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/run", headers=headers,
            )
            assert ran.status_code == 200, ran.text
            assert ran.json()["steps"][0]["status"] == "completed", ran.text

    steps = {step.step_key: step for step in await task_steps(session, task_id=task.id)}
    op_id = steps["create_op"].output_json["id"]
    await session.refresh(example)
    assert example.pre_steps == [{"op_id": op_id}]


# ---------------------------------------------------------------------------
# planner 注入数据源清单
# ---------------------------------------------------------------------------


def _planner_context(messages) -> dict:
    return json.loads(messages[1]["content"].split("\n", 1)[1])["page_context"]


def test_planner_receives_server_side_datasource_list():
    messages = build_planner_messages(
        request="给这个接口加一个查库前置条件",
        context={"project_id": 2},
        registry=build_registry(None, None),
        resources={"datasources": [
            {"id": 4, "name": "dev", "db_type": "mysql"},
        ]},
    )
    assert _planner_context(messages)["project_resources"] == {
        "datasources": [{"id": 4, "name": "dev", "db_type": "mysql"}],
    }


def test_planner_drops_frontend_forged_resources():
    """前端 context 只允许白名单键；伪造的数据源清单必须被丢弃。"""
    messages = build_planner_messages(
        request="给这个接口加一个查库前置条件",
        context={
            "project_id": 2,
            "project_resources": {
                "datasources": [{"id": 999, "name": "evil", "db_type": "mysql"}],
            },
        },
        registry=build_registry(None, None),
    )
    assert "project_resources" not in _planner_context(messages)
