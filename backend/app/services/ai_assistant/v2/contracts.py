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

from app.services.ai_assistant.permissions import (
    PERMISSION_ACTIONS,
    PermissionAction,
)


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
    preview: str = Field(default="", max_length=600)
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


class PlanTarget(StrictContract):
    """一条托盘条目被计划如何使用。

        ``client_id`` 指回 AssistantContextItem.client_id；``new=True`` 表示该
        步骤新建这个实体（无既有 id 可指）；``example_id`` 表示操作落在该接口
        的哪个示例上。归属校验（client_id 是否在本次 items）由 parse_and_review
        层做：非法条目**降级丢弃**而非 blocking——模型多写一个 target 不该
        拦住整个计划。
    """

    client_id: str = Field(min_length=1, max_length=64)
    new: bool = False
    example_id: int | None = Field(default=None, gt=0)


class PlanContextUsage(StrictContract):
    """托盘条目被计划引用的方式：target=目标实体 / reference=参照 / unused。"""

    client_id: str = Field(min_length=1, max_length=64)
    role: Literal["target", "reference", "unused"]


class PlanContextMissing(StrictContract):
    """用户点名但上下文/清单里找不到的实体——模型对「缺什么」的申报。

        这是**申报不是引用**：client_id 可以是任意非空串（模型可能自己编号），
        服务端不校验归属、不 blocking，只透传给前端展示「这些实体不在当前
        上下文里」。有 steps 的计划会被强制清空（有步骤就该直接做，不缺）。

        情形：此时必须零步骤并引导用户先去资源库上传。已有资源库素材只是不在
        当前上下文里时，不得用 asset 申报（应按缺参走澄清或正常引用）。
    """

    kind: Literal["api", "page", "overlay", "example", "asset", "other"]
    name: str = Field(default="", max_length=200)
    client_id: str = Field(default="", max_length=64)


class TaskPlan(StrictContract):
    """A dependency-checked task graph returned by the planning model."""

    plan_version: Literal["2"] = "2"
    goal: str = Field(min_length=1, max_length=1000)
    summary: str = Field(min_length=1, max_length=2000)
    steps: list[PlannedStep] = Field(default_factory=list, max_length=50)
    clarifications: list[ClarificationQuestion] = Field(default_factory=list, max_length=40)
    # 模型申报「需要但被禁用的动作」；Literal+strict 拒掉未知/不可哈希脏值，
    # max_length=4 不拒四个重复值，故在 after validator 按唯一真源去重定序。
    denied_actions: list[PermissionAction] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def normalize_denied_actions(self) -> "TaskPlan":
        ordered = [
            action for action in PERMISSION_ACTIONS if action in self.denied_actions
        ]
        if ordered != self.denied_actions:
            object.__setattr__(self, "denied_actions", ordered)
        return self

    # 顶层三字段：计划与托盘条目的关系申报（都是申报，不是引用
    # 服务端降级处理，绝不因它们 blocking；目标安全由 allowed_api_ids 守卫管）
    targets: list[PlanTarget] = Field(default_factory=list, max_length=10)
    context_usage: list[PlanContextUsage] = Field(default_factory=list, max_length=10)
    context_missing: list[PlanContextMissing] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def validate_graph(self) -> "TaskPlan":
        # 有 steps 的计划不允许申报「缺实体」：缺东西就该在 clarifications
        # 或 0 步 summary 里表达，两套通道并存只会让前端展示互相矛盾。
        if self.steps and self.context_missing:
            self.context_missing = []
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
        """Only answerable required questions gate execution.

        The clarification endpoint can only write into a declared step input
        path; a task-level ``required`` question (no ``step_id``/
        ``field_path``) has nowhere to go and makes the answer endpoint reject
        the submission. Counting it here used to persist a
        ``needs_clarification`` task that could never leave that state (audit
        P1: rejected project.create left a zero-step unanswerable task).
        Such questions stay in the plan for display, but never block approval.
        """
        return any(
            question.required
            and bool(question.step_id)
            and bool(question.field_path)
            for question in self.clarifications
        )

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

    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_plan",
        diagnostics: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        # 仅存放脱敏后的结构化字段路径与错误类型（不含任何原始模型文本/用户输入值），
        # 供单次 repair 轮精准定位违规字段。
        self.diagnostics = diagnostics


