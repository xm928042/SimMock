"""澄清问题指向 Literal 字段时，select 必须带枚举 options；非法值仍拒。"""
from __future__ import annotations

from typing import Literal

import pytest
from pydantic import ValidationError

from app.models.user import User
from app.routers.ai_assistant import _v2_task_response
from app.services.ai_assistant.v2.clarification_forms import control_for_annotation
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.tools import (
    ApiStepsUpdateInput,
    BankOperationCreateInput,
    BankVariableCreateInput,
    BankVariableUpdateInput,
)
from app.services.ai_assistant.v2.workflow import create_task


async def _user(session):
    user = User(username="literal-owner", password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


def _plan(*, tool: str, input: dict, field_path: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "goal": "测试 Literal 澄清", "summary": "测试 Literal 澄清",
        "steps": [{
            "step_id": "s1", "tool": tool, "title": "步骤",
            "input": input,
        }],
        "clarifications": [{
            "key": "literal", "prompt": "选一个合法值", "required": True,
            "step_id": "s1", "field_path": field_path,
        }],
    })


@pytest.mark.asyncio
async def test_pure_literal_clarification_gets_options(session):
    user = await _user(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(
            tool="bank_variable.create",
            input={"name": "time", "value": "1", "scope": "global"},
            field_path="input.scope",
        ),
        request_text="新增变量",
    )
    response = await _v2_task_response(session, task)
    item = response.clarifications[0]
    assert item["control"] == "select"
    assert [o["value"] for o in item["options"]] == ["global", "interface"]
    assert [o["label"] for o in item["options"]] == ["global", "interface"]


@pytest.mark.asyncio
async def test_optional_literal_clarification_gets_options_without_none(session):
    user = await _user(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(
            tool="bank_variable.update",
            input={"project_id": 1, "var_id": 1, "scope": "global"},
            field_path="input.scope",
        ),
        request_text="改变量",
    )
    response = await _v2_task_response(session, task)
    item = response.clarifications[0]
    assert item["control"] == "select"
    values = [o["value"] for o in item["options"]]
    assert values == ["global", "interface"]
    assert all(value is not None for value in values)


def test_control_for_annotation_real_literal_fields():
    assert control_for_annotation(
        BankOperationCreateInput.model_fields["apply_mode"].annotation,
    ) == "select"
    assert control_for_annotation(
        BankVariableCreateInput.model_fields["scope"].annotation,
    ) == "select"
    assert control_for_annotation(
        BankVariableUpdateInput.model_fields["scope"].annotation,
    ) == "select"
    assert control_for_annotation(
        ApiStepsUpdateInput.model_fields["target"].annotation,
    ) == "select"
    assert control_for_annotation(
        ApiStepsUpdateInput.model_fields["mode"].annotation,
    ) == "select"
    assert control_for_annotation(Literal["a", "b"] | None) == "select"


def test_illegal_literal_value_still_rejected():
    with pytest.raises(ValidationError):
        BankVariableUpdateInput(project_id=1, var_id=1, scope="bogus")