"""Read-only, RBAC-scoped discovery tools for the V2 multi-stage orchestrator.

Every query in this module is strictly read-only, scoped to the calling user via
``resolve_visible_project`` (never distinguishing "not found" from "forbidden"),
and strips all secrets/credentials (datasource host/password, bank variable
values, request/response secrets).

Write-scope provenance is tracked separately on ``DiscoverySnapshot``: only
entities belonging to projects where ``can_write_project`` holds are recorded in
``writable_*`` sets, and the caller decides whether/when to authorize them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import can_write_project
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.context_budget import (
    DEFAULT_CONTEXT_WINDOW,
    effective_context_window,
    effective_focus_body_token_budget,
    estimate_tokens,
)
from app.services.ai_assistant.query import resolve_visible_project
from app.services.ai_assistant.v2.catalog import (
    is_runtime_effect_operation,
    operation_side_effects,
)
from app.services.ai_assistant.v2.tools import ProjectListInput, list_projects_for_ai

MAX_QUERIES_PER_TURN = 4
MAX_TOTAL_QUERIES = 12
MAX_APIS_RETURNED = 100
MAX_BANK_OPS_RETURNED = 50
MAX_VARS_RETURNED = 100
MAX_OTHER_EXAMPLE_BODY_CHARS = 800
MAX_OTHER_EXAMPLES_WITH_BODY = 3


class _StrictQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ListProjectsQuery(_StrictQuery):
    query: str | None = Field(default=None, max_length=100)
    limit: int = Field(default=50, ge=1, le=50)


class ListProjectApisQuery(_StrictQuery):
    project_id: int = Field(ge=1)
    query: str | None = Field(default=None, max_length=120)
    limit: int = Field(default=100, ge=1, le=MAX_APIS_RETURNED)


class ListProjectScopedQuery(_StrictQuery):
    project_id: int = Field(ge=1)


class GetApiDetailQuery(_StrictQuery):
    api_id: int = Field(ge=1)


DISCOVERY_TOOL_MANIFEST: tuple[dict[str, Any], ...] = (
    {
        "tool": "list_projects",
        "description": "List projects visible to the current user (id, code, name, description).",
        "args": {"query": "optional keyword filter", "limit": "optional int 1..50"},
    },
    {
        "tool": "list_project_apis",
        "description": "List up to 100 APIs in a visible project (id, method, path, name, directory_id).",
        "args": {"project_id": "required int", "query": "optional keyword", "limit": "optional int 1..100"},
    },
    {
        "tool": "list_project_datasources",
        "description": "List configured database datasources in a visible project (id, name, db_type, is_enabled; no secrets).",
        "args": {"project_id": "required int"},
    },
    {
        "tool": "list_project_bank_operations",
        "description": "List data-bank operations in a visible project (id, name, op_type, datasource_id, is_write, capture_vars).",
        "args": {"project_id": "required int"},
    },
    {
        "tool": "list_project_variables",
        "description": "List data-bank variable names and scopes in a visible project (no stored secret values).",
        "args": {"project_id": "required int"},
    },
    {
        "tool": "get_api_detail",
        "description": "Inspect one visible API's examples (id, name, status_code, response_format, is_default, bounded response_body) and pre/post steps.",
        "args": {"api_id": "required int"},
    },
)


@dataclass
class DiscoverySnapshot:
    """Server-verified read facts accumulated during Stage 1 discovery."""

    records: list[dict[str, Any]] = field(default_factory=list)
    projects: dict[int, dict[str, Any]] = field(default_factory=dict)
    apis_by_project: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    datasources_by_project: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    operations_by_project: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    variables_by_project: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    api_details: dict[int, dict[str, Any]] = field(default_factory=dict)
    writable_project_ids: set[int] = field(default_factory=set)
    writable_api_ids_by_project: dict[int, set[int]] = field(default_factory=dict)
    writable_example_to_api_by_project: dict[int, dict[int, int]] = field(default_factory=dict)
    focus_api_id: int | None = None
    focus_example_id: int | None = None
    context_window: int = DEFAULT_CONTEXT_WINDOW
    max_output_tokens: int | None = None
    context_window_overflow: dict[str, Any] | None = None
    total_queries: int = 0

    @property
    def writable_api_ids(self) -> set[int]:
        out: set[int] = set()
        for ids in self.writable_api_ids_by_project.values():
            out |= ids
        return out

    @property
    def writable_example_to_api(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for mapping in self.writable_example_to_api_by_project.values():
            out.update(mapping)
        return out

    def writable_apis_for(self, project_id: int | None) -> set[int]:
        if project_id is None or project_id not in self.writable_project_ids:
            return set()
        return set(self.writable_api_ids_by_project.get(project_id) or ())

    def writable_examples_for(self, project_id: int | None) -> dict[int, int]:
        if project_id is None or project_id not in self.writable_project_ids:
            return {}
        return dict(self.writable_example_to_api_by_project.get(project_id) or {})

    def to_prompt_payload(self) -> dict[str, Any]:
        """Compact, secret-free summary safe to pass into Stage 2/3 prompts."""
        out: dict[str, Any] = {}
        if self.projects:
            out["projects"] = list(self.projects.values())[:50]
        if self.apis_by_project:
            out["apis_by_project"] = {
                str(pid): items[:MAX_APIS_RETURNED]
                for pid, items in self.apis_by_project.items()
            }
        if self.datasources_by_project:
            out["datasources_by_project"] = {
                str(pid): items
                for pid, items in self.datasources_by_project.items()
            }
        if self.operations_by_project:
            out["operations_by_project"] = {
                str(pid): items[:MAX_BANK_OPS_RETURNED]
                for pid, items in self.operations_by_project.items()
            }
        if self.variables_by_project:
            out["variables_by_project"] = {
                str(pid): items[:MAX_VARS_RETURNED]
                for pid, items in self.variables_by_project.items()
            }
        if self.api_details:
            out["api_details"] = {
                str(aid): detail for aid, detail in self.api_details.items()
            }
        return out


async def _load_visible_project(
    session: AsyncSession, user: User, project_id: int,
) -> tuple[Project | None, bool]:
    visible_id = await resolve_visible_project(session, user, project_id)
    if visible_id is None:
        return None, False
    project = await session.get(Project, visible_id)
    if project is None:
        return None, False
    writable = await can_write_project(session, project, user)
    return project, writable


def _extract_capture_vars(raw_rules: Any) -> list[dict[str, str]]:
    if not isinstance(raw_rules, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw_rules:
        if not isinstance(item, dict):
            continue
        var = item.get("var")
        if isinstance(var, str) and var.strip():
            scope = str(item.get("scope") or "global")
            out.append({"var": var.strip(), "scope": scope})
    return out


def _extract_step_op_ids(raw_steps: Any) -> list[int]:
    if not isinstance(raw_steps, list):
        return []
    out: list[int] = []
    for item in raw_steps:
        if isinstance(item, dict) and type(item.get("op_id")) is int:
            out.append(item["op_id"])
    return out


async def _run_list_projects(
    session: AsyncSession, user: User, args: dict[str, Any], snapshot: DiscoverySnapshot,
) -> dict[str, Any]:
    parsed = ListProjectsQuery.model_validate(args)
    raw = await list_projects_for_ai(
        session,
        user,
        ProjectListInput(search=parsed.query, limit=parsed.limit),
    )
    items = raw.get("items") or []
    for item in items:
        pid = item.get("id")
        if type(pid) is int:
            snapshot.projects[pid] = {
                "id": pid,
                "code": item.get("code"),
                "name": item.get("name"),
                "description": (item.get("description") or "")[:160],
            }
    return raw


async def _run_list_project_apis(
    session: AsyncSession, user: User, args: dict[str, Any], snapshot: DiscoverySnapshot,
) -> dict[str, Any]:
    parsed = ListProjectApisQuery.model_validate(args)
    project, writable = await _load_visible_project(session, user, parsed.project_id)
    if project is None:
        return {"items": [], "total": 0, "truncated": False, "not_found": True}
    if writable:
        snapshot.writable_project_ids.add(project.id)
    stmt = select(Api).where(Api.project_id == project.id)
    count_stmt = select(func.count()).select_from(Api).where(Api.project_id == project.id)
    if parsed.query:
        like = f"%{parsed.query}%"
        cond = or_(Api.name.ilike(like), Api.path.ilike(like), Api.method.ilike(like))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    total = int((await session.execute(count_stmt)).scalar_one() or 0)
    rows = (
        await session.execute(
            stmt.order_by(Api.sort_order.asc(), Api.id.asc()).limit(parsed.limit + 1)
        )
    ).scalars().all()
    truncated = len(rows) > parsed.limit
    items = [
        {
            "id": row.id,
            "method": row.method,
            "path": row.path,
            "name": row.name or f"{row.method} {row.path}",
            "directory_id": row.directory_id,
        }
        for row in rows[:parsed.limit]
    ]
    snapshot.apis_by_project[project.id] = items
    if writable:
        bucket = snapshot.writable_api_ids_by_project.setdefault(project.id, set())
        for item in items:
            bucket.add(item["id"])
    return {
        "project_id": project.id,
        "writable": writable,
        "items": items,
        "total": total,
        "truncated": truncated,
    }


async def _run_list_project_datasources(
    session: AsyncSession, user: User, args: dict[str, Any], snapshot: DiscoverySnapshot,
) -> dict[str, Any]:
    parsed = ListProjectScopedQuery.model_validate(args)
    project, writable = await _load_visible_project(session, user, parsed.project_id)
    if project is None:
        return {"items": [], "total": 0, "not_found": True}
    if writable:
        snapshot.writable_project_ids.add(project.id)
    rows = (
        await session.execute(
            select(DataSource)
            .where(DataSource.project_id == project.id)
            .order_by(DataSource.id.asc())
            .limit(50)
        )
    ).scalars().all()
    # 严禁暴露 host/port/username/password_enc 等凭据或内网拓扑信息。
    items = [
        {
            "id": row.id,
            "name": row.name,
            "db_type": row.db_type,
            "is_enabled": bool(row.is_enabled),
            "is_system_preset": row.preset_id is not None,
        }
        for row in rows
    ]
    snapshot.datasources_by_project[project.id] = items
    return {"project_id": project.id, "items": items, "total": len(items)}


async def _run_list_project_bank_operations(
    session: AsyncSession, user: User, args: dict[str, Any], snapshot: DiscoverySnapshot,
) -> dict[str, Any]:
    parsed = ListProjectScopedQuery.model_validate(args)
    project, writable = await _load_visible_project(session, user, parsed.project_id)
    if project is None:
        return {"items": [], "total": 0, "not_found": True}
    if writable:
        snapshot.writable_project_ids.add(project.id)
    rows = (
        await session.execute(
            select(BankOperation)
            .where(BankOperation.project_id == project.id)
            .order_by(BankOperation.id.asc())
            .limit(MAX_BANK_OPS_RETURNED)
        )
    ).scalars().all()
    items = [
        {
            "id": row.id,
            "name": row.name,
            "op_type": row.op_type,
            "datasource_id": row.datasource_id,
            "is_write": bool(getattr(row, "is_write", False)),
            "is_runtime_effect": is_runtime_effect_operation(row),
            "side_effects": list(operation_side_effects(row)),
            "capture_vars": _extract_capture_vars(getattr(row, "capture_rules", None)),
        }
        for row in rows
    ]
    snapshot.operations_by_project[project.id] = items
    return {"project_id": project.id, "items": items, "total": len(items)}


async def _run_list_project_variables(
    session: AsyncSession, user: User, args: dict[str, Any], snapshot: DiscoverySnapshot,
) -> dict[str, Any]:
    parsed = ListProjectScopedQuery.model_validate(args)
    project, writable = await _load_visible_project(session, user, parsed.project_id)
    if project is None:
        return {"items": [], "total": 0, "not_found": True}
    if writable:
        snapshot.writable_project_ids.add(project.id)
    rows = (
        await session.execute(
            select(BankVariable)
            .where(BankVariable.project_id == project.id)
            .order_by(BankVariable.id.asc())
            .limit(MAX_VARS_RETURNED)
        )
    ).scalars().all()
    # 严禁回传变量存储值（可能含令牌/凭据）。
    items = [
        {
            "id": row.id,
            "name": row.name,
            "scope": row.scope,
            "api_id": row.api_id,
        }
        for row in rows
    ]
    snapshot.variables_by_project[project.id] = items
    return {"project_id": project.id, "items": items, "total": len(items)}


async def _run_get_api_detail(
    session: AsyncSession,
    user: User,
    args: dict[str, Any],
    snapshot: DiscoverySnapshot,
    *,
    focus_example_id: int | None = None,
) -> dict[str, Any]:
    parsed = GetApiDetailQuery.model_validate(args)
    api = await session.get(Api, parsed.api_id)
    if api is None:
        return {"not_found": True}
    project, writable = await _load_visible_project(session, user, api.project_id)
    if project is None:
        return {"not_found": True}
    if writable:
        snapshot.writable_project_ids.add(project.id)
        snapshot.writable_api_ids_by_project.setdefault(project.id, set()).add(api.id)
    examples = (
        await session.execute(
            select(ApiExample)
            .where(ApiExample.api_id == api.id)
            .order_by(ApiExample.sort_order.asc(), ApiExample.id.asc())
            .limit(50)
        )
    ).scalars().all()
    effective_focus_example_id = (
        focus_example_id
        if focus_example_id is not None
        else (snapshot.focus_example_id if snapshot.focus_api_id == api.id else None)
    )
    lone_focus_id = (
        examples[0].id
        if effective_focus_example_id is None
        and snapshot.focus_api_id == api.id
        and snapshot.focus_example_id is None
        and len(examples) == 1
        else None
    )
    focus_token_budget = effective_focus_body_token_budget(
        snapshot.context_window, max_output_tokens=snapshot.max_output_tokens,
    )
    example_items: list[dict[str, Any]] = []
    other_body_count = 0
    for ex in examples:
        entry: dict[str, Any] = {
            "id": ex.id,
            "name": ex.name,
            "status_code": ex.status_code,
            "response_format": ex.response_format or "json",
            "is_default": bool(ex.is_default),
            "pre_step_op_ids": _extract_step_op_ids(ex.pre_steps),
        }
        raw_body = ex.response_body if isinstance(ex.response_body, str) else ""
        is_exact_focus = (
            effective_focus_example_id is not None and ex.id == effective_focus_example_id
        )
        is_focus_budget = (
            snapshot.focus_api_id == api.id
            and (is_exact_focus or (lone_focus_id is not None and ex.id == lone_focus_id))
        )
        if is_exact_focus:
            entry["is_current_page_example"] = True
        if is_focus_budget:
            body_tokens = estimate_tokens(raw_body)
            entry["response_body_tokens"] = body_tokens
            if body_tokens <= focus_token_budget:
                entry["response_body"] = raw_body
                entry["response_body_truncated"] = False
            else:
                entry["response_body_truncated"] = True
                entry["response_body_exceeds_context_window"] = True
                entry["context_window_tokens"] = snapshot.context_window
                if is_exact_focus or snapshot.context_window_overflow is None:
                    snapshot.context_window_overflow = {
                        "estimated_tokens": body_tokens,
                        "context_window": snapshot.context_window,
                        "api_id": api.id,
                        "example_id": ex.id,
                        "example_name": ex.name,
                    }
        elif raw_body:
            if (
                len(raw_body) <= MAX_OTHER_EXAMPLE_BODY_CHARS
                and other_body_count < MAX_OTHER_EXAMPLES_WITH_BODY
            ):
                entry["response_body"] = raw_body
                entry["response_body_truncated"] = False
                other_body_count += 1
            else:
                entry["response_body_truncated"] = True
                entry["response_body_chars"] = len(raw_body)
        example_items.append(entry)
    if writable:
        ex_bucket = snapshot.writable_example_to_api_by_project.setdefault(project.id, {})
        for ex in examples:
            ex_bucket[ex.id] = api.id
    detail = {
        "id": api.id,
        "project_id": api.project_id,
        "writable": writable,
        "method": api.method,
        "path": api.path,
        "name": api.name or f"{api.method} {api.path}",
        "match_type": api.match_type,
        "pre_step_op_ids": _extract_step_op_ids(api.pre_steps),
        "post_step_op_ids": _extract_step_op_ids(api.post_steps),
        "examples": example_items,
    }
    snapshot.api_details[api.id] = detail
    return detail


_HANDLERS = {
    "list_projects": _run_list_projects,
    "list_project_apis": _run_list_project_apis,
    "list_project_datasources": _run_list_project_datasources,
    "list_project_bank_operations": _run_list_project_bank_operations,
    "list_project_variables": _run_list_project_variables,
    "get_api_detail": _run_get_api_detail,
}


async def execute_discovery_queries(
    session: AsyncSession,
    user: User,
    raw_queries: Any,
    snapshot: DiscoverySnapshot,
) -> list[dict[str, Any]]:
    """Run up to ``MAX_QUERIES_PER_TURN`` read-only queries and record facts."""
    if not isinstance(raw_queries, list):
        return []
    batch_results: list[dict[str, Any]] = []
    for raw in raw_queries[:MAX_QUERIES_PER_TURN]:
        if snapshot.total_queries >= MAX_TOTAL_QUERIES:
            break
        if not isinstance(raw, dict):
            continue
        tool = raw.get("tool")
        args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
        if not isinstance(tool, str) or tool not in _HANDLERS:
            batch_results.append({
                "tool": str(tool or ""),
                "error": "unknown_discovery_tool",
            })
            continue
        snapshot.total_queries += 1
        try:
            result = await _HANDLERS[tool](session, user, args, snapshot)
        except ValidationError:
            result = {"error": "invalid_query_args"}
        record = {"tool": tool, "args": args, "result": result}
        snapshot.records.append(record)
        batch_results.append(record)
    return batch_results


async def seed_project_snapshot(
    session: AsyncSession,
    user: User,
    project_id: int | None,
    snapshot: DiscoverySnapshot,
    *,
    page_api_id: int | None = None,
    page_example_id: int | None = None,
    context_window: int | None = None,
    max_output_tokens: int | None = None,
) -> None:
    """Pre-populate non-secret datasources, APIs, and active page API/example for a visible project."""
    snapshot.context_window = effective_context_window(context_window)
    snapshot.max_output_tokens = max_output_tokens
    if type(project_id) is not int or project_id <= 0:
        return
    project, _writable = await _load_visible_project(session, user, project_id)
    if project is None:
        return
    await _run_list_project_datasources(
        session, user, {"project_id": project.id}, snapshot,
    )
    await _run_list_project_apis(
        session, user, {"project_id": project.id, "limit": MAX_APIS_RETURNED}, snapshot,
    )
    if type(page_api_id) is int and page_api_id > 0:
        # 严格校验页面 api_id 必须归属当前可见项目，防止跨项目伪造预读。
        owned_api_id = (
            await session.execute(
                select(Api.id).where(Api.id == page_api_id, Api.project_id == project.id)
            )
        ).scalar_one_or_none()
        if owned_api_id is not None:
            focus_ex = (
                page_example_id
                if type(page_example_id) is int and page_example_id > 0
                else None
            )
            snapshot.focus_api_id = owned_api_id
            snapshot.focus_example_id = focus_ex
            await _run_get_api_detail(
                session,
                user,
                {"api_id": owned_api_id},
                snapshot,
                focus_example_id=focus_ex,
            )
