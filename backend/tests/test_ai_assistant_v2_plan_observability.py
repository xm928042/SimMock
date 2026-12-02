"""Initial /v2/plan terminal errors are observable without logging secrets."""
from __future__ import annotations

import json
import logging
import math

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

import app.routers.ai_assistant as routes
import app.services.ai_assist as ai_assist
import app.services.ai_usage as ai_usage
from app.main import app
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_workflow import AIWorkflowTask
from app.services.ai_assistant import observability as obs
from app.services.ai_assistant.v2 import planner
from app.services.secret_box import encrypt_secret
from tests.test_ai_assistant_v2_plan_errors import (
    _bearer, _image, _personal, _plan, _plan_missing_reference, _user,
)


CORRELATION_KEYS = ("conversation_id", "task_id", "step_key", "effect_id", "trace_id")
SECRETS = {
    "prompt": "PLAN400_PROMPT_SECRET",
    "raw": "PLAN400_RAW_SECRET",
    "url": "https://plan400-url-secret.invalid/v1",
    "key": "PLAN400_KEY_SECRET",
    "model": "PLAN400_MODEL_SECRET",
}


def _failure_records(caplog):
    result = []
    for record in caplog.records:
        if record.name != obs.logger.name:
            continue
        data = json.loads(record.getMessage())
        if data.get("event") == "plan_failed":
            result.append((record, data))
    return result


def _raw_plan(*, blocked=False):
    data = json.loads(_plan_missing_reference() if blocked else _plan(html_with_upstream=False))
    data["summary"] = SECRETS["raw"]
    return json.dumps(data)


async def _setup(session, label):
    user = await _user(session, f"planobs-{label}")
    cfg = _personal(user, f"planobs-{label}-cfg")
    cfg.supports_vision = True
    cfg.base_url = SECRETS["url"]
    cfg.model = SECRETS["model"]
    cfg.api_key_enc = encrypt_secret(SECRETS["key"])
    session.add(cfg)
    image = await _image(session, user)
    await session.commit()
    return user, cfg, image


@pytest.mark.parametrize(
    ("stage", "exception_type"),
    [("llm", KeyError), ("usage", RuntimeError), ("review", ValueError), ("permissions", RuntimeError)],
    ids=["llm-response", "usage", "review", "permissions"],
)
async def test_plan_failure_logs_before_cleanup_without_secrets(
    session, monkeypatch, caplog, stage, exception_type,
):
    user, cfg, image = await _setup(session, stage)
    user_id, cfg_id, image_id = user.id, cfg.id, image.id
    caplog.set_level(logging.ERROR, logger=obs.logger.name)
    calls = []
    cleanup_counts = []
    original_discard = routes._discard_planning_turn
    message = "新建项目 " + SECRETS["prompt"]

    async def fake_llm(settings, messages):
        calls.append(messages)
        if stage == "llm":
            # Mimic a response-extraction failure inside the first _call_llm.
            raise exception_type(" | ".join(SECRETS.values()))
        return _raw_plan()

    async def usage_failure(*args, **kwargs):
        raise exception_type(" | ".join(SECRETS.values()))

    def sync_failure(*args, **kwargs):
        raise exception_type(" | ".join(SECRETS.values()))

    async def observe_cleanup(*args, **kwargs):
        cleanup_counts.append(len(_failure_records(caplog)))
        return await original_discard(*args, **kwargs)

    monkeypatch.setattr(ai_assist, "_call_llm", fake_llm)
    monkeypatch.setattr(routes, "_discard_planning_turn", observe_cleanup)
    if stage == "usage":
        monkeypatch.setattr(ai_usage, "record_usage", usage_failure)
    elif stage == "review":
        monkeypatch.setattr(planner, "parse_and_review_plan", sync_failure)
    elif stage == "permissions":
        monkeypatch.setattr(planner, "plan_permission_violations", sync_failure)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": message, "locale": "zh-CN", "image_ids": [image_id]},
            headers={**_bearer(user.username), "X-Trace-ID": SECRETS["prompt"]},
        )
    assert response.status_code == 400
    assert response.json() == {
        "error": "bad_request",
        "message": "AI 任务规划失败，请调整描述后重试",
        "message_key": "errors.ai.workflowPlanningFailed",
    }
    assert len(calls) == 1
    await session.refresh(image)
    assert image.conversation_id is None and image.message_id is None
    messages = (await session.execute(
        select(AIMessage).join(AIConversation, AIConversation.id == AIMessage.conversation_id)
        .where(AIConversation.user_id == user_id)
    )).scalars().all()
    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.user_id == user_id)
    )).scalars().all()
    assert messages == [] and tasks == []
    # Check after real cleanup, never raise inside the cleanup spy itself.
    assert cleanup_counts == [1]
    records = _failure_records(caplog)
    assert len(records) == 1
    record, data = records[0]
    assert set(data) == {
        "event", *CORRELATION_KEYS, "ai_config_id", "stage",
        "elapsed_ms", "error_type", "error_code",
    }
    assert all(data[key] is None for key in CORRELATION_KEYS)
    assert data["ai_config_id"] == cfg_id
    assert data["stage"] == stage
    assert data["error_type"] == exception_type.__name__
    assert data["error_code"] == "workflow_planning_failed"
    assert isinstance(data["elapsed_ms"], (int, float))
    assert math.isfinite(data["elapsed_ms"]) and data["elapsed_ms"] >= 0
    assert record.levelno == logging.ERROR
    assert record.exc_info is None and record.stack_info is None
    assert all(secret not in caplog.text for secret in SECRETS.values())
    assert "Traceback" not in caplog.text


@pytest.mark.parametrize("repair_fails", [False, True], ids=["success", "repair-best-effort"])
async def test_success_or_best_effort_repair_has_no_terminal_failure_log(
    session, monkeypatch, caplog, repair_fails,
):
    label = "repair" if repair_fails else "success"
    user, _cfg, image = await _setup(session, label)
    caplog.set_level(logging.ERROR, logger=obs.logger.name)
    calls = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 2:
            raise RuntimeError(" | ".join(SECRETS.values()))
        return _raw_plan(blocked=repair_fails)

    monkeypatch.setattr(ai_assist, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "新建项目 " + SECRETS["prompt"], "locale": "zh-CN", "image_ids": [image.id]},
            headers=_bearer(user.username),
        )
    assert response.status_code == 200, response.text
    assert len(calls) == (2 if repair_fails else 1)
    assert response.json()["task"]["status"] == ("blocked" if repair_fails else "awaiting_approval")
    await session.refresh(image)
    assert image.conversation_id is not None and image.message_id is not None
    assert _failure_records(caplog) == []
    assert all(secret not in caplog.text for secret in SECRETS.values())
