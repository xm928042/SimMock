"""Closed tool registry and schema validation for AI Assistant V2.

The registry describes capabilities. It is not an authorization boundary by itself:
the workflow executor must re-check account RBAC, project membership, grants and
per-step approval immediately before each write.
"""

from __future__ import annotations

import collections.abc
import inspect
import re
from dataclasses import dataclass, field
import types
import typing
from typing import Annotated, Any, Awaitable, Callable, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError

from app.services.ai_assistant.v2.contracts import StepOutputReference, TaskPlan


ToolAction = Literal["read", "create", "update", "delete"]
GrantMode = Literal["none", "conversation_grant", "per_action"]
ApprovalMode = Literal["none", "per_step"]
ToolExecutor = Callable[..., Awaitable[dict[str, Any]]]
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}(?:\.[a-z][a-z0-9_]{0,63}){1,3}$")
_POLICY_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,119}$")


def _is_async_callable(value: Any) -> bool:
    """Accept coroutine functions and callable objects with async __call__."""
    return inspect.iscoroutinefunction(value) or inspect.iscoroutinefunction(
        getattr(value, "__call__", None)
    )


def _annotation_models_are_strict(
    annotation: Any,
    seen: set[type[BaseModel]],
) -> bool:
    """Require every nested Pydantic model in unions/containers to be strict."""
    # PEP 695 TypeAliasType carries its underlying annotation in __value__.
    # Unwrap aliases so a lax nested BaseModel cannot hide behind a type alias.
    alias_value = (
        annotation.__value__
        if isinstance(annotation, getattr(typing, "TypeAliasType", ()))
        else None
    )
    if alias_value is not None:
        return _annotation_models_are_strict(alias_value, seen)
    supertype = getattr(annotation, "__supertype__", None)
    if supertype is not None:
        return _annotation_models_are_strict(supertype, seen)
    bound = getattr(annotation, "__bound__", None)
    if bound is not None:
        return _annotation_models_are_strict(bound, seen)
    constraints = getattr(annotation, "__constraints__", ())
    if constraints:
        return all(
            _annotation_models_are_strict(choice, seen)
            for choice in constraints
        )
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return True
        seen.add(annotation)
        config = annotation.model_config
        if config.get("extra") != "forbid" or config.get("strict") is not True:
            return False
        return all(
            _annotation_models_are_strict(field.annotation, seen)
            for field in annotation.model_fields.values()
        )
    return all(_annotation_models_are_strict(arg, seen) for arg in get_args(annotation))


def _input_model_tree_is_strict(model: type[BaseModel]) -> bool:
    """Validate strict/no-extra policy recursively, not just on the root model."""
    return _annotation_models_are_strict(model, set())


def _input_key_to_model_field(model: type[BaseModel], key: str) -> str | None:
    """Resolve accepted input key names to Pydantic model attributes."""
    for name, field_info in model.model_fields.items():
        aliases = {name}
        if isinstance(field_info.alias, str):
            aliases.add(field_info.alias)
        validation_alias = field_info.validation_alias
        if isinstance(validation_alias, str):
            aliases.add(validation_alias)
        for choice in getattr(validation_alias, "choices", ()):
            if isinstance(choice, str):
                aliases.add(choice)
        if key in aliases:
            return name
    return None



