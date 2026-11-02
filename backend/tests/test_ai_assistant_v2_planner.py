"""Pure-contract tests for the V2 task planner and tool registry."""

from __future__ import annotations

import collections.abc
import typing

from typing import Annotated, Callable, Any, Generator, Iterator, NewType, Sequence, TypeVar

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.ai_assistant.v2.contracts import (
    MAX_PLAN_JSON_CHARS,
    StepOutputReference,
    TaskPlan,
    TaskPlanValidationError,
    parse_task_plan,
)
from app.services.ai_assistant.v2.planner import build_planner_messages, parse_and_review_plan
from app.services.ai_assistant.v2.registry import (
    ToolDefinition,
    ToolRegistry,
    _annotation_field_path_exists,
    _annotation_models_are_strict,
    _input_field_path_exists,
)


class UnionBranchA(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    shared: str
    only_a: str


class UnionBranchB(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    shared: str
    only_b: str


class UnionClarificationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    payload: UnionBranchA | UnionBranchB


class TupleClarificationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mixed: tuple[int, UnionBranchA]
    uniform: tuple[UnionBranchA, UnionBranchB]
    variadic: tuple[UnionBranchA, ...]
    mixed_items: list[int | UnionBranchA]
    uniform_items: list[UnionBranchA | UnionBranchB]


BranchAlias = NewType("BranchAlias", UnionBranchA)


class GenericWrapperClarificationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    class_ref: type[UnionBranchA]
    callback: Callable[[UnionBranchA], str]
    annotated: Annotated[UnionBranchA, "schema metadata"]
    mapped: collections.abc.Mapping[str, UnionBranchA | UnionBranchB]


class CreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=3, max_length=40)
    parent_id: int | StepOutputReference | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


async def _execute(*, context: Any, payload: BaseModel) -> dict[str, Any]:
    return {"ok": True}


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="project.create",
        description="Create a project in the current account.",
        input_model=CreateInput,
        action="create",
        required_rbac="account.project.create",
        capability="project",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        executor=_execute,
    ))
    return registry.freeze()


def test_task_plan_uses_stable_topological_order():
    plan = TaskPlan.model_validate({
        "goal": "Create a project and then use its id.",
        "summary": "Two dependent steps.",
        "steps": [
            {
                "step_id": "create_api",
                "tool": "api.create",
                "title": "Create API",
                "input": {
                    "project_id": {
                        "$ref": "step_output",
                        "step_id": "create_project",
                        "path": "/id",
                    }
                },
                "depends_on": ["create_project"],
            },
            {
                "step_id": "create_project",
                "tool": "project.create",
                "title": "Create project",
                "input": {"name": "test0101"},
                "depends_on": [],
            },
        ],
    })
    assert plan.topological_order() == ("create_project", "create_api")


def test_task_plan_rejects_missing_dependency():
    with pytest.raises(ValueError, match="unknown step"):
        TaskPlan.model_validate({
            "goal": "x",
            "summary": "y",
            "steps": [{
                "step_id": "step_a",
                "tool": "project.create",
                "title": "Create",
                "depends_on": ["does_not_exist"],
            }],
        })


def test_task_plan_rejects_dependency_cycle():
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "x",
            "summary": "y",
            "steps": [
                {"step_id": "step_a", "tool": "project.create", "title": "A",
                 "depends_on": ["step_b"]},
                {"step_id": "step_b", "tool": "project.create", "title": "B",
                 "depends_on": ["step_a"]},
            ],
        })


def test_task_plan_rejects_output_reference_without_dependency():
    with pytest.raises(ValueError, match="must declare dependency"):
        TaskPlan.model_validate({
            "goal": "x",
            "summary": "y",
            "steps": [
                {"step_id": "step_a", "tool": "project.create", "title": "A"},
                {"step_id": "step_b", "tool": "project.create", "title": "B",
                 "input": {"source": {"$ref": "step_output", "step_id": "step_a", "path": "/id"}}},
            ],
        })


def test_parse_task_plan_accepts_json_fence_but_not_preamble():
    raw = """```json
{
  "plan_version": "2",
  "goal": "Create a project",
  "summary": "One step",
  "steps": [],
  "clarifications": [{"key": "project.code", "prompt": "What code?", "required": true}]
}
```"""
    assert parse_task_plan(raw).needs_input is True
    with pytest.raises(TaskPlanValidationError):
        parse_task_plan("Here is your plan: " + raw)


def test_registry_only_advertises_wired_tools():
    registry = _registry()
    manifest = registry.model_manifest()
    assert [item["name"] for item in manifest] == ["project.create"]


