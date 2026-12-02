"""澄清项控件与依赖编排。

唯一真源是工具 ``input_model`` 的字段注解：控件形态按类型推导，字段名只用于
选择候选源与依赖关系。前端的 ``control`` / ``ready`` / ``blocked_by`` 全部来自
这里，不在前端或路由写第二份清单。
"""
from __future__ import annotations

import types
from dataclasses import dataclass
from typing import Literal, Union, get_args, get_origin

from app.services.ai_assistant.v2.contracts import StepOutputReference

#: 字段 -> 必须先有值的依赖字段。依赖按同一步骤的输入判定；``project_id``
#: 还可由任务级 project_id 或同一批答案满足。
CLARIFICATION_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "project_id": (),
    "api_id": ("project_id",),
    "example_id": ("project_id", "api_id"),
    "operation_id": ("project_id",),
    "var_id": ("project_id",),
    "asset_id": ("project_id",),
    "datasource_id": ("project_id",),
}

#: 依赖提示用的 i18n 键。前端只做 ``t(label_key)``，不维护字段中文名。
FIELD_LABEL_KEYS: dict[str, str] = {
    "project_id": "aiAssistant.form.project.id",
    "api_id": "aiAssistant.form.api.id",
    "example_id": "aiAssistant.form.example.id",
    "operation_id": "aiAssistant.form.bankOp.id",
    "var_id": "aiAssistant.form.variable.id",
    "asset_id": "aiAssistant.form.asset.id",
    "datasource_id": "aiAssistant.form.bankOp.datasource",
}

#: 服务端错误文案用的中文标签。与 FIELD_LABEL_KEYS 同表维护：新增 id 字段时
FIELD_LABELS_CN: dict[str, str] = {
    "project_id": "项目",
    "api_id": "接口",
    "example_id": "响应模板",
    "operation_id": "数据银行操作",
    "var_id": "变量",
    "asset_id": "资源",
    "datasource_id": "数据源",
}

#: 英文标签（随 ``pN_en`` 下发）。键集合必须与 FIELD_LABELS_CN 完全一致；
#: 缺键时调用方落 "field"，绝不把中文塞进英文模板。
FIELD_LABELS_EN: dict[str, str] = {
    "project_id": "project",
    "api_id": "API",
    "example_id": "response template",
    "operation_id": "bank operation",
    "var_id": "variable",
    "asset_id": "asset",
    "datasource_id": "data source",
}


@dataclass(frozen=True)
class DependencyLabels:
    """依赖错误的中英标签：构造点只从这里取值，不各自手拼。"""

    blocked_cn: str
    field_cn: str
    blocked_en: str
    field_en: str


def dependency_labels(blocked_field: str, field: str) -> DependencyLabels:
    """依赖错误的中英标签；英文缺映射时显式落 "field"，绝不回中文。"""
    return DependencyLabels(
        blocked_cn=FIELD_LABELS_CN.get(blocked_field, blocked_field),
        field_cn=FIELD_LABELS_CN.get(field, field),
        blocked_en=FIELD_LABELS_EN.get(blocked_field, "field"),
        field_en=FIELD_LABELS_EN.get(field, "field"),
    )

_UNION_ORIGINS = (Union, types.UnionType)


def literal_values(annotation: object) -> tuple[object, ...]:
    """Literal 注解的枚举值；``Literal | None`` 只取 Literal 分支。

    非 Literal 返回空元组。``None`` 不是合法选项，由调用方过滤；这里的
    判据只负责「哪些值能选」，不参与可空语义。
    """
    if get_origin(annotation) is Literal:
        return get_args(annotation)
    if get_origin(annotation) in _UNION_ORIGINS:
        values: list[object] = []
        for arg in get_args(annotation):
            if get_origin(arg) is Literal:
                values.extend(get_args(arg))
        return tuple(values)
    return ()


def control_for_annotation(annotation: object) -> str:
    """按字段注解返回控件形态：id / number / select / switch / text。

    ``int | StepOutputReference`` 是 id 字段（可给候选下拉，否则数字框）；
    单独 ``int`` 只可能是数字。``Literal``（含 ``Literal | None``）是 select；
    未知形态一律 text，宁可让用户输入也不猜。
    """
    origin = get_origin(annotation)
    if origin in _UNION_ORIGINS:
        args = tuple(arg for arg in get_args(annotation) if arg is not type(None))
        if int in args and StepOutputReference in args:
            return "id"
        if int in args:
            return "number"
        if any(get_origin(arg) is Literal for arg in args):
            return "select"
        return "text"
    if origin is Literal:
        return "select"
    if annotation is int:
        return "number"
    if annotation is bool:
        return "switch"
    return "text"


