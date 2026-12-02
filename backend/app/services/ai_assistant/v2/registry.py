"""Closed tool registry and schema validation for AI Assistant V2.

The registry describes capabilities. It is not an authorization boundary by itself:
the workflow executor must re-check account RBAC, project membership, grants and
per-step approval immediately before each write.
"""

from __future__ import annotations

import collections.abc
import inspect
import re
from dataclasses import dataclass, field
import types
import typing
from typing import Annotated, Any, Awaitable, Callable, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError
from pydantic.json_schema import WithJsonSchema

from app.services.ai_assistant.permissions import (
    ACTION_LABELS,
    UserAIPermissions,
    action_allowed,
)
from app.services.ai_assistant.v2.apply_mode import (
    PREFILL_TOOL_NAMES,
    prefill_resource_counts,
    prefill_resource_key,
)
from app.services.ai_assistant.v2.contracts import (
    StepOutputReference, TaskPlan, iter_step_output_references,
)
from app.services.ai_assistant.v2.enums import (
    AUTO_FORBIDDEN_EFFECT_CLASSES,
    EFFECT_CLASSES,
    PERMISSION_TIERS,
    EffectClass,
    PermissionTier,
)


def _disabled_reason(
    action: str, permissions: UserAIPermissions | None,
) -> str | None:
    """服务端权限唯一真源：None / 非快照一律全关；只读工具永不禁用。"""
    if action == "read":
        return None
    perms = permissions if isinstance(permissions, UserAIPermissions) else None
    if perms is not None and action_allowed(perms, action):  # type: ignore[arg-type]
        return None
    label = ACTION_LABELS[action]  # type: ignore[index]
    return f"DISABLED — user has not authorized this action ({action}: {label})"


ToolAction = Literal["read", "create", "update", "delete"]
GrantMode = Literal["none", "conversation_grant", "per_action"]
ApprovalMode = Literal["none", "per_step"]
ToolExecutor = Callable[..., Awaitable[dict[str, Any]]]
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}(?:\.[a-z][a-z0-9_]{0,63}){1,3}$")
_POLICY_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,119}$")


def _is_async_callable(value: Any) -> bool:
    """Accept coroutine functions and callable objects with async __call__."""
    return inspect.iscoroutinefunction(value) or inspect.iscoroutinefunction(
        getattr(value, "__call__", None)
    )


def _annotation_models_are_strict(
    annotation: Any,
    seen: set[type[BaseModel]],
) -> bool:
    """Require every nested Pydantic model in unions/containers to be strict."""
    # PEP 695 TypeAliasType carries its underlying annotation in __value__.
    # Unwrap aliases so a lax nested BaseModel cannot hide behind a type alias.
    alias_value = (
        annotation.__value__
        if isinstance(annotation, getattr(typing, "TypeAliasType", ()))
        else None
    )
    if alias_value is not None:
        return _annotation_models_are_strict(alias_value, seen)
    supertype = getattr(annotation, "__supertype__", None)
    if supertype is not None:
        return _annotation_models_are_strict(supertype, seen)
    bound = getattr(annotation, "__bound__", None)
    if bound is not None:
        return _annotation_models_are_strict(bound, seen)
    constraints = getattr(annotation, "__constraints__", ())
    if constraints:
        return all(
            _annotation_models_are_strict(choice, seen)
            for choice in constraints
        )
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return True
        seen.add(annotation)
        config = annotation.model_config
        if config.get("extra") != "forbid" or config.get("strict") is not True:
            return False
        return all(
            _annotation_models_are_strict(field.annotation, seen)
            for field in annotation.model_fields.values()
        )
    return all(_annotation_models_are_strict(arg, seen) for arg in get_args(annotation))


def _input_model_tree_is_strict(model: type[BaseModel]) -> bool:
    """Validate strict/no-extra policy recursively, not just on the root model."""
    return _annotation_models_are_strict(model, set())


def _input_key_to_model_field(model: type[BaseModel], key: str) -> str | None:
    """Resolve accepted input key names to Pydantic model attributes."""
    for name, field_info in model.model_fields.items():
        aliases = {name}
        if isinstance(field_info.alias, str):
            aliases.add(field_info.alias)
        validation_alias = field_info.validation_alias
        if isinstance(validation_alias, str):
            aliases.add(validation_alias)
        for choice in getattr(validation_alias, "choices", ()):
            if isinstance(choice, str):
                aliases.add(choice)
        if key in aliases:
            return name
    return None



