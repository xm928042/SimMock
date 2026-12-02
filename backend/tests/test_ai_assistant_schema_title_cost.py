"""Planner tool schema title annotations: remove only Pydantic-derived noise.

The planner prompt embeds every tool's Pydantic JSON schema.  Pydantic derives
display titles from model/field names; those titles add prompt bytes without
adding validation information.  Explicit ``model_config(title=...)`` and
``Field(title=...)`` are semantic and must survive.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.json_schema import WithJsonSchema

from app.services.ai_assistant.v2.contracts import StepOutputReference
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.tools import build_registry


async def _execute(*, context: Any, payload: BaseModel) -> dict[str, Any]:
    return {"ok": True}


class AutoInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=3, max_length=40)
    api_id: int
    title: str = "literal-title-field"
    ref: StepOutputReference | None = None


class CustomInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, title="用户自定义输入",
    )

    name: str = Field(
        title="语义名称",
        examples=[{"title": "example-inner-title"}],
    )
    payload: dict[str, Any] = Field(
        default={"title": "default-inner-title"},
    )
    mode: Literal["fast", "safe"] = "safe"
    kept: str = Field(json_schema_extra={"title": "Kept"})
    exact: str = Field(title="Exact")


def _semantic_title(model: type[BaseModel]) -> str:
    return f"Semantic {model.__name__}"


class GeneratorTitleInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, model_title_generator=_semantic_title,
    )

    name: str


class WithJsonSchemaTitleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    x: Annotated[str, WithJsonSchema({"title": "X", "type": "string"})]


class ExtraTitleInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True,
        json_schema_extra={"title": "模型额外标题"},
    )

    name: str = Field(json_schema_extra={"title": "Name"})


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="test.auto",
        description="Auto-title tool.",
        input_model=AutoInput,
        action="create",
        required_rbac="account.project.create",
        capability="project.create",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        executor=_execute,
    ))
    registry.register(ToolDefinition(
        name="test.custom",
        description="Custom-title tool.",
        input_model=CustomInput,
        action="create",
        required_rbac="account.project.create",
        capability="project.custom",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        executor=_execute,
    ))
    registry.register(ToolDefinition(
        name="test.generator",
        description="model_title_generator tool.",
        input_model=GeneratorTitleInput,
        action="create",
        required_rbac="account.project.create",
        capability="project.generator",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        executor=_execute,
    ))
    registry.register(ToolDefinition(
        name="test.withjson",
        description="WithJsonSchema-title tool.",
        input_model=WithJsonSchemaTitleInput,
        action="create",
        required_rbac="account.project.create",
        capability="project.withjson",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        executor=_execute,
    ))
    registry.register(ToolDefinition(
        name="test.extra",
        description="json_schema_extra-title tool.",
        input_model=ExtraTitleInput,
        action="create",
        required_rbac="account.project.create",
        capability="project.extra",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        executor=_execute,
    ))
    return registry.freeze()


def _schema(name: str) -> dict[str, Any]:
    manifest = {item["name"]: item for item in _registry().model_manifest()}
    return manifest[name]["input_schema"]


def test_auto_model_and_property_titles_are_removed() -> None:
    schema = _schema("test.auto")
    assert "title" not in schema
    for field in ("name", "api_id", "ref"):
        assert "title" not in schema["properties"][field], field


def test_literal_title_field_and_nested_defs_keep_titles() -> None:
    schema = _schema("test.auto")
    # A property literally named "title" is a real input, not a display label.
    assert schema["properties"]["title"]["title"] == "Title"
    definition = schema["$defs"]["StepOutputReference"]
    assert definition["title"] == "StepOutputReference"
    assert definition["properties"]["$ref"]["title"] == "$Ref"
    assert definition["properties"]["step_id"]["title"] == "Step Id"


def test_custom_model_and_field_titles_and_default_examples_survive() -> None:
    schema = _schema("test.custom")
    assert schema["title"] == "用户自定义输入"
    name = schema["properties"]["name"]
    assert name["title"] == "语义名称"
    assert name["examples"] == [{"title": "example-inner-title"}]
    payload = schema["properties"]["payload"]
    assert "title" not in payload
    assert payload["default"] == {"title": "default-inner-title"}
    assert schema["properties"]["kept"]["title"] == "Kept"
    assert schema["properties"]["exact"]["title"] == "Exact"


def test_model_title_generator_is_custom() -> None:
    schema = _schema("test.generator")
    assert schema["title"] == "Semantic GeneratorTitleInput"


def test_with_json_schema_title_is_custom() -> None:
    schema = _schema("test.withjson")
    assert schema["properties"]["x"]["title"] == "X"


def test_json_schema_extra_titles_are_custom() -> None:
    schema = _schema("test.extra")
    assert schema["title"] == "模型额外标题"
    assert schema["properties"]["name"]["title"] == "Name"


def test_only_title_keys_change_contract_shape() -> None:
    schema = _schema("test.auto")
    assert schema["required"] == ["name", "api_id"]
    assert schema["additionalProperties"] is False
    name = schema["properties"]["name"]
    assert (name["minLength"], name["maxLength"], name["type"]) == (3, 40, "string")
    assert schema["properties"]["api_id"]["type"] == "integer"
    assert {"$ref": "#/$defs/StepOutputReference"} in (
        schema["properties"]["ref"]["anyOf"]
    )
    # Titles are display metadata; validation must still be identical.
    assert AutoInput.model_validate({
        "name": "abc", "api_id": 1, "title": "x", "ref": {
            "$ref": "step_output", "step_id": "step_a", "path": "/id",
        },
    }).api_id == 1
    try:
        AutoInput.model_validate({"api_id": 1})
    except ValidationError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("required field validation changed")


def test_real_registry_has_no_derived_root_or_direct_property_titles() -> None:
    manifest = build_registry(None, None).model_manifest()
    assert len(manifest) == 19
    root_titles = 0
    direct_titles = 0
    for tool in manifest:
        schema = tool["input_schema"]
        root_titles += "title" in schema
        for key, prop in (schema.get("properties") or {}).items():
            if key != "title" and "title" in prop:
                direct_titles += 1
    assert (root_titles, direct_titles) == (0, 0)


def test_real_registry_shared_definition_titles_are_preserved() -> None:
    manifest = {t["name"]: t for t in build_registry(None, None).model_manifest()}
    schema = manifest["api.create"]["input_schema"]
    definition = schema["$defs"]["StepOutputReference"]
    assert definition["title"] == "StepOutputReference"
    assert definition["properties"]["$ref"]["title"] == "$Ref"
    assert definition["properties"]["path"]["title"] == "Path"
    assert schema["required"] == ["project_id", "method", "path"]
    assert schema["properties"]["method"]["minLength"] == 3
