"""重排撤回接线回归：当前任务候选、反馈里的删除意图、非法重排不 500。

审计 P1（2026-11-20）三个独立缺口：

- P1-2：重排时当前任务是 ``replanning``，不在终态白名单里；它自己刚
  完成的创建步骤正是「撤回刚才那一步」的主要目标。
- P1-3：用户驳回时说「改成删除」，删除意图只在 ``task.request_text``
  （原始请求，通常是创建）里找是找不到的。
- P1-4：模型把目标步骤改成 ``$ref`` 却没改 ``depends_on`` 时，整份计划
  违约；漏到路由层就是 500，任务卡在 replanning 直到租约超时。
"""
from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
import app.services.ai_assistant.v2.replan as replan_mod
import app.services.ai_assistant.v2.withdrawal_candidates as withdrawal_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.withdrawal_candidates import (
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
        user_id=user.id, title="重排", scope="global", kind="assistant",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


def _two_step_plan(project_id: int) -> dict:
    return {
        "plan_version": "2", "goal": "创建两个接口", "summary": "两次创建",
        "steps": [
            {"step_id": "s1", "tool": "api.create", "title": "创建一",
             "input": {"project_id": project_id, "method": "GET", "path": "/x",
                       "name": "x"},
             "depends_on": []},
            {"step_id": "s2", "tool": "api.create", "title": "创建二",
             "input": {"project_id": project_id, "method": "GET", "path": "/y",
                       "name": "y"},
             "depends_on": []},
        ],
        "clarifications": [],
    }


async def _replanning_task(
    session, user: User, conv: AIConversation, project: Project,
    *, request_text: str = "帮我创建两个接口",
    feedback: str = "改成删除刚才创建的接口",
    status: str = "replanning",
) -> AIWorkflowTask:
    """s1 已完成（带创建输出），s2 被驳回，任务处于 replanning。"""
    task = AIWorkflowTask(
        user_id=user.id, conversation_id=conv.id, project_id=project.id,
        request_text=request_text, goal="创建两个接口", summary="两次创建",
        status=status, plan_json=_two_step_plan(project.id), revision=1,
        replan_target_key="s2", replan_feedback=feedback,
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    for key, step_status in (("s1", "completed"), ("s2", "failed")):
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=key, tool_name="api.create",
            input_json={}, dependency_keys=[], status=step_status,
            idempotency_key=f"idem-{uuid.uuid4().hex}", attempts=1,
        ))
    await session.commit()
    return task


async def _completed_api_step(session, task: AIWorkflowTask, api: Api) -> None:
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == "s1",
        )
    )).scalar_one()
    step.output_json = {
        "id": api.id, "project_id": api.project_id,
        "method": api.method, "path": api.path, "name": api.name,
    }
    await session.commit()


def _replacement_plan(project_id: int, *, api_ref: dict | None = None,
                      depends_on: list[str] | None = None) -> str:
    """把 s2 换成 api.delete；``depends_on`` 只影响模型计划本身。"""
    return json.dumps({
        "plan_version": "2", "goal": "撤回", "summary": "删除刚创建的接口",
        "steps": [
            {"step_id": "s1", "tool": "api.create", "title": "创建一",
             "input": {"project_id": project_id, "method": "GET", "path": "/x",
                       "name": "x"},
             "depends_on": []},
            {"step_id": "s2", "tool": "api.delete", "title": "删除",
             "input": {"api_id": api_ref},
             "depends_on": depends_on or []},
        ],
        "clarifications": [],
    })


def _fake_llm(output: str):
    async def call(settings, messages):
        return output

    return call


async def test_candidates_include_current_replanning_task(session):
    """P1-2：只放行当前任务 id，仍受会话 + 用户约束。"""
    user = await _user(session, "rw1")
    project = await _project(session, user, "rw1")
    conv = await _conversation(session, user)
    api = Api(project_id=project.id, method="GET", path="/created", name="created")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    task = await _replanning_task(session, user, conv, project)
    await _completed_api_step(session, task, api)

    # 不传 include_task_id：replanning 不是终态，当前任务被排除。
    assert await build_withdrawal_candidates(
        session, conv.id, user.id, project_id=project.id,
    ) is None

    candidates = await build_withdrawal_candidates(
        session, conv.id, user.id, project_id=project.id,
        include_task_id=task.id,
    )
    assert candidates is not None
    assert candidates.api_ids == {api.id}
    assert candidates.truncated is False