def _is_filled(value: object) -> bool:
    """依赖只看“有没有值”；空字符串与 None 都算未填。"""
    return value is not None and value != ""


def _int_or_none(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def resolve_int_value(
    value: object, completed_outputs: dict[str, dict] | None = None,
) -> int | None:
    """整数原值，或指向已完成步骤输出的 ``$ref`` 解析结果（只认整数）。"""
    direct = _int_or_none(value)
    if direct is not None:
        return direct
    if not isinstance(value, dict) or value.get("$ref") != "step_output":
        return None
    outputs = completed_outputs or {}
    step_id = value.get("step_id")
    if not isinstance(step_id, str) or step_id not in outputs:
        return None
    current: object = outputs[step_id]
    for segment in str(value.get("path") or "").lstrip("/").split("/"):
        if not segment:
            continue
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif (
            isinstance(current, list) and segment.isdigit()
            and int(segment) < len(current)
        ):
            current = current[int(segment)]
        else:
            return None
    return _int_or_none(current)


def resolve_project_id(
    *,
    task_project_id: int | None,
    step_inputs: dict[str, dict] | None,
    step_id: str | None,
    completed_outputs: dict[str, dict] | None = None,
) -> int | None:
    """澄清项的目标项目：就绪判定与候选查询共用这一个函数。

    解析顺序（设计 §4.2）：任务项目 → 本步骤输入整数 → 本步骤 ``$ref``
    解析（已完成步骤）→ 任务内任一步骤的整数项目。最后一层是任务级单项目
    假设：模板所属步骤通常没有 project_id 字段，不回退会让它永久未就绪。
    """
    direct = _int_or_none(task_project_id)
    if direct is not None:
        return direct
    inputs = step_inputs or {}
    step_input = inputs.get(step_id) if isinstance(step_id, str) else None
    resolved = resolve_int_value(
        (step_input or {}).get("project_id"), completed_outputs,
    )
    if resolved is not None:
        return resolved
    return first_project_id(inputs)


def dependency_blockers(
    field: str,
    *,
    step_id: str | None,
    step_inputs: dict[str, dict] | None,
    task_project_id: int | None,
    answered_fields: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
    completed_outputs: dict[str, dict] | None = None,
    available_fields: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> tuple[str, ...]:
    """返回该字段尚未满足的依赖字段名（按声明顺序）。

        ``answered_fields`` 是 ``(step_id, field)`` 集合：同一次提交里已答的字段
        也算满足，保证“一次填项目 + 数据源”能通过，而“单独填模板”不能。
        ``available_fields`` 是计划里**存在对应问题**的字段集合：只有存在可回答的
        依赖来源时才阻塞；没有任何来源（例如全局会话里模型只问了 api_id、却没问
        project_id）时不再把用户锁死，允许直接填数字 id，由注册表/执行器校验
        归属。

        项目是否已满足与候选查询同源：都调用 ``resolve_project_id``。若这里说
        “已就绪”而候选查询说“没有项目”，前端会看到一个不可用的空控件。
    """
    missing: list[str] = []
    inputs = step_inputs or {}
    step_input = inputs.get(step_id) if isinstance(step_id, str) else None
    project_answered = any(
        answered == "project_id" for _step, answered in answered_fields
    )
    known_project = resolve_project_id(
        task_project_id=task_project_id,
        step_inputs=inputs,
        step_id=step_id,
        completed_outputs=completed_outputs,
    )
    for dependency in CLARIFICATION_DEPENDENCIES.get(field, ()):
        if _is_filled((step_input or {}).get(dependency)):
            continue
        if dependency == "project_id" and (
            known_project is not None or project_answered
        ):
            continue
        if step_id is not None and (step_id, dependency) in answered_fields:
            continue
        if not _dependency_has_source(
            dependency,
            step_id=step_id,
            known_project=known_project,
            available_fields=available_fields,
        ):
            # 没有可回答的来源：依赖永远无法满足，不能阻塞提交/显示未就绪。
            continue
        missing.append(dependency)
    return tuple(missing)


def _dependency_has_source(
    dependency: str,
    *,
    step_id: str | None,
    known_project: int | None,
    available_fields: set[tuple[str, str]] | frozenset[tuple[str, str]],
) -> bool:
    """依赖是否有可回答来源：项目可由任务/步骤项目或项目问题提供，其余字段
    必须有同步骤的问题（或已在步骤输入里，调用方先判）。唯一判据，避免阻塞
    逻辑与死锁判定各写一份。"""
    if dependency == "project_id":
        return known_project is not None or any(
            field == "project_id" for _step, field in available_fields
        )
    return step_id is not None and (step_id, dependency) in available_fields


def first_project_id(step_inputs: dict[str, dict] | None) -> int | None:
    """任务内第一个整数 project_id（bool 不算）。"""
    for inputs in (step_inputs or {}).values():
        value = (inputs or {}).get("project_id")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _field_of(question: dict) -> str:
    field_path = question.get("field_path")
    if not isinstance(field_path, str) or not field_path.startswith("input."):
        return ""
    return field_path[len("input."):].split(".")[0]


def answerable_fields(questions: list[dict]) -> set[tuple[str, str]]:
    """计划里可由澄清问题回答的 ``(step_id, field)`` 集合。"""
    return {
        (question["step_id"], field)
        for question in questions
        if isinstance(question.get("step_id"), str)
        for field in (_field_of(question),)
        if field
    }


def unanswerable_required_fields(
    questions: list[dict],
    *,
    step_inputs: dict[str, dict] | None,
    task_project_id: int | None,
    completed_outputs: dict[str, dict] | None = None,
) -> tuple[str, ...]:
    """必答问题里依赖**没有任何来源**的字段路径（去重保序）。

    这类问题即使有 ``step_id + field_path`` 也无法回答：例如全局会话只问了
    ``api_id``，却没问 ``project_id``，步骤输入也没有项目。计划层据此不落库，
    回答端点据此放行直接填 id（执行器仍做归属校验），避免 H3 的第二种死任务。
    """
    available = answerable_fields(questions)
    deadlocked: list[str] = []
    for question in questions:
        if not question.get("required"):
            continue
        step_id = question.get("step_id")
        field_path = question.get("field_path")
        if not isinstance(step_id, str) or not isinstance(field_path, str):
            continue
        field = _field_of(question)
        if not field:
            continue
        step_input = (step_inputs or {}).get(step_id) or {}
        known_project = resolve_project_id(
            task_project_id=task_project_id,
            step_inputs=step_inputs,
            step_id=step_id,
            completed_outputs=completed_outputs,
        )
        for dependency in CLARIFICATION_DEPENDENCIES.get(field, ()):
            if _is_filled(step_input.get(dependency)):
                continue
            if _dependency_has_source(
                dependency,
                step_id=step_id,
                known_project=known_project,
                available_fields=available,
            ):
                continue
            deadlocked.append(field_path)
            break
    return tuple(dict.fromkeys(deadlocked))


def order_clarifications(
    questions: list[dict],
    *,
    step_inputs: dict[str, dict] | None = None,
    task_project_id: int | None = None,
    answered_fields: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
    completed_outputs: dict[str, dict] | None = None,
) -> list[dict]:
    """给每个澄清项附加 ``ready`` / ``blocked_by``，并按依赖层稳定排序。

    未就绪项照常下发（前端置灰并提示先填哪一层），不是删除：用户需要知道
    后面还有哪些问题，也能看到补答后的完整清单。
    """
    inputs = step_inputs or {}
    available = answerable_fields(questions)
    decorated: list[tuple[int, dict]] = []
    for index, question in enumerate(questions):
        field = _field_of(question)
        step_id = question.get("step_id")
        blocked = dependency_blockers(
            field,
            step_id=step_id if isinstance(step_id, str) else None,
            step_inputs=inputs,
            task_project_id=task_project_id,
            answered_fields=answered_fields,
            completed_outputs=completed_outputs,
            available_fields=available,
        )
        item = dict(question)
        item["ready"] = not blocked
        item["blocked_by"] = [FIELD_LABEL_KEYS.get(name, name) for name in blocked]
        decorated.append((len(CLARIFICATION_DEPENDENCIES.get(field, ())), index, item))
    decorated.sort(key=lambda entry: (entry[0], entry[1]))
    return [entry[2] for entry in decorated]
