"""目标项目解析：就绪判据与候选查询必须同源。

覆盖审计 P1：多步任务里项目答在别的步骤、任务级项目优先于步骤项目、
以及 project_id 是已完成步骤的 $ref 三种形态。
"""
from __future__ import annotations

import pytest

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.routers.ai_assistant import _v2_task_response
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.workflow import create_task, task_steps as v2_task_steps


async def _seed(session):
    user = User(username="resolve-owner", password_hash="x")
    session.add(user)
    await session.flush()
    project_a = Project(code="ra", name="项目A", owner_id=user.id)
    project_b = Project(code="rb", name="项目B", owner_id=user.id)
    session.add_all([project_a, project_b])
    await session.flush()
    api_a = Api(project_id=project_a.id, method="GET", path="/a", name="接口A")
    api_b1 = Api(project_id=project_b.id, method="GET", path="/b1", name="接口B1")
    api_b2 = Api(project_id=project_b.id, method="GET", path="/b2", name="接口B2")
    session.add_all([api_a, api_b1, api_b2])
    await session.flush()
    example_a = ApiExample(api_id=api_a.id, name="模板A")
    example_b1 = ApiExample(api_id=api_b1.id, name="模板B1")
    example_b2 = ApiExample(api_id=api_b2.id, name="模板B2")
    session.add_all([example_a, example_b1, example_b2])
    await session.commit()
    return {
        "user": user, "project_a": project_a, "project_b": project_b,
        "api_a": api_a, "api_b1": api_b1, "api_b2": api_b2,
        "example_a": example_a, "example_b1": example_b1, "example_b2": example_b2,
    }


def _plan(*, steps, clarifications):
    return TaskPlan.model_validate({
        "goal": "改模板", "summary": "先建变量再改模板",
        "steps": steps, "clarifications": clarifications,
    })


def _example_clarification(step_id: str, *, key: str = None):
    return {
        "key": key or f"{step_id}.example_id", "prompt": "改哪个模板？",
        "required": True, "step_id": step_id, "field_path": "input.example_id",
    }


@pytest.mark.asyncio
async def test_multi_step_project_answer_unlocks_template_options(session):
    """项目答在另一步骤：模板澄清仍要拿到该项目的候选并标就绪（审计 P1）。"""
    data = await _seed(session)
    plan = _plan(
        steps=[{
            "step_id": "create_var", "tool": "bank_variable.create",
            "title": "新增变量",
            "input": {
                "name": "time", "value": "1", "scope": "global",
                "project_id": data["project_b"].id,
            },
        }, {
            "step_id": "edit_example", "tool": "api_example.update",
            "title": "改模板",
            "input": {"name": "新名字", "api_id": data["api_b1"].id},
        }],
        clarifications=[_example_clarification("edit_example")],
    )
    task = await create_task(
        session, user_id=data["user"].id, conversation_id=None,
        project_id=None, plan=plan, request_text="改模板",
    )

    response = await _v2_task_response(session, task)

    item = response.clarifications[0]
    assert item["ready"] is True
    assert item["control"] == "select"
    assert [option["value"] for option in item["options"]] == [data["example_b1"].id]


@pytest.mark.asyncio
async def test_task_project_wins_over_step_project(session):
    """任务属于项目 A 时，候选只能来自 A，不被步骤里的项目 B 覆盖（设计 4.2）。"""
    data = await _seed(session)
    plan = _plan(
        steps=[{
            "step_id": "edit_example", "tool": "api_example.update",
            "title": "改模板",
            "input": {
                "name": "新名字", "api_id": data["api_a"].id,
                "project_id": data["project_b"].id,
            },
        }],
        clarifications=[_example_clarification("edit_example")],
    )
    task = await create_task(
        session, user_id=data["user"].id, conversation_id=None,
        project_id=data["project_a"].id, plan=plan, request_text="改模板",
    )

    response = await _v2_task_response(session, task)

    item = response.clarifications[0]
    assert item["control"] == "select"
    assert [option["value"] for option in item["options"]] == [data["example_a"].id]


@pytest.mark.asyncio
async def test_project_ref_to_completed_step_unlocks_options(session):
    """project_id 是已完成步骤输出的 $ref：解析成整数后再查候选（设计 4.2 第 3 条）。"""
    data = await _seed(session)
    plan = _plan(
        steps=[{
            "step_id": "create_project", "tool": "project.create",
            "title": "建项目", "input": {"code": "rp2", "name": "新项目"},
        }, {
            "step_id": "edit_example", "tool": "api_example.update",
            "title": "改模板",
            "input": {
                "name": "新名字", "api_id": data["api_b1"].id,
                "project_id": {
                    "$ref": "step_output", "step_id": "create_project", "path": "/id",
                },
            },
            "depends_on": ["create_project"],
        }],
        clarifications=[_example_clarification("edit_example")],
    )
    task = await create_task(
        session, user_id=data["user"].id, conversation_id=None,
        project_id=None, plan=plan, request_text="改模板",
    )
    steps = await v2_task_steps(session, task_id=task.id)
    producer = next(step for step in steps if step.step_key == "create_project")
    producer.status = "completed"
    producer.output_json = {"id": data["project_b"].id}
    await session.commit()

    response = await _v2_task_response(session, task)

    item = response.clarifications[0]
    assert item["ready"] is True
    assert item["control"] == "select"
    assert [option["value"] for option in item["options"]] == [data["example_b1"].id]


@pytest.mark.asyncio
async def test_example_options_filtered_by_selected_api(session):
    """同项目两个接口：已选 api_id 后模板候选不得混入另一个接口的模板。"""
    data = await _seed(session)
    plan = _plan(
        steps=[{
            "step_id": "edit_example", "tool": "api_example.update",
            "title": "改模板",
            "input": {
                "name": "新名字", "project_id": data["project_b"].id,
                "api_id": data["api_b1"].id,
            },
        }],
        clarifications=[_example_clarification("edit_example")],
    )
    task = await create_task(
        session, user_id=data["user"].id, conversation_id=None,
        project_id=None, plan=plan, request_text="改模板",
    )

    response = await _v2_task_response(session, task)

    item = response.clarifications[0]
    assert item["control"] == "select"
    assert [option["value"] for option in item["options"]] == [data["example_b1"].id]
