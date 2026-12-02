"""UI metadata for V2 tool inputs.

The backend owns the editable-field whitelist: the router serialises this
metadata, the frontend only renders it. Keeping it here (next to the tool
input models) is what prevents the "form shows a field the executor ignores"
drift found in the design audit.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Control = Literal[
    "text", "textarea", "number", "select", "switch", "code", "readonly_code",
]

#: 运行期选项源：当前项目的数据源。路由按 project_id 查询后注入
#: ``build_step_form(option_sets=...)``；表单与路由共用这一个键名。
PROJECT_DATASOURCES_OPTION_SOURCE = "project.datasources"


@dataclass(frozen=True)
class FormOption:
    """A select option whose submitted value differs from its display label.

    ``bank_operation.*`` submits the numeric datasource id while showing the
    human-readable datasource name; the internal id must not become the label.
    """

    value: str | int
    label: str


@dataclass(frozen=True)
class FormField:
    name: str
    label_key: str
    control: Control
    required: bool = False
    options: tuple[str | FormOption, ...] = ()
    #: 选项由路由层按运行期数据注入（如 ``project.datasources``）；
    #: 未注入时下发空列表，绝不回退到写死的候选值。
    option_source: str | None = None
    secret: bool = False
    readonly: bool = False


TargetEntity = Literal["project", "api", "example", "bank_operation"]


@dataclass(frozen=True)
class TargetField:
    """展示用身份字段：输入里的实体 id，只读回显给用户辨认改的是哪个对象。

    刻意不放进 ``ToolForm.fields``：那张表同时是 ``_apply_step_patch`` 的
    可编辑白名单，身份 id 一旦进去就允许用户/客户端改目标。

    ``entity`` 决定调用方怎么把 id 解析成名称：卡片展示的是名称，id 只留在
    接口契约里供排查，不渲染给用户（用户无法从 id 对应到页面上的对象）。
    """

    name: str
    label_key: str
    entity: TargetEntity


@dataclass(frozen=True)
class ToolForm:
    tool: str
    fields: tuple[FormField, ...]
    key_fields: tuple[str, ...]
    #: 目标实体 id（接口/响应模板/操作等）；项目 id 由 build_step_form 统一补。
    targets: tuple[TargetField, ...] = ()


#: create/update 共用同一份业务字段清单（Ruling 10）；身份/系统字段
#: （project_id / operation_id / apply_mode）刻意不在这里——`_apply_step_patch`
#: 以表单字段作为可编辑白名单，漏进来就等于允许用户改身份或绕过计划规范化。
#: 只有 create 的必填项是 required；update 是 partial merge，全部可选。
def _bank_operation_fields(*, required: bool) -> tuple[FormField, ...]:
    return (
        FormField(
            "name", "aiAssistant.form.bankOp.name", "text",
            required=required,
        ),
        FormField(
            "datasource_id", "aiAssistant.form.bankOp.datasource", "select",
            required=required, option_source=PROJECT_DATASOURCES_OPTION_SOURCE,
        ),
        FormField(
            "sql_text", "aiAssistant.form.bankOp.sql", "readonly_code",
            required=required,
        ),
        FormField("timeout_ms", "aiAssistant.form.bankOp.timeout", "number"),
        FormField("max_rows", "aiAssistant.form.bankOp.maxRows", "number"),
        FormField(
            "description", "aiAssistant.form.bankOp.description", "textarea",
        ),
        FormField("capture_rules", "aiAssistant.form.bankOp.captureRules", "code"),
    )


TOOL_FORMS: dict[str, ToolForm] = {
    "project.create": ToolForm(
        tool="project.create",
        fields=(
            FormField("code", "aiAssistant.form.project.code", "text", required=True),
            FormField("name", "aiAssistant.form.project.name", "text", required=True),
            FormField("description", "aiAssistant.form.project.description", "textarea"),
            FormField("is_public", "aiAssistant.form.project.visibility", "switch"),
        ),
        key_fields=("name", "code"),
    ),
    "api.create": ToolForm(
        tool="api.create",
        fields=(
            FormField(
                "method", "aiAssistant.form.api.method", "select", required=True,
                options=("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"),
            ),
            FormField("path", "aiAssistant.form.api.path", "text", required=True),
            FormField("name", "aiAssistant.form.api.name", "text"),
            FormField("description", "aiAssistant.form.api.description", "textarea"),
            FormField(
                "match_type", "aiAssistant.form.api.matchType", "select",
                options=("exact", "template", "regex"),
            ),
        ),
        key_fields=("method", "path", "name"),
    ),
    "api_example.create": ToolForm(
        tool="api_example.create",
        fields=(
            FormField("name", "aiAssistant.form.example.name", "text", required=True),
            FormField("status_code", "aiAssistant.form.example.statusCode", "number"),
            FormField(
                "response_format", "aiAssistant.form.example.format", "select",
                options=("json", "xml", "html", "text", "asset"),
            ),
            FormField("response_body", "aiAssistant.form.example.body", "code"),
            FormField(
                "upstream_api_id",
                "aiAssistant.form.example.upstreamApiId",
                "text",
                readonly=True,
            ),
            FormField(
                "upstream_response_field",
                "aiAssistant.form.example.upstreamResponseField",
                "text",
            ),
            FormField(
                "output_field",
                "aiAssistant.form.example.outputField",
                "text",
            ),
        ),
        key_fields=("name", "status_code"),
    ),
    # 补偿 update：只在重排提案里出现。code 不在白名单内（路由标识不可改）；
    # 更新表单没有必填项——用户只改想改的字段，未展示/未改的字段由 executor
    # 按“未传”处理，保留原值。
    "project.update": ToolForm(
        tool="project.update",
        fields=(
            FormField("name", "aiAssistant.form.project.name", "text"),
            FormField("description", "aiAssistant.form.project.description", "textarea"),
            FormField("is_public", "aiAssistant.form.project.visibility", "switch"),
        ),
        key_fields=("name",),
        targets=(
            TargetField("project_id", "aiAssistant.form.project.id", "project"),
        ),
    ),
    "api.update": ToolForm(
        tool="api.update",
        fields=(
            FormField(
                "method", "aiAssistant.form.api.method", "select",
                options=("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"),
            ),
            FormField("path", "aiAssistant.form.api.path", "text"),
            FormField("name", "aiAssistant.form.api.name", "text"),
            FormField("description", "aiAssistant.form.api.description", "textarea"),
            FormField(
                "match_type", "aiAssistant.form.api.matchType", "select",
                options=("exact", "template", "regex"),
            ),
        ),
        key_fields=("method", "path", "name"),
        targets=(TargetField("api_id", "aiAssistant.form.api.id", "api"),),
    ),
    "api.try_send": ToolForm(
        tool="api.try_send",
        fields=(
            FormField(
                "method", "aiAssistant.form.api.method", "select",
                options=("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"),
            ),
            FormField("path", "aiAssistant.form.api.path", "text"),
            FormField("headers", "aiAssistant.form.trySend.headers", "readonly_code", readonly=True),
            FormField("query", "aiAssistant.form.trySend.query", "readonly_code", readonly=True),
            FormField("body", "aiAssistant.form.trySend.body", "textarea"),
        ),
        key_fields=("method", "path"),
        targets=(TargetField("api_id", "aiAssistant.form.api.id", "api"),),
    ),
    "api_example.update": ToolForm(
        tool="api_example.update",
        fields=(
            FormField("name", "aiAssistant.form.example.name", "text"),
            FormField("status_code", "aiAssistant.form.example.statusCode", "number"),
            FormField(
                "response_format", "aiAssistant.form.example.format", "select",
                options=("json", "xml", "html", "text", "asset"),
            ),
            FormField("response_body", "aiAssistant.form.example.body", "code"),
        ),
        key_fields=("name", "status_code"),
        targets=(
            TargetField("api_id", "aiAssistant.form.api.id", "api"),
            TargetField("example_id", "aiAssistant.form.example.id", "example"),
        ),
    ),
    "bank_operation.create": ToolForm(
        tool="bank_operation.create",
        fields=_bank_operation_fields(required=True),
        # Ruling 4：数据源名称由前端从 options 的 label 取，key_values 不带 id。
        key_fields=("name",),
    ),
    "bank_operation.update": ToolForm(
        tool="bank_operation.update",
        fields=_bank_operation_fields(required=False),
        key_fields=("name",),
        targets=(
            TargetField(
                "operation_id", "aiAssistant.form.bankOp.id", "bank_operation",
            ),
        ),
    ),
    # 资源库（URL 型）：审批卡上可读、可改；删除仍走 per_action。
    "asset.create": ToolForm(
        tool="asset.create",
        fields=(
            FormField("name", "aiAssistant.form.asset.name", "text", required=True),
            FormField("url", "aiAssistant.form.asset.url", "text", required=True),
        ),
        key_fields=("name",),
    ),
    "asset.update": ToolForm(
        tool="asset.update",
        fields=(
            # 只读回显目标资源；编辑项仍为用户可改的 name/delivery/url。
            FormField(
                "asset_id", "aiAssistant.form.asset.id", "number", readonly=True,
            ),
            FormField("name", "aiAssistant.form.asset.name", "text"),
            FormField(
                "delivery", "aiAssistant.form.asset.delivery", "select",
                options=("inline", "attachment"),
            ),
            FormField("url", "aiAssistant.form.asset.url", "text"),
        ),
        key_fields=("name", "asset_id"),
    ),
    "asset.delete": ToolForm(
        tool="asset.delete",
        fields=(
            # 删除没有可编辑业务字段；只读回显目标资源，避免卡片一片空白。
            FormField(
                "asset_id", "aiAssistant.form.asset.id", "number", readonly=True,
            ),
        ),
        key_fields=("asset_id",),
    ),
}


def _serialize_option(option: str | FormOption) -> str | dict[str, Any]:
    """Strings keep the historical shape; FormOption becomes ``{value,label}``."""
    if isinstance(option, FormOption):
        return {"value": option.value, "label": option.label}
    return option


def _target_items(
    form: ToolForm,
    values: dict[str, Any],
    ref_labels: dict[str, str],
    project_id: int | None,
    target_labels: dict[str, str],
) -> list[dict[str, Any]]:
    """    用户 实拍：表单只带业务字段时，模板名空白就看不出改的是哪个对象。
        卡片展示 id 对用户没有意义（页面上看不到 id），因此
        ``target_labels`` 由调用方按实体查好名称后下发为 ``display_value``；
        ``value`` 里的 id 只保留在契约里供排查，前端不再渲染。
        身份 id 只回显、不可编辑；``$ref`` 目标沿用 ref_labels 的可读标签，不泄露
        其它项目的实体内容。
    """
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(name: str, label_key: str, value: Any) -> None:
        if name in seen:
            return
        if name in ref_labels:
            items.append({
                "name": name, "label_key": label_key,
                "value": None, "display_value": ref_labels[name],
            })
            seen.add(name)
            return
        if isinstance(value, int) and not isinstance(value, bool):
            item: dict[str, Any] = {
                "name": name, "label_key": label_key, "value": value,
            }
            # 名称缺失（实体已删除/调用者无权查看）时不下发伪造文案：
            # 前端展示「已删除或不可见」占位，绝不回落成裸 id。
            if target_labels.get(name):
                item["display_value"] = target_labels[name]
            items.append(item)
            seen.add(name)

    for target in form.targets:
        add(target.name, target.label_key, values.get(target.name))
    add("project_id", "aiAssistant.form.project.id", project_id)
    return items


def build_step_form(
    tool_name: str,
    input: dict[str, Any] | None,
    *,
    ref_labels: dict[str, str] | None = None,
    current_values: dict[str, Any] | None = None,
    option_sets: dict[str, list[FormOption]] | None = None,
    project_id: int | None = None,
    target_labels: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Serialise one step's editable fields for the approval card.

    ``ref_labels`` maps a field name to a human-readable label when its value
    is a step-output reference (e.g. project_id -> "上一步创建的项目"). Such a
    field stays read-only; the raw id never reaches the user.

    ``current_values`` is the target resource's current state for update
    tools: fields the user/planner did not mention fall back to it, so a card
    that only changes the description does not look like it will clear every
    other field. Explicit input (including an empty string) wins; when the
    resource is unknown the fields stay empty rather than inventing values.

    ``option_sets`` supplies run-time choices for fields declaring
    ``option_source`` (currently project datasources). A missing set yields
    ``options: []`` so the card can block approval instead of showing stale or
    invented choices.

    ``project_id`` becomes the read-only project target shown on every form;
    callers pass the step's own project_id or fall back to the task's project.

    ``target_labels`` maps a target field name to the target entity's human
    name (queried by the router after the project write-permission check).
    The card shows that name; a target without a label renders a "deleted or
    unavailable" placeholder, never the raw id.
    """
    form = TOOL_FORMS.get(tool_name)
    if form is None:
        return None
    values = dict(input or {})
    fields: list[dict[str, Any]] = []
    for field in form.fields:
        value = values.get(field.name)
        if field.name not in values and current_values is not None:
            value = current_values.get(field.name)
        if field.option_source:
            options = (option_sets or {}).get(field.option_source, [])
        else:
            options = field.options
        item: dict[str, Any] = {
            "name": field.name,
            "label_key": field.label_key,
            "control": field.control,
            "required": field.required,
            "options": [_serialize_option(option) for option in options],
            "secret": field.secret,
            "readonly": field.readonly,
            "value": value,
        }
        if ref_labels and field.name in ref_labels:
            item["readonly"] = True
            item["display_value"] = ref_labels[field.name]
            item["value"] = None
        elif field.control == "readonly_code" and isinstance(value, (dict, list)):
            import json as _json

            item["readonly"] = True
            item["display_value"] = _json.dumps(value, ensure_ascii=False, indent=2)
            item["value"] = None
        fields.append(item)

    key_values: list[dict[str, Any]] = []
    by_name = {item["name"]: item for item in fields}
    for name in form.key_fields:
        item = by_name.get(name)
        if item is None or item["value"] in (None, ""):
            continue
        key_values.append({
            "name": name,
            "label_key": item["label_key"],
            "value": item["value"],
        })
    return {
        "tool": form.tool,
        "fields": fields,
        "key_values": key_values,
        "targets": _target_items(
            form, values, ref_labels or {}, project_id, target_labels or {},
        ),
    }
