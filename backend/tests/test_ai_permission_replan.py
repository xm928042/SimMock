"""Task 3 / P0-1：replan 六真写读路径的服务端权限拒绝（真 HTTP + 真 stored proposal）。

Task 4 才改 router 接线；本文件用**服务端 DB 权限快照**驱动拒绝，避免
「router 未传 permissions 就一律 403」的假绿：同一链路在全开时也必须成功。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.errors import AppError
from app.main import app
from app.models.ai_workflow import AIWorkflowTask
from app.security import create_access_token
from app.services.ai_assistant.permissions import (
    UserAIPermissions,
    set_permissions,
)
from app.services.ai_assistant.v2 import replan as replan_service
from app.services.ai_assistant.v2.replan import confirm_replan
from app.services.ai_assistant.v2.tools import build_registry
from tests.test_ai_assistant_v2_replan import _chain_plan, _create, _user

_ALL_ALLOWED = dict(
    allow_create=True, allow_update=True,
    allow_delete=True, allow_datasource_query=True,
)
_ALL_CLOSED = dict(
    allow_create=False, allow_update=False,
    allow_delete=False, allow_datasource_query=False,
)


def all_allowed() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


async def _all_allowed(session, user_id: int):
    return await set_permissions(session, user_id, **_ALL_ALLOWED)


async def _all_closed(session, user_id: int):
    return await set_permissions(session, user_id, **_ALL_CLOSED)


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_stored_proposal(session, *, username: str = "perm-confirm-off"):
    """生成时开关全开：直接落 stored proposal（等价 run_replan 的 _apply_proposal）。"""
    user = await _user(session, username)
    await _all_allowed(session, user.id)
    plan = _chain_plan()
    task = await _create(session, user, plan)
    payload = plan.model_dump(mode="json", by_alias=True)
    task.proposed_plan_json = payload
    task.proposed_revision = task.revision or 1
    task.status = "awaiting_plan_confirmation"
    await session.commit()
    await session.refresh(task)
    return user, plan, task


async def _row(session, task_id: int) -> AIWorkflowTask:
    return (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == task_id)
    )).scalar_one()


async def test_confirm_denied_after_permission_revoked_keeps_live_plan(session):
    user, plan, task = await _seed_stored_proposal(session)
    live_before, rev_before = dict(task.plan_json), task.revision
    proposed_before = dict(task.proposed_plan_json)
    # 生成后关开关：confirm 必须在读回 proposal 后、apply_plan_preserving_completed 前 403。
    await _all_closed(session, user.id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/confirm",
            headers=_bearer(user.username), json={"revision": rev_before},
        )
    assert r.status_code == 403, r.text[:500]
    assert r.json()["message_key"] == "errors.aiAssistant.permissionDenied"
    after = await _row(session, task.id)
    assert after.plan_json == live_before and after.revision == rev_before
    assert after.proposed_plan_json == proposed_before


async def test_confirm_succeeds_when_permissions_stay_open(session):
    """反向边界：证明 403 来自服务端开关而非无条件拒绝（防自我确认假绿）。"""
    user, plan, task = await _seed_stored_proposal(session, username="perm-confirm-on")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/confirm",
            headers=_bearer(user.username), json={"revision": task.revision},
        )
    assert r.status_code == 200, r.text[:500]
    assert r.json()["proposed_plan"] is None


async def test_confirm_explicit_closed_snapshot_denies_without_db_lookup(session, monkeypatch):
    """服务层边界：显式快照优先，不再查库；拒绝前不写 live plan/revision。"""
    user, plan, task = await _seed_stored_proposal(session, username="perm-confirm-snap")
    live_before, rev_before = dict(task.plan_json), task.revision
    calls = {"n": 0}

    async def forbidden_load(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("explicit snapshot must not trigger a DB load")

    monkeypatch.setattr(replan_service, "load_permissions", forbidden_load)
    registry = build_registry(session, user)
    with pytest.raises(AppError) as exc:
        await confirm_replan(
            session, task_id=task.id, user_id=user.id, revision=rev_before,
            registry=registry, permissions=UserAIPermissions(False, False, False, False),
        )
    assert exc.value.status == 403
    assert exc.value.key == "errors.aiAssistant.permissionDenied"
    assert calls["n"] == 0
    after = await _row(session, task.id)
    assert after.plan_json == live_before and after.revision == rev_before
    assert after.proposed_plan_json is not None


async def test_stored_proposal_with_denied_actions_is_denied(session):
    """边界：stored proposal 自带 denied_actions，全开开关也必须按申报拒绝。"""
    user, plan, task = await _seed_stored_proposal(session, username="perm-confirm-declared")
    payload = dict(task.proposed_plan_json or {})
    payload["denied_actions"] = ["delete"]
    task.proposed_plan_json = payload
    await session.commit()
    await session.refresh(task)
    # 生成后关掉 delete：申报与实际权限取交集才构成违规。
    await set_permissions(session, user.id, allow_create=True, allow_update=True,
                          allow_delete=False, allow_datasource_query=True)
    live_before, rev_before = dict(task.plan_json), task.revision
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/confirm",
            headers=_bearer(user.username), json={"revision": rev_before},
        )
    assert r.status_code == 403, r.text[:500]
    assert r.json()["message_key"] == "errors.aiAssistant.permissionDenied"
    after = await _row(session, task.id)
    assert after.plan_json == live_before and after.revision == rev_before


async def test_run_replan_denies_before_writing_proposal(session, monkeypatch):
    """边界：生成后关开关 → run 不写 proposed_plan_json / 不改 live plan。"""
    from app.services.ai_assistant.v2.replan import reject_step, run_replan
    from tests.test_ai_assistant_v2_replan import _fake_llm

    user = await _user(session, "perm-run-closed")
    await _all_allowed(session, user.id)
    plan = _chain_plan()
    task = await _create(session, user, plan)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="换个名字",
    )
    monkeypatch.setattr(
        replan_service, "_call_llm",
        _fake_llm(plan.model_dump_json(by_alias=True)),
    )
    live_before, rev_before = dict(task.plan_json), task.revision
    await _all_closed(session, user.id)
    registry = build_registry(session, user)
    with pytest.raises(AppError) as exc:
        await run_replan(
            session, task_id=task.id, user_id=user.id, worker_id="perm-worker",
            settings=None, registry=registry, permissions=None,
        )
    assert exc.value.status == 403
    after = await _row(session, task.id)
    assert after.plan_json == live_before and after.revision == rev_before
    assert after.proposed_plan_json is None


async def test_apply_single_denies_before_writing_step_or_plan(session, monkeypatch):
    """边界：_apply_single 在 TaskPlan.model_validate 与 row/plan_json 写前拒绝。"""
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.replan import _apply_single, reject_step
    from tests.test_ai_assistant_v2_replan import _step

    user = await _user(session, "perm-single-closed")
    plan = _chain_plan()
    task = await _create(session, user, plan)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="换个名字",
    )
    before = await _step(session, task.id, "create_project")
    input_before = dict(before.input_json)
    live_before, rev_before = dict(task.plan_json), task.revision
    registry = build_registry(session, user)
    with pytest.raises(AppError) as exc:
        await _apply_single(
            session, task=task, plan=TaskPlan.model_validate({
                "goal": "g", "summary": "s",
                "steps": [{"step_id": "create_project", "tool": "project.create",
                           "title": "改名", "input": {"code": "abc", "name": "新名"}}],
            }),
            step_key="create_project", registry=registry,
            allowed_api_ids=None, example_to_api=None,
            permissions=UserAIPermissions(False, False, False, False),
        )
    assert exc.value.status == 403
    after = await _row(session, task.id)
    assert after.plan_json == live_before and after.revision == rev_before
    row_after = await _step(session, task.id, "create_project")
    assert row_after.input_json == input_before


async def test_apply_proposal_denies_before_writing_stored_proposal(session):
    """边界：_apply_proposal 在 task.proposed_plan_json 写前拒绝。"""
    from app.services.ai_assistant.v2.replan import _apply_proposal

    user, plan, task = await _seed_stored_proposal(session, username="perm-proposal-off")
    task.proposed_plan_json = None
    task.proposed_revision = None
    task.status = "replanning"
    task.lease_owner = "perm-worker"
    await session.commit()
    await session.refresh(task)
    live_before, rev_before = dict(task.plan_json), task.revision
    registry = build_registry(session, user)
    with pytest.raises(AppError) as exc:
        await _apply_proposal(
            session, task=task, plan=plan, registry=registry,
            allowed_api_ids=None, example_to_api=None,
            permissions=UserAIPermissions(False, False, False, False),
        )
    assert exc.value.status == 403
    after = await _row(session, task.id)
    assert after.plan_json == live_before and after.revision == rev_before
    assert after.proposed_plan_json is None


async def test_none_snapshot_is_not_treated_as_all_open(session):
    """边界：显式传 None 的服务层路径不能把权限翻成全开。"""
    user, plan, task = await _seed_stored_proposal(session, username="perm-confirm-none")
    await _all_closed(session, user.id)
    live_before, rev_before = dict(task.plan_json), task.revision
    registry = build_registry(session, user)
    with pytest.raises(AppError) as exc:
        await confirm_replan(
            session, task_id=task.id, user_id=user.id, revision=rev_before,
            registry=registry, permissions=None,
        )
    assert exc.value.status == 403
    after = await _row(session, task.id)
    assert after.plan_json == live_before and after.revision == rev_before