def test_registry_rejects_unregistered_tools():
    plan = TaskPlan.model_validate({
        "goal": "Do something",
        "summary": "One step",
        "steps": [{"step_id": "step_a", "tool": "api.create", "title": "Create"}],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.blocking_errors[0].code == "unknown_tool"


def test_registry_converts_missing_fields_to_clarification_issue():
    plan = TaskPlan.model_validate({
        "goal": "Create a project",
        "summary": "A code is required.",
        "steps": [{"step_id": "step_a", "tool": "project.create", "title": "Create",
                   "input": {}}],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.needs_clarification is True
    assert review.issues[0].path == ("name",)
    assert review.required_approval_steps == ()


def test_registry_blocks_required_planner_clarifications():
    plan = TaskPlan.model_validate({
        "goal": "Create a project",
        "summary": "The user must answer one question first.",
        "steps": [{
            "step_id": "create_project", "tool": "project.create",
            "title": "Create project", "input": {"name": "project_a"},
        }],
        "clarifications": [{
            "key": "project.owner",
            "prompt": "Who should own this project?",
            "required": True,
            "step_id": "create_project",
            "field_path": "input.name",
        }],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.needs_clarification is True
    assert review.required_approval_steps == ()
    assert any(issue.code == "required_clarification" for issue in review.issues)


def test_registry_resolves_clarification_path_through_nested_model():
    class SettingsInput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        project_name: str

    class NestedInput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        settings: SettingsInput

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="project.read",
        description="Read project configuration.",
        input_model=NestedInput,
        action="read",
        required_rbac="account.project.read",
        executor=_execute,
    ))
    registry.freeze()
    plan = TaskPlan.model_validate({
        "goal": "Read project configuration",
        "summary": "A nested field needs clarification.",
        "steps": [{
            "step_id": "read_project",
            "tool": "project.read",
            "title": "Read project",
            "input": {"settings": {"project_name": "alpha"}},
        }],
        "clarifications": [{
            "key": "project.settings.name",
            "prompt": "What project name?",
            "required": True,
            "step_id": "read_project",
            "field_path": "input.settings.project_name",
        }],
    })
    review = registry.review(plan)
    assert review.needs_clarification is True
    assert not any(issue.code == "invalid_clarification_field" for issue in review.issues)


def test_registry_converts_validator_runtime_error_to_blocking_issue():
    class BrokenInput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        name: str

        @field_validator("name")
        @classmethod
        def reject_due_to_bug(cls, value: str) -> str:
            raise RuntimeError("internal validator detail")

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="project.read",
        description="Read project data.",
        input_model=BrokenInput,
        action="read",
        required_rbac="account.project.read",
        executor=_execute,
    ))
    registry.freeze()
    plan = TaskPlan.model_validate({
        "goal": "Read project",
        "summary": "The input validator raises an unexpected TypeError.",
        "steps": [{
            "step_id": "read_project",
            "tool": "project.read",
            "title": "Read project",
            "input": {"name": "alpha"},
        }],
    })
    review = registry.review(plan)
    assert review.ready is False
    assert review.blocking_errors[0].code == "invalid_input"
    assert "internal validator detail" not in review.blocking_errors[0].message


def test_registry_does_not_treat_any_dictionary_values_as_nested_schemas():
    class MetadataInput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        metadata: dict[str, Any]

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="project.read_metadata",
        description="Read project metadata.",
        input_model=MetadataInput,
        action="read",
        required_rbac="account.project.read",
        executor=_execute,
    ))
    registry.freeze()

    def make_plan(field_path: str) -> TaskPlan:
        return TaskPlan.model_validate({
            "goal": "Read metadata",
            "summary": "Clarify one dynamic metadata value.",
            "steps": [{
                "step_id": "read_metadata",
                "tool": "project.read_metadata",
                "title": "Read metadata",
                "input": {"metadata": {"owner": "admin"}},
            }],
            "clarifications": [{
                "key": "metadata.owner",
                "prompt": "What is the metadata value?",
                "required": True,
                "step_id": "read_metadata",
                "field_path": field_path,
            }],
        })

    direct_key_review = registry.review(make_plan("input.metadata.owner"))
    assert not any(
        issue.code == "invalid_clarification_field"
        for issue in direct_key_review.issues
    )

    nested_path_review = registry.review(
        make_plan("input.metadata.owner.name")
    )
    assert any(
        issue.code == "invalid_clarification_field"
        for issue in nested_path_review.issues
    )


