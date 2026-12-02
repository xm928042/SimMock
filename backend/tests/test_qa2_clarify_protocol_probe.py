"""QA2 可执行协议探针：初始/重排澄清答案闭环（合成 fake LLM，不真实模型）。"""
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
import app.services.ai_assistant.v2.replan as replan_service
from app.main import app
from app.models.ai_config import AIConfig
from app.models.project import Project
from app.models.ai_workflow import AIWorkflowTask
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.replan import reject_step
from app.services.ai_assistant.v2.workflow import create_task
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


INITIAL_PLAN = """{
  "plan_version": "2",
  "goal": "建接口",
  "summary": "需要项目",
  "steps": [{
    "step_id": "s1", "tool": "api.create", "title": "建接口",
    "input": {"method": "GET", "path": "/clarify-probe", "name": "clarify"},
    "depends_on": []
  }],
  "clarifications": [{
    "key": "which_project", "prompt": "哪个项目？", "required": true,
    "step_id": "s1", "field_path": "input.project_id"
  }]
}"""

REPLAN_PLAN = INITIAL_PLAN.replace("clarify-probe", "clarify-replan-probe")

BASE_PLAN = TaskPlan.model_validate({
    "plan_version": "2",
    "goal": "重排前任务",
    "summary": "单步",
    "steps": [{
        "step_id": "s1", "tool": "project.create", "title": "创建项目",
        "input": {"code": "clarify-replan-base"}, "depends_on": [],
    }],
})


@pytest.mark.asyncio
async def test_initial_plan_clarification_answer_reaches_awaiting_approval(
    session, monkeypatch,
):
    user = await _user(session, "clarify-initial")
    session.add(_personal(user, "clarify-initial-cfg"))
    project = Project(code="clarify-initial-p", name="澄清初始项目", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)

    async def fake_llm(settings, messages):
        return INITIAL_PLAN

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        plan_resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我改个接口名", "locale": "zh-CN"},
            headers=_bearer(user.username),
        )
        assert plan_resp.status_code == 200, plan_resp.text[:1000]
        plan_data = plan_resp.json()
        task = plan_data["task"]
        assert task is not None, plan_data
        assert task["status"] == "needs_clarification", task
        assert [q["key"] for q in task["clarifications"]] == ["which_project"], task
        task_id = task["id"]

        answer_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/clarifications",
            json={"answers": {"which_project": project.id}},
            headers=_bearer(user.username),
        )
        assert answer_resp.status_code == 200, answer_resp.text[:1000]
        body = answer_resp.json()
        print("PROBE=initial status=%s clarifications=%s steps=%s" % (
            body["status"], body.get("clarifications"),
            [(s.get("step_key"), s.get("input")) for s in body.get("steps", [])],
        ))
        assert body["status"] == "awaiting_approval", body
        assert body["clarifications"] == [], body
        assert any(
            s.get("step_key") == "s1" and s.get("input", {}).get("project_id") == project.id
            for s in body.get("steps", [])
        ), body


@pytest.mark.asyncio
async def test_replan_clarification_answer_reaches_next_state(
    session, monkeypatch,
):
    user = await _user(session, "clarify-replan")
    session.add(_personal(user, "clarify-replan-cfg"))
    project = Project(code="clarify-replan-p", name="重排澄清项目", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=BASE_PLAN, request_text="先建项目，名字稍后给",
    )
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="s1", feedback="项目名需要补充",
    )

    async def fake_replan_llm(settings, messages):
        return REPLAN_PLAN

    monkeypatch.setattr(replan_service, "_call_llm", fake_replan_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        replan_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers=_bearer(user.username),
        )
        print("PROBE=replan_run http=%s body=%s" % (
            replan_resp.status_code, replan_resp.json(),
        ))
        assert replan_resp.status_code == 200, replan_resp.text[:1000]
        replan_body = replan_resp.json()
        row = (await session.execute(
            select(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        )).scalar_one()
        await session.refresh(row)
        print("PROBE=replan_row status=%s last_error=%s error=%s" % (
            row.status, getattr(row, "last_error_code", None),
            getattr(row, "replan_error_json", None),
        ))
        assert replan_body["status"] == "needs_clarification", replan_body
        assert replan_body["revision"] == 2, replan_body
        assert [q["key"] for q in replan_body["clarifications"]] == [
            "which_project",
        ], replan_body
        assert replan_body["proposed_plan"] is not None, replan_body
        assert replan_body["plan"]["steps"][0]["tool"] == "project.create", replan_body
        answer_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            json={
                "answers": {"which_project": project.id},
                "revision": replan_body["revision"],
            },
            headers=_bearer(user.username),
        )
        answer_body = answer_resp.json()
        print("PROBE=replan_answer http=%s body=%s" % (
            answer_resp.status_code, json.dumps(answer_body, ensure_ascii=False),
        ))
        assert answer_resp.status_code == 200, answer_resp.text[:1000]
        assert answer_body["status"] == "awaiting_plan_confirmation", answer_body
        assert answer_body["clarifications"] == [], answer_body
        assert answer_body["plan"]["steps"][0]["tool"] == "project.create", answer_body
        proposed = answer_body["proposed_plan"]["steps"]
        assert proposed[0]["tool"] == "api.create", answer_body
        assert proposed[0]["input"]["project_id"] == project.id, answer_body
        assert answer_body["request_text"] == "先建项目，名字稍后给", answer_body
        assert answer_body["replan_feedback"] == "项目名需要补充", answer_body


@pytest.mark.asyncio
async def test_initial_answer_boundaries_are_distinct_400s(session):
    """合法/空/未知键/重复提交：逐个看 message_key，不把 400 当同一原因。"""
    user = await _user(session, "clarify-bounds")
    project = Project(code="clarify-bounds-p", name="边界项目", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=TaskPlan.model_validate(json.loads(INITIAL_PLAN)),
        request_text="改接口名，项目稍后给",
    )
    assert task.status == "needs_clarification", task.status

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        url = f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications"

        empty = await client.post(url, json={"answers": {}}, headers=headers)
        print("PROBE=bound_empty http=%s key=%s" % (
            empty.status_code, empty.json().get("message_key"),
        ))

        unknown = await client.post(
            url, json={"answers": {"no_such_key": 1}}, headers=headers,
        )
        print("PROBE=bound_unknown http=%s key=%s" % (
            unknown.status_code, unknown.json().get("message_key"),
        ))

        valid = await client.post(
            url, json={"answers": {"which_project": project.id}}, headers=headers,
        )
        print("PROBE=bound_valid http=%s status=%s request=%s" % (
            valid.status_code, valid.json().get("status"),
            valid.json().get("request_text"),
        ))

        duplicate = await client.post(
            url, json={"answers": {"which_project": project.id}}, headers=headers,
        )
        print("PROBE=bound_duplicate http=%s key=%s" % (
            duplicate.status_code, duplicate.json().get("message_key"),
        ))

    assert empty.status_code == 400
    assert empty.json()["message_key"] == "errors.ai.clarificationEmptyAnswer"
    assert unknown.status_code == 400
    assert valid.status_code == 200, valid.text[:800]
    assert valid.json()["status"] == "awaiting_approval"
    assert valid.json()["request_text"] == "改接口名，项目稍后给"
    assert duplicate.status_code == 400
