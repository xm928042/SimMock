"""重排澄清：提案保存、回答、revision 边界与既有确认路径。"""
from __future__ import annotations

import copy
import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.ai_workflow import AIWorkflowStep
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import (
    UserAIPermissions, set_permissions,
)
from app.services.ai_assistant.v2 import replan as replan_service
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.replan import (
    confirm_replan, reject_replan, reject_step, run_replan,
)
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import create_task


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _all_allowed() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x", is_admin=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user


async def _step(session, task_id: int, key: str) -> AIWorkflowStep:
    from sqlalchemy import select
    return (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == key,
        )
    )).scalar_one()


def _base_plan() -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "建项目和接口",
        "summary": "先建项目，再建接口，最后改接口",
        "steps": [
            {
                "step_id": "s1", "tool": "project.create", "title": "建项目",
                "input": {"code": "base-p", "name": "Base"},
                "depends_on": [],
            },
            {
                "step_id": "s2", "tool": "api.create", "title": "建接口",
                "input": {
                    "method": "GET", "path": "/base", "name": "base",
                    "project_id": {
                        "$ref": "step_output", "step_id": "s1", "path": "/id",
                    },
                },
                "depends_on": ["s1"],
            },
            {
                "step_id": "s3", "tool": "api.update", "title": "改接口",
                "input": {
                    "api_id": {
                        "$ref": "step_output", "step_id": "s2", "path": "/id",
                    },
                    "name": "base2",
                },
                "depends_on": ["s2"],
            },
        ],
    })


def _replan_plan(
    *, key: str = "which_project", prompt: str = "哪个项目？",
    include_name_question: bool = False,
) -> str:
    clarifications = [{
        "key": key, "prompt": prompt, "required": True,
        "step_id": "s2", "field_path": "input.project_id",
    }]
    if include_name_question:
        clarifications.append({
            "key": "api_name", "prompt": "接口叫什么？", "required": True,
            "step_id": "s2", "field_path": "input.name",
        })
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "建项目和接口",
        "summary": "重排后先建项目，再建接口，最后改接口",
        "steps": [
            {
                "step_id": "s1", "tool": "project.create", "title": "建项目",
                "input": {"code": "base-p", "name": "Base"},
                "depends_on": [],
            },
            {
                "step_id": "s2", "tool": "api.create", "title": "建接口",
                "input": {"method": "GET", "path": "/replan", "name": "replan"},
                "depends_on": ["s1"],
            },
            {
                "step_id": "s3", "tool": "api.update", "title": "改接口",
                "input": {
                    "api_id": {
                        "$ref": "step_output", "step_id": "s2", "path": "/id",
                    },
                    "name": "replan2",
                },
                "depends_on": ["s2"],
            },
        ],
        "clarifications": clarifications,
    }).model_dump_json(by_alias=True)


def _single_chain_plan() -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "建项目和接口",
        "summary": "先建项目，再建接口",
        "steps": [
            {
                "step_id": "s1", "tool": "project.create", "title": "建项目",
                "input": {"code": "base-p", "name": "Base"},
                "depends_on": [],
            },
            {
                "step_id": "s2", "tool": "api.create", "title": "建接口",
                "input": {
                    "method": "GET", "path": "/base", "name": "base",
                    "project_id": {
                        "$ref": "step_output", "step_id": "s1", "path": "/id",
                    },
                },
                "depends_on": ["s1"],
            },
        ],
    })


async def _task_with_completed_first_step(
    session, username: str, plan: TaskPlan | None = None,
):
    user = await _user(session, username)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan or _base_plan(), request_text="建项目并接口",
    )
    step = await _step(session, task.id, "s1")
    step.status = "completed"
    step.output_json = {"id": 9001, "code": "base-p", "name": "Base"}
    step.attempts = 2
    step.approval_digest = "old-digest"
    await session.commit()
    await session.refresh(task)
    return user, task


