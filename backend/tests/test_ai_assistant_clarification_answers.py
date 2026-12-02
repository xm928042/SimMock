"""澄清答案：分批提交、依赖顺序、空提交拒绝。"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.workflow import create_task


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    user = User(username="ans-user", password_hash="x")
    session.add(user)
    await session.flush()
    project = Project(code="ans-p", name="答案项目", owner_id=user.id)
    session.add(project)
    await session.commit()
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user, project


def _plan(*, clarify: bool = True):
    return TaskPlan.model_validate({
        "goal": "改模板并建变量",
        "summary": "先建变量再改模板",
        "steps": [{
            "step_id": "create_var", "tool": "bank_variable.create",
            "title": "新增变量",
            "input": {"name": "time", "value": "1", "scope": "global"},
        }, {
            "step_id": "edit_example", "tool": "api_example.update",
            "title": "改模板",
            "input": {"name": "新名字"},
        }],
        "clarifications": [
            {
                "key": "create_var.project_id", "prompt": "在哪个项目？",
                "required": True, "step_id": "create_var",
                "field_path": "input.project_id",
            },
            {
                "key": "edit_example.api_id", "prompt": "哪个接口？",
                "required": True, "step_id": "edit_example",
                "field_path": "input.api_id",
            },
            {
                "key": "edit_example.example_id", "prompt": "哪个模板？",
                "required": True, "step_id": "edit_example",
                "field_path": "input.example_id",
            },
        ],
    })


async def _task(session, user, project):
    # 任务项目为 None：模拟从无项目上下文的页面发起，项目本身也要澄清。
    return await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(), request_text="改模板",
    )


@pytest.mark.asyncio
async def test_partial_answers_keep_task_waiting(session):
    user, project = await _seed(session)
    task = await _task(session, user, project)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers=_bearer(user.username),
            json={"answers": {"create_var.project_id": project.id}},
        )
    assert r.status_code == 200, r.text[:800]
    body = r.json()
    assert body["status"] == "needs_clarification"
    remaining = {q["key"] for q in body["clarifications"]}
    assert remaining == {"edit_example.api_id", "edit_example.example_id"}
    # 已答的项目写进步骤输入，未答的保持缺失。
    inputs = {s["step_key"]: s["input"] for s in body["steps"]}
    assert inputs["create_var"]["project_id"] == project.id
    assert "api_id" not in inputs["edit_example"]


@pytest.mark.asyncio
async def test_template_answer_rejected_before_project(session):
    user, project = await _seed(session)
    task = await _task(session, user, project)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers=_bearer(user.username),
            json={"answers": {"edit_example.example_id": 7}},
        )
    assert r.status_code == 400, r.text[:800]
    body = r.json()
    assert body["message_key"] == "errors.ai.clarificationDependencyMissing"
    assert "项目" in body["params"]["p1"]


@pytest.mark.asyncio
async def test_empty_answers_rejected(session):
    user, project = await _seed(session)
    task = await _task(session, user, project)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers=_bearer(user.username), json={"answers": {}},
        )
    assert r.status_code == 400, r.text[:800]
    assert r.json()["message_key"] == "errors.ai.clarificationEmptyAnswer"


@pytest.mark.asyncio
async def test_project_and_api_unlock_template(session):
    user, project = await _seed(session)
    task = await _task(session, user, project)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        first = await c.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers=_bearer(user.username),
            json={"answers": {
                "create_var.project_id": project.id,
                "edit_example.api_id": 12,
                "edit_example.example_id": 34,
            }},
        )
    assert first.status_code == 200, first.text[:800]
    body = first.json()
    assert body["clarifications"] == []
    assert body["status"] == "awaiting_approval"
    inputs = {s["step_key"]: s["input"] for s in body["steps"]}
    assert inputs["edit_example"]["api_id"] == 12
    assert inputs["edit_example"]["example_id"] == 34