# 静态图校验 ValueError 文案精确/前缀映射：绝不透传冒号后的原始未校验值。
_SAFE_VALUE_ERROR_EXACT: frozenset[str] = frozenset({
    "step_id values must be unique",
    "clarification keys must be unique",
    "clarification input targets must be unique",
    "depends_on contains duplicate step ids",
    "a step cannot depend on itself",
    "field_path requires a target step_id",
    "field_path must start with input.",
    "clarification path contains a forbidden segment",
    "step output path contains a forbidden segment",
    "malformed step output reference",
    "duplicate JSON object key",
})
_SAFE_VALUE_ERROR_PREFIX_TO_STATIC: tuple[tuple[str, str], ...] = (
    ("invalid dependency step id", "invalid dependency step id"),
    ("non-finite JSON number is not allowed", "non-finite JSON number is not allowed"),
    ("task graph contains a dependency cycle", "task graph contains a dependency cycle"),
)
# 契约合法字段名白名单：err["loc"] 中任何不在白名单且非整数下标的未知键统一替换为 <extra_field>，
# 防止 extra="forbid" 将原始 JSON 键名（含敏感值或注入文本）泄露到修复提示词。
_KNOWN_CONTRACT_LOC_PARTS: frozenset[str] = frozenset({
    "plan_version", "goal", "summary", "steps", "clarifications", "denied_actions",
    "targets", "context_usage", "context_missing",
    "step_id", "tool", "title", "preview", "rationale", "input", "depends_on",
    "key", "prompt", "required", "field_path", "reason",
    "$ref", "ref", "path",
    "client_id", "new", "example_id", "role", "kind", "name",
})


def _sanitize_loc(loc: Any) -> str:
    parts: list[str] = []
    for part in loc or ():
        if isinstance(part, int):
            parts.append(str(part))
        elif isinstance(part, str) and part in _KNOWN_CONTRACT_LOC_PARTS:
            parts.append(part)
        else:
            parts.append("<extra_field>")
    return ".".join(parts) if parts else "__root__"


def _safe_value_error_reason(text: str) -> str | None:
    """只放行本模块静态契约报错（绝不透传模型原始文本或敏感值）。"""
    clean = (text or "").strip()
    if clean in _SAFE_VALUE_ERROR_EXACT:
        return clean
    for prefix, static_label in _SAFE_VALUE_ERROR_PREFIX_TO_STATIC:
        if clean.startswith(prefix):
            return static_label
    if re.fullmatch(
        r"step [a-z0-9_-]{1,48} (?:depends on unknown step\(s\): [a-z0-9_,\s-]{1,120}"
        r"|references unknown output step [a-z0-9_-]{1,48}"
        r"|must declare dependency on output step [a-z0-9_-]{1,48})",
        clean,
    ):
        return clean
    if re.fullmatch(
        r"clarification [A-Za-z0-9_.-]{1,80} references unknown step [a-z0-9_-]{1,48}",
        clean,
    ):
        return clean
    return None


def _summarize_validation_errors(exc: BaseException) -> tuple[str, ...]:
    """提取脱敏的契约失败摘要（最多 8 条）：只有白名单字段路径 + 错误码/安全规则名，零原始值。"""
    if isinstance(exc, json.JSONDecodeError):
        return (f"json_invalid at line {exc.lineno} column {exc.colno}",)
    if isinstance(exc, RecursionError):
        return ("json_nesting_too_deep",)
    if isinstance(exc, ValidationError):
        out: list[str] = []
        for err in exc.errors(include_url=False, include_context=False, include_input=False):
            loc = _sanitize_loc(err.get("loc"))
            err_type = str(err.get("type") or "invalid")
            if err_type == "value_error":
                msg = str(err.get("msg") or "").removeprefix("Value error, ").strip()
                safe = _safe_value_error_reason(msg)
                out.append(f"{loc}: {safe}" if safe else f"{loc}: value_error")
            else:
                out.append(f"{loc}: {err_type}")
            if len(out) >= 8:
                break
        return tuple(out)
    if isinstance(exc, ValueError):
        safe = _safe_value_error_reason(str(exc))
        return (safe,) if safe else ("invalid_json_or_contract",)
    return ()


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
            "planner response does not match the task-plan contract",
            diagnostics=_summarize_validation_errors(exc),
        ) from exc
