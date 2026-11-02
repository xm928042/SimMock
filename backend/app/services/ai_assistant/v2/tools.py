"""First-party V2 tools for creating projects, APIs and response templates."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select

from app.models.api import ALLOWED_METHODS, Api
from app.models.example import ApiExample
from app.models.project import Project
from app.schemas.api import ApiCreate, ApiRead
from app.schemas.example import ExampleCreate, ExampleRead
from app.schemas.project import ProjectCreate, ProjectRead
from app.services.audit_writer import write_audit
from app.services.example_defaults import clear_other_defaults, lock_api_for_write
from app.services.example_versions import record_version
from app.services.upstream_snapshots import refs_for_save_template, refs_to_column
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
        if not value.startswith("/") or len(value) > 255 or "\x00" in value:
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
    response_body: str | None = Field(default=None, max_length=20000, description="Mock response template source. Faker expressions use parentheses, e.g. ${faker.user_name()} for a random username.")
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
        if value is not None and info.data.get("response_format", "json") == "json":
            try:
                json.loads(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("JSON response templates must contain valid JSON text") from exc
        return value

    @model_validator(mode="after")
    def upstream_fields_paired(self):
        if (self.upstream_api_id is None) != (self.upstream_response_field is None):
            raise ValueError("upstream_api_id and upstream_response_field must be provided together")
        if self.upstream_api_id is None and not self.response_body:
            raise ValueError("response_body is required unless an upstream response field is configured")
        if self.upstream_api_id is not None and self.response_format != "json":
            raise ValueError("upstream field templates currently require JSON response format")
        return self


def build_registry(session, user) -> ToolRegistry:
    """Bind async DB executors to this request; never share a session globally."""

    async def create_project(data: ProjectCreateInput) -> dict[str, Any]:
        payload = ProjectCreate(
            code=data.code, name=data.name, description=data.description,
        )
        exists = await session.scalar(
            select(Project.id).where(Project.code == payload.code)
        )
        if exists is not None:
            raise ValueError("project_code_exists")
        row = Project(
            code=payload.code, name=payload.name, description=payload.description,
            base_path=payload.base_path, global_headers=payload.global_headers,
            cors_origins=payload.cors_origins, fallback_upstream=payload.fallback_upstream,
            record_misses=payload.record_misses, is_public=False,
            faker_locale=payload.faker_locale or "zh_CN",
            log_retention_days=payload.log_retention_days, owner_id=user.id,
        )
        session.add(row)
        await session.flush()
        snapshot = ProjectRead.model_validate(row).model_dump(mode="json")
        await write_audit(
            session, project_id=row.id, user=user, action="create",
            resource_type="project", resource_id=row.id, resource_name=row.name,
            snapshot_before=None, snapshot_after=snapshot,
        )
        return {"id": row.id, "code": row.code, "name": row.name}

    async def create_api(data: ApiCreateInput) -> dict[str, Any]:
        project_id = data.project_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise ValueError("project reference was not resolved")
        payload = ApiCreate(
            method=data.method, path=data.path, name=data.name,
            description=data.description, match_type=data.match_type,
        )
        row = Api(
            project_id=project_id, directory_id=payload.directory_id,
            method=payload.method, path=payload.path, match_type=payload.match_type,
            priority=payload.priority, name=payload.name or payload.path[:100],
            description=payload.description,
        )
        if payload.match_type == "template":
            from app.schemas.api import validate_template_path
            validate_template_path(payload.path)
        elif payload.match_type == "regex":
            from app.schemas.api import validate_regex_path
            await asyncio.to_thread(validate_regex_path, payload.path)
        session.add(row)
        await session.flush()
        snapshot = ApiRead.model_validate(row).model_dump(mode="json")
        await write_audit(
            session, project_id=project_id, user=user, action="create",
            resource_type="api", resource_id=row.id,
            resource_name=f"{row.method} {row.path}",
            snapshot_before=None, snapshot_after=snapshot,
        )
        return {"id": row.id, "project_id": row.project_id,
                "method": row.method, "path": row.path, "name": row.name}

    async def create_template(data: TemplateCreateInput) -> dict[str, Any]:
        api_id = data.api_id
        if not isinstance(api_id, int) or isinstance(api_id, bool):
            raise ValueError("API reference was not resolved")
        response_body = data.response_body or "{}"
        if data.upstream_api_id is not None:
            upstream_api_id = data.upstream_api_id
            if not isinstance(upstream_api_id, int) or isinstance(upstream_api_id, bool):
                raise ValueError("upstream API reference was not resolved")
            upstream_expr = "$" + "{upstream.api[" + str(upstream_api_id) + "].body." + data.upstream_response_field + "}"
            response_body = json.dumps({data.output_field: upstream_expr}, ensure_ascii=False)
        api = await session.get(Api, api_id)
        if api is None:
            raise ValueError("api_not_found")
        if data.upstream_api_id is not None:
            upstream_api_id = data.upstream_api_id
            if not isinstance(upstream_api_id, int) or isinstance(upstream_api_id, bool):
                raise ValueError("upstream API reference was not resolved")
            source_api = await session.get(Api, upstream_api_id)
            if source_api is None or source_api.project_id != api.project_id:
                raise ValueError("upstream_api_must_belong_to_same_project")
        payload = ExampleCreate(
            name=data.name, status_code=data.status_code,
            response_format=data.response_format, response_body=response_body,
            is_default=True,
        )
        await lock_api_for_write(session, api.id)
        await clear_other_defaults(session, api.id, keep_id=None)
        row = ApiExample(
            api_id=api.id, name=payload.name, status_code=payload.status_code,
            response_format=payload.response_format, response_body=payload.response_body,
            response_headers=payload.response_headers, match_headers=payload.match_headers,
            match_query=payload.match_query, match_body=payload.match_body,
            match_mode=payload.match_mode, match_path_params=payload.match_path_params,
            pre_steps=payload.pre_steps, response_delay=payload.response_delay,
            delay_strategy=payload.delay_strategy, delay_min=payload.delay_min,
            delay_max=payload.delay_max, is_default=True,
            asset_delivery=payload.asset_delivery,
        )
        refs = await asyncio.to_thread(
            refs_for_save_template, payload.response_body, payload.response_headers,
            strict=True,
        )
        row.upstream_refs = refs_to_column(refs)
        row._upstream_refs_precomputed = True
        session.add(row)
        await session.flush()
        snapshot = ExampleRead.model_validate(row).model_dump(mode="json")
        await write_audit(
            session, project_id=api.project_id, user=user, action="create",
            resource_type="example", resource_id=row.id, resource_name=row.name,
            snapshot_before=None, snapshot_after=snapshot,
        )
        await record_version(session, row, source="create", user_id=user.id)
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
