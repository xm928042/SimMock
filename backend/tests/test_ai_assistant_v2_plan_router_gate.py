"""/v2/plan 的 Router 硬门接线（B2-01b，验收 12/19）。

契约：
- 只读问答：不调规划器（_call_llm 计数 0）、不建任务、不写消息，
  响应 kind="answer" 且 intent_reason 非空。
- 写动词：照旧进规划器（计数 1）、建任务，响应 kind="write"。
- 显式导航覆盖 answer 分类：规划器仍被调用、建任务；此时 kind=None
  （表示链路不是 Router 决定的），避免前端把有任务的请求判成纯问答。
- 含糊写：kind="answer"、reason="write_intent_ambiguous"。
- 无意图证据（default_answer）：**不**短路，仍进规划器，kind=None。
"""
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.ai_workflow import AIWorkflowTask
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.secret_box import encrypt_secret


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


_ONE_STEP_PLAN = """{
  "plan_version": "2",
  "goal": "Create a project",
  "summary": "Create one project.",
  "steps": [{
    "step_id": "make_project", "tool": "project.create", "title": "Create project",
    "input": {"name": "probe", "code": "probe"},
    "depends_on": []
  }],
  "clarifications": []
}"""


async def _project(session, owner: User, code: str) -> Project:
    project = Project(code=code, name=code, owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def _plan(client, message: str, headers: dict, *, project_id: int | None = None,
                page_state: dict | None = None):
    body: dict = {"message": message, "locale": "zh-CN"}
    if project_id is not None:
        # 路由用例的 mock 计划不再含 project.create（P1-02 后闸门只看用户
        # 原句是否整句新建命令，上下文不再是放行理由）。target 由顶层
        # project_id 决定，context 同步带上页面事实（与前端真实载荷一致）。
        body["project_id"] = project_id
        body["context"] = {
            "project_id": project_id,
            "route": f"/projects/{project_id}/workbench",
        }
    if page_state is not None:
        body["page_state"] = page_state
    return await client.post(
        "/api/v1/ai/assistant/v2/plan",
        json=body,
        headers=headers,
    )


def _update_plan(project_id: int) -> str:
    """非 project.create 的写步骤：P1-02 后闸门不再按上下文放行建项目。"""
    return json.dumps({
        "plan_version": "2",
        "goal": "Update one project",
        "summary": "Update one project.",
        "steps": [{
            "step_id": "update_project", "tool": "project.update",
            "title": "Update project",
            "input": {"project_id": project_id, "name": "probe"},
            "depends_on": [],
        }],
        "clarifications": [],
    })


async def test_read_only_question_answers_without_calling_planner(session, monkeypatch):
    """只读问句：规划器 0 调用、无任务/消息落库，kind=answer。"""
    user = await _user(session, "rg1")
    session.add(_personal(user, "rg1-cfg"))
    await session.commit()

    calls = {"n": 0}

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return _ONE_STEP_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(client, "这个接口是干什么的", _bearer("rg1"))
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert calls["n"] == 0, f"answer 路径不得调规划器，实际 {calls['n']} 次"
    assert data["task"] is None, data
    assert data["kind"] == "answer", data
    assert data["intent_reason"], "answer 分类必须带 reason"

    conv_id = data["conversation_id"]
    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert tasks == [], f"answer 路径不应建任务，得到 {len(tasks)} 行"
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id),
    )).scalars().all()
    assert msgs == [], f"answer 路径不落消息（由 /stream 落库），得到 {len(msgs)} 行"