def test_registry_checks_nested_dictionary_value_types_in_clarification_paths():
    class MetadataInput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        metadata: dict[str, str]

    class NestedMetadataInput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        metadata: dict[str, dict[str, str]]

    registry = ToolRegistry()
    for name, model in (
        ("project.read", MetadataInput),
        ("project.nested_read", NestedMetadataInput),
    ):
        registry.register(ToolDefinition(
            name=name,
            description="Read project metadata.",
            input_model=model,
            action="read",
            required_rbac="account.project.read",
            executor=_execute,
        ))
    registry.freeze()

    scalar_dict_plan = TaskPlan.model_validate({
        "goal": "Read metadata",
        "summary": "A nested path below a scalar dictionary value is invalid.",
        "steps": [{
            "step_id": "read_scalar",
            "tool": "project.read",
            "title": "Read metadata",
            "input": {"metadata": {"owner": "admin"}},
        }],
        "clarifications": [{
            "key": "metadata.owner.name",
            "prompt": "What is the owner name?",
            "required": True,
            "step_id": "read_scalar",
            "field_path": "input.metadata.owner.name",
        }],
    })
    scalar_review = registry.review(scalar_dict_plan)
    assert any(
        issue.code == "invalid_clarification_field"
        for issue in scalar_review.issues
    )

    nested_dict_plan = TaskPlan.model_validate({
        "goal": "Read nested metadata",
        "summary": "A nested path in a nested dictionary is valid.",
        "steps": [{
            "step_id": "read_nested",
            "tool": "project.nested_read",
            "title": "Read nested metadata",
            "input": {"metadata": {"owner": {"name": "admin"}}},
        }],
        "clarifications": [{
            "key": "metadata.owner.name",
            "prompt": "What is the owner name?",
            "required": True,
            "step_id": "read_nested",
            "field_path": "input.metadata.owner.name",
        }],
    })
    nested_review = registry.review(nested_dict_plan)
    assert not any(
        issue.code == "invalid_clarification_field"
        for issue in nested_review.issues
    )


