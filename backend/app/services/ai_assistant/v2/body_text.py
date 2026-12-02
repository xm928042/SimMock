"""Bound how much response-template source travels with a task.

``plan_json`` is capped at 65k, but a real response body can be close to 1 MB.
The plan (and the 3s polling payload) therefore carries a short prefix while
the full text lives on the step row and is fetched on demand.
"""
from __future__ import annotations

from typing import Any, Sequence

MAX_INLINE_BODY = 2000
BODY_TOOLS = frozenset({"api_example.create", "api_example.update"})


def split_body(
    tool_name: str, input: dict[str, Any] | None,
) -> tuple[dict[str, Any], str | None]:
    """Return (inline-safe input, full body when it was truncated)."""
    values = dict(input or {})
    if tool_name not in BODY_TOOLS:
        return values, None
    body = values.get("response_body")
    if not isinstance(body, str) or len(body) <= MAX_INLINE_BODY:
        return values, None
    summary = dict(values)
    summary["response_body"] = body[:MAX_INLINE_BODY]
    summary["body_truncated"] = True
    return summary, body


def restore_body(
    input: dict[str, Any] | None, body_text: str | None,
) -> dict[str, Any]:
    """Reattach the full body for validation/execution."""
    values = dict(input or {})
    if isinstance(body_text, str):
        values["response_body"] = body_text
        values.pop("body_truncated", None)
    return values


def restore_plan_bodies(
    plan_json: dict[str, Any] | None, steps: Sequence[Any],
) -> dict[str, Any]:
    """Return a copy of plan_json with truncated step response bodies reattached from step.body_text."""
    raw = dict(plan_json or {})
    by_key = {
        getattr(step, "step_key", None): getattr(step, "body_text", None)
        for step in (steps or ())
        if isinstance(getattr(step, "body_text", None), str)
    }
    restored_steps: list[Any] = []
    for item in raw.get("steps") or ():
        if not isinstance(item, dict):
            restored_steps.append(item)
            continue
        step_id = item.get("step_id")
        body_text = by_key.get(step_id)
        if body_text is not None and item.get("tool") in BODY_TOOLS:
            new_item = dict(item)
            new_item["input"] = restore_body(item.get("input"), body_text)
            restored_steps.append(new_item)
        else:
            restored_steps.append(item)
    raw["steps"] = restored_steps
    return raw


def summarize_body(
    tool_name: str, input: dict[str, Any] | None,
) -> dict[str, Any]:
    """Inline-safe input for API responses and form metadata."""
    return split_body(tool_name, input)[0]