async def test_write_verb_still_reaches_planner_with_kind_write(session, monkeypatch):
    """写动词：规划器 1 调用、建任务，kind=write（硬门不能把写判成问答）。"""
    user = await _user(session, "rg2")
    session.add(_personal(user, "rg2-cfg"))
    await session.commit()
    project = await _project(session, user, "rg2-project")

    calls = {"n": 0}

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return _update_plan(project.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(
            client, "帮我新建一个接口", _bearer("rg2"),
            project_id=project.id,
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert calls["n"] == 1, f"写路径应调规划器 1 次，实际 {calls['n']} 次"
    assert data["task"] is not None, data
    assert data["kind"] == "write", data
    assert data["intent_reason"] and "write" in data["intent_reason"], data


@pytest.mark.parametrize("message", [
    "打开接口详情", "可以打开接口详情吗？", "可以切到接口详情吗？", "可以回到设置吗？",
    "可以切到「接口详情」吗？", "可以打开「接口详情」吗？",
])
async def test_explicit_navigation_is_not_stolen_by_answer_gate(session, monkeypatch, message):
    """显式导航：Router 判 answer 但既有导航链路优先；kind=None 表示不是 Router 决定。"""
    user = await _user(session, "rg3")
    session.add(_personal(user, "rg3-cfg"))
    await session.commit()
    project = await _project(session, user, "rg3-project")

    calls = {"n": 0}

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return _update_plan(project.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(
            client, message, _bearer("rg3"),
            project_id=project.id,
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert calls["n"] == 1, f"显式导航应照旧进规划器，实际 {calls['n']} 次"
    assert data["task"] is not None, data
    assert data["kind"] is None, data
    assert data["intent_reason"] is None, data


async def test_no_evidence_message_still_reaches_planner(session, monkeypatch):
    """default_answer（无意图证据）不得短路：规划器仍被调用，kind=None。"""
    user = await _user(session, "rg5")
    session.add(_personal(user, "rg5-cfg"))
    await session.commit()

    calls = {"n": 0}

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return _ONE_STEP_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(client, "你好", _bearer("rg5"))
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert calls["n"] == 1, f"无证据消息应交规划器判定，实际 {calls['n']} 次"
    assert data["kind"] is None, data
    assert data["intent_reason"] is None, data


async def test_ambiguous_write_wish_reports_typed_reason(session, monkeypatch):
    """含糊写意图：answer + write_intent_ambiguous，仍然 0 次规划器调用。"""
    user = await _user(session, "rg4")
    session.add(_personal(user, "rg4-cfg"))
    await session.commit()

    calls = {"n": 0}

    async def fake_llm(settings, messages):
        calls["n"] += 1
        return _ONE_STEP_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(client, "用不用改一下？", _bearer("rg4"))
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert calls["n"] == 0, data
    assert data["task"] is None, data
    assert data["kind"] == "answer", data
    assert data["intent_reason"] == "write_intent_ambiguous", data


@pytest.mark.parametrize(("message", "kind"), [
    ("能不能帮我删掉接口 200？", "write"),
    ("能不能帮我删掉接口 550？", "write"),
    ("能不能帮我删掉接口 553？", "write"),
    ("请把接口 554 改名为 billing，并查昨天的调用日志", "write"),
    ("删除接口 553，然后查最近 500 错误日志", "write"),
    ("不要删除接口 550；请把接口 554 改名为 billing 并查调用日志", "write"),
    ("能否试一下 GET 接口 553？", "execute"),
    ("可否帮我删了接口 499？", "write"),
    ("可否帮我删了接口 499，然后列出昨天的调用日志？", "write"),
    ("别删除接口 401；麻烦你将接口 499 移除，可以吗？", "write"),
    ("把接口 201 改名为「风险核查」，可以吗？", "write"),
    ("把接口 201 改名为「调试样例」，可以吗？", "write"),
    ("请调用接口 553", "execute"),
])
async def test_resource_actions_reach_planner_with_full_request(
    session, monkeypatch, message, kind,
):
    """只 stub 模型；保留目标/审批链，确认请求没有被截成日志半句。"""
    user = await _user(session, "polite-write")
    session.add(_personal(user, "polite-cfg"))
    project = await _project(session, user, "polite-project")
    requests = []

    async def fake_llm(settings, messages):
        payload = json.loads(messages[-1]["content"].split("\n", 1)[1])
        requests.append(payload["user_request"])
        # 与本文件既有硬门测试同样，只验证路由，不让测试执行删除。
        return _update_plan(project.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await _plan(client, message, _bearer(user.username), project_id=project.id)
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert requests == [message]
    assert data["task"] is not None, data
    assert data["kind"] == kind, data
    assert data["intent_reason"], data
    assert data["task"]["status"] != "completed", data
    rows = (await session.execute(select(AIMessage).where(
        AIMessage.conversation_id == data["conversation_id"], AIMessage.role == "user",
    ))).scalars().all()
    assert [row.content for row in rows] == [message]
    tasks = (await session.execute(select(AIWorkflowTask).where(
        AIWorkflowTask.conversation_id == data["conversation_id"],
    ))).scalars().all()
    assert len(tasks) == 1
    await session.refresh(project)
    assert project.name == "polite-project", "规划阶段不得执行写步骤"


@pytest.mark.parametrize("message", [
    "接口 553 的调用方式怎么写？",
    "接口 599 何时创建？",
    "先别删除接口 553，我只是问问能否调用",
    "最近删除的接口 553 有哪些？",
    "如何删除接口 553？",
    "能不能先告诉我删除变量 499 有什么风险？",
    "可不可以解释一下移除接口 #400 的先决条件？",
    "不要切到接口详情；我只是问问它是什么",
])
async def test_resource_knowledge_history_and_negation_stay_read_only(
    session, monkeypatch, message,
):
    user = await _user(session, "polite-read")
    session.add(_personal(user, "read-cfg"))
    project = await _project(session, user, "read-project")
    calls = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        return _update_plan(project.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await _plan(client, message, _bearer(user.username), project_id=project.id)
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert calls == [], data
    assert data["task"] is None, data
    assert data["kind"] == "answer", data
    assert data["intent_reason"] == "read_question", data
    assert (await session.execute(select(AIWorkflowTask).where(
        AIWorkflowTask.conversation_id == data["conversation_id"],
    ))).scalars().all() == []
    assert (await session.execute(select(AIMessage).where(
        AIMessage.conversation_id == data["conversation_id"],
    ))).scalars().all() == []


@pytest.mark.parametrize(("message", "invalid_page"), [
    ("查接口 554 昨天的调用日志", True),
    ("先别删除接口 553，查最近 500 错误日志", True),
    ("查过去两小时调用失败的接口", False),
    ("帮我统计接口调用失败次数", False),
    ("排查过去两小时调用失败的接口", False),
    ("能不能先告诉我删除变量 499 有什么风险？另外请查昨天的调用日志。", False),
    ("我还没删除接口499；查昨天的调用日志", False),
    ("接口 499 昨天已经删除了，列出上周的请求日志？", False),
])
async def test_pure_resource_logs_keep_config_and_page_independent_shortcut(
    session, monkeypatch, message, invalid_page,
):
    user = await _user(session, "polite-log")
    project = await _project(session, user, "polite-log-project")
    calls = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        return _ONE_STEP_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await _plan(client, message, _bearer(user.username),
                               project_id=987654321 if invalid_page else project.id)
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert calls == []
    assert data["task"] is None and data["plan"] == {}, data
    assert data["kind"] is None, data
    assert (await session.execute(select(AIMessage).where(
        AIMessage.conversation_id == data["conversation_id"],
    ))).scalars().all() == []


@pytest.mark.parametrize("message", [
    "弄个接口，然后生成响应模板",
    "搞个接口，然后生成响应模板",
    "再帮我改成蓝色，然后查昨天的调用日志",
    "帮我把这个接口的名字改一下，然后列出503的错误日志？",
])
async def test_page_mixed_request_keeps_whole_planning_or_explicit_clarification(
    session, monkeypatch, message,
):
    from app.models.api import Api

    user = await _user(session, "polite-page")
    session.add(_personal(user, "page-cfg"))
    project = await _project(session, user, "page-project")
    api = Api(project_id=project.id, method="GET", path="/page-probe")
    session.add(api)
    await session.commit()
    requests = []

    async def fake_llm(settings, messages):
        requests.append(json.loads(messages[-1]["content"].split("\n", 1)[1])["user_request"])
        return _update_plan(project.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await _plan(client, message, _bearer(user.username), project_id=project.id,
                               page_state={"kind": "example_editor", "project_id": project.id,
                                           "api_id": api.id, "current_body": "{}"})
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["generation"] is None, "不得把同句另一操作截掉后只生成页面内容"
    if data["context_missing"]:
        assert data["task"] is None and requests in ([], [message]), data
    else:
        assert requests == [message], data
        assert data["task"] is not None and data["task"]["status"] != "completed", data
        assert data["kind"] != "answer", data
        messages = (await session.execute(select(AIMessage).where(
            AIMessage.conversation_id == data["conversation_id"], AIMessage.role == "user",
        ))).scalars().all()
        assert [row.content for row in messages] == [message]
    await session.refresh(project)
    assert project.name == "page-project"