def test_registry_rejects_clarification_for_unknown_tool_input_field():
    plan = TaskPlan.model_validate({
        "goal": "Create a project",
        "summary": "The planner requests an undeclared field.",
        "steps": [{
            "step_id": "create_project",
            "tool": "project.create",
            "title": "Create project",
            "input": {"name": "project_a"},
        }],
        "clarifications": [{
            "key": "project.owner",
            "prompt": "Who should own this project?",
            "required": True,
            "step_id": "create_project",
            "field_path": "input.owner_id",
        }],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.required_approval_steps == ()
    assert any(issue.code == "invalid_clarification_field" for issue in review.issues)


def test_task_plan_rejects_duplicate_clarification_input_targets():
    with pytest.raises(ValidationError, match="input targets must be unique"):
        TaskPlan.model_validate({
            "goal": "Clarify project name",
            "summary": "Two keys point to the same input field.",
            "steps": [{
                "step_id": "create_project",
                "tool": "project.create",
                "title": "Create project",
            }],
            "clarifications": [
                {
                    "key": "project.name.primary",
                    "prompt": "First name?",
                    "step_id": "create_project",
                    "field_path": "input.name",
                },
                {
                    "key": "project.name.secondary",
                    "prompt": "Second name?",
                    "step_id": "create_project",
                    "field_path": "input.name",
                },
            ],
        })


def test_task_plan_rejects_non_input_clarification_field_path():
    with pytest.raises(ValidationError, match="must start with input"):
        TaskPlan.model_validate({
            "goal": "Clarify project name",
            "summary": "The target path must be relative to input.",
            "steps": [{
                "step_id": "create_project",
                "tool": "project.create",
                "title": "Create project",
            }],
            "clarifications": [{
                "key": "project.name",
                "prompt": "What name?",
                "step_id": "create_project",
                "field_path": "project.name",
            }],
        })


def test_clarification_field_path_requires_target_step():
    with pytest.raises(ValidationError, match="requires a target step_id"):
        TaskPlan.model_validate({
            "goal": "Clarify",
            "summary": "A clarification without a target step.",
            "steps": [],
            "clarifications": [{
                "key": "project.name",
                "prompt": "What name?",
                "field_path": "name",
            }],
        })


def test_registry_rejects_optional_only_plan_as_non_actionable():
    plan = TaskPlan.model_validate({
        "goal": "Do something",
        "summary": "No tool step is present.",
        "steps": [],
        "clarifications": [{
            "key": "preference.optional",
            "prompt": "Any preference?",
            "required": False,
        }],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.blocking_errors[0].code == "empty_plan"


def test_registry_rejects_empty_plan_without_clarification():
    plan = TaskPlan.model_validate({
        "goal": "Do something",
        "summary": "No actionable work was returned.",
        "steps": [],
        "clarifications": [],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.blocking_errors[0].code == "empty_plan"


def test_registry_withholds_all_approvals_until_entire_plan_is_valid():
    plan = TaskPlan.model_validate({
        "goal": "Create two projects",
        "summary": "One valid write and one invalid write.",
        "steps": [
            {"step_id": "valid_project", "tool": "project.create", "title": "Valid",
             "input": {"name": "project_a"}},
            {"step_id": "invalid_project", "tool": "project.create", "title": "Invalid",
             "input": {"name": "ab"}},
        ],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.required_approval_steps == ()


def test_registry_requires_approval_for_each_write():
    plan = TaskPlan.model_validate({
        "goal": "Create a project",
        "summary": "A valid create step.",
        "steps": [{"step_id": "step_a", "tool": "project.create", "title": "Create",
                   "input": {"name": "test0101"}}],
    })
    review = _registry().review(plan)
    assert review.ready is True
    assert review.required_approval_steps == ("step_a",)


def test_planner_context_redacts_query_strings_and_untyped_ids():
    messages = build_planner_messages(
        request="List the APIs in this project.",
        context={
            "route": "/projects/17/apis/9?access_token=secret-value#fragment",
            "project_id": 17,
            "api_id": True,
            "access_token": "must-not-be-included",
        },
        registry=_registry(),
    )
    body = messages[1]["content"]
    assert '"route":"/projects"' in body
    assert '"project_id":17' in body
    assert '"api_id"' not in body
    assert "secret-value" not in body
    assert "must-not-be-included" not in body


def test_planner_context_omits_absolute_url_and_string_ids():
    messages = build_planner_messages(
        request="List APIs.",
        context={
            "route": "https://example.invalid/projects?api_key=secret-value",
            "project_id": "17",
            "api_id": -1,
        },
        registry=_registry(),
    )
    body = messages[1]["content"]
    assert '"route"' not in body
    assert '"project_id"' not in body
    assert '"api_id"' not in body
    assert "secret-value" not in body


def test_planner_rejects_non_text_request():
    with pytest.raises(ValueError, match="must be text"):
        build_planner_messages(
            request=123,  # type: ignore[arg-type]
            context=None,
            registry=_registry(),
        )


def test_planner_rejects_oversized_whitespace_before_stripping():
    with pytest.raises(ValueError, match="4000-character limit"):
        build_planner_messages(
            request=" " * 4001,
            context=None,
            registry=_registry(),
        )


@pytest.mark.parametrize("context,locale,error", [
    ([], "zh-CN", "context must be a mapping"),
    (None, 123, "locale must be text"),
])
def test_planner_rejects_malformed_context_and_locale(context, locale, error):
    with pytest.raises(ValueError, match=error):
        build_planner_messages(
            request="Create a project.",
            context=context,  # type: ignore[arg-type]
            registry=_registry(),
            locale=locale,  # type: ignore[arg-type]
        )


def test_planner_rejects_oversized_request_without_silent_truncation():
    with pytest.raises(ValueError, match="4000-character limit"):
        build_planner_messages(
            request="x" * 4001,
            context=None,
            registry=_registry(),
        )


def test_planner_prompt_does_not_ask_for_unavailable_capability():
    messages = build_planner_messages(
        request="Perform an action that has no registered tool.",
        context=None,
        registry=_registry(),
    )
    system_prompt = messages[0]["content"]
    assert "Do not ask a" in system_prompt
    assert "clarification question about a missing capability" in system_prompt
    assert "make an" in system_prompt
    assert "available registered tool executable" in system_prompt


def test_planner_prompt_contains_only_available_tools_and_allowlisted_context():
    registry = _registry()
    messages = build_planner_messages(
        request="Create a project named test0101.",
        context={
            "route": "/projects",
            "project_id": 17,
            "api_id": 9,
            "access_token": "must-not-be-included",
        },
        registry=registry,
    )
    body = messages[1]["content"]
    assert "project.create" in body
    assert "17" in body
    assert "access_token" not in body
    assert "must-not-be-included" not in body


def test_registry_requires_freeze_before_manifest_or_review():
    registry = ToolRegistry()
    with pytest.raises(RuntimeError, match="frozen"):
        registry.model_manifest()
    plan = TaskPlan.model_validate({"goal": "x", "summary": "y", "steps": []})
    with pytest.raises(RuntimeError, match="frozen"):
        registry.review(plan)


def test_registry_rejects_input_models_that_ignore_extra_fields():
    class LooseInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        name: str

    with pytest.raises(ValueError, match="strict and forbid extra"):
        ToolDefinition(
            name="project.create", description="Invalid loose input model.",
            input_model=LooseInput, action="create",
            required_rbac="account.project.create", capability="project",
            grant_mode="conversation_grant", grant_action="create",
            approval="per_step", executor=_execute,
        )


def test_registry_rejects_nested_input_models_that_ignore_extra_fields():
    class LooseNested(BaseModel):
        model_config = ConfigDict(extra="forbid")
        value: int

    class NestedInput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        payload: list[LooseNested]

    with pytest.raises(ValueError, match="input model trees"):
        ToolDefinition(
            name="project.read", description="Nested models must be strict.",
            input_model=NestedInput, action="read",
            required_rbac="account.project.read",
        )


def test_registry_rejects_non_callable_executor():
    with pytest.raises(TypeError, match="callable"):
        ToolDefinition(
            name="project.read", description="Invalid executor.",
            input_model=CreateInput, action="read",
            required_rbac="account.project.read", executor=object(),
        )


def test_registry_rejects_synchronous_executor():
    def sync_executor(**kwargs):
        return {"ok": True}

    with pytest.raises(TypeError, match="async-callable"):
        ToolDefinition(
            name="project.read", description="Synchronous executor must not be advertised.",
            input_model=CreateInput, action="read",
            required_rbac="account.project.read", executor=sync_executor,
        )


@pytest.mark.parametrize("permission", [
    "account.project.create\nother.permission",
    "permission with spaces",
    "x" * 121,
])
def test_registry_rejects_malformed_rbac_keys(permission):
    with pytest.raises(ValueError, match="valid required_rbac"):
        ToolDefinition(
            name="project.read", description="Invalid policy key.",
            input_model=CreateInput, action="read",
            required_rbac=permission,
        )



@pytest.mark.parametrize("field_path", [
    "input..name", "input.__proto__.polluted", "input.constructor",
    "input.prototype", "input.__private__", "input/" + "name",
])
def test_clarification_field_path_rejects_unsafe_segments(field_path):
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "Create a project", "summary": "Clarify the target field.",
            "steps": [{
                "step_id": "create_project", "tool": "project.create",
                "title": "Create project",
            }],
            "clarifications": [{
                "key": "project.name", "prompt": "Which name?",
                "step_id": "create_project", "field_path": field_path,
            }],
        })


def test_clarification_field_path_accepts_nested_field():
    plan = TaskPlan.model_validate({
        "goal": "Create a project", "summary": "Clarify the target field.",
        "steps": [{
            "step_id": "create_project", "tool": "project.create",
            "title": "Create project",
        }],
        "clarifications": [{
            "key": "project.name", "prompt": "Which name?",
            "step_id": "create_project", "field_path": "input.project_name",
        }],
    })
    assert plan.clarifications[0].field_path == "input.project_name"


def test_contracts_reject_coercion_and_duplicate_clarification_keys():
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "x", "summary": "y",
            "clarifications": [{"key": "project.name", "prompt": "Name?", "required": "false"}],
        })
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "x", "summary": "y",
            "clarifications": [
                {"key": "project.name", "prompt": "Name?"},
                {"key": "project.name", "prompt": "Again?"},
            ],
        })


def test_parser_rejects_non_text_payload():
    with pytest.raises(TaskPlanValidationError, match="must be text"):
        parse_task_plan(123)


def test_registry_freeze_prevents_runtime_tool_injection():
    registry = _registry()
    with pytest.raises(RuntimeError, match="frozen"):
        registry.register(ToolDefinition(
            name="fake.exec",
            description="Not allowed after boot.",
            input_model=CreateInput,
            action="read",
            required_rbac="account.project.read",
        ))


def test_parse_and_review_combines_contract_and_registry_validation():
    output = """{
      "plan_version": "2",
      "goal": "Create a project",
      "summary": "Create one project.",
      "steps": [{"step_id":"make_project","tool":"project.create","title":"Create",
                 "input":{"name":"test0101"},"depends_on":[]}],
      "clarifications": []
    }"""
    plan, review = parse_and_review_plan(output, registry=_registry())
    assert plan.goal == "Create a project"
    assert review.ready is True


def test_task_plan_rejects_duplicate_step_ids():
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "x", "summary": "y",
            "steps": [
                {"step_id": "same_step", "tool": "project.create", "title": "A"},
                {"step_id": "same_step", "tool": "project.create", "title": "B"},
            ],
        })