def _annotation_field_path_exists(annotation: Any, segments: list[str]) -> bool:
    """Resolve a path through unions, containers and nested Pydantic models."""
    if not segments:
        return True
    if annotation is Any:
        # Any is a terminal value, not a recursively declared object schema.
        # A dynamic dict key may target that value, but must not invent
        # additional nested fields beneath it.
        return False
    alias_value = (
        annotation.__value__
        if isinstance(annotation, getattr(typing, "TypeAliasType", ()))
        else None
    )
    if alias_value is not None:
        return _annotation_field_path_exists(alias_value, segments)
    supertype = getattr(annotation, "__supertype__", None)
    if supertype is not None:
        return _annotation_field_path_exists(supertype, segments)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _model_field_path_exists(annotation, segments)
    if annotation is dict:
        # An unparameterized dict declares one dynamic key, not arbitrary
        # nested object paths.
        return len(segments) == 1

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        # Annotated wraps the actual value schema; metadata is not a field type.
        return bool(args) and _annotation_field_path_exists(args[0], segments)
    if origin in (dict, collections.abc.Mapping, collections.abc.MutableMapping):
        # The first remaining segment is a dynamic mapping key. Continue
        # through the declared value type rather than treating all descendants
        # as valid (dict[str, str] must not accept input.meta.owner.name).
        value_type = args[1] if len(args) > 1 else Any
        return _annotation_field_path_exists(value_type, segments[1:])
    if origin in (Union, types.UnionType):
        # A path is safe only when every possible union variant declares it.
        # Otherwise clarification validity depends on an unresolved runtime variant.
        variants = [arg for arg in args if arg is not type(None)]
        return bool(variants) and all(
            _annotation_field_path_exists(arg, segments)
            for arg in variants
        )
    if origin is tuple:
        # A variadic tuple has one element schema; a fixed tuple is safe only
        # when every position supports the same nested path. Treating a fixed
        # tuple like a union (any position) would accept paths that fail for
        # some runtime positions, e.g. tuple[int, User].
        if len(args) == 2 and args[1] is Ellipsis:
            return _annotation_field_path_exists(args[0], segments)
        return bool(args) and all(
            _annotation_field_path_exists(arg, segments)
            for arg in args
        )
    if origin in (
        list,
        set,
        frozenset,
        collections.abc.Sequence,
        collections.abc.MutableSequence,
        collections.abc.Iterable,
        collections.abc.Iterator,
        collections.abc.Generator,
        collections.abc.Collection,
        collections.abc.Set,
        collections.abc.MutableSet,
    ):
        # A collection path traverses its element schema. If the element is a
        # union, the union handler above requires the field in every variant.
        return bool(args) and _annotation_field_path_exists(args[0], segments)
    # Unknown generic wrappers (e.g. type[Model] or Callable[..., Model]) do
    # not imply that their type arguments are traversable object fields.
    return False


def _model_field_path_exists(
    model: type[BaseModel],
    segments: list[str],
) -> bool:
    """Resolve dot-separated field segments inside a Pydantic model."""
    if not segments:
        return True
    field_name = _input_key_to_model_field(model, segments[0])
    if field_name is None:
        return False
    if len(segments) == 1:
        return True
    annotation = model.model_fields[field_name].annotation
    return _annotation_field_path_exists(annotation, segments[1:])


def _input_field_path_exists(model: type[BaseModel], path: str) -> bool:
    """Resolve an input-prefixed clarification path against the tool schema."""
    if not path.startswith("input."):
        return False
    return _model_field_path_exists(model, path[len("input.") :].split("."))


def _has_untyped_step_output_reference(raw: Any, validated: Any) -> bool:
    """Reject ref-shaped dictionaries unless schema validation produced the typed ref."""
    if isinstance(raw, dict):
        if "$ref" in raw:
            return not isinstance(validated, StepOutputReference)
        if isinstance(validated, BaseModel):
            for key, child in raw.items():
                field_name = _input_key_to_model_field(type(validated), key)
                if field_name is None:
                    return True
                parsed_child = getattr(validated, field_name)
                if _has_untyped_step_output_reference(child, parsed_child):
                    return True
            return False
        if isinstance(validated, dict):
            return any(
                _has_untyped_step_output_reference(child, validated.get(key))
                for key, child in raw.items()
            )
        return any(_has_untyped_step_output_reference(child, None) for child in raw.values())
    if isinstance(raw, list):
        if not isinstance(validated, list) or len(raw) != len(validated):
            return any(_has_untyped_step_output_reference(child, None) for child in raw)
        return any(
            _has_untyped_step_output_reference(child, parsed_child)
            for child, parsed_child in zip(raw, validated, strict=True)
        )
    return False


# API 引用键：
# - api_id / upstream_api_id：直接指 API 表；
# - example_id：指示例表，但示例属于接口——先解析回 api_id 再比对，
#   调用方经 example_to_api 映射传入（由查库方构建，registry 不查库）。
_API_REF_KEYS = frozenset({"api_id", "upstream_api_id", "example_id"})

