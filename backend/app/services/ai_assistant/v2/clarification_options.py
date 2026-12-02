"""澄清候选资源：按项目写权限过滤，候选不是授权路径。

每个门都与现有入口同源：项目写权限走 ``deps.can_write_project``；接口/模板的
可见性叠加 ``context_bundle._visible_project_clause``（管理员跳过该副本，
否则非成员的私有项目会把管理员可写的候选拦掉）。
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import or_, select, true

from app.deps import can_write_project
from app.models.api import Api
from app.models.asset import Asset
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.v2.clarification_forms import (
    control_for_annotation,
    literal_values,
    order_clarifications,
    resolve_int_value,
    resolve_project_id,
)
from app.services.ai_assistant.v2.context_bundle import _visible_project_clause
from app.services.ai_assistant.v2.tool_forms import FormOption

MAX_OPTIONS = 200

OptionQuery = Callable[[Any, User, int], Awaitable[list[FormOption]]]


def _visibility(user: User):
    if getattr(user, "is_admin", False):
        return true()
    return _visible_project_clause(user)


async def project_options(session, user: User) -> list[FormOption]:
    """当前用户可写的项目：owner、非 viewer 成员、管理员全量。"""
    conditions = [Project.is_disabled.is_(False)]
    if not getattr(user, "is_admin", False):
        member_ids = select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id,
            ProjectMember.role != "viewer",
        )
        conditions.append(or_(
            Project.owner_id == user.id,
            Project.id.in_(member_ids),
        ))
    rows = (await session.execute(
        select(Project.id, Project.name, Project.code)
        .where(*conditions)
        .order_by(Project.id)
        .limit(MAX_OPTIONS)
    )).all()
    return [
        FormOption(value=row[0], label=f"{row[1]}（{row[2]}）")
        for row in rows
    ]


async def _api_options(session, user: User, project_id: int) -> list[FormOption]:
    rows = (await session.execute(
        select(Api.id, Api.method, Api.path)
        .join(Project, Api.project_id == Project.id)
        .where(Api.project_id == project_id, _visibility(user))
        .order_by(Api.id)
        .limit(MAX_OPTIONS)
    )).all()
    return [FormOption(value=row[0], label=f"{row[1]} {row[2]}") for row in rows]


async def _example_options(
    session, user: User, project_id: int, api_id: int | None = None,
) -> list[FormOption]:
    conditions = [Api.project_id == project_id, _visibility(user)]
    if api_id is not None:
        # 模板属于接口：已选 api_id 时只给该接口的模板，避免用户选中后
        # 在执行层被 example_not_in_api 拒绝。
        conditions.append(ApiExample.api_id == api_id)
    rows = (await session.execute(
        select(ApiExample.id, ApiExample.name, Api.method, Api.path)
        .join(Api, ApiExample.api_id == Api.id)
        .join(Project, Api.project_id == Project.id)
        .where(*conditions)
        .order_by(ApiExample.id)
        .limit(MAX_OPTIONS)
    )).all()
    return [
        FormOption(value=row[0], label=f"{row[2]} {row[3]} · {row[1]}")
        for row in rows
    ]


async def _operation_options(session, user: User, project_id: int) -> list[FormOption]:
    rows = (await session.execute(
        select(BankOperation.id, BankOperation.name)
        .where(BankOperation.project_id == project_id)
        .order_by(BankOperation.id)
        .limit(MAX_OPTIONS)
    )).all()
    return [FormOption(value=row[0], label=row[1]) for row in rows]


async def _variable_options(session, user: User, project_id: int) -> list[FormOption]:
    rows = (await session.execute(
        select(BankVariable.id, BankVariable.name, BankVariable.scope)
        .where(BankVariable.project_id == project_id)
        .order_by(BankVariable.id)
        .limit(MAX_OPTIONS)
    )).all()
    return [FormOption(value=row[0], label=f"{row[1]}（{row[2]}）") for row in rows]


async def _asset_options(session, user: User, project_id: int) -> list[FormOption]:
    rows = (await session.execute(
        select(Asset.id, Asset.name, Asset.kind)
        .where(Asset.project_id == project_id)
        .order_by(Asset.id)
        .limit(MAX_OPTIONS)
    )).all()
    return [FormOption(value=row[0], label=f"{row[1]}（{row[2]}）") for row in rows]


async def _datasource_options(session, user: User, project_id: int) -> list[FormOption]:
    rows = (await session.execute(
        select(DataSource.id, DataSource.name, DataSource.db_type)
        .where(
            DataSource.project_id == project_id,
            DataSource.is_enabled.is_(True),
        )
        .order_by(DataSource.id)
        .limit(MAX_OPTIONS)
    )).all()
    return [FormOption(value=row[0], label=f"{row[1]}（{row[2]}）") for row in rows]


_RESOURCE_QUERIES: dict[str, OptionQuery] = {
    "api_id": _api_options,
    "example_id": _example_options,
    "operation_id": _operation_options,
    "var_id": _variable_options,
    "asset_id": _asset_options,
    "datasource_id": _datasource_options,
}


async def resource_options(
    session, user: User, *, project_id: int, field: str,
    api_id: int | None = None,
) -> list[FormOption] | None:
    """项目内资源候选；无写权限、未知字段或项目不存在时返回 None。"""
    query = _RESOURCE_QUERIES.get(field)
    if query is None:
        return None
    project = await session.get(Project, project_id)
    if project is None or not await can_write_project(session, project, user):
        return None
    if field == "example_id":
        return await _example_options(session, user, project_id, api_id)
    return await query(session, user, project_id)


async def options_for_field(
    session, user: User, *, field: str,
    project_id: int | None, api_id: int | None = None,
) -> list[FormOption] | None:
    """按字段给候选：project_id 走可写项目；其余走目标项目内资源。"""
    if field == "project_id":
        return await project_options(session, user)
    if field not in _RESOURCE_QUERIES or project_id is None:
        return None
    return await resource_options(
        session, user, project_id=project_id, field=field, api_id=api_id,
    )


async def build_clarification_views(
    session, *, task, user: User, registry,
    step_inputs: dict[str, dict], tool_by_key: dict[str, str],
    step_outputs: dict[str, dict] | None = None,
    plan_json: dict | None = None,
) -> list[dict]:
    """给澄清项附加控件/候选/就绪状态；不修改落库的计划。

    ``plan_json`` 显式指定问题来源：初始计划传 ``task.plan_json``；重排
    提案的澄清必须从 ``proposed_plan_json`` 读，否则前端看到的仍是旧计划。

    ``control == "id"`` 时才查候选：能查到就 select，查不到（无项目、无权限、
    项目内无资源）降级 number——类型仍然合法，不会退回文本框死锁。
    目标项目由 ``resolve_project_id`` 统一解析，与就绪判定同源。
    """
    source = plan_json if plan_json is not None else (task.plan_json or {})
    questions = list(source.get("clarifications") or [])
    controls: dict[str, dict] = {}
    for question in questions:
        key = question.get("key")
        step_id = question.get("step_id")
        field_path = question.get("field_path")
        if not (
            isinstance(key, str) and isinstance(step_id, str)
            and isinstance(field_path, str)
        ):
            continue
        field = (
            field_path[len("input."):].split(".")[0]
            if field_path.startswith("input.") else ""
        )
        tool_name = tool_by_key.get(step_id)
        definition = registry.get(tool_name) if tool_name else None
        model_field = (
            definition.input_model.model_fields.get(field)
            if definition is not None else None
        )
        if model_field is None:
            continue
        control = control_for_annotation(model_field.annotation)
        if control == "select":
            # Literal 的枚举就是候选；``None`` 不是可选项（可空语义由字段
            # 默认值决定，不能在这里造一个空选项）。前端对空 options 的
            # select 有文本兜底，异常注解不会把问题卡死。
            controls[key] = {
                "control": "select",
                "options": [
                    {"value": value, "label": str(value)}
                    for value in literal_values(model_field.annotation)
                    if value is not None
                ],
            }
            continue
        if control != "id":
            controls[key] = {"control": control}
            continue
        step_input = step_inputs.get(step_id) or {}
        options = await options_for_field(
            session, user, field=field,
            project_id=resolve_project_id(
                task_project_id=task.project_id,
                step_inputs=step_inputs,
                step_id=step_id,
                completed_outputs=step_outputs,
            ),
            api_id=resolve_int_value(step_input.get("api_id"), step_outputs),
        )
        if options:
            controls[key] = {
                "control": "select",
                "options": [
                    {"value": option.value, "label": option.label}
                    for option in options
                ],
                "options_truncated": len(options) >= MAX_OPTIONS,
            }
        else:
            controls[key] = {"control": "number"}
    ordered = order_clarifications(
        questions, step_inputs=step_inputs, task_project_id=task.project_id,
        completed_outputs=step_outputs,
    )
    return [{**question, **controls.get(question.get("key"), {})} for question in ordered]