def test_task_plan_rejects_malformed_output_reference():
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "x", "summary": "y",
            "steps": [
                {"step_id": "step_a", "tool": "project.create", "title": "A"},
                {"step_id": "step_b", "tool": "project.create", "title": "B",
                 "depends_on": ["step_a"],
                 "input": {"source": {"$ref": "step_output", "step_id": "step_a"}}},
            ],
        })


def test_task_plan_rejects_unknown_clarification_step():
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "x", "summary": "y", "steps": [],
            "clarifications": [{
                "key": "project.code",
                "prompt": "What project code should I use?",
                "step_id": "create_project",
            }],
        })


def test_registry_revalidates_plan_after_nested_list_mutation():
    plan = TaskPlan.model_validate({
        "goal": "Create a project",
        "summary": "One proposed write.",
        "steps": [{
            "step_id": "create_project",
            "tool": "project.create",
            "title": "Create project",
            "input": {"name": "demo"},
        }],
        "clarifications": [{
            "key": "project.name",
            "prompt": "Which name?",
            "required": False,
            "step_id": "create_project",
            "field_path": "input.name",
        }],
    })
    # validate_assignment cannot intercept mutation inside a nested list.
    plan.clarifications[0].step_id = "missing_step"

    review = _registry().review(plan)
    assert review.ready is False
    assert review.required_approval_steps == ()
    assert review.blocking_errors[0].code == "invalid_plan_state"