def _annotation_field_path_exists(annotation: Any, segments: list[str]) -> bool:
    """Resolve a path through unions, containers and nested Pydantic models."""
    if not segments:
        return True
    if annotation is Any:
        # Any is a terminal value, not a recursively declared object schema.
        # A dynamic dict key may target that value, but must not invent
        # additional nested fields beneath it.
        return False
    alias_value = (
        annotation.__value__
        if isinstance(annotation, getattr(typing, "TypeAliasType", ()))
        else None
    )
    if alias_value is not None:
        return _annotation_field_path_exists(alias_value, segments)
    supertype = getattr(annotation, "__supertype__", None)
    if supertype is not None:
        return _annotation_field_path_exists(supertype, segments)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _model_field_path_exists(annotation, segments)
    if annotation is dict:
        # An unparameterized dict declares one dynamic key, not arbitrary
        # nested object paths.
        return len(segments) == 1

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        # Annotated wraps the actual value schema; metadata is not a field type.
        return bool(args) and _annotation_field_path_exists(args[0], segments)
    if origin in (dict, collections.abc.Mapping, collections.abc.MutableMapping):
        # The first remaining segment is a dynamic mapping key. Continue
        # through the declared value type rather than treating all descendants
        # as valid (dict[str, str] must not accept input.meta.owner.name).
        value_type = args[1] if len(args) > 1 else Any
        return _annotation_field_path_exists(value_type, segments[1:])
    if origin in (Union, types.UnionType):
        # A path is safe only when every possible union variant declares it.
        # Otherwise clarification validity depends on an unresolved runtime variant.
        variants = [arg for arg in args if arg is not type(None)]
        return bool(variants) and all(
            _annotation_field_path_exists(arg, segments)
            for arg in variants
        )
    if origin is tuple:
        # A variadic tuple has one element schema; a fixed tuple is safe only
        # when every position supports the same nested path. Treating a fixed
        # tuple like a union (any position) would accept paths that fail for
        # some runtime positions, e.g. tuple[int, User].
        if len(args) == 2 and args[1] is Ellipsis:
            return _annotation_field_path_exists(args[0], segments)
        return bool(args) and all(
            _annotation_field_path_exists(arg, segments)
            for arg in args
        )
    if origin in (
        list,
        set,
        frozenset,
        collections.abc.Sequence,
        collections.abc.MutableSequence,
        collections.abc.Iterable,
        collections.abc.Iterator,
        collections.abc.Generator,
        collections.abc.Collection,
        collections.abc.Set,
        collections.abc.MutableSet,
    ):
        # A collection path traverses its element schema. If the element is a
        # union, the union handler above requires the field in every variant.
        return bool(args) and _annotation_field_path_exists(args[0], segments)
    # Unknown generic wrappers (e.g. type[Model] or Callable[..., Model]) do
    # not imply that their type arguments are traversable object fields.
    return False


def _model_field_path_exists(
    model: type[BaseModel],
    segments: list[str],
) -> bool:
    """Resolve dot-separated field segments inside a Pydantic model."""
    if not segments:
        return True
    field_name = _input_key_to_model_field(model, segments[0])
    if field_name is None:
        return False
    if len(segments) == 1:
        return True
    annotation = model.model_fields[field_name].annotation
    return _annotation_field_path_exists(annotation, segments[1:])


def _input_field_path_exists(model: type[BaseModel], path: str) -> bool:
    """Resolve an input-prefixed clarification path against the tool schema."""
    if not path.startswith("input."):
        return False
    return _model_field_path_exists(model, path[len("input.") :].split("."))


