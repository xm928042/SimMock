"""Contract tests for the AI Assistant V2 capability catalog."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.services.ai_assistant.v2.catalog import (
    CATALOG,
    _tool_name,
    capability_index,
    validate_catalog,
)
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.tools import build_registry


class _ReadInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target_id: int = Field(ge=1)


async def _execute(*, context, payload):
    return {"ok": True}


def test_catalog_matches_registry_and_permissions():
    registry = build_registry(None, None)
    validate_catalog(registry)  # 不抛错
    by_key = {(spec.capability, spec.action): spec for spec in CATALOG}
    assert by_key[("bank.operation", "create")].effect_class == "platform_db_write"
    assert by_key[("bank.operation", "create")].approval_mode == "per_action"
    assert all(
        spec.implementation_status in {"implemented", "manual_only", "rejected"}
        for spec in CATALOG
    )


@pytest.mark.parametrize(
    "effect_class",
    ["external_http", "external_sql_read", "external_sql_write", "file_write"],
)
def test_external_effect_cannot_be_auto(effect_class):
    with pytest.raises(ValueError, match="auto"):
        ToolDefinition(
            name="ghost.read",
            description="External effect must never be fully automatic.",
            input_model=_ReadInput,
            action="read",
            required_rbac="ghost.read",
            effect_class=effect_class,
            approval_mode="auto",
            executor=_execute,
        )


def test_validate_catalog_rejects_implemented_entry_without_tool():
    with pytest.raises(ValueError, match=r"bank\.operation\.create"):
        validate_catalog(ToolRegistry())


def test_validate_catalog_rejects_registered_tool_without_catalog_entry():
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="ghost.read",
        description="A read tool missing from the catalog.",
        input_model=_ReadInput,
        action="read",
        required_rbac="ghost.read",
        executor=_execute,
    ))
    with pytest.raises(ValueError, match=r"ghost\.read"):
        validate_catalog(registry)


def test_tool_definition_derives_approval_mode_from_existing_field():
    read_tool = ToolDefinition(
        name="ghost.read",
        description="Read-only tool.",
        input_model=_ReadInput,
        action="read",
        required_rbac="ghost.read",
        executor=_execute,
    )
    assert read_tool.approval_mode == "auto"

    write_tool = ToolDefinition(
        name="ghost.create",
        description="Platform write tool.",
        input_model=_ReadInput,
        action="create",
        required_rbac="ghost.create",
        capability="ghost",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        effect_class="platform_db_write",
        executor=_execute,
    )
    assert write_tool.approval_mode == "per_action"


def test_manual_and_rejected_tools_must_not_be_enabled():
    for approval_mode in ("manual", "rejected"):
        with pytest.raises(ValueError, match="disabled"):
            ToolDefinition(
                name="ghost.read",
                description="Manual tools never enter the AI tool surface.",
                input_model=_ReadInput,
                action="read",
                required_rbac="ghost.read",
                approval_mode=approval_mode,
                executor=_execute,
            )


def test_write_tool_defaults_to_platform_db_write():
    write_tool = ToolDefinition(
        name="ghost.create",
        description="Platform write tool without explicit effect class.",
        input_model=_ReadInput,
        action="create",
        required_rbac="ghost.create",
        capability="ghost",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        executor=_execute,
    )
    assert write_tool.effect_class == "platform_db_write"


def test_validate_catalog_rejects_effect_class_drift():
    from dataclasses import replace

    registry = build_registry(None, None)
    target = next(tool for tool in registry.all_tools() if tool.name == "project.create")
    drifted = replace(target, effect_class="external_sql_write")
    bad = ToolRegistry()
    for tool in registry.all_tools():
        bad.register(drifted if tool.name == target.name else tool)
    bad.freeze()
    with pytest.raises(ValueError, match="effect_class mismatch"):
        validate_catalog(bad)


def test_build_registry_fails_when_catalog_drifts(monkeypatch):
    """启动校验必须真的接在 build_registry 上，而不只是存在一个函数。"""
    from dataclasses import replace

    from app.services.ai_assistant.v2 import catalog as catalog_module
    from app.services.ai_assistant.v2 import tools as tools_module

    monkeypatch.setattr(tools_module, "_registry_catalog_checked", False)
    drifted = tuple(
        replace(spec, effect_class="external_sql_write")
        if (spec.capability, spec.action) == ("project", "create")
        else spec
        for spec in catalog_module.CATALOG
    )
    monkeypatch.setattr(catalog_module, "CATALOG", drifted)
    with pytest.raises(ValueError, match="effect_class mismatch"):
        build_registry(None, None)


def test_capability_index_shape():
    """只暴露 implemented 能力的紧凑索引，不把完整 input schema 塞给模型。"""
    index = capability_index()
    implemented = [
        spec for spec in CATALOG if spec.implementation_status == "implemented"
    ]

    assert len(index) == len(implemented)
    assert {
        (entry["name"], entry["action"]) for entry in index
    } == {
        (_tool_name(spec), spec.action) for spec in implemented
    }
    for entry in index:
        assert set(entry) == {"name", "action", "modes", "limits", "side_effects"}
        assert "input_schema" not in entry
        assert entry["limits"] == {}
