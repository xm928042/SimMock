"""澄清答案校验失败：错误里要指出哪个字段、为什么。"""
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
    user = User(username="detail-user", password_hash="x")
    session.add(user)
    await session.flush()
    project = Project(code="detail-p", name="详情项目", owner_id=user.id)
    session.add(project)
    await session.commit()
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user, project


def _plan():
    return TaskPlan.model_validate({
        "goal": "新增全局变量",
        "summary": "在数据银行新增变量",
        "steps": [{
            "step_id": "create_var", "tool": "bank_variable.create",
            "title": "新增变量",
            "input": {"name": "time", "value": "1", "scope": "global"},
        }],
        "clarifications": [{
            "key": "create_var.project_id", "prompt": "在哪个项目？",
            "required": True, "step_id": "create_var",
            "field_path": "input.project_id",
        }],
    })


@pytest.mark.asyncio
async def test_text_project_id_reports_field_and_reason(session):
    user, _project = await _seed(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(), request_text="新增变量",
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers=_bearer(user.username),
            json={"answers": {"create_var.project_id": "啊实打实的"}},
        )
    assert r.status_code == 400, r.text[:800]
    body = r.json()
    assert body["message_key"] == "errors.ai.invalidSupplementInput"
    detail = body["params"]["p1"]
    assert "project_id" in detail
    assert "整数" in detail


@pytest.mark.asyncio
async def test_generic_failure_uses_detail_less_key(session):
    """兜底分支没有可读原因：不能复用带 {p1} 的键，否则文案挂在冒号后。"""
    user, _project = await _seed(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(), request_text="新增变量",
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers=_bearer(user.username),
            json={"answers": {"not.a.key": 1}},
        )
    assert r.status_code == 400, r.text[:800]
    body = r.json()
    assert body["message_key"] == "errors.ai.invalidSupplementInputGeneric"
    assert "params" not in body
