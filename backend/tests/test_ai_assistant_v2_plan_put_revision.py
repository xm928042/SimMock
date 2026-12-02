"""人工 PUT /v2/tasks/{id}/plan 的 If-Match。

用户可见风险：任务所有者在一个标签页打开旧计划快照，另一个标签页/AI 路径
已把计划改掉；旧快照保存时当前实现整体替换并删除重建全部步骤，静默覆盖
新改动。修复只接线 replace_plan 已有的 expected_revision，不新增状态机。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.main import app
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.audit_log import AuditLog
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from tests.test_ai_assistant_v2_plan_edit import _create, _plan, _user

BASE = "/api/v1/ai/assistant/v2/tasks"


async def _seed_user(session):
    """PUT /plan 会过 AI 权限闸：project.create 需要 allow_create。"""
    user = await _user(session)
    await set_permissions(
        session, user.id,
        allow_create=True, allow_update=True,
        allow_delete=False, allow_datasource_query=False,
    )
    return user


def _body(plan, *, revision=None) -> dict:
    payload = {"plan": plan.model_dump(mode="json", by_alias=True)}
    if revision is not None:
        payload["revision"] = revision
    return payload


async def _put(task_id: int, plan, *, revision=None, username="plan-edit-user"):
    headers = {"Authorization": f"Bearer {create_access_token(username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        return await client.put(
            f"{BASE}/{task_id}/plan", headers=headers,
            json=_body(plan, revision=revision),
        )


async def _snapshot(session, task_id: int):
    session.expire_all()
    task = await session.get(AIWorkflowTask, task_id)
    steps = list((await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task_id)
    )).scalars().all())
    audits = (await session.execute(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.resource_id == task_id,
        )
    )).scalar_one()
    return (
        task.plan_json,
        task.revision,
        task.plan_version,
        [(s.step_key, s.status, s.input_json) for s in steps],
        audits,
    )


@pytest.mark.asyncio
async def test_put_plan_without_revision_is_422(session):
    user = await _seed_user(session)
    task = await _create(session, user)

    r = await _put(task.id, _plan())

    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert any("revision" in item.get("loc", ()) for item in detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", [0, -1])
async def test_put_plan_revision_below_one_is_422(session, revision):
    """If-Match 下界：0/-1 不是合法版本，必须 422 而不是落到比较逻辑。"""
    user = await _seed_user(session)
    task = await _create(session, user)

    r = await _put(task.id, _plan(), revision=revision)

    assert r.status_code == 422, (revision, r.text)
    assert any(
        "revision" in item.get("loc", ()) for item in r.json()["detail"]
    )


@pytest.mark.asyncio
async def test_stale_put_plan_is_409_and_writes_nothing(session):
    user = await _seed_user(session)
    task = await _create(session, user)
    task_id = task.id
    rev0 = task.revision

    first = await _put(
        task_id, _plan(input={"code": "aaa", "name": "A"}), revision=rev0,
    )
    assert first.status_code == 200, first.text
    after_first = await _snapshot(session, task_id)
    assert after_first[0]["steps"][0]["input"]["code"] == "aaa"
    assert after_first[1] == rev0 + 1

    stale = await _put(
        task_id, _plan(input={"code": "bbb", "name": "B"}), revision=rev0,
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["message_key"] == "errors.ai.workflowRevisionConflict"

    after_stale = await _snapshot(session, task_id)
    assert after_stale == after_first


@pytest.mark.asyncio
async def test_current_revision_saves_and_bumps(session):
    user = await _seed_user(session)
    task = await _create(session, user)
    task_id = task.id
    rev0 = task.revision

    r = await _put(
        task_id, _plan(input={"code": "ccc", "name": "C"}), revision=rev0,
    )
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == rev0 + 1
    assert r.json()["plan"]["steps"][0]["input"]["code"] == "ccc"


@pytest.mark.asyncio
async def test_same_revision_twice_second_is_rejected(session):
    user = await _seed_user(session)
    task = await _create(session, user)
    task_id = task.id
    rev0 = task.revision

    first = await _put(
        task_id, _plan(input={"code": "first", "name": "First"}), revision=rev0,
    )
    assert first.status_code == 200, first.text
    second = await _put(
        task_id, _plan(input={"code": "second", "name": "Second"}),
        revision=rev0,
    )
    assert second.status_code == 409, second.text
    snap = await _snapshot(session, task_id)
    assert snap[0]["steps"][0]["input"]["code"] == "first"
    assert snap[1] == rev0 + 1


@pytest.mark.asyncio
async def test_conflict_keeps_step_rows_identical(session):
    user = await _seed_user(session)
    task = await _create(session, user)
    task_id = task.id
    rev0 = task.revision

    first = await _put(
        task_id, _plan(input={"code": "keep", "name": "Keep"}), revision=rev0,
    )
    assert first.status_code == 200, first.text
    before = await _snapshot(session, task_id)
    stale = await _put(
        task_id, _plan(input={"code": "lose", "name": "Lose"}), revision=rev0,
    )
    assert stale.status_code == 409, stale.text
    assert await _snapshot(session, task_id) == before
    assert before[4] == 0, "PUT /plan 冲突不得写审计"