def test_task_plan_rejects_extra_model_control_fields():
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "x", "summary": "y",
            "execution_state": "approved", "steps": [],
        })


def test_parse_task_plan_rejects_empty_and_non_json_payloads():
    with pytest.raises(TaskPlanValidationError, match="empty"):
        parse_task_plan("  ")
    with pytest.raises(TaskPlanValidationError, match="contract"):
        parse_task_plan("{not-json}")


def test_registry_rejects_duplicate_tool_names():
    registry = ToolRegistry()
    tool = ToolDefinition(
        name="project.create", description="Create a project.",
        input_model=CreateInput, action="create",
        required_rbac="account.project.create", capability="project",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", executor=_execute,
    )
    registry.register(tool)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(tool)


def test_registry_does_not_advertise_unwired_tools():
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="project.create", description="Not wired yet.",
        input_model=CreateInput, action="create",
        required_rbac="account.project.create", capability="project",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", executor=None,
    ))
    registry.freeze()
    assert registry.model_manifest() == []


def test_registry_rejects_write_without_per_step_approval():
    with pytest.raises(ValueError, match="per-step"):
        ToolDefinition(
            name="project.create", description="Unsafe write descriptor.",
            input_model=CreateInput, action="create",
            required_rbac="account.project.create", capability="project",
            grant_mode="conversation_grant", grant_action="create",
            approval="none", executor=_execute,
        )


def test_step_output_reference_accepts_restricted_json_pointer():
    ref = StepOutputReference.model_validate({
        "$ref": "step_output", "step_id": "create_project", "path": "/id",
    })
    assert ref.path == "/id"

@pytest.mark.parametrize("path", [
    "/__class__", "/__dict__", "/__globals__", "/__mro__",
    "/__proto__", "/constructor", "/prototype", "/Constructor", "/Prototype",
    "/__shadow__", "/data/__toString__", "/safe/" + ("x" * 129),
])
def test_step_output_reference_rejects_forbidden_or_oversized_segments(path):
    with pytest.raises(ValidationError):
        StepOutputReference.model_validate({
            "$ref": "step_output", "step_id": "step_a", "path": path,
        })


def test_step_output_reference_accepts_nested_safe_fields():
    ref = StepOutputReference.model_validate({
        "$ref": "step_output", "step_id": "create_user",
        "path": "/data/user_name",
    })
    assert ref.path == "/data/user_name"


@pytest.mark.parametrize("path", [
    "id", ".", "..", "/.", "/..", "/__class__", "/__proto__/polluted", "/profile~1username",
    "/a/b/c/d/e/f/g/h/i",
])
def test_step_output_reference_rejects_unsafe_or_ambiguous_paths(path):
    with pytest.raises(ValidationError):
        StepOutputReference.model_validate({
            "$ref": "step_output", "step_id": "step_a", "path": path,
        })


def test_registry_accepts_typed_step_reference_when_schema_declares_it():
    plan = TaskPlan.model_validate({
        "goal": "Create two linked projects",
        "summary": "The second uses the first output.",
        "steps": [
            {"step_id": "first_project", "tool": "project.create", "title": "First",
             "input": {"name": "project_a"}},
            {"step_id": "second_project", "tool": "project.create", "title": "Second",
             "input": {"name": "project_b", "parent_id": {
                 "$ref": "step_output", "step_id": "first_project", "path": "/id"
             }}, "depends_on": ["first_project"]},
        ],
    })
    review = _registry().review(plan)
    assert review.ready is True
    assert review.required_approval_steps == ("first_project", "second_project")



def test_registry_rejects_step_output_reference_in_untyped_json_field():
    plan = TaskPlan.model_validate({
        "goal": "Create linked projects",
        "summary": "A reference was placed inside an untyped JSON field.",
        "steps": [
            {"step_id": "first_project", "tool": "project.create", "title": "First",
             "input": {"name": "project_a"}},
            {"step_id": "second_project", "tool": "project.create", "title": "Second",
             "input": {
                 "name": "project_b",
                 "metadata": {"parent_id": {
                     "$ref": "step_output", "step_id": "first_project", "path": "/id"
                 }},
             },
             "depends_on": ["first_project"]},
        ],
    })
    review = _registry().review(plan)
    assert review.ready is False
    assert review.required_approval_steps == ()
    assert review.blocking_errors[0].code == "untyped_step_output_reference"


