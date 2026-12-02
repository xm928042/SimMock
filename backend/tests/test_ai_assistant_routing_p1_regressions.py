"""Independent HTTP/SQL witnesses for the three deferred routing P1 families."""
from __future__ import annotations

import json
from pathlib import Path

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

import app.services.ai_assist as ai_assist
from app.main import app
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_workflow import AIWorkflowTask
from app.models.api import Api
from app.models.user import User
from app.services.ai_assistant import runner
from tests.test_ai_assistant_log_diagnosis import _log
from tests.test_ai_assistant_v2_plan_router_gate import (
    _bearer, _personal, _project, _update_plan, _user,
)


SUCCESS_QUERY = "统计过去两小时调用成功的接口数量"
PAST_QUERY = "接口201昨天下午就删了。帮我查昨天的请求日志。"
GLOBAL_QUERY = "全局汇总：全部项目504超时的调用日志"


@pytest.fixture(autouse=True)
def _require_this_worktree_sources():
    backend = Path(__file__).resolve().parents[1]
    assert Path(ai_assist.__file__).resolve().is_relative_to(backend)
    assert Path(runner.__file__).resolve().is_relative_to(backend)


async def _seed(session, *, configured=False, global_pair=False):
    user = await _user(session, "routing-p1")
    first = await _project(session, user, "routing-visible-a")
    second = await _project(session, user, "routing-visible-b")
    outsider = User(username="routing-outsider", password_hash="x")
    session.add(outsider)
    await session.flush()
    hidden = await _project(session, outsider, "routing-hidden")
    hidden.is_public = True  # Public project is still not log membership.
    history_api = Api(id=201, project_id=first.id, method="GET", path="/past")
    action_api = Api(id=499, project_id=first.id, method="GET", path="/now")
    session.add_all([history_api, action_api])
    await session.flush()
    second_api = Api(project_id=second.id, method="GET", path="/other-visible")
    hidden_api = Api(project_id=hidden.id, method="GET", path="/hidden")
    session.add_all([second_api, hidden_api])
    await session.flush()
    session.add_all([
        _log(first.id, api_id=history_api.id, status=200),
        _log(first.id, api_id=action_api.id, status=499),
        _log(second.id, api_id=second_api.id, status=504),
        _log(hidden.id, api_id=hidden_api.id, status=504),
    ])
    if global_pair:
        session.add(_log(first.id, api_id=action_api.id, status=504))
    if configured:
        session.add(_personal(user, "routing-p1-cfg"))
    await session.commit()
    return user, first, second


async def _history(session, user_id):
    messages = (await session.execute(
        select(AIMessage).join(AIConversation, AIConversation.id == AIMessage.conversation_id)
        .where(AIConversation.user_id == user_id).order_by(AIMessage.id)
    )).scalars().all()
    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.user_id == user_id)
    )).scalars().all()
    return messages, tasks


def _observe_sql(monkeypatch):
    diagnoses, model_calls = [], []
    real_diagnose = runner.diagnose_call_logs

    async def observed(*args, **kwargs):
        result = await real_diagnose(*args, **kwargs)
        diagnoses.append({
            "codes": kwargs["args"]["status_codes"],
            "total": result.payload["summary"]["total"],
            "scope": result.payload["scope"],
        })
        return result

    async def forbidden_model(*args, **kwargs):
        model_calls.append(True)
        raise AssertionError("The deterministic log route must not call a model")

    monkeypatch.setattr(runner, "diagnose_call_logs", observed)
    monkeypatch.setattr(runner, "_call_llm", forbidden_model)
    return diagnoses, model_calls


@pytest.mark.parametrize(
    ("message", "configured"),
    [(SUCCESS_QUERY, False), (PAST_QUERY, True)],
    ids=["success-stat-no-model", "past-delete-log-only"],
)
async def test_readonly_plan_has_no_model_task_or_message(
    session, monkeypatch, message, configured,
):
    user, project, _second = await _seed(session, configured=configured)
    user_id, project_id = user.id, project.id
    calls = []

    async def fake_planner(settings, messages):
        calls.append(json.loads(messages[-1]["content"].split("\n", 1)[1])["user_request"])
        return _update_plan(project_id)

    monkeypatch.setattr(ai_assist, "_call_llm", fake_planner)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan", headers=_bearer(user.username),
            json={"message": message, "locale": "zh-CN", "project_id": project_id,
                  "context": {"project_id": project_id}},
        )
    messages, tasks = await _history(session, user_id)
    assert response.status_code == 200, response.text
    assert calls == [], {"calls": calls, "kind": response.json().get("kind"),
                         "task_statuses": [row.status for row in tasks],
                         "message_roles": [row.role for row in messages]}
    assert tasks == [] and messages == []
    data = response.json()
    assert data["task"] is None and data["generation"] is None
    assert data["kind"] is None and data["issues"] == []
    assert await session.get(Api, 201) is not None