def _has_untyped_step_output_reference(raw: Any, validated: Any) -> bool:
    """Reject ref-shaped dictionaries unless schema validation produced the typed ref."""
    if isinstance(raw, dict):
        if "$ref" in raw:
            return not isinstance(validated, StepOutputReference)
        if isinstance(validated, BaseModel):
            for key, child in raw.items():
                field_name = _input_key_to_model_field(type(validated), key)
                if field_name is None:
                    return True
                parsed_child = getattr(validated, field_name)
                if _has_untyped_step_output_reference(child, parsed_child):
                    return True
            return False
        if isinstance(validated, dict):
            return any(
                _has_untyped_step_output_reference(child, validated.get(key))
                for key, child in raw.items()
            )
        return any(_has_untyped_step_output_reference(child, None) for child in raw.values())
    if isinstance(raw, list):
        if not isinstance(validated, list) or len(raw) != len(validated):
            return any(_has_untyped_step_output_reference(child, None) for child in raw)
        return any(
            _has_untyped_step_output_reference(child, parsed_child)
            for child, parsed_child in zip(raw, validated, strict=True)
        )
    return False


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_model: type[BaseModel]
    action: ToolAction
    required_rbac: str
    schema_version: str = "1"
    capability: str | None = None
    grant_mode: GrantMode = "none"
    grant_action: Literal["create", "update"] | None = None
    approval: ApprovalMode = "none"
    requires_project: bool = False
    idempotent: bool = True
    enabled: bool = True
    executor: ToolExecutor | None = field(default=None, repr=False, compare=False)

    @property
    def available(self) -> bool:
        return self.enabled and self.executor is not None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.name, str)
            or len(self.name) > 120
            or not _TOOL_NAME.fullmatch(self.name)
            or self.name.split(".", 1)[0] in {"exec", "shell", "python", "sql", "system"}
        ):
            raise ValueError("tool name must be a valid namespaced identifier")
        if (
            not isinstance(self.description, str)
            or not self.description.strip()
            or len(self.description) > 1000
        ):
            raise ValueError("tool description is required and must be at most 1000 characters")
        if not isinstance(self.input_model, type) or not issubclass(self.input_model, BaseModel):
            raise TypeError("input_model must be a Pydantic model")
        if not _input_model_tree_is_strict(self.input_model):
            raise ValueError(
                "tool input model trees must be strict and forbid extra fields"
            )
        if self.executor is not None and not _is_async_callable(self.executor):
            raise TypeError("executor must be async-callable when provided")
        if self.schema_version != "1":
            raise ValueError("unsupported tool schema_version")
        if self.action not in ("read", "create", "update", "delete"):
            raise ValueError("unsupported tool action")
        if self.grant_mode not in ("none", "conversation_grant", "per_action"):
            raise ValueError("unsupported grant mode")
        if self.approval not in ("none", "per_step"):
            raise ValueError("unsupported approval mode")
        if (
            not isinstance(self.required_rbac, str)
            or not _POLICY_KEY.fullmatch(self.required_rbac)
        ):
            raise ValueError("every tool must declare a valid required_rbac key")
        if any(
            not isinstance(value, bool)
            for value in (self.requires_project, self.idempotent, self.enabled)
        ):
            raise ValueError("requires_project, idempotent and enabled must be booleans")

        if self.action == "read":
            if (
                self.grant_mode != "none"
                or self.approval != "none"
                or self.capability is not None
                or self.grant_action is not None
            ):
                raise ValueError("read tools cannot request write grants or approval")
            return

        if self.approval != "per_step":
            raise ValueError("write tools must require per-step user approval")
        if self.action == "delete":
            if (
                self.grant_mode != "per_action"
                or not isinstance(self.capability, str)
                or not _POLICY_KEY.fullmatch(self.capability)
                or self.grant_action is not None
            ):
                raise ValueError("delete tools require per-action approval, never a grant")
            return

        if (
            self.grant_mode != "conversation_grant"
            or not isinstance(self.capability, str)
            or not _POLICY_KEY.fullmatch(self.capability)
            or self.grant_action != self.action
        ):
            raise ValueError(
                "create/update tools require a matching conversation grant"
            )


@dataclass(frozen=True)
class ToolValidationIssue:
    step_id: str
    code: str
    path: tuple[str | int, ...] = ()
    message: str = ""
    severity: Literal["clarification", "error"] = "error"


