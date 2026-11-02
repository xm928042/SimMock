"""First-party V2 tools for creating projects, APIs and response templates."""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import Field, field_validator, model_validator

from app.models.api import ALLOWED_METHODS, Api
from app.models.example import ApiExample
from app.models.project import Project
from app.services.ai_assistant.v2.contracts import StepOutputReference, StrictContract
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry


class ProjectCreateInput(StrictContract):
    code: str = Field(min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


class ApiCreateInput(StrictContract):
    project_id: int | StepOutputReference
    method: str = Field(min_length=3, max_length=10)
    path: str = Field(min_length=1, max_length=255)
    name: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    match_type: str = "exact"

    @field_validator("method")
    @classmethod
    def method_allowed(cls, value: str) -> str:
        value = value.upper()
        if value not in ALLOWED_METHODS:
            raise ValueError("unsupported HTTP method")
        return value

    @field_validator("path")
    @classmethod
    def path_safe(cls, value: str) -> str:
        if not value.startswith("/") or len(value) > 255 or "\\x00" in value:
            raise ValueError("invalid API path")
        return value

    @field_validator("match_type")
    @classmethod
    def match_allowed(cls, value: str) -> str:
        if value not in {"exact", "template", "regex"}:
            raise ValueError("unsupported match type")
        return value


class TemplateCreateInput(StrictContract):
    api_id: int | StepOutputReference
    name: str = Field(default="默认响应", min_length=1, max_length=100)
    status_code: int = Field(default=200, ge=100, le=599)
    response_format: str = "json"
    response_body: str = Field(min_length=1, max_length=20000, description="Mock response template source. Faker expressions use parentheses, e.g. ${faker.user_name()} for a random username.")
    upstream_api_id: int | StepOutputReference | None = None
    upstream_response_field: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    output_field: str = Field(default="username", pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")

    @field_validator("response_format")
    @classmethod
    def format_allowed(cls, value: str) -> str:
        if value not in {"json", "xml", "html", "text"}:
            raise ValueError("unsupported response format")
        return value

    @field_validator("response_body")
    @classmethod
    def json_body_valid(cls, value: str, info) -> str:
        if info.data.get("response_format", "json") == "json":
            try:
                json.loads(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("JSON response templates must contain valid JSON text") from exc
        return value

    @model_validator(mode="after")
    def upstream_fields_paired(self):
        if (self.upstream_api_id is None) != (self.upstream_response_field is None):
            raise ValueError("upstream_api_id and upstream_response_field must be provided together")
        return self


def build_registry(session, user) -> ToolRegistry:
    """Bind async DB executors to this request; never share a session globally."""

    async def create_project(data: ProjectCreateInput) -> dict[str, Any]:
        row = Project(
            code=data.code, name=data.name, description=data.description,
            owner_id=user.id, is_public=False,
        )
        session.add(row)
        await session.flush()
        return {"id": row.id, "code": row.code, "name": row.name}

    async def create_api(data: ApiCreateInput) -> dict[str, Any]:
        project_id = data.project_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise ValueError("project reference was not resolved")
        row = Api(
            project_id=project_id, method=data.method, path=data.path,
            name=data.name, description=data.description, match_type=data.match_type,
        )
        session.add(row)
        await session.flush()
        return {"id": row.id, "project_id": row.project_id,
                "method": row.method, "path": row.path, "name": row.name}

    async def create_template(data: TemplateCreateInput) -> dict[str, Any]:
        api_id = data.api_id
        if not isinstance(api_id, int) or isinstance(api_id, bool):
            raise ValueError("API reference was not resolved")
        response_body = data.response_body
        if data.upstream_api_id is not None:
            upstream_api_id = data.upstream_api_id
            if not isinstance(upstream_api_id, int) or isinstance(upstream_api_id, bool):
                raise ValueError("upstream API reference was not resolved")
            upstream_expr = "$" + "{upstream.api[" + str(upstream_api_id) + "].body." + data.upstream_response_field + "}"
            response_body = json.dumps({data.output_field: upstream_expr}, ensure_ascii=False)
        row = ApiExample(
            api_id=api_id, name=data.name, status_code=data.status_code,
            response_format=data.response_format, response_body=response_body,
            is_default=True,
        )
        session.add(row)
        await session.flush()
        return {"id": row.id, "api_id": row.api_id, "name": row.name,
                "status_code": row.status_code, "response_body": row.response_body}

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="project.create", description="Create a project owned by the current user.",
        input_model=ProjectCreateInput, action="create", required_rbac="project.create",
        capability="project", grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=False, executor=create_project,
    ))
    registry.register(ToolDefinition(
        name="api.create", description="Create an API endpoint inside an authorized project.",
        input_model=ApiCreateInput, action="create", required_rbac="project.write",
        capability="project", grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=True, executor=create_api,
    ))
    registry.register(ToolDefinition(
        name="api_example.create", description="Create a response template for an API. Use ${faker.user_name()} for a random username. To copy a previous API response field, set upstream_api_id to a typed step-output reference, upstream_response_field to the field name, and output_field to the returned field name. The server creates a snapshot-backed upstream.api reference; calls must share X-Mock-Session. response_body must be valid JSON text when response_format is json.",
        input_model=TemplateCreateInput, action="create", required_rbac="project.write",
        capability="response_template", grant_mode="conversation_grant",
        grant_action="create", approval="per_step", requires_project=True,
        executor=create_template,
    ))
    return registry.freeze()