# 用户可见的错误文案只说“引用了什么”，不暴露 step_id / 输入字段名 / 数据库 id。
# 动态文案（含引用类型词）仍由 diagnostics.py 判为 dynamic，无需建 i18n 键。
_API_REF_LABELS = {
    "api_id": "接口",
    "upstream_api_id": "上游接口",
    "example_id": "响应模板",
}


_API_REF_REMEDY = {
    "api_id": "该接口",
    "upstream_api_id": "该上游接口",
    "example_id": "该响应模板所属的接口",
}


def api_ref_message(key: str) -> str:
    """上下文外引用 issue 的用户文案：只描述引用类型，不带 step/id。"""
    label = _API_REF_LABELS.get(key, "接口")
    remedy = _API_REF_REMEDY.get(key, "该接口")
    return (
        f"这一步引用的{label}不在当前上下文范围内；"
        f"请改用前面步骤的输出引用，或先把{remedy}加入上下文。"
    )


def user_facing_api_ref_message(
    persisted: str | None, ref_key: str | None = None,
) -> str:
    """把持久化文案归一成用户可读的一行（存量兼容）。

        之前落库的 message 带 ``步骤“<step_id>”的 <key>=<id>``；
        任务卡会原样回放。新文案以「这一步引用的」开头，直接复用；旧文案
        优先用结构化 ``error_detail.path[0]`` 还原引用类型（空/截断文案也可靠），
        拿不到才解析旧字符串。匹配顺序必须最长/最具体优先：
        ``api_id=`` 是 ``upstream_api_id=`` 的子串。
    """
    if persisted and persisted.startswith("这一步引用的"):
        return persisted
    if ref_key in _API_REF_LABELS:
        return api_ref_message(ref_key)
    source = persisted or ""
    for key in ("upstream_api_id", "example_id", "api_id"):
        if f"{key}=" in source:
            return api_ref_message(key)
    return api_ref_message("api_id")

# typed $ref 的实体契约：输入字段名声明它要的是哪种实体 id，
# 目标步骤的 `/id` 是它「自己」那种实体。两边不一致 = 把项目 id 当接口 id 用。
_TYPED_REF_ENTITY: dict[str, str] = {
    "api_id": "api",
    "upstream_api_id": "api",
    "example_id": "example",
    "project_id": "project",
    "asset_id": "asset",
    "datasource_id": "datasource",
    "var_id": "variable",
    "op_ids": "operation",
}
_TOOL_OWN_ENTITY: dict[str, str] = {
    "project.create": "project",
    "project.update": "project",
    "api.create": "api",
    "api.update": "api",
    "api_example.create": "example",
    "api_example.update": "example",
    "asset.create": "asset",
    "asset.update": "asset",
    "bank_operation.create": "operation",
    "bank_variable.create": "variable",
    "bank_variable.update": "variable",
}
# 目标输出的其它字段也能携带真实实体 id（api_example.create 的 api_id 等）。
_OUTPUT_FIELD_ENTITY: dict[str, str] = {
    "/api_id": "api",
    "/example_id": "example",
    "/project_id": "project",
    "/asset_id": "asset",
    "/datasource_id": "datasource",
    "/var_id": "variable",
    "/op_ids": "operation",
}


FOLLOWUP_API_TOOLS = frozenset({"api_example.create", "api.update"})


def _iter_api_refs(value: Any, *, top_level: bool = True):
    """全树遍历步骤输入，产出 (key, literal_value, top_level)；跳过 $ref。"""
    if isinstance(value, dict):
        if "$ref" in value:
            return
        for key, child in value.items():
            if key in _API_REF_KEYS and isinstance(child, int) and not isinstance(child, bool):
                yield key, child, top_level
            yield from _iter_api_refs(child, top_level=False)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_api_refs(child, top_level=False)