async def _make_proposal(
    session, monkeypatch, username: str, *, include_name_question: bool = False,
    key: str = "which_project", prompt: str = "哪个项目？",
):
    user, task = await _task_with_completed_first_step(session, username)
    live_before = copy.deepcopy(task.plan_json)
    # 让 revision 从 >1 开始：stale 用例要能构造合法的旧 token（>=1），
    # 不能被 Pydantic 的 ge=1 抢先拒绝而掩盖真正的 revision 门。
    task.revision = (task.revision or 1) + 4
    await session.commit()
    await session.refresh(task)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="s2", feedback="项目要补",
    )
    raw = _replan_plan(
        key=key, prompt=prompt, include_name_question=include_name_question,
    )

    async def fake(settings, messages):
        return raw

    monkeypatch.setattr(replan_service, "_call_llm", fake)
    registry = build_registry(session, user)
    proposal = await run_replan(
        session, task_id=task.id, user_id=user.id,
        worker_id=f"w-{username}", settings=None, registry=registry,
        permissions=_all_allowed(),
    )
    return user, task, proposal, registry, live_before


async def _add_project(session, user, code: str) -> Project:
    project = Project(code=code, name=code, owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


@pytest.mark.asyncio
async def test_replan_needs_input_saves_answerable_proposal_without_live_write(
    session, monkeypatch,
):
    user, task, proposal, _, live_before = await _make_proposal(
        session, monkeypatch, "clarify-save",
    )
    assert proposal.status == "needs_clarification"
    assert proposal.proposed_plan_json is not None
    assert proposal.proposed_revision == proposal.revision
    assert proposal.plan_json == live_before
    assert proposal.request_text == "建项目并接口"
    assert proposal.replan_feedback == "项目要补"
    assert proposal.replan_target_key == "s2"
    step = await _step(session, task.id, "s1")
    assert step.status == "completed"
    assert step.output_json["id"] == 9001
    assert step.attempts == 2
    assert step.approval_digest == "old-digest"

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        resp = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer(user.username),
        )
    assert resp.status_code == 200, resp.text[:800]
    body = resp.json()
    assert body["status"] == "needs_clarification"
    assert [q["key"] for q in body["clarifications"]] == ["which_project"]
    assert body["proposed_plan"]["steps"][1]["input"].get("project_id") is None
    assert "replan_confirm" not in body["allowed_actions"]
    assert "cancel" in body["allowed_actions"]
    assert body["revision"] == proposal.revision


@pytest.mark.asyncio
async def test_answer_proposal_then_existing_confirm_preserves_completed_step(
    session, monkeypatch,
):
    user, task, proposal, registry, live_before = await _make_proposal(
        session, monkeypatch, "clarify-confirm",
    )
    project = await _add_project(session, user, "answer-p")
    step_before = await _step(session, task.id, "s1")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        current = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer(user.username),
        )).json()
        resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            json={
                "answers": {"which_project": project.id},
                "revision": current["revision"],
            },
            headers=_bearer(user.username),
        )
    assert resp.status_code == 200, resp.text[:1000]
    body = resp.json()
    assert body["status"] == "awaiting_plan_confirmation"
    assert body["clarifications"] == []
    assert body["plan"] == live_before
    proposed = body["proposed_plan"]["steps"]
    assert proposed[1]["input"]["project_id"] == project.id
    assert "replan_confirm" in body["allowed_actions"]
    assert "replan_reject" in body["allowed_actions"]
    assert body["request_text"] == "建项目并接口"
    assert body["replan_feedback"] == "项目要补"
    assert body["revision"] == current["revision"]

    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=body["revision"], registry=registry,
        permissions=_all_allowed(),
    )
    assert confirmed.status == "awaiting_approval"
    assert confirmed.proposed_plan_json is None
    step_after = await _step(session, task.id, "s1")
    assert step_after.id == step_before.id
    assert step_after.status == "completed"
    assert step_after.output_json["id"] == 9001
    assert step_after.attempts == 2
    step_s2 = await _step(session, task.id, "s2")
    assert step_s2.input_json["project_id"] == project.id