@pytest.mark.parametrize(
    ("message", "global_pair", "codes", "total"),
    [(SUCCESS_QUERY, False, [], 3), (PAST_QUERY, False, [], 3),
     (GLOBAL_QUERY, True, [504], 2)],
    ids=["success-stat-real-sql", "past-delete-real-sql", "global-504-visible-projects"],
)
async def test_readonly_stream_uses_real_sql_without_model(
    session, monkeypatch, message, global_pair, codes, total,
):
    user, project, _second = await _seed(session, global_pair=global_pair)
    diagnoses, model_calls = _observe_sql(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/ai/assistant/stream", headers=_bearer(user.username),
            json={"message": message, "locale": "zh-CN",
                  "context": {"project_id": project.id, "api_id": 499}},
        )
    done = next((json.loads(frame.split("\ndata: ", 1)[1])
                 for frame in response.text.split("\n\n") if frame.startswith("event: done\n")), {})
    assert response.status_code == 200 and done and done["error"] is None, done
    assert model_calls == []
    assert len(diagnoses) == 1, done
    assert diagnoses[0]["codes"] == codes, diagnoses
    assert diagnoses[0]["total"] == total, diagnoses
    assert diagnoses[0]["scope"]["kind"] == "global"
    assert diagnoses[0]["scope"]["visible_projects"] == 2
    if global_pair:
        assert diagnoses[0]["scope"]["context_ignored"] is True
    assert done["answer"] and done["action"] is None and done["navigate"] is None
    messages, tasks = await _history(session, user.id)
    assert tasks == [] and [row.role for row in messages] == ["user", "assistant"]
    assert messages[0].content == message and messages[1].meta["diagnosis"] is True


@pytest.mark.parametrize(
    ("message", "kind"),
    [("能否替我调用接口499？", "execute"), ("可不可以帮我删了接口499？", "write")],
    ids=["genuine-current-call", "polite-current-delete"],
)
async def test_current_actions_still_reach_existing_planner(
    session, monkeypatch, message, kind,
):
    user, project, _second = await _seed(session, configured=True)
    project_id, user_id, original_name = project.id, user.id, project.name
    calls = []

    async def fake_planner(settings, messages):
        calls.append(json.loads(messages[-1]["content"].split("\n", 1)[1])["user_request"])
        return _update_plan(project_id)

    monkeypatch.setattr(ai_assist, "_call_llm", fake_planner)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan", headers=_bearer(user.username),
            json={"message": message, "locale": "zh-CN", "project_id": project_id,
                  "context": {"project_id": project_id}},
        )
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == kind and calls == [message]
    messages, tasks = await _history(session, user_id)
    assert len(tasks) == 1 and tasks[0].status == "awaiting_approval"
    assert [row.role for row in messages] == ["user", "assistant"]
    assert messages[0].content == message
    await session.refresh(project)
    assert project.name == original_name
    assert await session.get(Api, 499) is not None


@pytest.mark.parametrize(
    ("message", "kind", "total"),
    [("查当前项目 HTTP504超时的调用日志", "project", 1),
     ("查接口 499的调用记录，HTTP504", "global", 2),
     ("查昨天的调用日志\r\n504 超时", "global", 2)],
    ids=["current-project-http-filter", "nbsp-resource-http-filter", "newline-http-filter"],
)
async def test_existing_log_filters_keep_scope_and_real_sql(
    session, monkeypatch, message, kind, total,
):
    user, project, _second = await _seed(session, global_pair=True)
    diagnoses, model_calls = _observe_sql(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/ai/assistant/stream", headers=_bearer(user.username),
            json={"message": message, "locale": "zh-CN", "context": {"project_id": project.id}},
        )
    done = next((json.loads(frame.split("\ndata: ", 1)[1])
                 for frame in response.text.split("\n\n") if frame.startswith("event: done\n")), {})
    assert response.status_code == 200 and done and done["error"] is None, done
    assert model_calls == [] and len(diagnoses) == 1
    assert diagnoses[0]["codes"] == [504] and diagnoses[0]["total"] == total
    assert diagnoses[0]["scope"]["kind"] == kind
