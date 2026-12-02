"""撤回/删除请求的结构化候选资源与目标守卫。

钉住两个真实缺口：
1. 项目接口 >200 条时，``_v2_project_resources`` 按 id 升序只给前 200，
   刚创建的高 id 接口落在截断尾部；只并资源清单 id 的目标守卫会让
   「撤回刚创建的接口」在初始规划里失败。
2. 前序任务创建的模板不在 ``example_to_api``（只由托盘/page_scope 构建）
   里，按事实里的 example_id 删除会被判「上下文外」。

修复口径：本会话 completed 的创建步骤产出结构化候选，绕过事实文本的
1500 字符上限；候选只放行对应资源自身，不放大其父接口的 api 权限。
"""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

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
from app.services.ai_assistant.v2.contracts import parse_task_plan
from app.services.ai_assistant.v2.planner import _shrink_withdrawal_candidates
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.withdrawal_candidates import (
    MAX_WITHDRAWAL_STEPS,
    MAX_WITHDRAWAL_TASKS,
    build_withdrawal_candidates,
)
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


async def _conversation(session, user: User) -> AIConversation:
    conv = AIConversation(
        user_id=user.id, title="撤回", scope="global", kind="assistant",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


async def _task(
    session, user: User, conv: AIConversation, project: Project,
    *, status: str = "completed",
) -> AIWorkflowTask:
    task = AIWorkflowTask(
        user_id=user.id, conversation_id=conv.id, project_id=project.id,
        request_text="创建接口", goal="创建接口", summary="",
        status=status,
        plan_json={
            "plan_version": "2", "goal": "创建接口", "summary": "",
            "steps": [],
        },
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    return task


async def _step(
    session, task: AIWorkflowTask, tool: str, output: dict | None,
    *, status: str = "completed",
) -> AIWorkflowStep:
    step = AIWorkflowStep(
        task_id=task.id,
        step_key=f"s-{uuid.uuid4().hex[:12]}",
        tool_name=tool,
        input_json={},
        idempotency_key=f"idem-{uuid.uuid4().hex}",
        dependency_keys=[],
        status=status,
        output_json=output,
    )
    session.add(step)
    await session.commit()
    await session.refresh(step)
    return step


def _delete_plan(tool: str, field: str, value: int) -> str:
    return json.dumps({
        "plan_version": "2",
        "goal": "撤回刚创建的资源",
        "summary": "「计划」\n撤回资源。\n「将执行」\n1. 删除资源。",
        "steps": [{
            "step_id": "delete_one",
            "tool": tool,
            "title": "删除资源",
            "preview": "删除资源。",
            "rationale": "用户要求撤回。",
            "input": {field: value},
            "depends_on": [],
        }],
        "clarifications": [],
    })


def _planner_payload(messages: list[dict]) -> dict:
    payload = messages[-1]["content"]
    marker = "Return JSON only.\n"
    assert marker in payload
    return json.loads(payload.split(marker, 1)[1])


def _outside_issues(body: dict) -> list:
    return [
        issue for issue in body.get("issues") or []
        if issue.get("code") == "api_reference_outside_context"
    ]


def _visible_api_ids(payload: dict) -> set[int]:
    """规划器实际看到的接口 id；预算裁剪后可能退化成区间摘要。"""
    apis = (
        (payload.get("page_context") or {})
        .get("project_resources") or {}
    ).get("apis") or []
    return {
        entry["id"] for entry in apis
        if isinstance(entry, dict)
        and type(entry.get("id")) is int
    }


async def test_candidates_are_scoped_and_only_include_created_resources(session):
    user = await _user(session, "wc-scope")
    other = await _user(session, "wc-other")
    project = await _project(session, user, "wc-project")
    other_project = await _project(session, user, "wc-other-project")
    conv = await _conversation(session, user)
    other_conv = await _conversation(session, other)

    task1 = await _task(session, user, conv, project)
    await _step(session, task1, "api.create", {
        "id": 501, "project_id": project.id, "method": "GET", "path": "/a",
        "name": "A",
    })
    await _step(session, task1, "api_example.create", {
        "id": 701, "api_id": 501, "name": "模板 A", "status_code": 200,
    })
    await _step(session, task1, "api.update", {
        "id": 501, "project_id": project.id, "path": "/a2",
    })
    await _step(session, task1, "api.delete", {
        "target_type": "api", "target_ids": [501], "deleted_ids": [501],
    })
    await _step(session, task1, "api.create", {
        "id": 502, "project_id": project.id, "method": "GET", "path": "/b",
    })

    task2 = await _task(session, user, conv, project, status="awaiting_approval")
    await _step(session, task2, "api.create", {
        "id": 503, "project_id": project.id, "method": "POST", "path": "/c",
    })
    # 同用户、不同会话；同会话 id 但不同用户：都不得混入。
    other_task = await _task(session, user, other_conv, project)
    await _step(session, other_task, "api.create", {
        "id": 601, "project_id": project.id, "method": "GET", "path": "/x",
    })
    foreign = AIWorkflowTask(
        user_id=other.id, conversation_id=conv.id, project_id=project.id,
        request_text="别人", goal="别人", summary="", status="completed",
        plan_json={"plan_version": "2", "goal": "别人", "summary": "", "steps": []},
    )
    session.add(foreign)
    await session.commit()
    await session.refresh(foreign)
    await _step(session, foreign, "api.create", {
        "id": 602, "project_id": project.id, "method": "GET", "path": "/y",
    })
    # 其它项目：显式 project_id 过滤后不得出现。
    other_project_task = await _task(session, user, conv, other_project)
    await _step(session, other_project_task, "api.create", {
        "id": 603, "project_id": other_project.id, "method": "GET", "path": "/z",
    })

    candidates = await build_withdrawal_candidates(
        session, conv.id, user.id, project_id=project.id,
    )
    assert candidates is not None
    assert candidates.api_ids == {501, 502, 503}
    assert candidates.example_ids == {701}
    assert candidates.example_to_api == {701: 501}
    assert candidates.truncated is False
    kinds = {(entry["kind"], entry["id"]) for entry in candidates.entries}
    assert ("api", 601) not in kinds and ("api", 602) not in kinds
    assert ("api", 603) not in kinds
    assert all(entry["kind"] != "update" for entry in candidates.entries)
    # 最新任务/步骤在前：task2 的 503 必须排在 task1 之前。
    assert candidates.entries[0]["id"] == 503


async def test_candidates_skip_invalid_outputs_and_pending_steps(session):
    user = await _user(session, "wc-invalid")
    project = await _project(session, user, "wc-invalid-project")
    conv = await _conversation(session, user)
    task = await _task(session, user, conv, project)

    await _step(session, task, "api.create", {
        "id": 801, "project_id": project.id, "method": "GET", "path": "/ok",
    })
    await _step(session, task, "api.update", {"id": 801})
    await _step(session, task, "api.create", {
        "project_id": project.id, "method": "GET", "path": "/no-id",
    })
    await _step(session, task, "api_example.create", {"id": 901, "name": "无父"},
                 )
    await _step(session, task, "api.create", {
        "id": 802, "project_id": project.id, "method": "GET", "path": "/pending",
    }, status="pending")

    candidates = await build_withdrawal_candidates(
        session, conv.id, user.id, project_id=project.id,
    )
    assert candidates is not None
    assert candidates.api_ids == {801}
    assert candidates.example_ids == set()
    assert all(entry["id"] != 901 for entry in candidates.entries)


async def test_candidates_mark_truncation_at_step_cap(session):
    user = await _user(session, "wc-cap")
    project = await _project(session, user, "wc-cap-project")
    conv = await _conversation(session, user)
    task = await _task(session, user, conv, project)

    for index in range(MAX_WITHDRAWAL_STEPS + 5):
        await _step(session, task, "api.create", {
            "id": 1000 + index, "project_id": project.id,
            "method": "GET", "path": f"/cap/{index}",
        })

    candidates = await build_withdrawal_candidates(
        session, conv.id, user.id, project_id=project.id,
    )
    assert candidates is not None
    assert candidates.truncated is True
    assert candidates.steps_total == MAX_WITHDRAWAL_STEPS + 5
    assert len(candidates.entries) == MAX_WITHDRAWAL_STEPS
    # 保留最新的条目，而不是最早的一批。
    assert candidates.entries[0]["id"] == 1000 + MAX_WITHDRAWAL_STEPS + 4


def test_shrink_keeps_newest_entries_and_marks_truncated():
    data = {"entries": [{"id": index} for index in range(20)], "truncated": False}
    assert _shrink_withdrawal_candidates(data) is True
    assert len(data["entries"]) == 10
    assert data["entries"][0]["id"] == 0
    assert data["truncated"] is True

    small = {"entries": [{"id": index} for index in range(8)], "truncated": False}
    assert _shrink_withdrawal_candidates(small) is False
    assert len(small["entries"]) == 8
    assert small["truncated"] is False


def test_review_allows_candidate_example_without_widening_parent_api():
    registry = build_registry(None, None)
    plan = parse_task_plan(json.dumps({
        "plan_version": "2", "goal": "撤回",
        "summary": "「计划」\n撤回资源。",
        "steps": [
            {
                "step_id": "delete_example", "tool": "api_example.delete",
                "title": "删模板", "preview": "删模板。", "rationale": "撤回。",
                "input": {"example_id": 990001}, "depends_on": [],
            },
            {
                "step_id": "delete_api", "tool": "api.delete",
                "title": "删接口", "preview": "删接口。", "rationale": "撤回。",
                "input": {"api_id": 424242}, "depends_on": [],
            },
        ],
        "clarifications": [],
    }))
    review = registry.review(
        plan, allowed_api_ids=set(), example_to_api={},
        allowed_example_ids={990001},
    )
    outside = {
        (issue.step_id, tuple(issue.path))
        for issue in review.issues
        if issue.code == "api_reference_outside_context"
    }
    assert ("delete_example", ("example_id",)) not in outside
    # 只放行模板，不得顺带放行其父接口（此处给一个完全不相关的 api id）。
    assert ("delete_api", ("api_id",)) in outside

    without = registry.review(
        plan, allowed_api_ids=set(), example_to_api={},
    )
    assert any(
        issue.code == "api_reference_outside_context"
        and issue.step_id == "delete_example"
        for issue in without.issues
    )


async def _many_apis(session, project: Project, count: int = 201) -> Api:
    apis = [
        Api(project_id=project.id, method="GET", path=f"/old/{index}",
            name=f"old{index}")
        for index in range(count - 1)
    ]
    session.add_all(apis)
    await session.commit()
    newest = Api(project_id=project.id, method="GET", path="/just-created",
                 name="just-created")
    session.add(newest)
    await session.commit()
    await session.refresh(newest)
    return newest


async def test_plan_route_accepts_new_api_beyond_resource_limit(
    session, monkeypatch,
):
    user = await _user(session, "wc-route-api")
    session.add(_personal(user, "wc-route-api-cfg"))
    await session.commit()
    project = await _project(session, user, "wc-route-api-project")
    newest = await _many_apis(session, project)
    conv = await _conversation(session, user)
    task = await _task(session, user, conv, project)
    await _step(session, task, "api.create", {
        "id": newest.id, "project_id": project.id, "method": "GET",
        "path": "/just-created", "name": "just-created",
    })

    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return _delete_plan("api.delete", "api_id", newest.id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "撤回你刚才创建的所有接口",
                "locale": "zh-CN",
                "conversation_id": conv.id,
                "project_id": project.id,
                "context": {
                    "route": f"/projects/{project.id}/workbench",
                    "project_id": project.id,
                },
            },
            headers=_bearer("wc-route-api"),
        )

    assert response.status_code == 200, response.text[:800]
    body = response.json()
    assert body["task"] is not None, body
    assert [step["tool"] for step in body["plan"]["steps"]] == ["api.delete"]
    assert _outside_issues(body) == [], body.get("issues")

    data = _planner_payload(captured[0])
    visible_ids = _visible_api_ids(data)
    assert newest.id not in visible_ids, "本用例必须复现资源清单截断"
    candidate_ids = {
        entry["id"] for entry in data["withdrawal_candidates"]["entries"]
        if entry["kind"] == "api"
    }
    assert newest.id in candidate_ids


async def test_plan_route_accepts_created_example_outside_resources(
    session, monkeypatch,
):
    user = await _user(session, "wc-route-example")
    session.add(_personal(user, "wc-route-example-cfg"))
    await session.commit()
    project = await _project(session, user, "wc-route-example-project")
    parent = await _many_apis(session, project)
    conv = await _conversation(session, user)
    task = await _task(session, user, conv, project)
    example_id = 990001
    await _step(session, task, "api_example.create", {
        "id": example_id, "api_id": parent.id, "name": "前序模板",
        "status_code": 200,
    })

    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return _delete_plan("api_example.delete", "example_id", example_id)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "撤回你刚才创建的响应模板",
                "locale": "zh-CN",
                "conversation_id": conv.id,
                "project_id": project.id,
                "context": {
                    "route": f"/projects/{project.id}/workbench",
                    "project_id": project.id,
                },
            },
            headers=_bearer("wc-route-example"),
        )

    assert response.status_code == 200, response.text[:800]
    body = response.json()
    assert body["task"] is not None, body
    assert [step["tool"] for step in body["plan"]["steps"]] == [
        "api_example.delete",
    ]
    assert _outside_issues(body) == [], body.get("issues")

    data = _planner_payload(captured[0])
    visible_ids = _visible_api_ids(data)
    assert parent.id not in visible_ids, "本用例必须复现父接口不在资源清单"
    entries = data["withdrawal_candidates"]["entries"]
    assert any(
        entry["kind"] == "example" and entry["id"] == example_id
        and entry["api_id"] == parent.id
        for entry in entries
    )


async def test_candidates_mark_truncation_at_task_cap(session):
    """审计 P2-2：任务数上限同样要写 truncated，模型不能把不完整当完整。"""
    user = await _user(session, "wc-taskcap")
    project = await _project(session, user, "wc-taskcap-project")
    conv = await _conversation(session, user)

    for index in range(MAX_WITHDRAWAL_TASKS + 1):
        task = await _task(session, user, conv, project)
        await _step(session, task, "api.create", {
            "id": 2000 + index, "project_id": project.id,
            "method": "GET", "path": f"/task-cap/{index}",
        })

    candidates = await build_withdrawal_candidates(
        session, conv.id, user.id, project_id=project.id,
    )
    assert candidates is not None
    assert candidates.truncated is True
    assert candidates.tasks_total == MAX_WITHDRAWAL_TASKS + 1
    assert len({entry["task_id"] for entry in candidates.entries}) == (
        MAX_WITHDRAWAL_TASKS
    )
    # 最新任务在前：最早那一个任务的条目应被截掉。
    assert candidates.entries[0]["id"] == 2000 + MAX_WITHDRAWAL_TASKS
