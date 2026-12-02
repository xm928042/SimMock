"""Single source of truth for AI Assistant V2 capabilities.

``CATALOG`` is the machine-readable capability fact table shared by the V2
planner, permission UI, manual/knowledge generation and startup validation.

Tool names are derived from ``(capability, action)`` by replacing dots in the
capability with underscores: ``bank.operation + create`` maps to
``bank_operation.create``.  That convention is intentionally checked in both
directions by :func:`validate_catalog`, so a catalog entry without a wired tool
or a registered tool without a catalog entry fails startup instead of drifting.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.ai_assistant.v2.enums import (
    AUTO_FORBIDDEN_EFFECT_CLASSES,
    EFFECT_CLASSES,
    IMPLEMENTATION_STATUSES,
    PERMISSION_TIERS,
    EffectClass,
    ImplementationStatus,
    PermissionTier,
)
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry


@dataclass(frozen=True)
class ActionSpec:
    capability: str
    action: str
    approval_mode: PermissionTier
    implementation_status: ImplementationStatus
    effect_class: EffectClass
    side_effects: tuple[str, ...] = ()
    variants: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.capability, str)
            or not self.capability
            or any(not part for part in self.capability.split("."))
        ):
            raise ValueError("capability must be a non-empty dotted identifier")
        if (
            not isinstance(self.action, str)
            or not self.action
            or "." in self.action
        ):
            raise ValueError("action must be a non-empty single segment")
        if self.approval_mode not in PERMISSION_TIERS:
            raise ValueError(f"unsupported permission tier: {self.approval_mode}")
        if self.implementation_status not in IMPLEMENTATION_STATUSES:
            raise ValueError(
                f"unsupported implementation status: {self.implementation_status}"
            )
        if self.effect_class not in EFFECT_CLASSES:
            raise ValueError(f"unsupported effect class: {self.effect_class}")
        if (
            self.implementation_status == "manual_only"
            and self.approval_mode != "manual"
        ):
            raise ValueError("manual_only entries must use the manual tier")
        if (
            self.implementation_status == "rejected"
            and self.approval_mode != "rejected"
        ):
            raise ValueError("rejected entries must use the rejected tier")
        if (
            self.implementation_status == "implemented"
            and self.approval_mode in {"manual", "rejected"}
        ):
            raise ValueError("implemented entries cannot use manual/rejected tiers")
        if (
            self.effect_class in AUTO_FORBIDDEN_EFFECT_CLASSES
            and self.approval_mode == "auto"
        ):
            raise ValueError(
                f"effect class {self.effect_class} must not use auto approval"
            )
        for value in (*self.side_effects, *self.variants):
            if not isinstance(value, str) or not value:
                raise ValueError(
                    "side_effects and variants must be non-empty strings"
                )

    @property
    def is_write(self) -> bool:
        """该能力是否写数据（由 effect_class 派生，不是另立一份声明）。

        M-8（验收 67）要求 catalog 条目能回答「写不写」；把它做成派生属性，
        避免在 20 多条 CATALOG 里手抄一份与 effect_class 会漂移的布尔值。
        """
        return self.effect_class in WRITE_EFFECT_CLASSES


#: 会写平台/外部数据的 effect_class。 ``ActionSpec.is_write`` 只从这里派生。
WRITE_EFFECT_CLASSES: frozenset[str] = frozenset({
    "platform_db_write",
    "external_sql_write",
    "file_write",
    "capture_writeback",
})


def _implemented(
    capability: str,
    action: str,
    effect_class: EffectClass = "platform_db_write",
    *,
    side_effects: tuple[str, ...] = (),
) -> ActionSpec:
    return ActionSpec(
        capability,
        action,
        "per_action",
        "implemented",
        effect_class,
        side_effects=side_effects,
    )


def _manual(
    capability: str,
    action: str,
    effect_class: EffectClass = "platform_db_write",
) -> ActionSpec:
    return ActionSpec(
        capability,
        action,
        "manual",
        "manual_only",
        effect_class,
    )


def _rejected(
    capability: str,
    action: str,
    effect_class: EffectClass,
) -> ActionSpec:
    return ActionSpec(
        capability,
        action,
        "rejected",
        "rejected",
        effect_class,
    )


# Keep this table grouped by the §9 domains.  Implemented entries must have a
# matching wired tool; manual_only/rejected entries must not be registered.
CATALOG: tuple[ActionSpec, ...] = (
    # 项目域
    _implemented("project", "create", side_effects=("project_row",)),
    _implemented("project", "update", side_effects=("project_row",)),
    _implemented("project", "delete", side_effects=("project_row", "cascade")),
    # 域 7 缺口：撤销 AI 发起的项目删除。
    _implemented("project", "undo_delete", side_effects=("project_row",)),

    # 工作台：接口 / 目录 / 模板 / 日志
    _implemented("api", "create", side_effects=("api_row",)),
    _implemented("api", "update", side_effects=("api_row",)),
    _implemented("api", "delete", side_effects=("api_row", "cascade")),
    _implemented("api", "try_send", side_effects=("request_log_row",)),
    _implemented("directory", "create", side_effects=("directory_row",)),
    _implemented("directory", "update", side_effects=("directory_row",)),
    _implemented(
        "directory", "delete",
        side_effects=("directory_row", "api_row", "example_row", "cascade"),
    ),
    _implemented(
        "api.example", "create",
        side_effects=("example_row", "runtime_template"),
    ),
    _implemented(
        "api.example", "update",
        side_effects=("example_row", "runtime_template"),
    ),
    _implemented(
        "api.example", "delete",
        side_effects=("example_row", "cascade"),
    ),
    _manual("logs", "read", "none"),

    # 数据银行
    _implemented(
        "bank.operation", "create",
        side_effects=("bank_operation_row",),
    ),
    _implemented(
        "bank.operation", "update",
        side_effects=("bank_operation_row",),
    ),
    _implemented(
        "bank.operation", "delete",
        side_effects=("bank_operation_row", "ai_conversation", "cascade"),
    ),
    # 当前 V2 只支持 db_query；HTTP / 写 SQL 的 execute 由后续批次接入。
    _manual("bank.operation", "run", "external_sql_read"),
    _manual("datasource", "test", "external_sql_read"),

    # 前后置步骤：挂载本身会改变每次 /mock 的执行面（M-8 拦截对象）。
    _implemented(
        "api.steps", "update",
        side_effects=("api_steps_mount", "runtime_effect_mount"),
    ),

    # 变量（global / interface 两作用域共用 bank_variable）
    _implemented("bank.variable", "create", side_effects=("bank_variable",)),
    _implemented("bank.variable", "update", side_effects=("bank_variable",)),
    _implemented("bank.variable", "delete", side_effects=("bank_variable",)),

    # 资源库
    _implemented("asset", "create", side_effects=("asset_row",)),
    _implemented("asset", "update", side_effects=("asset_row",)),
    _implemented("asset", "delete", side_effects=("asset_row",)),
    _manual("asset", "preview", "none"),
    # 二进制上传是本期非目标；保留枚举位，但不注册工具。
    _rejected("asset", "upload", "file_write"),

    # 混合编排人工接力节点：零写副作用，用于暂停等待用户完成平台外/人工步骤后自动续编。
    ActionSpec(
        "workflow",
        "manual_checkpoint",
        "auto",
        "implemented",
        "none",
        side_effects=("manual_checkpoint",),
    ),
)


def is_runtime_effect_operation(op: Any) -> bool:
    """单一谓词：一条数据银行操作在运行时是否产生副作用。

    V1 ``_format_op_catalog``（模型可见清单）与 V2 检索/前后置挂载必须
    共用本函数（验收 67「双入口同一谓词」）。判据只看**操作行本身**：

    - ``is_write=True``：写 SQL（含自建源的写闸门）；
    - ``op_type == "http_request"``：每次 /mock 都会外呼（URL/正文是模板）。

    不接受 ``ToolDefinition.side_effects`` 之类的静态声明作为放行依据 ——
    那是能力面描述，不是这一条操作的真实载荷。
    """
    if bool(getattr(op, "is_write", False)):
        return True
    return str(getattr(op, "op_type", "") or "") == "http_request"


def operation_side_effects(op: Any) -> tuple[str, ...]:
    """按实际操作行派生的副作用标签（供检索/挂载结果披露）。"""
    effects: list[str] = []
    if bool(getattr(op, "is_write", False)):
        effects.append("db_write")
    if str(getattr(op, "op_type", "") or "") == "http_request":
        effects.append("http")
    return tuple(effects)


def describe_operation(op: Any) -> dict[str, Any]:
    """操作检索/工具结果的统一可见字段（V1/V2 同口径）。

    ``is_write`` 是库内真实列值（用户能在数据银行列表核对）；
    ``side_effects`` 与 ``is_runtime_effect`` 由上面的单一谓词派生。
    """
    return {
        "id": getattr(op, "id", None),
        "name": getattr(op, "name", None),
        "op_type": getattr(op, "op_type", None),
        "is_write": bool(getattr(op, "is_write", False)),
        "is_runtime_effect": is_runtime_effect_operation(op),
        "side_effects": list(operation_side_effects(op)),
    }


def _tool_name(spec: ActionSpec) -> str:
    return f"{spec.capability.replace('.', '_')}.{spec.action}"


def capability_index() -> tuple[dict[str, Any], ...]:
    """Return the compact, model-facing index of implemented capabilities.

    This is deliberately not a schema dump: callers that need the full input
    contract ask the registry for the matching tool.  ``limits`` is kept as an
    empty object in this batch rather than inventing budgets before attribution
    data exists.
    """
    return tuple(
        {
            "name": _tool_name(spec),
            "action": spec.action,
            # Router 四分类（answer/generate/execute/write）尚未建模：
            # 增加显式字段前**不得**从 approval_mode 推断（那是审批档位，
            # 不是意图分类）。暂输出空数组，避免消费方误读。
            "modes": [],
            "limits": {},
            "side_effects": list(spec.side_effects),
        }
        for spec in CATALOG
        if spec.implementation_status == "implemented"
    )


def _catalog_key(tool: ToolDefinition) -> tuple[str, str]:
    capability, _, action = tool.name.rpartition(".")
    if not capability or not action:
        raise ValueError(f"tool name has no capability/action split: {tool.name}")
    return capability.replace("_", "."), action


def validate_catalog(registry: ToolRegistry) -> None:
    """Fail startup when the catalog and the wired tool registry disagree.

    Bidirectional: every ``implemented`` catalog entry must have its derived
    tool (same approval mode), every registered tool must have an implemented
    catalog entry, and manual_only/rejected entries must not be registered.
    """

    by_key: dict[tuple[str, str], ActionSpec] = {}
    for spec in CATALOG:
        key = (spec.capability, spec.action)
        label = f"{spec.capability}.{spec.action}"
        if key in by_key:
            raise ValueError(f"duplicate catalog entry: {label}")
        by_key[key] = spec

    tools = {tool.name: tool for tool in registry.all_tools()}
    problems: list[str] = []

    for (capability, action), spec in by_key.items():
        label = f"{capability}.{action}"
        tool_name = _tool_name(spec)
        tool = tools.get(tool_name)
        if spec.implementation_status == "implemented":
            if tool is None:
                problems.append(
                    f"{label} is implemented but registry has no {tool_name}"
                )
                continue
            if tool.approval_mode != spec.approval_mode:
                problems.append(
                    f"{label} approval mismatch: catalog={spec.approval_mode}, "
                    f"tool={tool.approval_mode}"
                )
            if tool.effect_class != spec.effect_class:
                problems.append(
                    f"{label} effect_class mismatch: catalog={spec.effect_class}, "
                    f"tool={tool.effect_class}"
                )
        elif tool is not None:
            problems.append(
                f"{label} is {spec.implementation_status} but registry "
                f"registers {tool_name}"
            )

    for name, tool in tools.items():
        capability, action = _catalog_key(tool)
        label = f"{capability}.{action}"
        spec = by_key.get((capability, action))
        if spec is None:
            problems.append(f"registry tool {name} has no catalog entry ({label})")
        elif spec.implementation_status != "implemented":
            problems.append(
                f"registry tool {name} is registered but catalog entry "
                f"{label} is {spec.implementation_status}"
            )

    if problems:
        raise ValueError("catalog/registry mismatch: " + "; ".join(problems))


# ---------------------------------------------------------------------------
# （杠杆 2/3）：prompt 分域与 planner facts 的单一真源
# ---------------------------------------------------------------------------
#: 提示域 → CATALOG capability 全名。``api`` 吞并 directory / api.example /
#: api.steps：它们属于同一次「工作台」写操作面，拆开会让改模板的请求拿不到
#: 挂前后置步骤的 schema；``bank`` 按 把 datasource 算进数据银行。
DOMAIN_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "project": ("project",),
    "api": ("api", "directory", "api.example", "api.steps"),
    "bank": ("bank.operation", "bank.variable", "datasource"),
    "asset": ("asset",),
    "logs": ("logs",),
    "workflow": ("workflow",),
}

#: 域 facts 从 planner 原 system 整段移出（不是新写一份）；前后置步骤这条
#: 同时属于 bank 与 api，共享同一个常量对象。
_HINT_PROJECT_CREATE = """When the user explicitly asks to create a project, never ask for a missing
  project name or code just to proceed: the server fills blank name/code fields
  with a default identity, and the server default only applies when the user asked for a project.
  If the user supplied a project name that is a valid project code
  (3-50 ASCII letters, digits, '_' or '-'), use that same value for both fields
  unless the user gave a different code. If YOU add a project.create step for an
  API request that did not ask for a new project, the server rejects the plan:
  never invent a project to host APIs. Without project context, ask the user
  which project to use (or whether to create a new one) and return no steps."""

_HINT_API_DEFAULT_IDENTITY = """If the user names an API but gives no HTTP method or path, default to GET and
  '/<api_name>' when the name is a valid path segment. Explain these defaults in
  the plan summary so the user can edit them before approval."""

_HINT_FAKER_USERNAME = """If the user asks for a random username in a JSON response, use
  ${faker.user_name()} inside a JSON string when the faker group lists it."""

_HINT_UPSTREAM_BINDING = """If one API response must supply a field to a later API template, make the later
  template step depend on the source API-creation step and pass upstream_api_id
  as a typed step-output reference to that step's /id output. Set
  upstream_response_field to the requested field. Do not invent an API id."""

_HINT_API_GROUPING = """Keep dependent APIs in the same project. The snapshot service scopes by project
  and, when supplied, X-Mock-Session; tell the user to reuse the same session header
  when they need deterministic session-specific chaining."""

_HINT_AB_UPSTREAM_STEPS = """For a request to create source API A and target API B where B returns a field
  from A, create these distinct steps in dependency order:
    project.create -> api.create(A) -> api_example.create(A);
    project.create -> api.create(B) -> api_example.create(B).
  The B template must declare dependencies on both api.create(A) and api.create(B),
  set api_id to the /id output of api.create(B), set upstream_api_id to the /id
  output of api.create(A), and set upstream_response_field to the requested field.
  If A's response should contain a random username, its JSON body is
  {"username":"${faker.user_name()}"}; B's upstream-backed JSON body can be omitted.
  Do not serialize the upstream API id as a guessed integer."""

_HINT_HTML_RESPONSE = """For an HTML/text response from B, keep the same five dependency-ordered
  steps and replace B's JSON response template with exactly one HTML
  api_example.create(B) step (只生成一个 B 模板; never add a sixth step or a
  second B template). Set response_format=html and keep the HTML body
  verbatim with exactly one
  ${default(upstream.api[__step_output__:<api.create(A) step_id>:/id].body.username, '访客')}
  (shorthand: `default(upstream.api[...].body.username, '访客')`) expression.
  Write the restricted expression exactly once in response_body. Set
  upstream_api_id to the typed
  {"$ref":"step_output","step_id":"<api.create(A) step_id>","path":"/id"}
  reference, set upstream_response_field and output_field to username. Never
  write a numeric API id or a second B template. The B template must declare
  depends_on on both api.create(A) and api.create(B), keep A/B in the same
  project, and write in the summary: 先调 A，再复用同一 `X-Mock-Session` 调 B.
  The fallback literal is exactly '访客'; do not implement automatic A
  invocation when B is requested."""

_HINT_PREPOST_STEPS = """For DB pre/post steps ("query DB and capture variable"):
  bank_operation.create -> api_steps.update.
  No tool creates data sources; pick datasource_id ONLY from
  page_context.project_resources.datasources or discovered datasources (never
  invent). If datasources are empty: for a multi-part request (e.g. create
  project/API + configure DB datasource + DB pre-step + mock response
  template), plan the executable steps first (project.create, api.create), then
  add a workflow.manual_checkpoint step (action_kind=configure_datasource,
  passing project_id via $ref if newly created, and setting resume_goal to the
  remaining DB pre-step + template goal) so the user can configure the data
  source and resume seamlessly; you may also include an initial mock template
  step with ${vars.interface.<var>} if helpful. Pass the new op's /id via $ref
  into api_steps.update (target=example_pre|api_pre|api_post;
  capture_rules[].scope=interface -> ${vars.interface.<var>}, global ->
  ${vars.global.<var>})."""

_HINT_MANUAL_CHECKPOINT = """Use workflow.manual_checkpoint ONLY when a multi-step user request includes
  a step the platform does not expose as an AI tool (such as configuring a
  database datasource or uploading a local binary file). Put executable AI
  steps before it, pass project_id (or $ref to project.create /id), set
  action_kind (configure_datasource / upload_asset / external_setup /
  manual_verify / other), write clear human instructions, and set resume_goal
  describing the follow-up AI steps to compile once the user clicks continue."""

_HINT_BANK_VARIABLE_VALUE = """A bank-variable value is STATIC text and is never evaluated as a template:
  never put ${...} into a variable value. For a current-time variable, fill
  it with the server_time snapshot (iso / utc_iso / unix_seconds /
  unix_milliseconds, per the requested format) and say in the summary that
  it is a snapshot rather than a per-request value. If the user needs the
  variable itself to refresh, the only platform mechanism is a data-bank SQL
  operation capturing the datasource's current-time expression (NOW() on
  MySQL/PostgreSQL, CURRENT_TIMESTAMP on SQLite; it requires a data
  source) — offer that as an option when relevant."""

_HINT_BANK_VARIABLES = """For data-bank variables, use bank_variable.create, bank_variable.update or
  bank_variable.delete. For update/delete, choose var_id ONLY from
  page_context.project_resources.variables; never guess one. scope=global is
  project-level; scope=interface requires api_id of an API in the same project.
  The variable value is static text and is never evaluated as a template:
  never put ${...} into it. For a "current time" value use the server_time
  snapshot (rule 4) and say it is a snapshot; never ask the user for the
  current time. Never invent secrets, never repeat a stored value, and if
  the user gave no value for a new variable and it cannot be derived from
  server_time or their request, omit it rather than asking for a secret in
  plain text. Deleting is confirmed per step and needs no capability grant."""

_HINT_ASSET_LIBRARY = """For the asset library, use asset.create only with an http(s) URL; the
  platform never fetches the URL.
  File uploads (binary content) are not available to the planner. If the
  user asks to upload a local file, return no steps, explain that they
  must upload it in the asset library first, and declare it in top-level
  context_missing as [{"kind": "asset", "name": "<file name if known>"}].
  Use kind "asset" ONLY for a local binary upload that the planner cannot
  perform; for an existing asset that is merely absent from the context
  tray, use kind "other" and ask the user to add it to the tray.
  asset.update can rename, change display mode, or repoint a URL-type
  asset; asset.delete is confirmed per step. Choose asset_id ONLY from
  page_context.project_resources.assets."""

_HINT_ASSET_RESPONSE = """For an asset response, set response_format=asset and make response_body
  exactly one whole static asset:<id> reference whose id is a positive
  integer (for example asset:12). Never wrap it in ${...}, never use a typed
  step-output reference, and never add a prefix or suffix besides
  surrounding whitespace (the id has at most 10 digits and no larger than
  2147483647). Dynamic HTML that
  needs upstream or template expressions must use response_format=html, not
  asset. An existing asset id may come only from
  page_context.project_resources.assets; never invent one. A response body
  with response_format=asset cannot reference a brand-new id created by an
  earlier step: copy the id from the asset library after the create step
  runs, and say so in the summary. A new asset's /id may still be used by
  asset.update or asset.delete through a typed step-output reference."""

_DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    "project": (_HINT_PROJECT_CREATE,),
    "api": (
        _HINT_API_DEFAULT_IDENTITY,
        _HINT_FAKER_USERNAME,
        _HINT_UPSTREAM_BINDING,
        _HINT_API_GROUPING,
        _HINT_AB_UPSTREAM_STEPS,
        _HINT_HTML_RESPONSE,
        _HINT_PREPOST_STEPS,
    ),
    "bank": (
        _HINT_BANK_VARIABLE_VALUE,
        _HINT_PREPOST_STEPS,
        _HINT_BANK_VARIABLES,
    ),
    "asset": (_HINT_ASSET_LIBRARY, _HINT_ASSET_RESPONSE),
    "logs": (),
    "workflow": (_HINT_MANUAL_CHECKPOINT,),
}

if set(_DOMAIN_HINTS) != set(DOMAIN_CAPABILITIES):  # pragma: no cover
    raise RuntimeError("planner hint domains drifted from DOMAIN_CAPABILITIES")


def planner_hints(domain: str | None = None) -> tuple[str, ...]:
    """域裁剪的 system facts；``None``/``all`` 返回去重后的全量视图。

    权限文本、禁用项、安全规则等 base 不变量不在这里——它们在
    ``prompt.build_system_prompt`` 里固定保留，绝不随域裁剪。
    """
    if domain in (None, "", "all"):
        ordered: list[str] = []
        for hints in _DOMAIN_HINTS.values():
            for hint in hints:
                if hint not in ordered:
                    ordered.append(hint)
        return tuple(ordered)
    try:
        return _DOMAIN_HINTS[domain]
    except KeyError:
        raise ValueError(f"unknown prompt domain: {domain}") from None


def render_planner_hints(domain: str | None = None) -> str:
    """把域 facts 渲染成 system 尾部的要点列表（planner/prompt 共用）。"""
    hints = planner_hints(domain)
    return "\n".join(f"- {hint}" for hint in hints)


def _domain_for_capability(capability: str) -> str:
    for domain, capabilities in DOMAIN_CAPABILITIES.items():
        if capability in capabilities:
            return domain
    raise ValueError(f"capability has no prompt domain: {capability}")


#: tool 名（``bank_operation.create``）→ 域，由 CATALOG 派生，禁止手写第二份。
TOOL_DOMAINS: dict[str, str] = {
    _tool_name(spec): _domain_for_capability(spec.capability)
    for spec in CATALOG
}


#: 确定性预路由能力（``capabilities.plan_capability*``）→ prompt 域。
#: 只列**单域明确**的能力：删除/导航/手册/总览要么跨域、要么与能力域无关，
#: 不在这里 → 不裁剪（回全量，宁可多花 token 也不丢别的域的事实）。
PLANNER_CAPABILITY_DOMAINS: dict[str, str] = {
    "create_project": "project",
    "query_projects": "project",
    "query_apis": "api",
    "generate_template": "api",
    "generate_pre_steps": "api",
    "generate_sql": "bank",
    "query_call_logs": "logs",
}

#: 页面类型（``page_state.page_state_hints`` 的 page_kind）→ 域。
#: 仅在能力判定没有给出域时兜底；两种页面类型是 page_state 的既有先验。
PAGE_KIND_DOMAINS: dict[str, str] = {
    "example_editor": "api",
    "bank_op": "bank",
}

if (
    set(PLANNER_CAPABILITY_DOMAINS.values()) | set(PAGE_KIND_DOMAINS.values())
) - set(DOMAIN_CAPABILITIES):  # pragma: no cover
    raise RuntimeError("routing domains drifted from DOMAIN_CAPABILITIES")


def domain_for_routing(
    capability: str | None, page_kind: str | None,
) -> str | None:
    """把路由阶段**既有**判定投影成 prompt 域。

    能力优先、页面类型兜底；未知一律 ``None``（= 不做域裁剪）。
    这不是新的意图判据：capability 来自 ``plan_capability_with_page``，
    page_kind 来自 ``page_state_hints``。
    """
    if capability:
        mapped = PLANNER_CAPABILITY_DOMAINS.get(capability)
        if mapped:
            return mapped
    if page_kind:
        return PAGE_KIND_DOMAINS.get(page_kind)
    return None