@pytest.mark.asyncio
async def test_missing_and_stale_revision_answers_keep_new_questions(
    session, monkeypatch,
):
    user, task, proposal, _, _ = await _make_proposal(
        session, monkeypatch, "clarify-stale",
    )
    project = await _add_project(session, user, "stale-p")
    first_revision = proposal.revision

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        url = f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications"
        no_rev = await client.post(
            url, json={"answers": {"which_project": project.id}},
            headers=headers,
        )
        assert no_rev.status_code == 400, no_rev.text[:800]
        stale = await client.post(
            url, json={
                "answers": {"which_project": project.id},
                "revision": first_revision - 1,
            },
            headers=headers,
        )
        assert stale.status_code == 400, stale.text[:800]
        still = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        assert [q["key"] for q in still["clarifications"]] == ["which_project"]

    # 第二次重排生成新提案：revision 必须前进，旧答案不能覆盖新问题。
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="s2", feedback="再补一个",
    )
    raw = _replan_plan(key="which_project2", prompt="新项目？")

    async def fake(settings, messages):
        return raw

    monkeypatch.setattr(replan_service, "_call_llm", fake)
    registry = build_registry(session, user)
    second = await run_replan(
        session, task_id=task.id, user_id=user.id,
        worker_id="w-clarify-stale-2", settings=None, registry=registry,
        permissions=_all_allowed(),
    )
    assert second.status == "needs_clarification"
    assert second.revision == first_revision + 1
    assert [q["key"] for q in second.proposed_plan_json["clarifications"]] == [
        "which_project2",
    ]

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        url = f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications"
        old = await client.post(
            url, json={
                "answers": {"which_project2": project.id},
                "revision": first_revision,
            },
            headers=headers,
        )
        assert old.status_code == 400, old.text[:800]
        shown = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        assert [q["key"] for q in shown["clarifications"]] == [
            "which_project2",
        ]
        fresh = await client.post(
            url, json={
                "answers": {"which_project2": project.id},
                "revision": shown["revision"],
            },
            headers=headers,
        )
    assert fresh.status_code == 200, fresh.text[:1000]
    assert fresh.json()["status"] == "awaiting_plan_confirmation"


@pytest.mark.asyncio
async def test_empty_unknown_partial_and_duplicate_answers_keep_proposal(
    session, monkeypatch,
):
    user, task, proposal, _, _ = await _make_proposal(
        session, monkeypatch, "clarify-bounds",
        include_name_question=True,
    )
    project = await _add_project(session, user, "bounds-p")
    revision = proposal.revision

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        url = f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications"
        empty = await client.post(
            url, json={"answers": {}, "revision": revision}, headers=headers,
        )
        assert empty.status_code == 400, empty.text[:800]
        assert empty.json()["message_key"] == "errors.ai.clarificationEmptyAnswer"
        unknown = await client.post(
            url, json={"answers": {"nope": 1}, "revision": revision},
            headers=headers,
        )
        assert unknown.status_code == 400, unknown.text[:800]
        still = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        assert {q["key"] for q in still["clarifications"]} == {
            "which_project", "api_name",
        }

        partial = await client.post(
            url, json={"answers": {"api_name": "新名字"}, "revision": revision},
            headers=headers,
        )
        assert partial.status_code == 200, partial.text[:1000]
        partial_body = partial.json()
        assert partial_body["status"] == "needs_clarification"
        assert [q["key"] for q in partial_body["clarifications"]] == [
            "which_project",
        ]
        assert (
            partial_body["proposed_plan"]["steps"][1]["input"]["name"]
            == "新名字"
        )
        assert partial_body["revision"] == revision

        duplicate = await client.post(
            url, json={"answers": {"api_name": "新名字"}, "revision": revision},
            headers=headers,
        )
        assert duplicate.status_code == 400, duplicate.text[:800]
        after_dup = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        assert [q["key"] for q in after_dup["clarifications"]] == [
            "which_project",
        ]

        done = await client.post(
            url, json={
                "answers": {"which_project": project.id},
                "revision": revision,
            },
            headers=headers,
        )
    assert done.status_code == 200, done.text[:1000]
    assert done.json()["status"] == "awaiting_plan_confirmation"
    assert done.json()["clarifications"] == []

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        url = f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications"
        duplicate_done = await client.post(
            url, json={
                "answers": {"which_project": project.id},
                "revision": revision,
            },
            headers=headers,
        )
        assert duplicate_done.status_code == 400, duplicate_done.text[:800]
        shown = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
    assert shown["status"] == "awaiting_plan_confirmation"
    assert shown["clarifications"] == []
    assert shown["proposed_plan"]["steps"][1]["input"]["project_id"] == project.id


