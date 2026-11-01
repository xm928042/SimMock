"""AI Assistant V2 domain layer.

V2 is introduced alongside the existing assistant. The legacy runner remains the
compatibility path until the workflow persistence and tool adapters are wired.
"""

from app.services.ai_assistant.v2.contracts import (
    ClarificationQuestion,
    PlannedStep,
    TaskPlan,
    TaskPlanValidationError,
)
from app.services.ai_assistant.v2.registry import (
    PlanReview,
    ToolDefinition,
    ToolRegistry,
    ToolValidationIssue,
)

__all__ = [
    "ClarificationQuestion",
    "PlannedStep",
    "TaskPlan",
    "TaskPlanValidationError",
    "PlanReview",
    "ToolDefinition",
    "ToolRegistry",
    "ToolValidationIssue",
]
