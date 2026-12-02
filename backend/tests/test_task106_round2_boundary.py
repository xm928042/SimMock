"""Task106 第二轮：会话回指等价类与显式目标优先。

审计首轮 P1/P2：
- P1：无 facts/锚时，本次/之前等回指仍把普通项目接口变成 awaiting_approval；
- P2：显式名称 checkout 被 last release 修饰语误判成会话撤回而 blocked。

本文件只做测试；fake planner 固定返回目标 API 的 delete 计划，不执行。
"""
from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.security import create_access_token
from app.services.ai_assistant.capabilities import extract_delete_keyword
from app.services.ai_assistant.v2.withdrawal_candidates import (
    mentions_session_withdrawal,
)
from tests.test_task106_withdrawal_source_boundary import (
    PLAN_URL,
    _api,
    _api_rows,
    _assert_not_executed,
    _conversation,
    _delete_plan,
    _personal,
    _project,
    _user,
)


async def _request(session, monkeypatch, *, message, api_name="Gone"):
    username = f"t106r2-{uuid.uuid4().hex[:8]}"
    user = await _user(session, username)
    session.add(_personal(user, f"{username}-cfg"))
    await session.commit()
    project = await _project(session, user, f"{username}-project")
    api = await _api(session, project, f"/{username}-api")
    if api.name != api_name:
        api.name = api_name
        await session.commit()
        await session.refresh(api)
    conv = await _conversation(session, user, project)
    before = await _api_rows(session, project.id)
    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return _delete_plan(api.id, goal=message)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            PLAN_URL,
            json={
                "message": message,
                "locale": "zh-CN",
                "project_id": project.id,
                "conversation_id": conv.id,
                "context": {
                    "route": f"/projects/{project.id}/workbench",
                    "project_id": project.id,
                    "items": [],
                },
                "page_state": None,
            },
            headers={"Authorization": f"Bearer {create_access_token(username)}"},
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    await _assert_not_executed(session, data)
    assert await _api_rows(session, project.id) == before, "规划阶段不得改 API 表"
    return data, api, captured


@pytest.mark.parametrize("message", [
    "撤回本次创建的接口",
    "删除之前创建的接口",
    "撤销此次新建的接口",
    "删除刚刚创建的 API",
    "Remove an API from this conversation",
    "Remove what you just created",
    "删除早先添加的接口",
    "撤回上一条接口",
])
@pytest.mark.asyncio
async def test_equivalent_session_reference_without_source_is_blocked(
    session, monkeypatch, message,
):
    data, api, captured = await _request(session, monkeypatch, message=message)
    task = data.get("task")
    assert task is not None, data
    assert task["status"] == "blocked", {
        "message": message, "status": task.get("status"),
        "issues": data.get("issues"), "steps": task.get("steps"),
    }
    codes = [issue["code"] for issue in data.get("issues") or []]
    assert "api_reference_outside_context" in codes, data.get("issues")
    assert all(step["status"] == "blocked" for step in task.get("steps") or []), task
    wire = _wire(captured)
    assert not (wire.get("withdrawal_candidates") or {}).get("entries"), wire


@pytest.mark.asyncio
async def test_named_target_with_incidental_last_scope_remains_supported(
    session, monkeypatch,
):
    data, api, _ = await _request(
        session, monkeypatch,
        message="Delete the API named checkout from last release",
        api_name="checkout",
    )
    task = data["task"]
    assert task is not None, data
    assert task["status"] == "awaiting_approval", {
        "status": task.get("status"), "issues": data.get("issues"),
    }
    assert task["steps"][0]["input"]["api_id"] == api.id, task
    assert "api_reference_outside_context" not in {
        issue["code"] for issue in data.get("issues") or []
    }


@pytest.mark.asyncio
async def test_explicit_name_wins_over_real_session_scope(
    session, monkeypatch,
):
    data, api, _ = await _request(
        session, monkeypatch,
        message="Delete the API called checkout-2 from this conversation",
        api_name="checkout-2",
    )
    task = data["task"]
    assert task is not None, data
    assert task["status"] == "awaiting_approval", {
        "status": task.get("status"), "issues": data.get("issues"),
    }
    assert task["steps"][0]["input"]["api_id"] == api.id, task


@pytest.mark.asyncio
async def test_time_release_scope_alone_is_not_session_source(
    session, monkeypatch,
):
    data, api, _ = await _request(
        session, monkeypatch, message="Delete the API from last release",
    )
    task = data["task"]
    assert task is not None, data
    assert task["status"] == "awaiting_approval", {
        "status": task.get("status"), "issues": data.get("issues"),
    }
    assert task["steps"][0]["input"]["api_id"] == api.id, task


def _wire(captured: list[list[dict]]) -> dict:
    import json

    marker = "Return JSON only.\n"
    for message in reversed(captured):
        for row in reversed(message):
            content = row.get("content") or ""
            if marker in content:
                return json.loads(content.split(marker, 1)[1])
    raise AssertionError("no planner payload")


@pytest.mark.parametrize("text, expected", [
    ("撤回本会话创建的接口", True),
    ("撤回本次创建的接口", True),
    ("删除之前创建的接口", True),
    ("撤销此次新建的接口", True),
    ("删除刚刚创建的 API", True),
    ("删除早先添加的接口", True),
    ("撤回上一条接口", True),
    ("删除上次创建的接口", True),
    ("Remove an API from this conversation", True),
    ("Remove what you just created", True),
    ("Delete the previous API", True),
    ("Delete the API named checkout from last release", False),
    ("Delete the API named release from last release", False),
    ("Delete the API called checkout-2 from this conversation", False),
    ("Delete the API from last release", False),
    ("删除上次发布版本的接口", False),
    ("删除这个接口", False),
    ("删除接口 /random/001", False),
    ("撤回接口 /random/001", False),
    ("撤回刚才那个接口 /random/001", False),
    ("删除所有接口", False),
])
def test_mentions_session_withdrawal_round2_matrix(text, expected):
    assert mentions_session_withdrawal(text) is expected, text


@pytest.mark.parametrize("text, expected", [
    ("Delete the API named checkout from last release", "checkout"),
    ("Delete the API named release from last release", "release"),
    ("Delete the API called checkout-2 from this conversation", "checkout-2"),
    ("删除名为 checkout 的接口", "checkout"),
    ("Delete the API from last release", ""),
    ("Remove an API from this conversation", ""),
    ("删除刚刚创建的 API", ""),
    ("Remove what you just created", ""),
    ("删除接口 /users", "/users"),
    ("删除这个接口", ""),
])
def test_extract_delete_keyword_round2(text, expected):
    assert extract_delete_keyword(text) == expected, text
