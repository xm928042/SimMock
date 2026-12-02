"""撤回/删除请求的初始规划能力（P1-1 初始路径）。

真实 E2E 场景 3（会话 166）暴露：删除工具设 ``enabled_for_initial_plan=False``，
初始 planner 清单只有新增/修改，模型据此（诚实地）回答「没有删除入口」，
「撤回本会话创建的资源」无法生成逐项 delete 步骤。

本文件钉住四件事：
1. 删除/撤回意图识别（中英文正例 + 普通创建负例）；
2. 初始清单：普通请求仍隐藏删除工具，删除意图请求才放行；
3. 删除意图请求追加专用规则，且明确扩展规则 11 的 id 来源；
4. 目标守卫：删除意图下当前项目可见接口 id 放行，未放宽的集合仍拦截。

不覆盖：真实 LLM 是否按规则生成完整步骤（提示词行为，由 E2E 复验）。
"""
from __future__ import annotations

import json
import re

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.contracts import parse_task_plan
from app.services.ai_assistant.v2.planner import (
    _DELETE_INTENT_RULE,
    build_planner_messages,
    has_delete_intent,
)
from app.services.ai_assistant.v2.tools import build_registry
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


async def _project(session, owner: User, code: str) -> Project:
    project = Project(code=code, name=code, owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def _api(session, project: Project, path: str = "/gone") -> Api:
    api = Api(project_id=project.id, method="GET", path=path, name="Gone")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


def _delete_plan(api_id: int) -> str:
    return json.dumps({
        "plan_version": "2",
        "goal": "撤回刚创建的接口",
        "summary": "「计划」\n删除一个接口。\n「将执行」\n1. 删除接口。",
        "steps": [{
            "step_id": "delete_api",
            "tool": "api.delete",
            "title": "删除接口",
            "preview": "删除接口 Gone。",
            "rationale": "用户要求撤回。",
            "input": {"api_id": api_id},
            "depends_on": [],
        }],
        "clarifications": [],
    })


def _manifest_names(messages: list[dict]) -> set[str]:
    payload = messages[-1]["content"]
    marker = "Return JSON only.\n"
    assert marker in payload
    data = json.loads(payload.split(marker, 1)[1])
    return {item["name"] for item in data["available_tools"]}


def test_has_delete_intent_matrix():
    positives = (
        "撤回你刚才创建的所有接口",
        "撤销上次的操作",
        "删除接口 /random/001",
        "把刚才那个删掉",
        "please remove the duplicate API",
        "undo the last task",
        "roll back what you did",
    )
    negatives = (
        "帮我创建 100 个接口",
        "再创建 5 个接口",
        "这个接口是干什么的",
        "把模板改具体一点",
        "",
    )
    for text in positives:
        assert has_delete_intent(text) is True, text
    for text in negatives:
        assert has_delete_intent(text) is False, text
    assert has_delete_intent(None) is False  # type: ignore[arg-type]


async def test_initial_manifest_hides_delete_until_request_asks_for_it(session):
    user = await _user(session, "wd-manifest")
    registry = build_registry(session, user)

    create_messages = build_planner_messages(
        request="帮我创建一个接口", context=None, registry=registry,
    )
    assert "api.delete" not in _manifest_names(create_messages)
    assert "project.delete" not in _manifest_names(create_messages)
    assert _DELETE_INTENT_RULE not in create_messages[0]["content"]

    delete_messages = build_planner_messages(
        request="撤回你刚才创建的所有接口", context=None, registry=registry,
    )
    delete_names = _manifest_names(delete_messages)
    assert {"api.delete", "api_example.delete", "project.delete"} <= delete_names
    assert _DELETE_INTENT_RULE in delete_messages[0]["content"]
    assert "project_resources.apis" in _DELETE_INTENT_RULE
    assert "rule 11" in _DELETE_INTENT_RULE


async def test_delete_target_guard_accepts_project_resources_ids(session):
    user = await _user(session, "wd-guard")
    registry = build_registry(session, user)
    plan = parse_task_plan(_delete_plan(42))

    allowed = registry.review(plan, allowed_api_ids={42})
    assert not [
        issue for issue in allowed.issues
        if issue.code == "api_reference_outside_context"
    ]

    blocked = registry.review(plan, allowed_api_ids=set())
    assert [
        issue for issue in blocked.issues
        if issue.code == "api_reference_outside_context"
    ]


async def test_plan_route_accepts_withdrawal_delete_step(session, monkeypatch):
    """端到端接线：删除意图 → 清单含 api.delete、守卫放行项目内接口 id。"""
    user = await _user(session, "wd-route")
    session.add(_personal(user, "wd-route-cfg"))
    await session.commit()
    project = await _project(session, user, "wd-project")
    api = await _api(session, project)

    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return _delete_plan(api.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "删除这个接口",
                "locale": "zh-CN",
                "project_id": project.id,
                "context": {
                    "route": f"/projects/{project.id}/workbench",
                    "project_id": project.id,
                },
            },
            headers=_bearer("wd-route"),
        )

    assert response.status_code == 200, response.text[:500]
    body = response.json()
    assert body["task"] is not None, body
    assert [step["tool"] for step in body["plan"]["steps"]] == ["api.delete"]
    assert not [
        issue for issue in body.get("issues") or []
        if issue.get("code") == "api_reference_outside_context"
    ], body.get("issues")
    assert captured, "规划器必须被调用一次"
    assert "api.delete" in _manifest_names(captured[0])


