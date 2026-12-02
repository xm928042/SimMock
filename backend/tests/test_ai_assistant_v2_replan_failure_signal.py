"""Replan failure must be explicit in the 200 DTO, without provider text.

A provider/parse failure returns ``replanning`` with ``replan_error_json``; the
normal task DTO used to hide it, so the client saw a successful response and
POSTed /replan/run again on every tick.  These tests pin the stable, sanitized
signal and the unchanged client-facing 400 for a busy lease.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.models.ai_workflow import AIWorkflowTask
from app.routers import ai_assistant as router
from app.security import create_access_token
from app.services.ai_assistant.v2 import replan as replan_service
from app.services.ai_assistant.v2.replan import reject_step
from tests.test_ai_assistant_v2_plan_edit_contract import _Session, _task
from tests.test_ai_assistant_v2_replan import (
    _create, _fake_llm, _open_permissions, _single_plan, _user,
)

RAW_PROVIDER = "SECRET_PROVIDER_RAW"
RAW_INVALID = "SECRET_INVALID_RAW"


def app_for_test():
    from app.main import app
    return app


async def _fake_router(monkeypatch):
    async def fake_settings(*args, **kwargs):
        return SimpleNamespace(ai_config_id=None, model="fake")

    async def fake_guards(*args, **kwargs):
        return {}, set(), {}, {}

    async def fake_resources(*args, **kwargs):
        return None

    monkeypatch.setattr(router, "resolve_ai_settings", fake_settings)
    monkeypatch.setattr(router, "_v2_plan_guards", fake_guards)
    monkeypatch.setattr(router, "_v2_project_resources", fake_resources)


async def _replan_task(session, *, username: str) -> tuple[AIWorkflowTask, str]:
    user = await _user(session, username)
    await _open_permissions(session, user.id)
    task = await _create(session, user, _single_plan())
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="项目名不够清楚",
    )
    return task, create_access_token(user.username)


def test_task_response_exposes_only_stable_replan_error_fields(monkeypatch):
    async def fake_steps(session, *, task_id):
        return []

    monkeypatch.setattr(router, "v2_task_steps", fake_steps)
    task = _task(
        status="replanning",
        replan_error_json={
            "code": "replan_failed",
            "message": RAW_PROVIDER,
            "issues": [{"message": RAW_PROVIDER}],
        },
    )
    out = asyncio.run(router._v2_task_response(_Session(), task))
    assert out.replan_error is not None
    assert out.replan_error.code == "replan_failed"
    assert out.replan_error.message_key == "errors.ai.workflowReplanFailed"
    dumped = out.model_dump_json()
    assert RAW_PROVIDER not in dumped
    assert "issues" not in out.replan_error.model_dump()

    cleared = asyncio.run(router._v2_task_response(
        _Session(), _task(status="awaiting_approval",
                          replan_error_json={"code": "replan_failed",
                                             "message": RAW_PROVIDER}),
    ))
    assert cleared.replan_error is None


@pytest.mark.asyncio
async def test_provider_failure_route_returns_sanitized_signal_then_retry_recovers(
    session, monkeypatch,
):
    task, token = await _replan_task(session, username="replan-signal-provider")
    await _fake_router(monkeypatch)
    calls = []

    async def boom(settings, messages):
        calls.append(messages)
        raise RuntimeError(RAW_PROVIDER)

    monkeypatch.setattr(replan_service, "_call_llm", boom)
    async with AsyncClient(
        transport=ASGITransport(app=app_for_test()), base_url="http://t",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "replanning"
    assert body["replan_error"] == {
        "code": "replan_failed",
        "message_key": "errors.ai.workflowReplanFailed",
    }
    assert RAW_PROVIDER not in response.text
    assert len(calls) == 1

    monkeypatch.setattr(
        replan_service, "_call_llm",
        _fake_llm(_single_plan().model_dump_json(by_alias=True)),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app_for_test()), base_url="http://t",
    ) as client:
        retried = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "awaiting_approval"
    assert retried.json()["replan_error"] is None
    assert RAW_PROVIDER not in retried.text


@pytest.mark.asyncio
async def test_invalid_output_route_returns_sanitized_signal(
    session, monkeypatch,
):
    task, token = await _replan_task(session, username="replan-signal-invalid")
    await _fake_router(monkeypatch)

    async def invalid(settings, messages):
        return f"not json {RAW_INVALID}"

    monkeypatch.setattr(replan_service, "_call_llm", invalid)
    async with AsyncClient(
        transport=ASGITransport(app=app_for_test()), base_url="http://t",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "replanning"
    assert body["replan_error"] == {
        "code": "replan_invalid",
        "message_key": "errors.ai.workflowPlanInvalid",
    }
    assert RAW_INVALID not in response.text


@pytest.mark.asyncio
async def test_busy_lease_keeps_400_and_does_not_call_model(
    session, monkeypatch,
):
    from datetime import datetime, timedelta, timezone

    task, token = await _replan_task(session, username="replan-signal-busy")
    task.lease_owner = "other-worker"
    task.lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=60)
    await session.commit()
    await _fake_router(monkeypatch)
    calls = []

    async def model(settings, messages):
        calls.append(messages)
        return _single_plan().model_dump_json(by_alias=True)

    monkeypatch.setattr(replan_service, "_call_llm", model)
    async with AsyncClient(
        transport=ASGITransport(app=app_for_test()), base_url="http://t",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 400, response.text
    assert response.json().get("message_key") == "errors.ai.workflowReplanFailed"
    assert calls == []
