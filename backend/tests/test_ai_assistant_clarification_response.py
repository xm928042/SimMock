"""任务响应里的澄清项：控件、候选、依赖就绪状态。

原则：只读路径动态附加，不改写 task.plan_json；旧字段保持原样。
"""
from __future__ import annotations

import pytest

from app.models.project import Project
from app.models.user import User
from app.routers.ai_assistant import _v2_task_response
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.workflow import create_task


async def _seed(session):
    user = User(username="resp-owner", password_hash="x")
    other_user = User(username="resp-other", password_hash="x")
    session.add_all([user, other_user])
    await session.flush()
    project = Project(code="resp-p", name="响应项目", owner_id=user.id)
    other = Project(code="resp-q", name="别人的项目", owner_id=other_user.id)
    session.add_all([project, other])
    await session.commit()
    return user, project, other


def _plan(*, steps, clarifications):
    return TaskPlan.model_validate({
        "goal": "新增全局变量",
        "summary": "在数据银行新增变量",
        "steps": steps,
        "clarifications": clarifications,
    })


@pytest.mark.asyncio
async def test_project_clarification_gets_select_options(session):
    user, project, _other = await _seed(session)
    plan = _plan(
        steps=[{
            "step_id": "create_var", "tool": "bank_variable.create",
            "title": "新增变量",
            "input": {"name": "time", "value": "1", "scope": "global"},
        }],
        clarifications=[{
            "key": "create_var.project_id", "prompt": "在哪个项目？",
            "required": True, "step_id": "create_var",
            "field_path": "input.project_id",
        }],
    )
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan, request_text="新增变量",
    )

    response = await _v2_task_response(session, task)

    item = response.clarifications[0]
    assert item["control"] == "select"
    assert [o["value"] for o in item["options"]] == [project.id]
    assert item["options"][0]["label"] == "响应项目（resp-p）"
    assert item["ready"] is True
    assert item["blocked_by"] == []
    # 动态附加不能落回计划。
    assert "control" not in task.plan_json["clarifications"][0]


@pytest.mark.asyncio
async def test_template_clarification_ordered_after_project_and_blocked(session):
    user, project, _other = await _seed(session)
    plan = _plan(
        steps=[{
            "step_id": "edit_example", "tool": "api_example.update",
            "title": "改模板",
            "input": {"example_id": {"$ref": "step_output", "step_id": "create_var", "path": "/id"}},
            "depends_on": ["create_var"],
        }, {
            "step_id": "create_var", "tool": "bank_variable.create",
            "title": "新增变量",
            "input": {"name": "time", "value": "1", "scope": "global"},
        }],
        clarifications=[{
            "key": "edit_example.example_id", "prompt": "改哪个模板？",
            "required": True, "step_id": "edit_example",
            "field_path": "input.example_id",
        }, {
            "key": "create_var.project_id", "prompt": "在哪个项目？",
            "required": True, "step_id": "create_var",
            "field_path": "input.project_id",
        }],
    )
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan, request_text="改模板",
    )

    response = await _v2_task_response(session, task)

    assert [c["field_path"] for c in response.clarifications] == [
        "input.project_id", "input.example_id",
    ]
    assert response.clarifications[0]["control"] == "select"
    # 项目未定：模板拿不到候选，降级数字框而不是文本框；仍标未就绪。
    assert response.clarifications[1]["control"] == "number"
    assert response.clarifications[1]["ready"] is False
    # 计划里没有 api_id 问题：该依赖没有可回答来源，不再计入阻塞
    # （审计 P1，2026-11-20 改期望；与 clarification_forms 单测同口径）。
    assert response.clarifications[1]["blocked_by"] == [
        "aiAssistant.form.project.id",
    ]