@pytest.mark.parametrize("tool, repair, wrong_target", [
    ("api_example.create", False, False), ("api.update", False, False),
    ("api_example.create", True, False), ("api.update", False, True),
])
@pytest.mark.asyncio
async def test_followup_target_from_completed_api_create_is_accepted(
    session, monkeypatch, tool, repair, wrong_target,
):
    """初稿与修复轮只放行同一个服务端选定的接口，不放行清单中的其他项。"""
    user = await _user(session, "followup-target")
    session.add(_personal(user, "followup-target-model"))
    await session.commit()
    project = await _project(session, user, "followup-target-project")
    api = await _api(session, project, path="/followup")
    other = await _api(session, project, path="/other-api")

    from tests import test_ai_v2_task_facts as task_facts

    conversation = await task_facts._conversation(session, user)
    task = await task_facts._task(
        session, user, conversation, status="completed", project_id=project.id,
    )
    await task_facts._step(session, task, "api.create", {
        "id": api.id, "project_id": project.id, "name": api.name,
        "method": api.method, "path": api.path,
    })
    await session.commit()

    target_id = other.id if wrong_target else api.id
    step_input = {"api_id": target_id, "name": "Success"}
    if tool == "api_example.create":
        step_input.update(status_code=200, response_body='{"ok":true}')
    reply = {
        "plan_version": "2", "goal": "更新刚创建的接口", "summary": "继续修改接口",
        "steps": [{
            "step_id": "change_api", "tool": tool, "title": "更新接口",
            "depends_on": [], "input": step_input,
        }],
    }
    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        if repair and len(captured) == 1:
            invalid = {**reply["steps"][0], "input": {**step_input, "status_code": 20}}
            return json.dumps({**reply, "steps": [invalid]})
        return json.dumps(reply)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            headers=_bearer("followup-target"),
            json={
                "message": (
                    "把它再加一个200的响应示例" if tool == "api_example.create"
                    else "把刚创建的接口改名为 Success"
                ),
                "locale": "zh-CN", "conversation_id": conversation.id,
                "project_id": project.id,
                "page_state": None,
                "context": {
                    "items": [], "api_id": None,
                    "route": f"/projects/{project.id}/workbench",
                },
            },
        )

    assert response.status_code == 200, response.text[:500]
    assert captured, "规划器必须被调用一次"
    wire = json.loads(
        captured[0][-1]["content"].split("Return JSON only.\n", 1)[1]
    )
    assert re.search(
        rf"api\.create[^\n]*\bid={api.id}\b", wire["executed_task_facts"]
    ), wire["executed_task_facts"]

    data = response.json()
    assert data["task"] is not None, data
    step = data["plan"]["steps"][0]
    assert step["tool"] == tool
    assert step["input"]["api_id"] == target_id
    assert await session.scalar(
        select(func.count()).select_from(ApiExample).where(ApiExample.api_id.in_([api.id, other.id]))
    ) == 0, "规划阶段不得写入产品示例"
    assert (await session.scalars(select(Api.name).where(Api.id.in_([api.id, other.id])))).all() == [
        "Gone", "Gone",
    ]
    codes = [issue["code"] for issue in data["issues"]]
    assert codes == (["api_reference_outside_context"] if wrong_target else []), codes
    assert data["task"]["status"] == ("blocked" if wrong_target else "awaiting_approval")
    assert len(captured) == (2 if repair or wrong_target else 1)
    assert {api.id, other.id} <= {
        item["id"] for item in wire["page_context"]["project_resources"]["apis"]
    }
    assert wire["followup_targets"] == {
        "target": {
            "id": api.id, "project_id": project.id,
            "method": "GET", "path": "/followup", "name": "Gone",
        },
        "truncated": False, "ambiguous": False, "candidates_total": 1,
    }
    if repair:
        assert captured[1][:-2] == captured[0]
        assert "invalid_input" in captured[1][-1]["content"]
        assert step["input"]["status_code"] == 200