@dataclass(frozen=True)
class PlanReview:
    issues: tuple[ToolValidationIssue, ...] = ()
    required_approval_steps: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return not self.issues

    @property
    def needs_clarification(self) -> bool:
        return any(issue.severity == "clarification" for issue in self.issues)

    @property
    def blocking_errors(self) -> tuple[ToolValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")


class ToolRegistry:
    """An explicit allow-list of tools that are wired and safe to expose to a model."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._frozen = False

    def register(self, tool: ToolDefinition) -> None:
        if self._frozen:
            raise RuntimeError("tool registry is frozen")
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def freeze(self) -> "ToolRegistry":
        self._frozen = True
        return self

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def available(self) -> tuple[ToolDefinition, ...]:
        return tuple(tool for tool in self._tools.values() if tool.available)

    def model_manifest(self) -> list[dict[str, Any]]:
        """Return only wired tools; unimplemented descriptors are never advertised."""
        if not self._frozen:
            raise RuntimeError("tool registry must be frozen before publication")
        result: list[dict[str, Any]] = []
        for tool in self.available():
            result.append({
                "name": tool.name,
                "description": tool.description,
                "schema_version": tool.schema_version,
                "input_schema": tool.input_model.model_json_schema(),
                "action": tool.action,
                "requires_project": tool.requires_project,
                "approval": tool.approval,
            })
        return result

    def review(self, plan: TaskPlan) -> PlanReview:
        """Validate tool allow-list and input schemas without executing anything."""
        if not self._frozen:
            raise RuntimeError("tool registry must be frozen before plan review")
        # Pydantic assignment validation does not intercept in-place mutation of
        # nested lists/dicts. Revalidate a detached snapshot so a plan changed
        # after parsing cannot bypass graph/reference/clarification invariants.
        try:
            plan = TaskPlan.model_validate(
                plan.model_dump(mode="python", by_alias=True)
            )
        except (ValidationError, ValueError, TypeError):
            return PlanReview(issues=(
                ToolValidationIssue(
                    step_id="__task__",
                    code="invalid_plan_state",
                    message="任务计划在审查前发生了无效修改。",
                ),
            ))
        issues: list[ToolValidationIssue] = []
        approvals: list[str] = []

        if plan.is_empty:
            issues.append(ToolValidationIssue(
                step_id="__task__",
                code="empty_plan",
                message="计划没有可执行步骤或待回答的必填问题。",
            ))
        steps_by_id = {step.step_id: step for step in plan.steps}
        for question in plan.clarifications:
            if question.field_path is not None and question.step_id is not None:
                target_step = steps_by_id[question.step_id]
                target_tool = self.get(target_step.tool)
                if (
                    target_tool is not None
                    and not _input_field_path_exists(
                        target_tool.input_model,
                        question.field_path,
                    )
                ):
                    issues.append(ToolValidationIssue(
                        step_id=question.step_id,
                        code="invalid_clarification_field",
                        message="澄清字段未在目标工具的输入结构中定义。",
                    ))
            if question.required:
                issues.append(ToolValidationIssue(
                    step_id=question.step_id or "__task__",
                    code="required_clarification",
                    message="计划中有尚未回答的必填问题。",
                    severity="clarification",
                ))

        for step in plan.steps:
            tool = self.get(step.tool)
            if tool is None:
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="unknown_tool",
                    message="计划引用了未注册的工具。",
                ))
                continue
            if not tool.available:
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="tool_not_ready",
                    message="工具已注册，但尚未启用可用的执行器。",
                ))
                continue

            try:
                validated_input = tool.input_model.model_validate(step.input)
                if _has_untyped_step_output_reference(step.input, validated_input):
                    issues.append(ToolValidationIssue(
                        step_id=step.step_id,
                        code="untyped_step_output_reference",
                        message="步骤输出引用必须位于声明为 StepOutputReference 类型的字段中。",
                    ))
                    continue
            except ValidationError as exc:
                for error in exc.errors(include_url=False, include_input=False):
                    loc = tuple(
                        str(part) if isinstance(part, (str, int)) else str(part)
                        for part in error.get("loc", ())
                    )
                    if error.get("type") == "missing":
                        issues.append(ToolValidationIssue(
                            step_id=step.step_id,
                            code="missing_input",
                            path=loc,
                            message="步骤缺少必填输入字段。",
                            severity="clarification",
                        ))
                    else:
                        issues.append(ToolValidationIssue(
                            step_id=step.step_id,
                            code="invalid_input",
                            path=loc,
                            message="工具输入不符合声明的参数结构。",
                        ))
            except Exception:
                # Input schemas are application-owned, but a broken custom
                # validator must still fail closed without leaking exception text.
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="invalid_input",
                    message="工具输入不符合声明的参数结构。",
                ))
            else:
                if tool.approval == "per_step":
                    approvals.append(step.step_id)

        # Never surface partial write approvals while any plan step needs
        # clarification or has a blocking validation error.
        if issues:
            approvals.clear()

        return PlanReview(
            issues=tuple(issues),
            required_approval_steps=tuple(approvals),
        )