def _api_reference_guard(
    plan: TaskPlan,
    allowed_api_ids: set[int],
    example_to_api: dict[int, int] | None = None,
    allowed_example_ids: set[int] | None = None,
    *,
    followup_api_id: int | None = None,
    try_send_allowed_api_ids: set[int] | None = None,
) -> list[ToolValidationIssue]:
    """上下文外 API 引用守卫：字面量 id 不在白名单 → blocking error。

    ``example_id`` 字面量先看 ``allowed_example_ids``（本会话创建、可撤回的
    模板），再经 ``example_to_api`` 解析回 api id 比对：示例属于接口，放行
    一个上下文外的示例 = 放行该接口本身。直接放行模板 id 而不放大其父接口
    的 api 权限：撤回模板不应顺带允许删除未创建的旧接口。

    ``try_send_allowed_api_ids`` 仅对 ``api.try_send`` 的顶层 ``api_id`` 放行
    当前项目可见接口（不改变任何写接口工具的严格上下文边界）。
    """
    issues: list[ToolValidationIssue] = []
    mapping = example_to_api or {}
    allowed_examples = allowed_example_ids or set()
    for step in plan.steps:
        for key, value, top_level in _iter_api_refs(step.input):
            if (
                top_level and key == "api_id"
                and step.tool in FOLLOWUP_API_TOOLS
                and type(followup_api_id) is int and followup_api_id > 0
                and value == followup_api_id
            ):
                continue
            if (
                top_level and key == "api_id"
                and step.tool == "api.try_send"
                and try_send_allowed_api_ids is not None
                and value in try_send_allowed_api_ids
            ):
                continue
            if key == "example_id":
                if value in allowed_examples:
                    continue
                resolved = mapping.get(value)
                if resolved is not None and resolved in allowed_api_ids:
                    continue
            elif value in allowed_api_ids:
                continue
            issues.append(ToolValidationIssue(
                step_id=step.step_id,
                code="api_reference_outside_context",
                path=(key,),
                message=api_ref_message(key),
            ))
    return issues


def _iter_typed_refs(value: Any, path: tuple[str | int, ...] = ()):
    """产出 (key, ref, path)：key 是声明实体类型的输入字段名。

    只下钻普通 dict/list；遇到 `$ref` 节点就停，避免把 step_id/path 当输入。
    键的值可以是 dict（单引用，如 upstream_api_id）或 list（多引用，如
    op_ids）——漏掉 list 形态会让该键成为死键，错误实体静默放行。
    """
    if isinstance(value, dict):
        if value.get("$ref") == "step_output":
            return
        for key, child in value.items():
            if key not in _TYPED_REF_ENTITY:
                yield from _iter_typed_refs(child, path + (key,))
                continue
            if isinstance(child, dict) and child.get("$ref") == "step_output":
                yield key, child, path + (key,)
            elif isinstance(child, list):
                for index, item in enumerate(child):
                    if isinstance(item, dict) and item.get("$ref") == "step_output":
                        yield key, item, path + (key, index)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _iter_typed_refs(child, path + (index,))


def typed_ref_step_issues(
    step_id: str,
    tool: str,
    step_input: Any,
    target_tools: dict[str, str],
    *,
    prefix: tuple[str | int, ...] = (),
) -> list[ToolValidationIssue]:
    """校验 `$ref` 指向的步骤真的产出该字段所代表的实体 id。

    `output_fields` 只能证明目标步骤会返回同名顶层字段：`project.create`
    也有 `id`，但把项目 id 绑给 `upstream_api_id`（或 `api_id`）会在执行期
    静默指向同 id 的另一个接口。实体类型由输入字段名决定；目标步骤的
    `/id` 是它自己那种实体，其它输出字段（`/api_id` 等）按字段名判断。
    未知工具（未声明该实体）不做静态判断。
    """
    issues: list[ToolValidationIssue] = []
    for key, ref, path in _iter_typed_refs(step_input):
        target_key = ref.get("step_id")
        target_tool = target_tools.get(target_key) if isinstance(target_key, str) else None
        if target_tool is None:
            continue  # 目标缺失由既有 ref 校验报，避免重复诊断
        ref_path = ref.get("path")
        if ref_path == "/id":
            actual = _TOOL_OWN_ENTITY.get(target_tool)
        elif isinstance(ref_path, str):
            actual = _OUTPUT_FIELD_ENTITY.get(ref_path)
        else:
            actual = None
        if actual is None:
            continue
        expected = _TYPED_REF_ENTITY[key]
        if actual != expected:
            issues.append(ToolValidationIssue(
                step_id=step_id,
                code="step_ref_wrong_entity",
                path=prefix + path,
                message=f"{key} 必须引用产出 {expected} id 的步骤。",
                detail=(
                    f"{key} expects a {expected} id; target step uses "
                    f"{target_tool} and {ref_path!r} carries a {actual} id"
                ),
            ))
    # 字面量上游 id + 正文 marker：模型会从 marker 还原 pattern，绕过
    # 「计划期禁止字面量上游引用」；两者必须同时声明为 typed 或都不用。
    if tool == "api_example.create" and isinstance(step_input, dict):
        upstream = step_input.get("upstream_api_id")
        body = step_input.get("response_body")
        if (
            isinstance(upstream, int)
            and not isinstance(upstream, bool)
            and isinstance(body, str)
            and "__step_output__" in body
        ):
            issues.append(ToolValidationIssue(
                step_id=step_id,
                code="literal_upstream_with_step_marker",
                path=prefix + ("upstream_api_id",),
                message="上游 id 为字面量时，正文不能包含步骤输出占位符。",
                detail=(
                    "upstream_api_id is a literal int but response_body "
                    "contains a step-output marker; use a typed reference."
                ),
            ))
    return issues


