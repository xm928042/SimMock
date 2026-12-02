"""Contract tests for the V2 read-tool envelope and manifest side effects."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.tools import (
    READ_TOOL_MAX_ITEMS,
    ProjectListInput,
    build_registry,
    list_projects_for_ai,
)


class _ReadInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target_id: int = Field(ge=1)


async def _execute(*, context, payload):
    return {"ok": True}


async def _seed_user(session, username: str = "read-tools") -> User:
    user = User(username=username, password_hash="x", is_admin=False)
    session.add(user)
    await session.flush()
    return user


async def test_project_list_truncates_at_limit_with_n_plus_one(session):
    user = await _seed_user(session)
    for index in range(60):
        session.add(Project(
            code=f"read-{index:03}",
            name=f"read project {index}",
            owner_id=user.id,
        ))
    await session.flush()

    out = await list_projects_for_ai(session, user, ProjectListInput())

    assert READ_TOOL_MAX_ITEMS <= 50
    assert out["truncated"] is True
    assert out["total"] == 60
    assert len(out["items"]) == READ_TOOL_MAX_ITEMS


async def test_project_list_keeps_envelope_when_not_truncated(session):
    user = await _seed_user(session, "read-tools-small")
    for index in range(3):
        session.add(Project(
            code=f"small-{index:03}",
            name=f"small project {index}",
            owner_id=user.id,
        ))
    await session.flush()

    out = await list_projects_for_ai(session, user, ProjectListInput())

    assert out["truncated"] is False
    assert out["total"] == 3
    assert len(out["items"]) == 3


def test_model_manifest_exposes_side_effects():
    registry = build_registry(None, None)
    manifest = registry.model_manifest()
    assert manifest
    assert all(isinstance(item["side_effects"], list) for item in manifest)

    custom = ToolRegistry()
    custom.register(ToolDefinition(
        name="ghost.read",
        description="Read-only tool with declared side effects.",
        input_model=_ReadInput,
        action="read",
        required_rbac="ghost.read",
        side_effects=("read:projects",),
        executor=_execute,
    ))
    custom.freeze()
    assert custom.model_manifest()[0]["side_effects"] == ["read:projects"]