@pytest.mark.parametrize("mode", ["zero", "ambiguous", "truncated", "unanchored", "tray", "create"])
async def test_unavailable_followup_does_not_plan_an_unguarded_api(
    session, monkeypatch, mode,
):
    from app.models.ai_workflow import AIWorkflowTask
    from app.services.ai_assistant.v2 import followup_targets
    from tests import test_ai_v2_task_facts as task_facts

    user = await _user(session, "followup-boundary")
    session.add(_personal(user, "followup-boundary-model"))
    project = await _project(session, user, "followup-boundary-project")
    api = await _api(session, project, path="/one")
    other = await _api(session, project, path="/two")
    conversation = await task_facts._conversation(session, user)
    if mode == "truncated":
        monkeypatch.setattr(followup_targets, "MAX_FOLLOWUP_CANDIDATES", 1)
    facts = [] if mode == "zero" else [api, other] if mode != "unanchored" else [api]
    for row in facts:
        task = await task_facts._task(
            session, user, conversation, status="completed", project_id=project.id,
        )
        await task_facts._step(session, task, "api.create", {
            "id": row.id, "project_id": project.id,
        })
    await session.commit()

    captured = []
    lookup_calls = []
    real_lookup = followup_targets.build_followup_targets

    async def record_lookup(*args, **kwargs):
        lookup_calls.append(kwargs)
        return await real_lookup(*args, **kwargs)

    async def fake_llm(settings, messages):
        captured.append(messages)
        step = (
            {"tool": "api.create", "input": {"project_id": project.id, "method": "GET",
                                            "path": "/new", "name": "New"}}
            if mode == "create" else
            {"tool": "api_example.create", "input": {"api_id": api.id, "response_body": "{}"}}
        )
        return json.dumps({
            "plan_version": "2", "goal": "更新模拟资源", "summary": "准备更新",
            "steps": [{"step_id": "write", "title": "更新模拟资源", **step}],
        })

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    monkeypatch.setattr(followup_targets, "build_followup_targets", record_lookup)
    items = [{"client_id": "target", "kind": "api", "id": api.id}] if mode == "tray" else []
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan", headers=_bearer(user.username),
            json={"message": "新建一个接口" if mode == "create" else "把它再加一个200的响应示例",
                  "locale": "zh-CN", "conversation_id": conversation.id,
                  "project_id": None if mode == "unanchored" else project.id,
                  "context": {"items": items}},
        )

    assert response.status_code == 200, response.text[:500]
    wire = json.loads(captured[0][-1]["content"].split("Return JSON only.\n", 1)[1])
    body = response.json()
    if mode in {"tray", "create"}:
        assert not lookup_calls
        assert "followup_targets" not in wire
        assert "followup_targets" not in captured[0][0]["content"]
        assert body["task"]["status"] == "awaiting_approval"
        step = body["plan"]["steps"][0]
        if mode == "tray":
            assert step["input"]["api_id"] == api.id
        else:
            assert step["tool"] == "api.create"
        return

    view = wire["followup_targets"]
    assert view["target"] is None
    assert view["truncated"] is (mode == "truncated")
    assert view["ambiguous"] is (mode == "ambiguous")
    assert [i["code"] for i in body["issues"]] == ["api_reference_outside_context"]
    assert body["task"] is None, body["task"]
    assert not body["plan"].get("steps")
    assert "加入上下文" in body["boundary"]
    assert await session.scalar(select(func.count()).select_from(AIWorkflowTask).where(
        AIWorkflowTask.conversation_id == conversation.id,
    )) == len(facts)