def typed_ref_target_issues(plan: TaskPlan) -> list[ToolValidationIssue]:
    """计划级入口：对每个步骤复用同一个实体契约检查。"""
    tools = {step.step_id: step.tool for step in plan.steps}
    issues: list[ToolValidationIssue] = []
    for step in plan.steps:
        issues.extend(typed_ref_step_issues(step.step_id, step.tool, step.input, tools))
    return issues


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_model: type[BaseModel]
    action: ToolAction
    required_rbac: str
    schema_version: str = "1"
    capability: str | None = None
    grant_mode: GrantMode = "none"
    grant_action: Literal["create", "update"] | None = None
    approval: ApprovalMode = "none"
    # catalog 的运行时授权档；None 时按既有 approval 推导（per_step→per_action，
    # 否则 auto），二者必须同口径。external/file_write 不得为 auto。
    effect_class: EffectClass = "none"
    approval_mode: PermissionTier | None = None
    requires_project: bool = False
    idempotent: bool = True
    enabled: bool = True
    # 初始规划是否向模型暴露。起 update 三兄弟对初始规划开放
    # （「改 X」类请求必须一开始就有对应工具）；删除两兄弟维持仅重排暴露：
    # 初始计划带删除体验与安全都差，走重排评估才给。
    enabled_for_initial_plan: bool = True
    # 删除工具没有通用 executor：执行必须带 task/step 上下文（C7 票据、
    # 审批时的影响摘要），由 workflow 调 delete_tools.execute_delete_step。
    requires_impact: bool = False
    # 执行器实际返回的顶层字段。$ref 的 path 只能指向这里声明的字段：
    # 计划校验与执行前预解析都靠它，别让模型引用一个永远不会出现的值。
    output_fields: tuple[str, ...] = ()
    # 只读工具可声明其读取面（例如 read:projects），供 manifest/审批卡展示；
    # 写工具的副作用由 effect_class 表达，side_effects 只做人类可读补充。
    side_effects: tuple[str, ...] = ()
    executor: ToolExecutor | None = field(default=None, repr=False, compare=False)

    @property
    def available(self) -> bool:
        # requires_impact 的工具走专门的执行入口（delete_tools），不需要
        # 通用 executor；但仍必须是 enabled 且由 workflow 明确调度。
        return self.enabled and (self.executor is not None or self.requires_impact)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.name, str)
            or len(self.name) > 120
            or not _TOOL_NAME.fullmatch(self.name)
            or self.name.split(".", 1)[0] in {"exec", "shell", "python", "sql", "system"}
        ):
            raise ValueError("tool name must be a valid namespaced identifier")
        if (
            not isinstance(self.description, str)
            or not self.description.strip()
            or len(self.description) > 1000
        ):
            raise ValueError("tool description is required and must be at most 1000 characters")
        if not isinstance(self.input_model, type) or not issubclass(self.input_model, BaseModel):
            raise TypeError("input_model must be a Pydantic model")
        if not _input_model_tree_is_strict(self.input_model):
            raise ValueError(
                "tool input model trees must be strict and forbid extra fields"
            )
        if self.executor is not None and not _is_async_callable(self.executor):
            raise TypeError("executor must be async-callable when provided")
        if self.schema_version != "1":
            raise ValueError("unsupported tool schema_version")
        if self.action not in ("read", "create", "update", "delete"):
            raise ValueError("unsupported tool action")
        if self.grant_mode not in ("none", "conversation_grant", "per_action"):
            raise ValueError("unsupported grant mode")
        if self.approval not in ("none", "per_step"):
            raise ValueError("unsupported approval mode")
        if self.effect_class not in EFFECT_CLASSES:
            raise ValueError("unsupported effect class")
        if self.approval_mode is None:
            object.__setattr__(
                self,
                "approval_mode",
                "per_action" if self.approval == "per_step" else "auto",
            )
        elif self.approval_mode not in PERMISSION_TIERS:
            raise ValueError("unsupported approval mode")
        if self.approval_mode in ("manual", "rejected") and self.enabled:
            raise ValueError("manual and rejected tools must be disabled")
        if self.approval_mode == "per_action" and self.approval != "per_step":
            raise ValueError("per_action approval requires per-step approval")
        if self.approval_mode == "auto" and self.approval != "none":
            raise ValueError("auto approval requires no per-step approval")
        if (
            self.effect_class in AUTO_FORBIDDEN_EFFECT_CLASSES
            and self.approval_mode == "auto"
        ):
            raise ValueError(
                f"effect class {self.effect_class} must not use auto approval"
            )
        # 写入工具缺省就是平台写；外部效果必须显式声明，避免新工具默认漏账。
        # read 工具允许声明 external_sql_read（只读外部查询仍要入账）。
        if self.action != "read" and self.effect_class == "none":
            object.__setattr__(self, "effect_class", "platform_db_write")
        if (
            not isinstance(self.required_rbac, str)
            or not _POLICY_KEY.fullmatch(self.required_rbac)
        ):
            raise ValueError("every tool must declare a valid required_rbac key")
        if any(
            not isinstance(value, bool)
            for value in (self.requires_project, self.idempotent, self.enabled)
        ):
            raise ValueError("requires_project, idempotent and enabled must be booleans")
        if (
            not isinstance(self.side_effects, tuple)
            or any(
                not isinstance(value, str) or not value
                for value in self.side_effects
            )
        ):
            raise ValueError("side_effects must be a tuple of non-empty strings")

        if self.action == "read":
            if (
                self.grant_mode != "none"
                or self.approval != "none"
                or self.capability is not None
                or self.grant_action is not None
            ):
                raise ValueError("read tools cannot request write grants or approval")
            return

        if self.approval != "per_step":
            raise ValueError("write tools must require per-step user approval")
        if self.action == "delete":
            if (
                self.grant_mode != "per_action"
                or not isinstance(self.capability, str)
                or not _POLICY_KEY.fullmatch(self.capability)
                or self.grant_action is not None
            ):
                raise ValueError("delete tools require per-action approval, never a grant")
            return

        if (
            self.grant_mode != "conversation_grant"
            or not isinstance(self.capability, str)
            or not _POLICY_KEY.fullmatch(self.capability)
            or self.grant_action != self.action
        ):
            raise ValueError(
                "create/update tools require a matching conversation grant"
            )