def test_parse_task_plan_rejects_duplicate_json_object_keys():
    raw = '{"plan_version":"2","goal":"safe","goal":"overwritten","summary":"x","steps":[]}'
    with pytest.raises(TaskPlanValidationError, match="contract"):
        parse_task_plan(raw)


def test_parse_task_plan_rejects_non_finite_json_numbers():
    raw = '{"plan_version":"2","goal":"safe","summary":"x","steps":[],"extra_number":NaN}'
    with pytest.raises(TaskPlanValidationError, match="contract"):
        parse_task_plan(raw)


def test_parse_task_plan_rejects_float_overflow():
    raw = (
        '{"plan_version":"2","goal":"safe","summary":"x","steps":['
        '{"step_id":"read_data","tool":"data.read","title":"Read",'
        '"input":{"limit":1e10000}}]}'
    )
    with pytest.raises(TaskPlanValidationError, match="contract"):
        parse_task_plan(raw)


def test_parse_task_plan_rejects_oversized_model_output():
    with pytest.raises(TaskPlanValidationError) as exc:
        parse_task_plan(" " + ("x" * (MAX_PLAN_JSON_CHARS + 1)))
    assert exc.value.code == "plan_too_large"

def test_parse_task_plan_rejects_oversized_whitespace_before_trimming():
    with pytest.raises(TaskPlanValidationError) as exc:
        parse_task_plan(" " * (MAX_PLAN_JSON_CHARS + 1))
    assert exc.value.code == "plan_too_large"


def test_parse_task_plan_rejects_non_text_payload():
    with pytest.raises(TaskPlanValidationError, match="must be text"):
        parse_task_plan({"goal": "not raw model output"})  # type: ignore[arg-type]


def test_step_output_reference_accepts_array_index_pointer():
    ref = StepOutputReference.model_validate({
        "$ref": "step_output", "step_id": "read_items", "path": "/items/0/id",
    })
    assert ref.path == "/items/0/id"


@pytest.mark.parametrize("path", [
    "/constructor", "/prototype", "/data/__proto__", "/a/to~1b",
    "/trailing/", "/a//b",
])
def test_step_output_reference_rejects_prototype_and_noncanonical_tokens(path):
    with pytest.raises(ValidationError):
        StepOutputReference.model_validate({
            "$ref": "step_output", "step_id": "step_a", "path": path,
        })


def test_registry_accepts_namespaced_tool_name_and_positional_required_fields():
    tool = ToolDefinition(
        "api.example.create",
        "Create an API example.",
        CreateInput,
        "read",
        "account.project.read",
    )
    assert tool.name == "api.example.create"
    assert tool.schema_version == "1"


def test_task_plan_rejects_more_than_fifty_steps():
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({
            "goal": "large",
            "summary": "too many steps",
            "steps": [
                {
                    "step_id": f"step_{index}",
                    "tool": "project.create",
                    "title": "Step",
                }
                for index in range(51)
            ],
        })


@pytest.mark.parametrize("name", [
    "exec.run", "../project.create", "Project.create", "x." + ("a" * 130),
    "project." + ("a" * 65),
])
def test_registry_rejects_invalid_tool_names(name):
    with pytest.raises(ValueError, match="namespaced"):
        ToolDefinition(
            name=name, description="Invalid tool identifier.",
            input_model=CreateInput, action="read",
            required_rbac="account.project.read",
        )


@pytest.mark.parametrize("name", ["project.create", "api.example.create", "data_bank.operation.read"])
def test_registry_accepts_valid_namespaced_tool_names(name):
    tool = ToolDefinition(
        name=name, description="Valid read-only tool.",
        input_model=CreateInput, action="read",
        required_rbac="account.project.read",
    )
    assert tool.name == name


def test_registry_rejects_unsupported_runtime_action_value():
    with pytest.raises(ValueError, match="action"):
        ToolDefinition(
            name="project.exec", description="Not a supported action.",
            input_model=CreateInput, action="execute",
            required_rbac="account.project.read",
        )


def test_registry_delete_must_not_use_conversation_grant():
    with pytest.raises(ValueError, match="per-action"):
        ToolDefinition(
            name="project.delete", description="Delete a project.",
            input_model=CreateInput, action="delete",
            required_rbac="account.project.delete", capability="delete",
            grant_mode="conversation_grant", grant_action="delete",
            approval="per_step", executor=_execute,
        )


def test_registry_manifest_pins_schema_version():
    manifest = _registry().model_manifest()
    assert manifest[0]["schema_version"] == "1"


