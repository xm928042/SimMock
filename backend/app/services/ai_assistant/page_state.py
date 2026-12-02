"""AI 助手 page_state 契约与有界截断。

前端把当前页面（示例编辑器 / 数据银行操作）的必要上下文放进 ``page_state``
随 /plan 与 /stream 请求发给后端。本模块是该载荷的唯一解析入口：

:func:`parse_page_state` 按 ``kind`` 选择模型；任何非法载荷都收敛成空
  envelope，绝不向上抛异常（客户端输入不能把接口打成 500）；
截断规则集中在这里：``page_token`` 64、正文 20000、选区 2000、``name``
  200、``sample_vars`` 仅 ``interface``/``global`` 且合计 ≤50 项、值 ≤500；
  任一截断或丢弃都让 ``truncated=True``；
:func:`page_state_hints` 只输出路由字段，绝不带出正文 / 选区 / 变量内容；
:func:`truncate_generation_hint` 把生成补充说明限制在 4000 字符；
:func:`sample_vars_for_prompt` 把页面变量收敛成生成调用需要的
  ``dict[str, dict[str, str]]``。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

PAGE_STATE_BODY_MAX = 20_000
PAGE_STATE_SELECTION_MAX = 2_000
PAGE_STATE_TOKEN_MAX = 64
PAGE_STATE_SAMPLE_VARS_MAX = 50
PAGE_STATE_SAMPLE_VALUE_MAX = 500
GENERATION_HINT_MAX = 4_000

# 数据银行操作名上限（spec 只给了数值，未要求导出为公共常量）。
_PAGE_STATE_NAME_MAX = 200

# sample_vars 允许的命名空间；顺序即输出顺序，interface 优先占用 50 项配额。
_SAMPLE_VAR_SCOPES = ("interface", "global")


class PageSelection(BaseModel):
    """编辑器选区：只带选中文本，不带位置（服务端按首次出现定位）。"""

    text: str = ""


class ExampleEditorPageState(BaseModel):
    """示例编辑器页面的状态载荷。

    ``strict=True``：Pydantic 默认会把 ``"1"`` 强转成 ``1``，但契约要求
    坏类型失败关闭（返回空 envelope），因此禁掉隐式类型转换。
    """

    model_config = ConfigDict(extra="ignore", strict=True)

    kind: Literal["example_editor"]
    page_token: str = ""
    project_id: int
    api_id: int | None = None
    example_id: int | None = None
    response_format: Literal["json", "text"] = "json"
    current_body: str = ""
    selection: PageSelection | None = None
    sample_vars: dict[str, dict[str, Any]] = {}
    readonly: bool = False


class BankOpPageState(BaseModel):
    """数据银行操作页面的状态载荷（同 ``ExampleEditorPageState``，严格类型）。"""

    model_config = ConfigDict(extra="ignore", strict=True)

    kind: Literal["bank_op"]
    page_token: str = ""
    project_id: int
    datasource_id: int | None = None
    operation_id: int | None = None
    api_id: int | None = None
    example_id: int | None = None
    name: str = ""
    current_sql: str = ""
    readonly: bool = False


class ParsedPageState(BaseModel):
    """解析结果信封：解析失败时 ``state`` 为 None，``truncated`` 表示发生过裁剪。"""

    state: ExampleEditorPageState | BankOpPageState | None = None
    truncated: bool = False


def _clip_text(value: str, limit: int) -> tuple[str, bool]:
    """按字符数截断文本，返回 (截断后文本, 是否发生截断)。"""
    if len(value) <= limit:
        return value, False
    return value[:limit], True


def _bounded_sample_vars(
    raw: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, str]], bool]:
    """收敛 sample_vars：仅保留 interface/global，合计 ≤50 项，值转 str 且 ≤500。

    未知命名空间、超出配额的项、超长值都计入「丢弃/截断」。
    """
    truncated = any(scope not in _SAMPLE_VAR_SCOPES for scope in raw)
    kept: dict[str, dict[str, str]] = {}
    remaining = PAGE_STATE_SAMPLE_VARS_MAX
    for scope in _SAMPLE_VAR_SCOPES:
        bucket = raw.get(scope)
        if bucket is None:
            continue
        bounded: dict[str, str] = {}
        for key, value in bucket.items():
            if remaining <= 0:
                truncated = True
                break
            text = str(value)
            if len(text) > PAGE_STATE_SAMPLE_VALUE_MAX:
                text = text[:PAGE_STATE_SAMPLE_VALUE_MAX]
                truncated = True
            bounded[key] = text
            remaining -= 1
        kept[scope] = bounded
    return kept, truncated


def _truncate_example(
    state: ExampleEditorPageState,
) -> tuple[ExampleEditorPageState, bool]:
    """对示例编辑器状态做有界裁剪；返回新模型，避免共享原始对象。"""
    truncated = False
    updates: dict[str, Any] = {}

    page_token, cut = _clip_text(state.page_token, PAGE_STATE_TOKEN_MAX)
    updates["page_token"] = page_token
    truncated = truncated or cut

    body, cut = _clip_text(state.current_body, PAGE_STATE_BODY_MAX)
    updates["current_body"] = body
    truncated = truncated or cut

    if state.selection is not None:
        selection_text, cut = _clip_text(
            state.selection.text, PAGE_STATE_SELECTION_MAX)
        if cut:
            updates["selection"] = state.selection.model_copy(
                update={"text": selection_text})
            truncated = True

    sample_vars, cut = _bounded_sample_vars(state.sample_vars)
    updates["sample_vars"] = sample_vars
    truncated = truncated or cut

    return state.model_copy(update=updates), truncated


def _truncate_bank_op(
    state: BankOpPageState,
) -> tuple[BankOpPageState, bool]:
    """对数据银行操作状态做有界裁剪。"""
    truncated = False
    updates: dict[str, Any] = {}

    page_token, cut = _clip_text(state.page_token, PAGE_STATE_TOKEN_MAX)
    updates["page_token"] = page_token
    truncated = truncated or cut

    name, cut = _clip_text(state.name, _PAGE_STATE_NAME_MAX)
    updates["name"] = name
    truncated = truncated or cut

    current_sql, cut = _clip_text(state.current_sql, PAGE_STATE_BODY_MAX)
    updates["current_sql"] = current_sql
    truncated = truncated or cut

    return state.model_copy(update=updates), truncated


def parse_page_state(raw: Any) -> ParsedPageState:
    """解析前端 page_state；失败关闭为空 envelope，永不抛异常。

    按 ``raw["kind"]`` 显式选择模型，不用联合类型自动推断，避免同一载荷
    在多个模型间产生歧义。裁剪在模型校验之后进行，保证 ``truncated``
    反映真实的丢弃/截断。
    """
    if not isinstance(raw, Mapping):
        return ParsedPageState()

    kind = raw.get("kind")
    if kind == "example_editor":
        model_cls = ExampleEditorPageState
    elif kind == "bank_op":
        model_cls = BankOpPageState
    else:
        return ParsedPageState()

    try:
        state = model_cls.model_validate(raw)
        if isinstance(state, ExampleEditorPageState):
            state, truncated = _truncate_example(state)
        else:
            state, truncated = _truncate_bank_op(state)
    except Exception:  # noqa: BLE001 - 客户端载荷不可信，不能因此 500
        return ParsedPageState()
    return ParsedPageState(state=state, truncated=truncated)


def page_state_hints(
    state: ExampleEditorPageState | BankOpPageState | dict | None,
) -> dict[str, Any]:
    """只提取路由字段；正文、选区、变量内容一律不出现在返回值里。

    ``None`` 返回空字典：调用方通常执行 ``{**ctx, **hints}``，返回全 None
    的键会覆盖掉 ctx 里已有的项目/接口上下文。
    """
    if state is None:
        return {}
    if isinstance(state, ExampleEditorPageState):
        return {
            "page_kind": "example_editor",
            "project_id": state.project_id,
            "api_id": state.api_id,
            "example_id": state.example_id,
            "operation_id": None,
            "datasource_id": None,
            "readonly": state.readonly,
        }
    if isinstance(state, BankOpPageState):
        return {
            "page_kind": "bank_op",
            "project_id": state.project_id,
            "api_id": state.api_id,
            "example_id": state.example_id,
            "operation_id": state.operation_id,
            "datasource_id": state.datasource_id,
            "readonly": state.readonly,
        }
    if isinstance(state, Mapping):
        return {
            "page_kind": state.get("kind"),
            "project_id": state.get("project_id"),
            "api_id": state.get("api_id"),
            "example_id": state.get("example_id"),
            "operation_id": state.get("operation_id"),
            "datasource_id": state.get("datasource_id"),
            "readonly": state.get("readonly", False),
        }
    return {}


def truncate_generation_hint(text: str | None) -> tuple[str | None, bool]:
    """截断生成补充说明：空白视为未提供，超长截 4000 并标记。"""
    if text is None or not text.strip():
        return None, False
    if len(text) > GENERATION_HINT_MAX:
        return text[:GENERATION_HINT_MAX], True
    return text, False


def sample_vars_for_prompt(
    state: ExampleEditorPageState | None,
) -> dict[str, dict[str, str]] | None:
    """把页面变量收敛成生成调用需要的形状；无变量时返回 None。"""
    if state is None:
        return None
    result: dict[str, dict[str, str]] = {}
    for scope in _SAMPLE_VAR_SCOPES:
        bucket = state.sample_vars.get(scope)
        if bucket is None:
            continue
        result[scope] = {str(key): str(value) for key, value in bucket.items()}
    return result or None
