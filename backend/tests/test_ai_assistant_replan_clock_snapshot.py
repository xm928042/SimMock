"""Replan budget reassembly must reuse one request-local clock snapshot."""
from datetime import datetime, timezone
import json

import pytest

from app.services.ai_assistant.v2 import planner


class _EmptyRegistry:
    def model_manifest(self, **_kwargs):
        return []


@pytest.mark.parametrize("now", [None, datetime(2026, 11, 21, tzinfo=timezone.utc)])
def test_replan_reuses_clock_snapshot_across_budget_reassemblies(monkeypatch, now):
    calls = []
    payloads = []

    def clock_payload(value):
        calls.append(value)
        payload = {"iso": f"2026-11-21T00:00:{len(calls):02d}+00:00"}
        payloads.append(payload)
        return payload

    monkeypatch.setattr(planner, "_server_time_payload", clock_payload)
    # Force the no-op/rollback assembly paths independently of registry growth.
    # The real-registry, unchanged-8000 clock boundary is also independently tested.
    monkeypatch.setattr(
        planner, "budget_for_domain",
        lambda _domain: planner.BudgetTarget(1, 2500, 1),
    )
    context = {"goal": "Keep the existing target", "feedback": "Keep its input"}
    messages = planner.build_replan_messages(
        context=context, registry=_EmptyRegistry(), now=now,
    )
    body = json.loads(messages[-1]["content"].split("\n", 1)[1])

    assert calls == [now], "budget retries must not read a new server clock"
    assert body["server_time"] == payloads[0], "emit the first request snapshot"
    assert body["task_goal"] == context["goal"]
    assert body["rejection_note"] == context["feedback"]
    assert context == {
        "goal": "Keep the existing target", "feedback": "Keep its input",
    }