def test_planner_accepts_request_at_exact_character_limit():
    request = "x" * 4000
    messages = build_planner_messages(
        request=request,
        context=None,
        registry=_registry(),
    )
    assert request in messages[1]["content"]


def test_planner_context_rejects_scheme_relative_route_and_boolean_project_id():
    messages = build_planner_messages(
        request="Read project details.",
        context={
            "route": "//attacker.example/projects/17",
            "project_id": True,
        },
        registry=_registry(),
    )
    body = messages[1]["content"]
    assert '"route"' not in body
    assert '"project_id"' not in body
    assert "attacker.example" not in body


def test_parse_task_plan_rejects_duplicate_keys_inside_nested_objects():
    raw = (
        '{"plan_version":"2","goal":"safe","summary":"x","steps":['
        '{"step_id":"step_a","tool":"project.create","title":"Create",'
        '"input":{"metadata":{"owner":"first","owner":"second"}}}]}'
    )
    with pytest.raises(TaskPlanValidationError, match="contract"):
        parse_task_plan(raw)


def test_parse_task_plan_rejects_non_object_json_root():
    with pytest.raises(TaskPlanValidationError, match="contract"):
        parse_task_plan('[{"goal":"not a task plan"}]')


def test_parse_task_plan_rejects_unterminated_json_fence():
    raw = ' ```json\n{"plan_version":"2","goal":"x","summary":"y","steps":[]}'
    with pytest.raises(TaskPlanValidationError, match="invalid JSON fence"):
        parse_task_plan(raw)



def test_clarification_path_in_union_requires_field_in_every_variant():
    assert _input_field_path_exists(UnionClarificationInput, "input.payload.shared")
    assert not _input_field_path_exists(UnionClarificationInput, "input.payload.only_a")
    assert not _input_field_path_exists(UnionClarificationInput, "input.payload.only_b")


def test_clarification_path_in_fixed_tuple_requires_every_position_to_support_it():
    assert not _input_field_path_exists(TupleClarificationInput, "input.mixed.shared")
    assert _input_field_path_exists(TupleClarificationInput, "input.uniform.shared")
    assert _input_field_path_exists(TupleClarificationInput, "input.variadic.shared")


def test_clarification_path_in_collection_union_requires_every_element_variant():
    assert not _input_field_path_exists(
        TupleClarificationInput, "input.mixed_items.shared"
    )
    assert _input_field_path_exists(
        TupleClarificationInput, "input.uniform_items.shared"
    )
    assert not _input_field_path_exists(
        TupleClarificationInput, "input.uniform_items.only_a"
    )


def test_pep695_type_aliases_are_unwrapped_for_schema_checks():
    type_alias_type = getattr(typing, "TypeAliasType", None)
    if type_alias_type is None:
        pytest.skip("PEP 695 type aliases require Python 3.12+")

    class LooseModel(BaseModel):
        value: str

    LooseAlias = type_alias_type("LooseAlias", LooseModel)
    BranchAliasType = type_alias_type(
        "BranchAliasType", UnionBranchA | UnionBranchB
    )

    assert not _annotation_models_are_strict(LooseAlias, set())
    assert _annotation_field_path_exists(BranchAliasType, ["shared"])
    assert not _annotation_field_path_exists(BranchAliasType, ["only_a"])


def test_typevar_bound_models_must_also_be_strict():
    class LooseModel(BaseModel):
        value: str

    BoundedModel = TypeVar("BoundedModel", bound=LooseModel)
    ConstrainedModel = TypeVar(
        "ConstrainedModel", UnionBranchA, LooseModel
    )

    assert not _annotation_models_are_strict(BoundedModel, set())
    assert not _annotation_models_are_strict(ConstrainedModel, set())


def test_clarification_paths_only_traverse_known_generic_wrappers():
    assert not _input_field_path_exists(
        GenericWrapperClarificationInput, "input.class_ref.shared"
    )
    assert not _input_field_path_exists(
        GenericWrapperClarificationInput, "input.callback.shared"
    )
    assert _input_field_path_exists(
        GenericWrapperClarificationInput, "input.annotated.shared"
    )
    assert _input_field_path_exists(
        GenericWrapperClarificationInput, "input.mapped.dynamic_key.shared"
    )
    assert not _input_field_path_exists(
        GenericWrapperClarificationInput, "input.mapped.dynamic_key.only_a"
    )
    assert _annotation_field_path_exists(BranchAlias, ["shared"])
    assert _annotation_field_path_exists(Iterator[UnionBranchA], ["shared"])
    assert _annotation_field_path_exists(
        Generator[UnionBranchA, None, None], ["shared"]
    )
    assert _annotation_field_path_exists(Sequence[UnionBranchA], ["shared"])