@pytest.mark.asyncio
async def test_replan_run_after_questions_does_not_call_llm(session, monkeypatch):
    user, task, _, _, _ = await _make_proposal(
        session, monkeypatch, "clarify-nollm",
    )
    calls = 0

    async def fake(settings, messages):
        nonlocal calls
        calls += 1
        return _replan_plan()

    monkeypatch.setattr(replan_service, "_call_llm", fake)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers=_bearer(user.username),
        )
    assert resp.status_code == 400, resp.text[:800]
    assert calls == 0


@pytest.mark.asyncio
async def test_initial_answer_without_revision_still_works(session):
    user = await _user(session, "clarify-initial-compat")
    project = await _add_project(session, user, "initial-compat-p")
    plan = TaskPlan.model_validate(json.loads(_replan_plan()))
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan, request_text="建接口",
    )
    assert task.status == "needs_clarification"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            json={"answers": {"which_project": project.id}},
            headers=_bearer(user.username),
        )
    assert resp.status_code == 200, resp.text[:1000]
    assert resp.json()["status"] == "awaiting_approval"


@pytest.mark.asyncio
async def test_editing_live_step_clears_proposal_without_dead_state(
    session, monkeypatch,
):
    user, task, _, _, _ = await _make_proposal(
        session, monkeypatch, "clarify-edit-live",
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        current = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        edited = await client.patch(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/s2/input",
            json={
                "input": {"name": "edited"},
                "revision": current["revision"],
            },
            headers=headers,
        )
    assert edited.status_code == 200, edited.text[:1000]
    body = edited.json()
    assert body["status"] != "needs_clarification", body
    assert body["clarifications"] == []
    assert body["proposed_plan"] is None
    assert "approve" in body["allowed_actions"]


@pytest.mark.asyncio
async def test_reject_after_proposal_answer_restores_live_plan(
    session, monkeypatch,
):
    user, task, proposal, _, live_before = await _make_proposal(
        session, monkeypatch, "clarify-reject-proposal",
    )
    project = await _add_project(session, user, "reject-p")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        current = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        answered = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            json={
                "answers": {"which_project": project.id},
                "revision": current["revision"],
            },
            headers=headers,
        )
    assert answered.status_code == 200, answered.text[:1000]
    assert answered.json()["status"] == "awaiting_plan_confirmation"
    answered_revision = answered.json()["revision"]
    await session.refresh(task)

    rejected = await reject_replan(
        session, task_id=task.id, user_id=user.id,
    )
    assert rejected.status == "awaiting_approval"
    assert rejected.revision == answered_revision + 1
    assert rejected.plan_json == live_before
    assert rejected.proposed_plan_json is None
    assert rejected.replan_feedback == "项目要补"
    step = await _step(session, task.id, "s1")
    assert step.status == "completed"
    assert step.output_json["id"] == 9001