async def test_include_task_id_does_not_admit_other_replanning_tasks(session):
    """P1-2 边界：只放行指定 id，会话里另一个 replanning 任务仍不可见。"""
    user = await _user(session, "rw2")
    project = await _project(session, user, "rw2")
    conv = await _conversation(session, user)
    kept = Api(project_id=project.id, method="GET", path="/kept", name="kept")
    other = Api(project_id=project.id, method="GET", path="/other", name="other")
    session.add_all([kept, other])
    await session.commit()
    await session.refresh(kept)
    await session.refresh(other)
    task = await _replanning_task(session, user, conv, project)
    await _completed_api_step(session, task, kept)
    other_task = await _replanning_task(session, user, conv, project)
    await _completed_api_step(session, other_task, other)

    candidates = await build_withdrawal_candidates(
        session, conv.id, user.id, project_id=project.id,
        include_task_id=task.id,
    )
    assert candidates is not None
    assert candidates.api_ids == {kept.id}, candidates.api_ids


async def test_replan_route_uses_feedback_delete_intent(session, monkeypatch):
    """P1-3 + P1-2 路由接线：原始请求是创建、反馈是删除，也能重排成删除。"""
    user = await _user(session, "rw3")
    session.add(_personal(user, "rw3-cfg"))
    await session.commit()
    project = await _project(session, user, "rw3")
    api = Api(project_id=project.id, method="GET", path="/created", name="created")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    conv = await _conversation(session, user)
    task = await _replanning_task(
        session, user, conv, project,
        request_text="帮我创建两个接口",
        feedback="改成删除刚才创建的接口",
    )
    await _completed_api_step(session, task, api)
    task_id = task.id

    seen: dict = {}
    real = withdrawal_mod.build_withdrawal_candidates

    async def spy(session_, conversation_id, user_id, **kwargs):
        seen.update(kwargs)
        return await real(session_, conversation_id, user_id, **kwargs)

    monkeypatch.setattr(withdrawal_mod, "build_withdrawal_candidates", spy)
    fake = _fake_llm(_replacement_plan(project.id, api_ref=api.id))
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake)
    monkeypatch.setattr(replan_mod, "_call_llm", fake)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/replan/run",
            headers=_bearer("rw3"),
        )
    assert response.status_code == 200, response.text[:800]
    assert seen.get("include_task_id") == task_id, seen
    session.expire_all()
    fresh = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == task_id),
    )).scalar_one()
    assert fresh.replan_error_json is None, fresh.replan_error_json
    assert fresh.status == "awaiting_approval", fresh.status
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id, AIWorkflowStep.step_key == "s2",
        )
    )).scalar_one()
    assert step.tool_name == "api.delete"
    assert step.status == "awaiting_approval"


async def test_replan_route_turns_invalid_ref_into_replan_invalid(
    session, monkeypatch,
):
    """P1-4：``$ref`` 未声明依赖 → 200 + replan_invalid + 租约释放。"""
    user = await _user(session, "rw4")
    session.add(_personal(user, "rw4-cfg"))
    await session.commit()
    project = await _project(session, user, "rw4")
    api = Api(project_id=project.id, method="GET", path="/created", name="created")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    conv = await _conversation(session, user)
    task = await _replanning_task(session, user, conv, project)
    await _completed_api_step(session, task, api)
    task_id = task.id

    ref = {"$ref": "step_output", "step_id": "s1", "path": "/id"}
    # 模型计划本身合法（引用声明了依赖）；服务端存储的 s2 depends_on 仍是
    # 空——单步重排保留服务端原依赖，重建后的整份计划才违约。
    fake = _fake_llm(_replacement_plan(
        project.id, api_ref=ref, depends_on=["s1"],
    ))
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake)
    monkeypatch.setattr(replan_mod, "_call_llm", fake)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/replan/run",
            headers=_bearer("rw4"),
        )
    assert response.status_code == 200, response.text[:800]
    session.expire_all()
    fresh = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == task_id),
    )).scalar_one()
    assert fresh.status == "replanning", fresh.status
    assert fresh.replan_error_json is not None
    assert fresh.replan_error_json["code"] == "replan_invalid"
    assert fresh.last_error_code == "replan_invalid"
    assert fresh.lease_owner is None, "失败后必须释放租约，否则客户端重试永远 409"