def _prefill_block_detail(
    step: Any,
    counts: dict[tuple[str, int], int],
    referenced_step_ids: set[str],
) -> str | None:
    """prefill 的硬约束；返回 None 表示允许。

        计划期由 ``normalize_apply_modes`` 改写成 direct 是允许的；这里只拦
        **模型自己申报 prefill** 且形状不成立的计划，让现有 repair 轮把原因
        反馈给模型，绝不静默把已申报的 prefill 当 direct 执行。
    """
    if step.tool not in PREFILL_TOOL_NAMES:
        return "该工具不在 prefill 白名单内"
    if step.step_id in referenced_step_ids:
        return "prefill 步骤的输出被后续步骤以 $ref 依赖"
    key = prefill_resource_key(step.tool, step.input)
    if key is None:
        # 与 normalize_apply_modes 同口径（判据源唯一：prefill_resource_key）：
        # 拿不到正整数目标 id 就无法判断是否与其他步骤共享表单，fail-closed。
        return "无法判定目标资源，不能预填"
    if counts.get(key, 0) > 1:
        return "同一资源有多个写步骤，逐条代填会互相覆盖"
    return None


@dataclass(frozen=True)
class ToolValidationIssue:
    step_id: str
    code: str
    path: tuple[str | int, ...] = ()
    message: str = ""
    # 引擎给出的具体原因（例如 Pydantic 契约冲突）。与 message 分开存：
    # message 是这个 code 的稳定文案（i18n 目录按它建键），动态半不能混进去，
    # 否则诊断码清单会把整条判成 dynamic，英文界面反而退回中文。
    detail: str = ""
    severity: Literal["clarification", "error"] = "error"

    @property
    def full_message(self) -> str:
        """给用户/模型看的完整原因：稳定文案 + 本次细节。"""
        return f"{self.message} {self.detail}".strip()