@pytest.mark.asyncio
async def test_single_mode_replan_keeps_completed_step_and_answers(
    session, monkeypatch,
):
    user, task = await _task_with_completed_first_step(
        session, "clarify-single", _single_chain_plan(),
    )
    live_before = copy.deepcopy(task.plan_json)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="s2", feedback="项目要补",
    )
    raw = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "建项目和接口",
        "summary": "单步重排",
        "steps": [{
            "step_id": "s2", "tool": "api.create", "title": "建接口",
            "input": {"method": "GET", "path": "/single", "name": "single"},
            "depends_on": [],
        }],
        "clarifications": [{
            "key": "which_project", "prompt": "哪个项目？", "required": True,
            "step_id": "s2", "field_path": "input.project_id",
        }],
    }).model_dump_json(by_alias=True)

    async def fake(settings, messages):
        return raw

    monkeypatch.setattr(replan_service, "_call_llm", fake)
    registry = build_registry(session, user)
    proposal = await run_replan(
        session, task_id=task.id, user_id=user.id,
        worker_id="w-clarify-single", settings=None, registry=registry,
        permissions=_all_allowed(),
    )
    assert proposal.status == "needs_clarification"
    assert proposal.plan_json == live_before
    proposed_steps = proposal.proposed_plan_json["steps"]
    assert proposed_steps[0]["step_id"] == "s1"
    assert proposed_steps[0]["input"] == live_before["steps"][0]["input"]
    assert proposed_steps[1]["tool"] == "api.create"
    assert proposed_steps[1]["input"].get("project_id") is None
    first = await _step(session, task.id, "s1")
    assert first.status == "completed"
    assert first.output_json["id"] == 9001

    project = await _add_project(session, user, "single-p")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        current = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        answered = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            json={
                "answers": {"which_project": project.id},
                "revision": current["revision"],
            },
            headers=headers,
        )
    assert answered.status_code == 200, answered.text[:1000]
    assert answered.json()["status"] == "awaiting_plan_confirmation"
    await session.refresh(task)
    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=answered.json()["revision"], registry=registry,
        permissions=_all_allowed(),
    )
    assert confirmed.status == "awaiting_approval"
    after = await _step(session, task.id, "s1")
    assert after.status == "completed"
    assert after.output_json["id"] == 9001
    assert (await _step(session, task.id, "s2")).input_json["project_id"] == project.id


@pytest.mark.asyncio
async def test_plan_edit_bumps_revision_and_rejects_old_answer(session):
    user = await _user(session, "clarify-plan-edit-rev")
    project = await _add_project(session, user, "plan-edit-p")
    plan_payload = json.loads(_replan_plan())
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=TaskPlan.model_validate(plan_payload), request_text="建接口",
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        current = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        edited = await client.put(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/plan",
            # 合同变更（2026-11-21）：PUT /plan 要求 revision If-Match；
            # 补上打开时读到的版本，旧答案被拒的断言不变。
            json={"plan": plan_payload, "revision": current["revision"]},
            headers=headers,
        )
        assert edited.status_code == 200, edited.text[:1000]
        assert edited.json()["revision"] == current["revision"] + 1
        old_answer = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            json={
                "answers": {"which_project": project.id},
                "revision": current["revision"],
            },
            headers=headers,
        )
        assert old_answer.status_code == 400, old_answer.text[:800]
        shown = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        assert [q["key"] for q in shown["clarifications"]] == ["which_project"]
        fresh = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            json={
                "answers": {"which_project": project.id},
                "revision": shown["revision"],
            },
            headers=headers,
        )
    assert fresh.status_code == 200, fresh.text[:1000]
    assert fresh.json()["status"] == "awaiting_approval"


@pytest.mark.asyncio
async def test_initial_multi_batch_uses_new_revision(session):
    user = await _user(session, "clarify-initial-batches")
    project = await _add_project(session, user, "initial-batches-p")
    plan = TaskPlan.model_validate(json.loads(
        _replan_plan(include_name_question=True)
    ))
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan, request_text="建接口",
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(user.username)
        url = f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications"
        current = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )).json()
        first = await client.post(
            url, json={
                "answers": {"api_name": "分批接口"},
                "revision": current["revision"],
            },
            headers=headers,
        )
        assert first.status_code == 200, first.text[:1000]
        first_body = first.json()
        assert first_body["status"] == "needs_clarification"
        assert [q["key"] for q in first_body["clarifications"]] == [
            "which_project",
        ]
        assert first_body["revision"] == current["revision"] + 1
        second = await client.post(
            url, json={
                "answers": {"which_project": project.id},
                "revision": first_body["revision"],
            },
            headers=headers,
        )
    assert second.status_code == 200, second.text[:1000]
    assert second.json()["status"] == "awaiting_approval"


