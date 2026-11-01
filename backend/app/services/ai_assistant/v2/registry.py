"""Closed tool registry and schema validation for AI Assistant V2.

The registry describes capabilities. It is not an authorization boundary by itself:
the workflow executor must re-check account RBAC, project membership, grants and
per-step approval immediately before each write.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, ValidationError

from app.services.ai_assistant.v2.contracts import TaskPlan


ToolAction = Literal["read", "create", "update", "delete"]
GrantMode = Literal["none", "conversation_grant", "per_action"]
ApprovalMode = Literal["none", "per_step"]
ToolExecutor = Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_model: type[BaseModel]
    action: ToolAction
    required_rbac: str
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
        if not self.name or "." not in self.name:
            raise ValueError("tool name must be a namespaced name")
        if not self.description.strip():
            raise ValueError("tool description is required")
        if not issubclass(self.input_model, BaseModel):
            raise TypeError("input_model must be a Pydantic model")
        if self.action == "read":
            if self.grant_mode != "none" or self.approval != "none":
                raise ValueError("read tools cannot request write grants or approval")
        else:
            if not self.required_rbac:
                raise ValueError("write tools must declare required_rbac")
            if self.approval != "per_step":
                raise ValueError("write tools must require per-step user approval")
            if self.grant_mode == "conversation_grant":
                if not self.capability or self.grant_action not in ("create", "update"):
                    raise ValueError("conversation grants need capability and create/update action")
            elif self.grant_mode == "per_action":
                if not self.capability or self.grant_action is not None:
                    raise ValueError("per-action approval must not create a persistent grant")
            elif self.grant_mode == "none":
                raise ValueError("write tools need a grant mode")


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
        result: list[dict[str, Any]] = []
        for tool in self.available():
            result.append({
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_model.model_json_schema(),
                "action": tool.action,
                "requires_project": tool.requires_project,
                "approval": tool.approval,
            })
        return result

    def review(self, plan: TaskPlan) -> PlanReview:
        """Validate tool allow-list and input schemas without executing anything."""
        issues: list[ToolValidationIssue] = []
        approvals: list[str] = []

        for step in plan.steps:
            tool = self.get(step.tool)
            if tool is None:
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="unknown_tool",
                    message="This tool is not registered.",
                ))
                continue
            if not tool.available:
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="tool_not_ready",
                    message="This tool is registered but has no enabled executor.",
                ))
                continue

            if tool.approval == "per_step":
                approvals.append(step.step_id)

            try:
                tool.input_model.model_validate(step.input)
            except ValidationError as exc:
                for error in exc.errors(include_url=False, include_input=False):
                    loc = tuple(
                        str(part) if isinstance(part, (str, int)) else str(part)
                        for part in error.get("loc", ())
                    )
                    missing = error.get("type") == "missing"
                    issues.append(ToolValidationIssue(
                        step_id=step.step_id,
                        code="missing_input" if missing else "invalid_input",
                        path=loc,
                        message=(
                            "A required value is missing."
                            if missing else "A supplied value does not match the tool schema."
                        ),
                        severity="clarification" if missing else "error",
                    ))

        return PlanReview(
            issues=tuple(issues),
            required_approval_steps=tuple(approvals),
        )