@dataclass(frozen=True)
class PlanReview:
    issues: tuple[ToolValidationIssue, ...] = ()
    required_approval_steps: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return not self.issues

    @property
    def needs_clarification(self) -> bool:
        return any(issue.severity == "clarification" for issue in self.issues)

    @property
    def blocking_errors(self) -> tuple[ToolValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")


def _derived_field_title(name: str) -> str:
    """Pydantic's auto title for a field name (see ``get_title_from_name``)."""
    return name.title().replace("_", " ")


def _strip_derived_schema_titles(
    model: type[BaseModel], schema: dict[str, Any],
) -> dict[str, Any]:
    """Drop only Pydantic-derived display titles from a tool input schema.

    ``model_json_schema()`` adds a title for the root model and for each
    property based on its name. The tool name and property key already carry
    that information, so these titles are prompt-only noise. Explicit
    ``model_config(title=...)`` / ``Field(title=...)`` are semantic and stay.
    ``$defs`` (including its nested titles), ``default``/``examples`` payloads
    and a property literally named ``title`` are deliberately untouched.
    """
    config = model.model_config
    model_extra = config.get("json_schema_extra")
    custom_root_title = (
        config.get("title") is not None
        or config.get("model_title_generator") is not None
        or (isinstance(model_extra, dict) and "title" in model_extra)
        or callable(model_extra)
    )
    if not custom_root_title and len(schema) > 1:
        schema.pop("title", None)
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return schema
    fields_by_key: dict[str, Any] = {}
    for field_name, field_info in model.model_fields.items():
        fields_by_key[field_name] = field_info
        if isinstance(field_info.alias, str):
            fields_by_key[field_info.alias] = field_info
        validation_alias = field_info.validation_alias
        if isinstance(validation_alias, str):
            fields_by_key[validation_alias] = field_info
        for choice in getattr(validation_alias, "choices", ()):
            if isinstance(choice, str):
                fields_by_key[choice] = field_info
    for key, property_schema in properties.items():
        if (
            key == "title"
            or not isinstance(property_schema, dict)
            or len(property_schema) <= 1
        ):
            continue
        field_info = fields_by_key.get(key)
        if field_info is None or field_info.title is not None:
            continue
        field_extra = field_info.json_schema_extra
        if isinstance(field_extra, dict) and "title" in field_extra:
            continue
        if callable(field_extra):
            continue
        custom_metadata_title = any(
            isinstance(meta, WithJsonSchema)
            and (
                not isinstance(getattr(meta, "json_schema", None), dict)
                or "title" in getattr(meta, "json_schema", {})
            )
            for meta in field_info.metadata
        )
        if custom_metadata_title:
            continue
        if property_schema.get("title") == _derived_field_title(key):
            property_schema.pop("title")
    return schema


class ToolRegistry:
    """An explicit allow-list of tools that are wired and safe to expose to a model."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._frozen = False

    def register(self, tool: ToolDefinition) -> None:
        if self._frozen:
            raise RuntimeError("tool registry is frozen")
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def freeze(self) -> "ToolRegistry":
        self._frozen = True
        return self

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def available(self) -> tuple[ToolDefinition, ...]:
        return tuple(tool for tool in self._tools.values() if tool.available)

    def all_tools(self) -> tuple[ToolDefinition, ...]:
        """Return every registered descriptor, including disabled ones.

        Catalog validation must see disabled/manual descriptors too;
        ``available()`` intentionally hides them from the model manifest.
        """
        return tuple(self._tools.values())

    def model_manifest(
        self, *, include_replan_only: bool = False,
        permissions: UserAIPermissions | None = None,
    ) -> list[dict[str, Any]]:
        """Return only wired tools; unimplemented descriptors are never advertised.

        ``include_replan_only=True`` also exposes compensation tools that must
        not appear in the initial planner (they edit resources that already
        exist); only the rejection-driven replan prompt asks for it.
        """
        if not self._frozen:
            raise RuntimeError("tool registry must be frozen before publication")
        result: list[dict[str, Any]] = []
        for tool in self.available():
            if not include_replan_only and not tool.enabled_for_initial_plan:
                continue
            result.append({
                "name": tool.name,
                "description": tool.description,
                "schema_version": tool.schema_version,
                "input_schema": _strip_derived_schema_titles(
                    tool.input_model, tool.input_model.model_json_schema(),
                ),
                "action": tool.action,
                "requires_project": tool.requires_project,
                "approval": tool.approval,
                "side_effects": list(tool.side_effects),
                # 不隐藏禁用工具：混合请求仍需让模型申报 denied_actions。
                "disabled_reason": _disabled_reason(tool.action, permissions),
            })
        return result

    def review(
        self,
        plan: TaskPlan,
        *,
        allowed_api_ids: set[int] | None = None,
        example_to_api: dict[int, int] | None = None,
        allowed_example_ids: set[int] | None = None,
        followup_api_id: int | None = None,
        try_send_allowed_api_ids: set[int] | None = None,
    ) -> PlanReview:
        """Validate tool allow-list and input schemas without executing anything.

                ``allowed_api_ids``：本次上下文 bundle 产出的合法
                API id 集合。启用后（非 None）全树遍历每个步骤输入，收集字面量
                API 引用键——``api_id``、``upstream_api_id``、嵌套任意位置的
                ``example_id``（先看 ``allowed_example_ids``，再经 ``example_to_api``
                查库解析回 api 比对）——值不在集合且不是 step-output 引用形态即
                blocking error。模型拿不到的 id 就是不该用的 id：防「凭空编一个
                接口 id 绕过上下文边界」。
        """
        if not self._frozen:
            raise RuntimeError("tool registry must be frozen before plan review")
        # Pydantic assignment validation does not intercept in-place mutation of
        # nested lists/dicts. Revalidate a detached snapshot so a plan changed
        # after parsing cannot bypass graph/reference/clarification invariants.
        try:
            plan = TaskPlan.model_validate(
                plan.model_dump(mode="python", by_alias=True)
            )
        except (ValidationError, ValueError, TypeError):
            return PlanReview(issues=(
                ToolValidationIssue(
                    step_id="__task__",
                    code="invalid_plan_state",
                    message="任务计划在审查前发生了无效修改。",
                ),
            ))
        issues: list[ToolValidationIssue] = []
        approvals: list[str] = []

        if allowed_api_ids is not None:
            issues.extend(_api_reference_guard(
                plan, allowed_api_ids, example_to_api, allowed_example_ids,
                followup_api_id=followup_api_id,
                try_send_allowed_api_ids=try_send_allowed_api_ids,
            ))
        issues.extend(typed_ref_target_issues(plan))

        if plan.is_empty:
            issues.append(ToolValidationIssue(
                step_id="__task__",
                code="empty_plan",
                message="计划没有可执行步骤或待回答的必填问题。",
            ))
        steps_by_id = {step.step_id: step for step in plan.steps}
        prefill_counts = prefill_resource_counts(
            (step.tool, step.input) for step in plan.steps
        )
        referenced_step_ids = {
            ref.step_id
            for step in plan.steps
            for ref in iter_step_output_references(step.input)
        }
        for question in plan.clarifications:
            if question.field_path is not None and question.step_id is not None:
                target_step = steps_by_id[question.step_id]
                target_tool = self.get(target_step.tool)
                if (
                    target_tool is not None
                    and not _input_field_path_exists(
                        target_tool.input_model,
                        question.field_path,
                    )
                ):
                    issues.append(ToolValidationIssue(
                        step_id=question.step_id,
                        code="invalid_clarification_field",
                        message="澄清字段未在目标工具的输入结构中定义。",
                    ))
            if question.required:
                issues.append(ToolValidationIssue(
                    step_id=question.step_id or "__task__",
                    code="required_clarification",
                    message="计划中有尚未回答的必填问题。",
                    severity="clarification",
                ))

        for step in plan.steps:
            tool = self.get(step.tool)
            if tool is None:
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="unknown_tool",
                    message="计划引用了未注册的工具。",
                ))
                continue
            if not tool.available:
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="tool_not_ready",
                    message="工具已注册，但尚未启用可用的执行器。",
                ))
                continue

            if step.input.get("apply_mode") == "prefill":
                detail = _prefill_block_detail(
                    step, prefill_counts, referenced_step_ids,
                )
                if detail is not None:
                    issues.append(ToolValidationIssue(
                        step_id=step.step_id,
                        code="prefill_not_allowed",
                        path=("apply_mode",),
                        message="该步骤不能使用预填（prefill）模式。",
                        detail=detail,
                    ))

            try:
                validated_input = tool.input_model.model_validate(step.input)
                if _has_untyped_step_output_reference(step.input, validated_input):
                    issues.append(ToolValidationIssue(
                        step_id=step.step_id,
                        code="untyped_step_output_reference",
                        message="步骤输出引用必须位于声明为 StepOutputReference 类型的字段中。",
                    ))
                    continue
            except ValidationError as exc:
                for error in exc.errors(include_url=False, include_input=False):
                    loc = tuple(
                        str(part) if isinstance(part, (str, int)) else str(part)
                        for part in error.get("loc", ())
                    )
                    if error.get("type") == "missing":
                        issues.append(ToolValidationIssue(
                            step_id=step.step_id,
                            code="missing_input",
                            path=loc,
                            message="步骤缺少必填输入字段。",
                            severity="clarification",
                        ))
                    else:
                        # 把 Pydantic 的契约原因带上：只给「不符合参数结构」时，
                        # 用户和修复轮都看不出到底哪条规则冲突（例如
                        # upstream 字段模板只允许 JSON 响应格式）。
                        # include_input=False 保证不会把输入值/敏感内容拼进文案。
                        detail = str(error.get("msg") or "").strip()
                        if detail.startswith("Value error, "):
                            detail = detail[len("Value error, "):]
                        issues.append(ToolValidationIssue(
                            step_id=step.step_id,
                            code="invalid_input",
                            path=loc,
                            message="工具输入不符合声明的参数结构。",
                            detail=detail,
                        ))
            except Exception:
                # Input schemas are application-owned, but a broken custom
                # validator must still fail closed without leaking exception text.
                issues.append(ToolValidationIssue(
                    step_id=step.step_id,
                    code="invalid_input",
                    message="工具输入不符合声明的参数结构。",
                ))
            else:
                if tool.approval == "per_step":
                    approvals.append(step.step_id)

        # Never surface partial write approvals while any plan step needs
        # clarification or has a blocking validation error.
        if issues:
            approvals.clear()

        return PlanReview(
            issues=tuple(issues),
            required_approval_steps=tuple(approvals),
        )