def _normal_replan_plan(name: str) -> str:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "建项目和接口",
        "summary": "无问题重排",
        "steps": [
            {
                "step_id": "s1", "tool": "project.create", "title": "建项目",
                "input": {"code": "base-p", "name": "Base"},
                "depends_on": [],
            },
            {
                "step_id": "s2", "tool": "api.create", "title": "建接口",
                "input": {
                    "method": "GET", "path": f"/{name}", "name": name,
                    "project_id": {
                        "$ref": "step_output", "step_id": "s1", "path": "/id",
                    },
                },
                "depends_on": ["s1"],
            },
            {
                "step_id": "s3", "tool": "api.update", "title": "改接口",
                "input": {
                    "api_id": {
                        "$ref": "step_output", "step_id": "s2", "path": "/id",
                    },
                    "name": f"{name}2",
                },
                "depends_on": ["s2"],
            },
        ],
    }).model_dump_json(by_alias=True)


@pytest.mark.asyncio
async def test_confirm_token_identifies_normal_proposal(session, monkeypatch):
    user, task = await _task_with_completed_first_step(
        session, "clarify-proposal-token",
    )
    # 完成步骤的 output.id 必须指向真实项目，确认前的 DB 预检才能通过。
    completed_project = await _add_project(session, user, "completed-p")
    completed_step = await _step(session, task.id, "s1")
    completed_step.output_json = {
        **completed_step.output_json, "id": completed_project.id,
    }
    await session.commit()

    async def fake_first(settings, messages):
        return _normal_replan_plan("first")

    monkeypatch.setattr(replan_service, "_call_llm", fake_first)
    registry = build_registry(session, user)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="s2", feedback="第一次",
    )
    first = await run_replan(
        session, task_id=task.id, user_id=user.id,
        worker_id="w-proposal-token-1", settings=None, registry=registry,
        permissions=_all_allowed(),
    )
    assert first.status == "awaiting_plan_confirmation"
    first_revision = first.revision

    await reject_replan(session, task_id=task.id, user_id=user.id)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="s2", feedback="第二次",
    )

    async def fake_second(settings, messages):
        return _normal_replan_plan("second")

    monkeypatch.setattr(replan_service, "_call_llm", fake_second)
    second = await run_replan(
        session, task_id=task.id, user_id=user.id,
        worker_id="w-proposal-token-2", settings=None, registry=registry,
        permissions=_all_allowed(),
    )
    assert second.status == "awaiting_plan_confirmation"
    # P0 +1；reject_replan 放弃提案 +1；P1 +1。
    assert second.revision == first_revision + 2

    with pytest.raises(Exception) as exc:
        await confirm_replan(
            session, task_id=task.id, user_id=user.id,
            revision=first_revision, registry=registry,
            permissions=_all_allowed(),
        )
    assert getattr(exc.value, "code", None) == "revision_conflict"
    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=second.revision, registry=registry,
        permissions=_all_allowed(),
    )
    assert confirmed.status == "awaiting_approval"
    assert (await _step(session, task.id, "s2")).input_json["name"] == "second"


def _live_clarification_plan() -> TaskPlan:
    payload = _base_plan().model_dump(mode="json", by_alias=True)
    payload["clarifications"] = [{
        "key": "live_name", "prompt": "live 名称？", "required": True,
        "step_id": "s2", "field_path": "input.name",
    }]
    return TaskPlan.model_validate(payload)


@pytest.mark.asyncio
async def test_awaiting_confirmation_dto_does_not_reemit_live_questions(
    session, monkeypatch,
):
    user, task = await _task_with_completed_first_step(
        session, "clarify-dto-confirm", _live_clarification_plan(),
    )
    assert task.status == "needs_clarification"
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="s2", feedback="改一版",
    )

    async def fake(settings, messages):
        return _normal_replan_plan("dto")

    monkeypatch.setattr(replan_service, "_call_llm", fake)
    registry = build_registry(session, user)
    proposal = await run_replan(
        session, task_id=task.id, user_id=user.id,
        worker_id="w-dto-confirm", settings=None, registry=registry,
        permissions=_all_allowed(),
    )
    assert proposal.status == "awaiting_plan_confirmation"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        body = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer(user.username),
        )).json()
    assert body["status"] == "awaiting_plan_confirmation"
    assert body["clarifications"] == []
    assert body["plan"]["clarifications"][0]["key"] == "live_name"
    assert body["allowed_actions"] == ["cancel", "replan_confirm", "replan_reject"]
