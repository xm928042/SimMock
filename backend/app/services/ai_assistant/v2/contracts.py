"""Typed, untrusted model-output contracts for multi-step assistant plans.

The model may describe work, but it never supplies executable code, authorization
decisions, database identifiers as trusted facts, or confirmation tokens.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict, deque
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


_STEP_ID = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}(?:\.[a-z][a-z0-9_]{0,63}){1,3}$")
# Restrict output pointers to simple object keys / array indexes, and reject
# magic prototype names, JSON Pointer escapes and paths deeper than eight segments.
_OUTPUT_PATH = re.compile(
    r"^/[A-Za-z0-9_-]{1,80}(?:/[A-Za-z0-9_-]{1,80}){0,7}$"
)
_FIELD_PATH = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}(?:\.[A-Za-z][A-Za-z0-9_-]{0,63}){0,7}$")
MAX_PLAN_JSON_CHARS = 65_536


class StrictContract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
        validate_assignment=True,
    )


class ClarificationQuestion(StrictContract):
    """A user-visible question needed before the plan can be executed."""

    key: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}(?:\.[a-zA-Z][a-zA-Z0-9_-]{0,63}){0,5}$")
    prompt: str = Field(min_length=1, max_length=500)
    required: bool = True
    step_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    field_path: str | None = Field(default=None, max_length=160, pattern=_FIELD_PATH.pattern)
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_safe_paths(self) -> "ClarificationQuestion":
        if self.field_path is not None and self.step_id is None:
            raise ValueError("field_path requires a target step_id")
        if self.field_path is not None and not self.field_path.startswith("input."):
            raise ValueError("field_path must start with input.")
        for path in (self.key, self.field_path):
            if path is None:
                continue
            segments = path.split(".")
            if any(
                segment.startswith("__")
                or segment.lower() in {"constructor", "prototype"}
                for segment in segments
            ):
                raise ValueError("clarification path contains a forbidden segment")
        return self


class StepOutputReference(StrictContract):
    """A declarative reference to a previous step output; never executable code."""

    ref: Literal["step_output"] = Field(alias="$ref")
    step_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    path: str = Field(
        min_length=2,
        max_length=656,
        pattern=_OUTPUT_PATH.pattern,
        description="Restricted JSON Pointer, e.g. /id or /data/username",
    )

    @model_validator(mode="after")
    def validate_restricted_path(self) -> "StepOutputReference":
        segments = self.path[1:].split("/")
        if any(
            segment in {".", ".."}
            or segment.startswith("__")
            or segment.lower() in {"constructor", "prototype"}
            for segment in segments
        ):
            raise ValueError("step output path contains a forbidden segment")
        return self


class PlannedStep(StrictContract):
    """One proposed tool invocation inside a task plan."""

    step_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    tool: str = Field(pattern=_TOOL_NAME.pattern, max_length=120)
    title: str = Field(min_length=1, max_length=120)
    rationale: str = Field(default="", max_length=600)
    input: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validate_dependencies(self) -> "PlannedStep":
        if len(self.depends_on) != len(set(self.depends_on)):
            raise ValueError("depends_on contains duplicate step ids")
        if self.step_id in self.depends_on:
            raise ValueError("a step cannot depend on itself")
        for dependency in self.depends_on:
            if not _STEP_ID.fullmatch(dependency):
                raise ValueError(f"invalid dependency step id: {dependency}")
        return self


class TaskPlan(StrictContract):
    """A dependency-checked task graph returned by the planning model."""

    plan_version: Literal["2"] = "2"
    goal: str = Field(min_length=1, max_length=1000)
    summary: str = Field(min_length=1, max_length=1200)
    steps: list[PlannedStep] = Field(default_factory=list, max_length=50)
    clarifications: list[ClarificationQuestion] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def validate_graph(self) -> "TaskPlan":
        ids = [step.step_id for step in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("step_id values must be unique")
        known = set(ids)
        clarification_keys = [question.key for question in self.clarifications]
        if len(clarification_keys) != len(set(clarification_keys)):
            raise ValueError("clarification keys must be unique")
        clarification_targets = [
            (question.step_id, question.field_path)
            for question in self.clarifications
            if question.step_id is not None and question.field_path is not None
        ]
        if len(clarification_targets) != len(set(clarification_targets)):
            raise ValueError("clarification input targets must be unique")

        for step in self.steps:
            missing = set(step.depends_on) - known
            if missing:
                raise ValueError(
                    f"step {step.step_id} depends on unknown step(s): "
                    + ", ".join(sorted(missing))
                )
            for ref in iter_step_output_references(step.input):
                if ref.step_id not in known:
                    raise ValueError(
                        f"step {step.step_id} references unknown output step {ref.step_id}"
                    )
                if ref.step_id not in step.depends_on:
                    raise ValueError(
                        f"step {step.step_id} must declare dependency on output step "
                        f"{ref.step_id}"
                    )

        for question in self.clarifications:
            if question.step_id is not None and question.step_id not in known:
                raise ValueError(
                    f"clarification {question.key} references unknown step {question.step_id}"
                )

        self.topological_order()
        return self

    @property
    def needs_input(self) -> bool:
        return any(question.required for question in self.clarifications)

    @property
    def is_empty(self) -> bool:
        return not self.steps and not self.needs_input

    def topological_order(self) -> tuple[str, ...]:
        """Return a stable topological ordering or reject a cyclic graph."""
        index = {step.step_id: pos for pos, step in enumerate(self.steps)}
        incoming = {step.step_id: len(step.depends_on) for step in self.steps}
        outgoing: dict[str, list[str]] = defaultdict(list)
        for step in self.steps:
            for dependency in step.depends_on:
                outgoing[dependency].append(step.step_id)

        ready = deque(
            step.step_id
            for step in self.steps
            if incoming[step.step_id] == 0
        )
        ordered: list[str] = []
        while ready:
            current = ready.popleft()
            ordered.append(current)
            for child in sorted(outgoing[current], key=index.__getitem__):
                incoming[child] -= 1
                if incoming[child] == 0:
                    ready.append(child)

        if len(ordered) != len(self.steps):
            cyclic = sorted(step_id for step_id, count in incoming.items() if count > 0)
            raise ValueError("task graph contains a dependency cycle: " + ", ".join(cyclic))
        return tuple(ordered)


def iter_step_output_references(value: Any):
    """Yield typed references from nested JSON-like tool input."""
    if isinstance(value, dict):
        if "$ref" in value:
            try:
                yield StepOutputReference.model_validate(value)
            except ValidationError as exc:
                raise ValueError("malformed step output reference") from exc
            return
        for child in value.values():
            yield from iter_step_output_references(child)
    elif isinstance(value, list):
        for child in value:
            yield from iter_step_output_references(child)


class TaskPlanValidationError(ValueError):
    """A model response could not be trusted as a V2 task plan."""

    def __init__(self, message: str, *, code: str = "invalid_plan") -> None:
        super().__init__(message)
        self.code = code


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate object keys instead of accepting parser-dependent values."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_non_finite_json(value: str):
    raise ValueError(f"non-finite JSON number is not allowed: {value}")


def _parse_finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite JSON number is not allowed")
    return parsed


def parse_task_plan(payload: str) -> TaskPlan:
    """Parse bounded, strict JSON into a graph; never repair or execute it."""
    if payload is None:
        payload = ""
    if not isinstance(payload, str):
        raise TaskPlanValidationError("planner response must be text")
    if len(payload) > MAX_PLAN_JSON_CHARS:
        raise TaskPlanValidationError(
            "planner response exceeds the maximum size",
            code="plan_too_large",
        )
    raw = payload.strip()
    if len(raw) > MAX_PLAN_JSON_CHARS:
        raise TaskPlanValidationError(
            "planner response exceeds the maximum size",
            code="plan_too_large",
        )
    if raw.startswith("```"):
        first_newline = raw.find("\n")
        if first_newline < 0 or not raw.endswith("```"):
            raise TaskPlanValidationError("planner response has an invalid JSON fence")
        language = raw[3:first_newline].strip().lower()
        if language not in ("", "json"):
            raise TaskPlanValidationError("planner response must be JSON")
        raw = raw[first_newline + 1 : -3].strip()
    if not raw:
        raise TaskPlanValidationError("planner response is empty")
    if len(raw) > MAX_PLAN_JSON_CHARS:
        raise TaskPlanValidationError(
            "planner response exceeds the maximum size",
            code="plan_too_large",
        )
    try:
        parsed = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_non_finite_json,
            parse_float=_parse_finite_json_float,
        )
        return TaskPlan.model_validate(parsed)
    except (ValidationError, ValueError, RecursionError) as exc:
        raise TaskPlanValidationError(
            "planner response does not match the task-plan contract"
        ) from exc
