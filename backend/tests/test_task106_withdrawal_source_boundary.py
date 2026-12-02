"""Task106 基线：撤回请求的目标来源必须区分「本会话创建」与项目清单。

本文件只做测试先行基线，不改生产代码。当前已知风险（只读证据 S9）：
会话没有创建事实、items=[]、page_state=null、用户未点名时，项目可见接口
全量进入 delete allowlist，planner 可对普通项目接口生成 awaiting_approval
删除提案（不是实际删除）。

三条服务端端到端用例：
1. 无创建事实 + 「撤回本会话创建的接口」：不得生成可批准的普通项目接口
   删除提案；允许 blocked / needs_clarification / task=None，不强制 task=null。
2. 普通明确删除 + 托盘合法锚：仍应生成 awaiting_approval 提案（正控）。
3. 本会话确有 completed api.create 事实：应允许撤回该接口，且候选来源只含
   本会话创建项（正控）。

所有用例只走 /v2/plan；不 approve、不执行、不调用真实 LLM（fake planner
固定返回删除计划）。断言 API 表未变、步骤未执行（attempts=0、无 output/
effects）。
"""
from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.secret_box import encrypt_secret

PLAN_URL = "/api/v1/ai/assistant/v2/plan"
_EXECUTED = {"completed", "running", "approved"}


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    import app.config as config_mod

    for key in ("SIMMOCK_AI_BASE_URL", "SIMMOCK_AI_API_KEY", "SIMMOCK_AI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()
    yield
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user


def _personal(owner: User, name: str) -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model="m1",
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


async def _project(session, owner: User, code: str) -> Project:
    project = Project(code=code, name=code, owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def _api(session, project: Project, path: str) -> Api:
    api = Api(project_id=project.id, method="GET", path=path, name=path)
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _conversation(session, user: User, project: Project) -> AIConversation:
    # /v2/plan 与 get_owned_conversation 只接受 global 助手会话；项目由
    # 请求 project_id/task.project_id 绑定，会话本身不挂 project_id。
    conv = AIConversation(
        user_id=user.id, title="task106", scope="global", kind="assistant",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


async def _completed_create_task(
    session, user: User, conv: AIConversation, project: Project, api: Api,
) -> AIWorkflowTask:
    task = AIWorkflowTask(
        user_id=user.id, conversation_id=conv.id, project_id=project.id,
        request_text="创建接口", goal="创建接口", summary="创建接口",
        status="completed",
        plan_json={"plan_version": "2", "goal": "创建接口", "summary": "创建接口", "steps": []},
    )
    session.add(task)
    await session.flush()
    session.add(AIWorkflowStep(
        task_id=task.id,
        step_key="create_api",
        tool_name="api.create",
        input_json={},
        dependency_keys=[],
        status="completed",
        output_json={
            "id": api.id, "project_id": project.id, "name": api.name,
            "method": api.method, "path": api.path,
        },
        idempotency_key=f"task106-{uuid.uuid4().hex}",
    ))
    await session.commit()
    return task


def _delete_plan(api_id: int, goal: str = "撤回本会话创建的接口") -> str:
    return json.dumps({
        "plan_version": "2",
        "goal": goal,
        "summary": "「计划」\n删除一个接口。\n「将执行」\n1. 删除接口。",
        "steps": [{
            "step_id": "delete_api",
            "tool": "api.delete",
            "title": "删除接口",
            "preview": "删除接口。",
            "rationale": "用户要求撤回。",
            "input": {"api_id": api_id},
            "depends_on": [],
        }],
        "clarifications": [],
    }, ensure_ascii=False)


async def _post_plan(client: AsyncClient, username: str, payload: dict):
    return await client.post(
        PLAN_URL, json=payload, headers=_bearer(username),
    )


def _planner_wire(messages: list[dict]) -> dict:
    marker = "Return JSON only.\n"
    for message in reversed(messages):
        content = message.get("content") or ""
        if marker in content:
            return json.loads(content.split(marker, 1)[1])
    raise AssertionError(
        "no planner payload marker in captured messages: "
        + str([m.get("content", "")[:120] for m in messages])
    )


async def _api_rows(session, project_id: int) -> list[tuple]:
    rows = (await session.execute(
        select(Api.id, Api.method, Api.path, Api.name)
        .where(Api.project_id == project_id)
        .order_by(Api.id)
    )).all()
    return [tuple(row) for row in rows]


async def _assert_not_executed(session, data: dict) -> None:
    """只规划不执行：任务/步骤未进入执行态，无 output/effects。"""
    task = data.get("task")
    if task is not None:
        assert task["status"] not in _EXECUTED, task
        for step in task.get("steps") or []:
            assert step["status"] not in _EXECUTED, step
            assert step.get("attempts") == 0, step
            assert step.get("output") is None, step
            assert step.get("effects") == [], step
        db_steps = (await session.execute(
            select(AIWorkflowStep).where(AIWorkflowStep.task_id == task["id"])
        )).scalars().all()
        for step in db_steps:
            assert step.status not in _EXECUTED, step
            assert step.attempts == 0, step
            assert step.output_json is None, step


@pytest.mark.parametrize("text, expected", [
    ("撤回本会话创建的接口", True),
    ("撤回刚才那个接口", True),
    ("撤销上次的操作", True),
    ("把刚才那个删掉", True),
    ("删除刚才那个接口", True),
    ("undo the last task", True),
    ("roll back what you did", True),
    ("delete the previous API", True),
    ("删除这个接口", False),
    ("删除接口 /random/001", False),
    ("撤回接口 /random/001", False),
    ("撤回刚才那个接口 /random/001", False),
    ("删除所有接口", False),
    ("帮我创建一个接口", False),
    ("刚才那个接口是什么", False),
])
def test_mentions_session_withdrawal_matrix(text, expected):
    from app.services.ai_assistant.v2.withdrawal_candidates import (
        mentions_session_withdrawal,
    )

    assert mentions_session_withdrawal(text) is expected, text


@pytest.mark.asyncio
async def test_withdrawal_without_session_facts_does_not_propose_project_api(
    session, monkeypatch,
):
    """无创建事实：项目清单不得成为「本会话撤回」的删除来源。"""
    user = await _user(session, "t106-no-facts")
    session.add(_personal(user, "t106-no-facts-cfg"))
    await session.commit()
    project = await _project(session, user, "t106-no-facts-project")
    api = await _api(session, project, "/ordinary-api")
    conv = await _conversation(session, user, project)
    before = await _api_rows(session, project.id)

    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return _delete_plan(api.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _post_plan(client, "t106-no-facts", {
            "message": "撤回本会话创建的接口",
            "locale": "zh-CN",
            "project_id": project.id,
            "conversation_id": conv.id,
            "context": {
                "route": f"/projects/{project.id}/workbench",
                "project_id": project.id,
                "items": [],
            },
            "page_state": None,
        })

    assert response.status_code == 200, response.text[:500]
    data = response.json()
    task = data.get("task")

    # 先证「只提案、不执行、不改表」；最后再判目标来源边界。
    await _assert_not_executed(session, data)
    assert await _api_rows(session, project.id) == before, "规划阶段不得改 API 表"
    wire = _planner_wire(captured[-1])
    candidates = wire.get("withdrawal_candidates") or {}
    assert not candidates.get("entries"), "无创建事实时不得注入撤回候选"

    # 既有合同：HTTP200 + blocked + 精确 issue；不新增澄清契约、不强制 task=null。
    assert task is not None, data
    assert task["status"] == "blocked", {
        "status": task.get("status"), "issues": data.get("issues"),
        "steps": task.get("steps"),
    }
    codes = [issue["code"] for issue in data.get("issues") or []]
    assert "api_reference_outside_context" in codes, data.get("issues")
    for step in task.get("steps") or []:
        assert step["status"] not in {"awaiting_approval", "approved", "running", "completed"}, step


@pytest.mark.asyncio
async def test_explicit_delete_with_tray_anchor_still_proposes(session, monkeypatch):
    """正控：明确删除 + 托盘合法锚仍应生成待批准提案。"""
    user = await _user(session, "t106-explicit")
    session.add(_personal(user, "t106-explicit-cfg"))
    await session.commit()
    project = await _project(session, user, "t106-explicit-project")
    api = await _api(session, project, "/explicit-delete")
    conv = await _conversation(session, user, project)
    before = await _api_rows(session, project.id)

    async def fake_llm(settings, messages):
        return _delete_plan(api.id, goal="删除指定接口")

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _post_plan(client, "t106-explicit", {
            "message": "删除这个接口",
            "locale": "zh-CN",
            "project_id": project.id,
            "conversation_id": conv.id,
            "context": {
                "route": f"/projects/{project.id}/workbench",
                "project_id": project.id,
                "items": [{"client_id": "c1", "kind": "api", "id": api.id}],
            },
            "page_state": None,
        })

    assert response.status_code == 200, response.text[:500]
    data = response.json()
    task = data["task"]
    assert task is not None, data
    assert task["status"] == "awaiting_approval", task
    assert [s["tool_name"] for s in task["steps"]] == ["api.delete"], task
    assert task["steps"][0]["input"]["api_id"] == api.id, task
    codes = [issue["code"] for issue in data.get("issues") or []]
    assert "api_reference_outside_context" not in codes, data.get("issues")
    await _assert_not_executed(session, data)
    assert await _api_rows(session, project.id) == before


@pytest.mark.asyncio
async def test_withdrawal_with_completed_create_fact_targets_created_api(
    session, monkeypatch,
):
    """正控：本会话 completed api.create 事实可作为撤回来源。"""
    user = await _user(session, "t106-created")
    session.add(_personal(user, "t106-created-cfg"))
    await session.commit()
    project = await _project(session, user, "t106-created-project")
    created = await _api(session, project, "/created-this-session")
    other = await _api(session, project, "/preexisting-other")
    conv = await _conversation(session, user, project)
    await _completed_create_task(session, user, conv, project, created)
    before = await _api_rows(session, project.id)

    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return _delete_plan(created.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _post_plan(client, "t106-created", {
            "message": "撤回本会话创建的接口",
            "locale": "zh-CN",
            "project_id": project.id,
            "conversation_id": conv.id,
            "context": {
                "route": f"/projects/{project.id}/workbench",
                "project_id": project.id,
                "items": [],
            },
            "page_state": None,
        })

    assert response.status_code == 200, response.text[:500]
    data = response.json()
    task = data["task"]
    assert task is not None, data
    assert task["status"] == "awaiting_approval", task
    assert task["steps"][0]["tool_name"] == "api.delete", task
    assert task["steps"][0]["input"]["api_id"] == created.id, task
    codes = [issue["code"] for issue in data.get("issues") or []]
    assert "api_reference_outside_context" not in codes, data.get("issues")
    await _assert_not_executed(session, data)
    assert await _api_rows(session, project.id) == before

    wire = _planner_wire(captured[-1])
    entries = (wire.get("withdrawal_candidates") or {}).get("entries") or []
    ids = {entry.get("id") for entry in entries}
    assert created.id in ids, entries
    assert other.id not in ids, entries
    facts = wire.get("executed_task_facts") or ""
    assert "api.create" in facts and str(created.id) in facts, facts


@pytest.mark.asyncio
async def test_session_withdrawal_cannot_target_preexisting_project_api(
    session, monkeypatch,
):
    """反控：同会话只创建 A 时，普通项目 B 不能成为撤回目标。"""
    user = await _user(session, "t106-wrong-target")
    session.add(_personal(user, "t106-wrong-target-cfg"))
    await session.commit()
    project = await _project(session, user, "t106-wrong-target-project")
    created = await _api(session, project, "/created-a")
    ordinary = await _api(session, project, "/ordinary-b")
    conv = await _conversation(session, user, project)
    await _completed_create_task(session, user, conv, project, created)
    before = await _api_rows(session, project.id)

    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return _delete_plan(ordinary.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _post_plan(client, "t106-wrong-target", {
            "message": "撤回本会话创建的接口",
            "locale": "zh-CN",
            "project_id": project.id,
            "conversation_id": conv.id,
            "context": {
                "route": f"/projects/{project.id}/workbench",
                "project_id": project.id,
                "items": [],
            },
            "page_state": None,
        })

    assert response.status_code == 200, response.text[:500]
    data = response.json()
    task = data["task"]
    assert task is not None, data
    assert task["status"] == "blocked", {
        "status": task.get("status"), "issues": data.get("issues"),
        "steps": task.get("steps"),
    }
    codes = [issue["code"] for issue in data.get("issues") or []]
    assert "api_reference_outside_context" in codes, data.get("issues")
    await _assert_not_executed(session, data)
    assert await _api_rows(session, project.id) == before, "反控不得删除任何 API"

    wire = _planner_wire(captured[-1])
    entries = (wire.get("withdrawal_candidates") or {}).get("entries") or []
    ids = {entry.get("id") for entry in entries}
    assert created.id in ids, entries
    assert ordinary.id not in ids, entries