@pytest.mark.parametrize("source", ["tray", "malformed_tray", "example_item", "page", "page_example", "legacy"])
async def test_explicit_unavailable_target_never_falls_back_to_history(session, monkeypatch, source):
    from app.services.ai_assistant.v2 import followup_targets
    from tests import test_ai_v2_task_facts as task_facts

    user = await _user(session, "followup-explicit")
    session.add(_personal(user, "followup-explicit"))
    project = await _project(session, user, "followup-explicit")
    history_api = await _api(session, project, path="/created")
    conversation = await task_facts._conversation(session, user)
    task = await task_facts._task(
        session, user, conversation, status="completed", project_id=project.id,
    )
    await task_facts._step(session, task, "api.create", {
        "id": history_api.id, "project_id": project.id,
    })
    await session.commit()

    missing_id = history_api.id + 100_000
    context = {}
    page_state = None
    if source in {"tray", "malformed_tray", "example_item"}:
        context["items"] = [{
            "client_id": "selected", "kind": "example" if source == "example_item" else "api",
            "id": str(missing_id) if source == "malformed_tray" else missing_id,
        }]
    elif source in {"page", "page_example"}:
        page_state = {"kind": "example_editor", "project_id": project.id, **(
            {"api_id": str(missing_id)} if source == "page" else {"example_id": missing_id}
        )}
    else:
        context["api_id"] = missing_id

    calls = []
    captured = []
    real_lookup = followup_targets.build_followup_targets

    async def record_lookup(*args, **kwargs):
        calls.append(kwargs)
        return await real_lookup(*args, **kwargs)

    async def fake_llm(settings, messages):
        captured.append(messages)
        return json.dumps({
            "plan_version": "2", "goal": "加示例", "summary": "加示例",
            "steps": [{"step_id": "add", "tool": "api_example.create", "title": "加示例",
                       "input": {"api_id": history_api.id, "response_body": "{}"}}],
        })

    monkeypatch.setattr(followup_targets, "build_followup_targets", record_lookup)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan", headers=_bearer(user.username),
            json={"message": "把它再加一个200的响应示例", "conversation_id": conversation.id,
                  "project_id": project.id, "context": context, "page_state": page_state},
        )
    assert response.status_code == 200, response.text[:500]
    body = response.json()
    assert body["task"]["status"] == "blocked", body["issues"]
    assert [i["code"] for i in body["issues"]] == ["api_reference_outside_context"]
    assert not calls
    wire = json.loads(captured[0][-1]["content"].split("Return JSON only.\n", 1)[1])
    assert "followup_targets" not in wire
    assert await session.scalar(
        select(func.count()).select_from(ApiExample).where(ApiExample.api_id == history_api.id)
    ) == 0
