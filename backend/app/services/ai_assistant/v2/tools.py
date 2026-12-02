"""First-party V2 tools for creating projects, APIs and response templates."""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, TypedDict

from pydantic import Field, field_validator, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import can_write_project
from app.errors import AppError
from app.models.api import ALLOWED_METHODS, Api
from app.models.asset import Asset
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable, utf8_size, value_fits_column
from app.models.data_source import DataSource
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project
from app.schemas.api import (
    ApiCreate, ApiRead, ApiUpdate, validate_regex_path, validate_template_path,
)
from app.schemas.bank import (
    MAX_CAPTURE_RULES, _VAR_NAME_MAX, _VAR_NAME_PATTERN,
)
from app.schemas.example import (
    MAX_RESPONSE_BODY_CHARS, RESPONSE_FORMATS,
    ExampleCreate, ExampleRead, ExampleUpdate,
)
from app.schemas.project import ProjectCreate, ProjectRead, ProjectUpdate
from app.services import api_service
from app.services.asset_refs import (
    parse_asset_ref, referencing_examples, referencing_operations,
)
from app.services.asset_store import (
    is_bitmap_mime, sanitize_asset_name, url_header_problem,
)
from app.services.asset_urls import URL_RE
from app.services.ai_assistant.query import visible_project_clause
from app.services.audit_writer import write_audit
from app.services.project_service import (
    ProjectCodeExistsError,
    create_project as create_project_use_case,
)
from app.services.bank_operations import (    validate_capture_rules_payload, validate_operation_payload,
)
from app.services.bank_variables import (
    VariableSlotError, find_slot_conflict, resolve_update_slot,
    validate_create_slot, validate_update_slot,
)
from app.services import directory_service
from app.services import example_service
from app.services.example_defaults import clear_other_defaults, lock_api_for_write
from app.services.example_versions import (
    record_version,
)
from app.services.step_runner import check_datasource_configure_access, resolve_datasource
from app.services.upstream_snapshots import (
    refs_for_save_sql, refs_for_save_template, refs_to_column,
)
from app.services.ai_assistant.v2.catalog import (
    describe_operation,
    is_runtime_effect_operation,
    operation_side_effects,
)
from app.services.ai_assistant.v2.contracts import StepOutputReference, StrictContract
from app.services.ai_assistant.v2.delete_tools import (
    ApiDeleteInput, BankOperationDeleteInput, DirectoryDeleteInput,
    ExampleDeleteInput, ProjectDeleteInput,
)
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.workflow import WorkflowError
from app.services.ai_assistant.write_actions import (
    TargetVersionConflict, assert_target_version, target_version_token,
)
from app.services.system_settings import get_bool_setting
from app.template.context import build_default_context
from app.template.engine import scan_placeholders_ex
from app.template.functions import build_function_namespace
from app.template.functions.http_fns import HTTP_EFFECT_FUNCTIONS
from app.template.json_ast import _RESERVED_KEYS, _parse_repeat_directive
from app.template.sandbox import get_env
from jinja2 import meta as _jinja_meta
from jinja2 import nodes as _jinja_nodes


_UPSTREAM_REF_PREFIX = "upstream.api["
_UPSTREAM_REF_MARKER = "__step_output__:"
_UPSTREAM_REF_MESSAGE = (
    "exactly one restricted upstream placeholder is required when "
    "upstream_api_id is bound"
)


def _upstream_reference(ref: StepOutputReference) -> str:
    """唯一的受限 id 占位符定义；计划期校验与执行期替换共用同一个形状。"""
    return (
        _UPSTREAM_REF_PREFIX + _UPSTREAM_REF_MARKER + ref.step_id
        + ":" + ref.path + "]"
    )


def _invalid_upstream_body() -> WorkflowError:
    return WorkflowError("invalid_input")


async def _assert_expected_version(
    session: AsyncSession, model: Any, pk: int, expected: str | None,
) -> None:
    """update 工具的并发丢失更新守卫（**不是防伪造授权门**）。

        ``expected_version`` 由模型从 context_bundle / project_resources 的
        ``version`` 原样回传；服务端在这里按主键**当前读并加行锁**
        （``SELECT ... FOR UPDATE`` + ``populate_existing``），再用唯一真源
        ``target_version_token`` 重新计算比对。显式声明不匹配 → typed
        ``target_version_conflict``，且必须在任何 ``setattr`` / / 版本
        计数之前触发（零写）。

        行锁持有到本事务提交：两个事务拿同一 ``expected_version`` 并发写同一行
        时，后到者在前者提交后重新读到新版本并报冲突，不会 last-write-wins。
        锁序与 ``lock_api_for_write`` 一致（先父 Api 后子行）；本函数只锁目标
        行，调用方不得在拿锁后再反向锁其祖先。

        已知边界：无版本列的模型用 ``updated_at``，MySQL 秒级精度——同一秒
        内的纯内容修改可能漏判漂移。它挡的是跨请求的明显丢失更新，不是
        逐字节 CAS，也不是「客户端不能伪造」的授权判据（伪造匹配值只会
        让这次写通过版本门，仍要过权限 / 审批 / 输入校验）。
    """
    if expected is None:
        return
    row = (await session.execute(
        select(model)
        .where(model.id == int(pk))
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if row is None:
        return  # 存在性由各 executor 自己的 not_found 判据负责
    try:
        assert_target_version(expected, target_version_token(row))
    except TargetVersionConflict as exc:
        raise WorkflowError("target_version_conflict") from exc


def _resolved_upstream_body(
    body: str, upstream_api_id: int, typed_ref: StepOutputReference | None,
) -> str:
    """Replace the one declared plan-time placeholder, then scan with the engine."""
    if typed_ref is not None:
        body = body.replace(
            _UPSTREAM_REF_MARKER + typed_ref.step_id + ":" + typed_ref.path,
            str(upstream_api_id),
        )
    try:
        report: list[bool] = []
        refs = refs_for_save_template(
            body, {}, strict=True, report=report,
        )
    except ValueError as exc:
        raise _invalid_upstream_body() from exc
    if report or refs != {("api", upstream_api_id)}:
        raise _invalid_upstream_body()
    return body


class ProjectCreateInput(StrictContract):
    code: str = Field(min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    is_public: bool = False

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_base_path(cls, data):
        """base_path 不参与路由，字段下线。旧任务 input 里残留的
                值直接剔除——既不能 422（老任务还得能跑），也不能悄悄落库。
        """
        if isinstance(data, dict) and "base_path" in data:
            return {k: v for k, v in data.items() if k != "base_path"}
        return data


class ProjectUpdateInput(StrictContract):
    """补偿更新：只开放用户改得懂的字段，code 是路由标识不允许改。

    与产品 PUT /projects/{id} 同名同义；权限也同源（owner 或全局管理员，
    项目管理员不放开）。显式传 null 只对 description 有意义（清空），
    其余非空列传 null 直接拒绝，避免 AI 把必填列写坏。
    """

    project_id: int | StepOutputReference
    # 并发丢失更新守卫：context_bundle / project_resources 下发的 version
    # 原样回传；缺省保持旧行为（不校验）。不是授权判据。
    expected_version: str | None = Field(default=None, max_length=512)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    is_public: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_base_path(cls, data):
        """base_path 下线；旧任务/旧 planner 输出里的值静默剔除。"""
        if isinstance(data, dict) and "base_path" in data:
            return {k: v for k, v in data.items() if k != "base_path"}
        return data

    @model_validator(mode="after")
    def at_least_one_editable(self):
        changed = self.model_fields_set - {"project_id", "expected_version"}
        if not changed:
            raise ValueError("at least one editable field is required")
        for name in ("name", "is_public"):
            if name in changed and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class ProjectUndoDeleteInput(StrictContract):
    """撤销一次 AI 发起的项目删除。

        字段**故意不叫 ``project_id``**：项目已不存在，``requires_project``
        无从校验；而 router 的 ``authorize_step`` 会把 ``project_id`` 当作会话
        授权五元组里的项目键——用被删 id 去查「建项目」授权必然失配。改叫
        ``deleted_project_id`` 后授权键保持 ``project_id=None``，与 C6 建项目
        时落的 create 授权同键。
    """

    deleted_project_id: int | StepOutputReference
    # 可选的身份复核：用户点名了项目名就比对快照，防止 id 复用/说错对象。
    expected_name: str | None = Field(default=None, min_length=1, max_length=100)


class ApiCreateInput(StrictContract):
    project_id: int | StepOutputReference
    method: str = Field(min_length=3, max_length=10)
    path: str = Field(min_length=1, max_length=255)
    name: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    match_type: str = "exact"

    @field_validator("method")
    @classmethod
    def method_allowed(cls, value: str) -> str:
        value = value.upper()
        if value not in ALLOWED_METHODS:
            raise ValueError("unsupported HTTP method")
        return value

    @field_validator("path")
    @classmethod
    def path_safe(cls, value: str) -> str:
        if not value.startswith("/") or len(value) > 255 or "\x00" in value:
            raise ValueError("invalid API path")
        return value

    @field_validator("match_type")
    @classmethod
    def match_allowed(cls, value: str) -> str:
        if value not in {"exact", "template", "regex"}:
            raise ValueError("unsupported match type")
        return value


class ApiUpdateInput(StrictContract):
    """补偿更新：改已有接口，按 api_id 定位（不暴露 project_id）。

    权限走产品同一判据 can_write_project（owner/admin 成员可写），
    executor 内二次校验。path 的最终 match_type 与产品路由同源校验。
    """

    api_id: int | StepOutputReference
    # 同 project.update：服务端重读比对，缺省不校验。
    expected_version: str | None = Field(default=None, max_length=512)
    method: str | None = Field(default=None, min_length=3, max_length=10)
    path: str | None = Field(default=None, min_length=1, max_length=255)
    name: str | None = Field(default=None, max_length=100)
    description: str | None = None
    match_type: Literal["exact", "template", "contains", "regex"] | None = None

    @field_validator("method")
    @classmethod
    def method_allowed(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.upper()
        if value not in ALLOWED_METHODS:
            raise ValueError("unsupported HTTP method")
        return value

    @field_validator("path")
    @classmethod
    def path_safe(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value.startswith("/") or len(value) > 255 or "\x00" in value:
            raise ValueError("invalid API path")
        return value

    @model_validator(mode="after")
    def at_least_one_editable(self):
        changed = self.model_fields_set - {"api_id", "expected_version"}
        if not changed:
            raise ValueError("at least one editable field is required")
        for name in ("method", "path", "name", "match_type"):
            if name in changed and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


# 通过服务端内部 Mock 引擎执行一次试一试请求并落带 AI 标记的调用日志。
# 刻意不用 class docstring：Pydantic 会把它拷进 input_schema.description 挤占 api 域 8k 预算。
class ApiTrySendInput(StrictContract):
    api_id: int | StepOutputReference
    method: str | None = None
    path: str | None = None
    headers: dict[str, str] | None = None
    query: dict[str, str] | None = None
    body: str | None = None

    @field_validator("method")
    @classmethod
    def method_allowed(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.upper()
        if len(value) < 3 or len(value) > 10 or value not in ALLOWED_METHODS:
            raise ValueError("unsupported HTTP method")
        return value

    @field_validator("path")
    @classmethod
    def path_safe(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if (
            not value
            or not value.startswith("/")
            or len(value) > 255
            or any(c in value for c in ("\x00", "\r", "\n", "?", "#"))
            or ".." in value.split("/")
        ):
            raise ValueError("invalid API path")
        return value

    @field_validator("body")
    @classmethod
    def body_bounded(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 65536:
            raise ValueError("request body exceeds 64KB limit")
        return value

    @field_validator("headers", mode="before")
    @classmethod
    def headers_no_raw_crlf(cls, value: Any) -> Any:
        if isinstance(value, dict):
            for k, v in value.items():
                if isinstance(k, str) and any(c in k for c in ("\x00", "\r", "\n", ":")):
                    raise ValueError("invalid header name")
                if isinstance(v, str) and any(c in v for c in ("\x00", "\r", "\n")):
                    raise ValueError("invalid header value")
        return value

    @field_validator("headers")
    @classmethod
    def headers_safe(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return value
        if len(value) > 20:
            raise ValueError("too many headers (max 20)")
        for k, v in value.items():
            if not k or len(k) > 100 or any(c in k for c in ("\x00", "\r", "\n", ":")):
                raise ValueError("invalid header name")
            if len(v) > 2000 or any(c in v for c in ("\x00", "\r", "\n")):
                raise ValueError("invalid header value")
        return value

    @field_validator("query")
    @classmethod
    def query_safe(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return value
        if len(value) > 20:
            raise ValueError("too many query parameters (max 20)")
        for k, v in value.items():
            if not k or len(k) > 100:
                raise ValueError("invalid query parameter name")
            if len(v) > 2000:
                raise ValueError("invalid query parameter value")
        return value


class DirectoryCreateInput(StrictContract):
    project_id: int | StepOutputReference
    parent_id: int = Field(default=0, ge=0)
    name: str = Field(min_length=1, max_length=100)


class DirectoryUpdateInput(StrictContract):
    """改目录名 / 移动目录；两个字段都可选，至少给一个。"""

    directory_id: int | StepOutputReference
    name: str | None = Field(default=None, min_length=1, max_length=100)
    parent_id: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def at_least_one_editable(self):
        changed = self.model_fields_set - {"directory_id"}
        if not changed:
            raise ValueError("at least one editable field is required")
        for name in ("name", "parent_id"):
            if name in changed and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class TemplateCreateInput(StrictContract):
    api_id: int | StepOutputReference
    name: str = Field(default="默认响应", min_length=1, max_length=100)
    status_code: int = Field(default=200, ge=100, le=599)
    response_format: str = "json"
    response_body: str | None = Field(default=None, max_length=20000, description="Mock response template source. Faker expressions use parentheses, e.g. ${faker.user_name()} for a random username.")
    upstream_api_id: int | StepOutputReference | None = None
    upstream_response_field: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    output_field: str = Field(default="username", pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    upstream_ref_pattern: StepOutputReference | None = Field(
        default=None, exclude=True, alias="__upstream_ref_pattern",
    )

    @model_validator(mode="before")
    @classmethod
    def _capture_upstream_ref(cls, data):
        """从受限占位符恢复 typed reference，供执行期替换函数复用同一形状。

        workflow._resolve_refs 会把 upstream_api_id 解析成整数后再交给
        Pydantic；这里由计划正文中的唯一占位符还原 step_id/path，不另写
        表达式词法器，也不接受模型输出中的隐藏字段。
        """
        if isinstance(data, TemplateCreateInput) or not isinstance(data, dict):
            return data
        raw = {
            key: value for key, value in data.items()
            if key != "__upstream_ref_pattern"
        }
        if isinstance(raw.get("upstream_api_id"), int) and isinstance(raw.get("response_body"), str):
            body = raw["response_body"]
            marker = _UPSTREAM_REF_MARKER
            start = body.find(_UPSTREAM_REF_PREFIX + _UPSTREAM_REF_MARKER)
            if start >= 0:
                end = body.find("]", start)
                if end > start:
                    inner = body[start + len(_UPSTREAM_REF_PREFIX):end]
                    if inner.startswith(marker) and inner.count(":") == 2:
                        step_id, path = inner[len(marker):].split(":", 1)
                        if path.startswith("/"):
                            return {**raw, "__upstream_ref_pattern": {
                                "$ref": "step_output", "step_id": step_id,
                                "path": path,
                            }}
                return raw
        ref = data.get("upstream_api_id")
        if isinstance(ref, StepOutputReference):
            ref = ref.model_dump(by_alias=True)
        if isinstance(ref, dict):
            normalized = dict(ref)
            if "$ref" not in normalized and "ref" in normalized:
                normalized["$ref"] = normalized.pop("ref")
            if normalized.get("$ref") == "step_output":
                raw["__upstream_ref_pattern"] = normalized
        return raw

    @field_validator("response_format")
    @classmethod
    def format_allowed(cls, value: str) -> str:
        if value not in RESPONSE_FORMATS:
            raise ValueError("unsupported response format")
        return value

    @field_validator("response_body")
    @classmethod
    def json_body_valid(cls, value: str, info) -> str:
        if value is not None and info.data.get("response_format", "json") == "json":
            try:
                json.loads(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("JSON response templates must contain valid JSON text") from exc
        return value

    @model_validator(mode="after")
    def upstream_fields_paired(self):
        if (self.upstream_api_id is None) != (self.upstream_response_field is None):
            raise ValueError("upstream_api_id and upstream_response_field must be provided together")
        if self.upstream_api_id is None and not self.response_body:
            raise ValueError("response_body is required unless an upstream response field is configured")
        if self.upstream_api_id is None:
            return self
        if self.response_format not in {"json", "xml", "html", "text"}:
            raise ValueError("unsupported response format")
        if self.upstream_ref_pattern is None:
            # 计划输入里的字面量上游 id（如 upstream_api_id=12 +
            # ${upstream.api[12]...}）不是合法形态：要求计划期
            # 恰好一个受限占位符。执行期 workflow 解析 typed 引用时，
            # 正文里的 __step_output__ 标记会被 _capture_upstream_ref
            # 还原成 pattern，因此这里拒绝不会误伤执行期。
            if not self.response_body:
                if self.response_format != "json":
                    raise ValueError(
                        "response_body is required for non-JSON upstream templates"
                    )
                return self  # legacy JSON auto-template
            raise ValueError(
                "literal upstream reference is not allowed; "
                "use the restricted placeholder"
            )
        if self.upstream_ref_pattern.path != "/id":
            raise ValueError("upstream reference path must be /id")
        if not self.response_body:
            if self.response_format != "json":
                raise ValueError(
                    "response_body is required for non-JSON upstream templates"
                )
            return self  # legacy JSON auto-template (resolved at execution)
        expected = _upstream_reference(self.upstream_ref_pattern)
        if self.response_body.count(expected) != 1 or self.response_body.count(
            "__step_output__"
        ) != 1:
            raise ValueError(_UPSTREAM_REF_MESSAGE)
        # Use the engine's placeholder scanner, not a second expression lexer.
        spans, truncated = scan_placeholders_ex(self.response_body)
        expression = "default(" + expected + ".body." + self.upstream_response_field + ", '访客')"
        if truncated or len(spans) != 1:
            raise ValueError(_UPSTREAM_REF_MESSAGE)
        start, end, expr = spans[0]
        if (
            expr != expression
            or start < 0
            or self.response_body[start:start + 2] != "${"
            or end < 1
            or self.response_body[end - 1:end] != "}"
        ):
            raise ValueError(_UPSTREAM_REF_MESSAGE)
        return self

    @model_validator(mode="after")
    def asset_body_is_static_reference(self):
        """asset 格式的正文只能是整体静态 `asset:<正数>`。

        复用运行时 `parse_redirect_body` → `parse_asset_ref` 的同一解析真源，
        不另写 `asset:<id>` 正则：这里放过的形态必然也能被 `/mock` 渲染，
        两处口径不会分叉。占位符、typed step-output、前后缀与非正整数都在
        这一步拒绝；与 upstream 绑定共存时上面的 `upstream_fields_paired`
        先以 `unsupported response format` 拒绝。
        """
        if self.response_format != "asset":
            return self
        if self.upstream_api_id is not None:
            # 正常路径已由 upstream_fields_paired 拒绝；显式再挡一次，
            # 避免将来调整 validator 顺序后 asset 被套上上游渲染。
            raise ValueError("unsupported response format")
        if not self.response_body:
            raise ValueError("response_body is required unless an upstream response field is configured")
        # AssetError 是 ValueError 子类；文案取自规格 §9（单一真源）。
        parse_asset_ref(self.response_body)
        return self


class TemplateUpdateInput(StrictContract):
    """补偿更新：改已有响应模板，按 api_id + example_id 定位。

    只开放 name/status_code/response_format/response_body；匹配条件、
    延迟、默认标记等字段不在表单白名单内。显式 null 一律拒绝——更新工具
    的语义是「给新值」，不是「清空」。
    """

    api_id: int | StepOutputReference
    example_id: int | StepOutputReference
    # 目标示例（ApiExample）的版本：优先 latest_version_no 计数器。
    expected_version: str | None = Field(default=None, max_length=512)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    status_code: int | None = Field(default=None, ge=100, le=599)
    # 与创建侧共用同一个 RESPONSE_FORMATS 真源（asset 只在两边同时存在）。
    response_format: Literal[*RESPONSE_FORMATS] | None = None
    response_body: str | None = None

    @model_validator(mode="after")
    def at_least_one_editable(self):
        changed = self.model_fields_set - {
            "api_id", "example_id", "expected_version",
        }
        if not changed:
            raise ValueError("at least one editable field is required")
        for name in ("name", "status_code", "response_format", "response_body"):
            if name in changed and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self

    @model_validator(mode="after")
    def asset_body_is_static_reference(self):
        """asset 格式更新同样只接受整体静态 `asset:<正数>`。

        复用 `parse_asset_ref`（与 `/mock` 的 `parse_redirect_body` 同一真源）；
        占位符、前后缀、零/非正整数都拒。`response_body` 是 `str`，typed
        step-output 在类型层就被拒，不进入本校验器。
        """
        if self.response_format != "asset":
            return self
        if self.response_body is None:
            raise ValueError("response_body is required when response_format is asset")
        parse_asset_ref(self.response_body)
        return self

    @model_validator(mode="after")
    def body_cannot_carry_upstream_marker(self):
        """update 不设上游绑定声明：正文含上游引用一律拒绝。

        create 侧靠 upstream_api_id + 唯一受限占位符声明绑定；update 没有
        对应声明字段，带 `__step_output__` marker 或数字引用的正文落库后
        每次渲染都会失败（final review I-1）。含 64KB 正文时 find 是
        线性扫描，成本可忽略。
        """
        body = self.response_body
        if isinstance(body, str) and (
            "__step_output__" in body or "upstream.api[" in body
        ):
            raise ValueError(
                "upstream references are not allowed on update; "
                "recreate the template with an upstream binding instead"
            )
        return self


class ManualCheckpointInput(StrictContract):
    """混合执行人工接力检查点输入：零写副作用，暂停等待用户操作后继续或跳过。"""

    title: str = Field(min_length=1, max_length=120)
    instruction: str = Field(min_length=1, max_length=1000)
    action_kind: Literal[
        "configure_datasource",
        "upload_asset",
        "external_setup",
        "manual_verify",
        "other",
    ] = "other"
    project_id: int | StepOutputReference | None = None
    resume_goal: str = Field(default="", max_length=1000)
    skippable: bool = True

    @model_validator(mode="after")
    def validate_project_id(self):
        if isinstance(self.project_id, int) and self.project_id <= 0:
            raise ValueError("project_id must be a positive integer")
        return self


#: catalog 与 registry 的一致性只需在进程内校验一次：不一致必须让首个
#: build_registry 直接失败，而不是等到用户触发某个工具才发现能力面漂移。
_registry_catalog_checked = False


def _validate_catalog_once(registry: ToolRegistry) -> None:
    global _registry_catalog_checked
    if _registry_catalog_checked:
        return
    from app.services.ai_assistant.v2.catalog import validate_catalog

    validate_catalog(registry)
    _registry_catalog_checked = True


# ---------------------------------------------------------------------------
# M-8：运行期副作用可见与挂载拦截（验收 67）
# ---------------------------------------------------------------------------
#: 系统设置键：模板运行时副作用总闸。
ALLOW_RUNTIME_EFFECTS_SETTING = "allow_runtime_effects"


async def runtime_effects_allowed(session) -> bool:
    """读总闸；键缺省/读取失败一律按关闭（fail-closed）。"""
    return await get_bool_setting(session, ALLOW_RUNTIME_EFFECTS_SETTING, False)


def _scan_http_effect_calls(expr: str, found: list[str]) -> None:
    """在一条表达式里找 ``http_*`` Call 节点（含嵌套调用，如 repeat 参数）。

    解析复用沙箱环境自身的 Jinja 解析器：不另写正则/第二份词法器。
    语法错由既有校验路径报，这里静默跳过（只看副作用）。
    """
    try:
        tree = get_env().parse("${" + expr + "}")
    except Exception:  # noqa: BLE001 —— 语法错不在这里重复报
        return
    for node in tree.find_all(_jinja_nodes.Call):
        callee = node.node
        if not (
            isinstance(callee, _jinja_nodes.Name)
            and callee.name in HTTP_EFFECT_FUNCTIONS
        ):
            continue
        found.append(callee.name)
        # http_request(method, url, ...) 的 URL 在第 2 个位置参数；
        # 其余四个函数都是 (url, ...)。从真实签名派生而不是抄死下标。
        url_index = 1 if callee.name == "http_request" else 0
        arg = node.args[url_index] if len(node.args) > url_index else None
        if isinstance(arg, _jinja_nodes.Const) and isinstance(arg.value, str):
            found.append(f"url:{arg.value}")
        else:
            found.append("url:dynamic")


def _iter_bare_json_conditions(node: Any) -> list[str]:
    """收集 JSON 指令里会被求值的**裸表达式**：``$if`` / ``$switch[].$if``。

        它们没有 ``${}`` 包装，只扫占位符会漏掉
        ``{"$if": "http_get(url).status == 200"}`` 这类副作用。
        ``$raw`` 的值原样输出、引擎不求值，整棵子树跳过。
    """
    out: list[str] = []
    if isinstance(node, dict):
        if "$raw" in node:
            return out
        condition = node.get("$if")
        if isinstance(condition, str):
            out.append(condition)
        branches = node.get("$switch")
        if isinstance(branches, list):
            for branch in branches:
                if not isinstance(branch, dict):
                    continue
                cond = branch.get("$if")
                if isinstance(cond, str):
                    out.append(cond)
                for key in ("$then", "$else"):
                    if key in branch:
                        out.extend(_iter_bare_json_conditions(branch[key]))
        for key, value in node.items():
            if key in _RESERVED_KEYS:
                continue
            out.extend(_iter_bare_json_conditions(value))
        if isinstance(condition, str):
            for key in ("$then", "$else"):
                if key in node:
                    out.extend(_iter_bare_json_conditions(node[key]))
    elif isinstance(node, list):
        for item in node:
            out.extend(_iter_bare_json_conditions(item))
    return out


def template_runtime_effects(text: str | None) -> tuple[str, ...]:
    """扫描模板正文里**实际**的 ``http_*`` 调用（函数名 + 字面量 URL）。

        覆盖两个求值面：``${...}`` 占位符与 JSON 指令的**裸条件**
        （``$if`` / ``$switch[].$if``）。生成期自检与挂载闸共用本函数
        只扫 ``${}`` 会让 ``{"$if": "http_get(url)..."}`` 静默绕过。

        解析复用沙箱环境自身的 Jinja 解析器：不另写正则/第二份词法器
        （手写解析器与引擎口径漂移是已知缺陷源）。占位符扫描截断时返回
        ``("scan_truncated",)``，调用方按「有副作用」处理（fail-closed）。

        返回形如 ``("http_request", "url:https://example.com")``；动态 URL 记
        ``url:dynamic``。仅用于展示与开关关闭时的拒绝，不在这里做 SSRF 判定
        （执行期仍由 ``http_fns._safe_url`` 兜底）。
    """
    if not isinstance(text, str) or not text:
        return ()
    spans, truncated = scan_placeholders_ex(text)
    found: list[str] = []
    if truncated:
        found.append("scan_truncated")
    for _start, _end, expr in spans:
        if expr:
            _scan_http_effect_calls(expr, found)
    try:
        parsed = json.loads(text)
    except Exception:  # noqa: BLE001 —— text 模式/非法 JSON：没有指令条件
        parsed = None
    if parsed is not None:
        for condition in _iter_bare_json_conditions(parsed):
            _scan_http_effect_calls(condition, found)
    return tuple(dict.fromkeys(found))


#: C4 生成期自检的 ``render_state`` 三态。
RENDER_VALIDATED = "render_validated"
RENDER_DEFERRED = "render_deferred"
RENDER_FAILED = "render_failed"

#: C4 生成期**硬禁止**的副作用函数：它失败即抛错，生成期无法
#: 真实验证，模型应改用 ``http_try``；其余 ``http_*`` 只判 ``render_deferred``。
#: 禁止在提示词之外只靠文案——模型漏看提示词时由这里兜底。
C4_FORBIDDEN_FUNCTIONS = frozenset({"http_require"})
C4_FORBIDDEN_REPLACEMENT = "http_try"


@dataclass(frozen=True)
class TemplateSelfCheck:
    """C4 生成自检结论；``render_state is None`` 表示可以进入真实渲染。"""

    render_state: str | None
    effects: tuple[str, ...] = ()
    error: str | None = None


_SCAN_TRUNCATED_MESSAGE = (
    "[lint_scan_truncated] 模板里有过多未闭合的 `${`，静态检查已中止 —— "
    "**后面的表达式没有被检查**。请先修掉这些未闭合的 `${`"
    "（常见原因：该写字面量 `$${` 的地方写成了 `${`，或漏了 `}`）。"
)

#: repeat 循环变量（与 ``json_ast._make_loop_ctx`` 注入的键同名）。
_REPEAT_SCOPE_NAMES = frozenset({"index", "index1", "total", "first", "last"})
#: ``repeat(items, as='x')`` 里 ``as`` 的名字。语法真源在
#: ``json_ast._eval_repeat_args``（那里同时做求值）；这里只做静态取名字。
_REPEAT_AS_RE = re.compile(r",\s*as\s*=\s*['\"]([A-Za-z_]\w*)['\"]\s*$")


class _TemplateScanTruncated(Exception):
    """占位符扫描预算耗尽：fail-closed，不把「没检查完」当通过。"""


@lru_cache(maxsize=1)
def _known_template_names() -> frozenset[str]:
    """模板表达式可见的顶层名字：默认上下文键 + 内置函数名（同一真源）。"""
    names = set(build_default_context().keys())
    names.update(build_function_namespace().keys())
    return frozenset(names)


def _collect_string_expressions(
    value: str,
    scope: frozenset[str],
    out: list[tuple[str, frozenset[str]]],
) -> None:
    spans, truncated = scan_placeholders_ex(value)
    if truncated:
        raise _TemplateScanTruncated
    for _start, _end, expr in spans:
        if expr:
            out.append((expr, scope))


def _collect_json_expressions(
    node: Any,
    scope: frozenset[str],
    out: list[tuple[str, frozenset[str]]],
) -> None:
    """收集 JSON 模板里**会被求值**的表达式及其局部名字作用域。

    - ``$raw`` 的值原样输出，整棵子树跳过；
    - ``$set`` 变量按顺序对同一对象子树可见；
    - 数组首元素 ``${repeat(...)}`` 是伪函数：``repeat`` 只在该位置已知，
      元素子树额外可见 index/index1/total/first/last 与 ``as='x'`` 的名字。
    """
    if isinstance(node, str):
        _collect_string_expressions(node, scope, out)
        return
    if isinstance(node, list):
        if node and isinstance(node[0], str):
            repeat_args = _parse_repeat_directive(node[0])
            if repeat_args is not None:
                out.append(("repeat(" + repeat_args + ")", scope | {"repeat"}))
                loop_names = set(_REPEAT_SCOPE_NAMES)
                match = _REPEAT_AS_RE.search(repeat_args)
                if match:
                    loop_names.add(match.group(1))
                child_scope = frozenset(set(scope) | loop_names)
                for item in node[1:]:
                    _collect_json_expressions(item, child_scope, out)
                return
        for item in node:
            _collect_json_expressions(item, scope, out)
        return
    if not isinstance(node, dict):
        return
    if "$raw" in node:
        return
    local = set(scope)
    set_def = node.get("$set")
    if isinstance(set_def, dict):
        for name, value in set_def.items():
            _collect_json_expressions(value, frozenset(local), out)
            if isinstance(name, str):
                local.add(name)
    local_scope = frozenset(local)
    condition = node.get("$if")
    if isinstance(condition, str):
        out.append((condition, local_scope))
    branches = node.get("$switch")
    if isinstance(branches, list):
        for branch in branches:
            if not isinstance(branch, dict):
                continue
            cond = branch.get("$if")
            if isinstance(cond, str):
                out.append((cond, local_scope))
            for key in ("$then", "$else"):
                if key in branch:
                    _collect_json_expressions(branch[key], local_scope, out)
    for key, value in node.items():
        if key in _RESERVED_KEYS:
            continue
        _collect_json_expressions(value, local_scope, out)
    if isinstance(condition, str):
        for key in ("$then", "$else"):
            if key in node:
                _collect_json_expressions(node[key], local_scope, out)


def _deferred_static_error(text: str, mode: str) -> str | None:
    """deferred 模板的 undefined/语法静态检查；返回第一条可回喂的错误。"""
    exprs: list[tuple[str, frozenset[str]]] = []
    try:
        if mode == "json":
            try:
                parsed = json.loads(text)
            except Exception:  # noqa: BLE001 —— 非法 JSON 由 validate 前置分支报
                parsed = None
            if parsed is not None:
                _collect_json_expressions(parsed, frozenset(), exprs)
            else:
                _collect_string_expressions(text, frozenset(), exprs)
        else:
            _collect_string_expressions(text, frozenset(), exprs)
    except _TemplateScanTruncated:
        return _SCAN_TRUNCATED_MESSAGE
    env = get_env()
    known = _known_template_names()
    parsed: list[tuple[Any, frozenset[str]]] = []
    for expr, extra in exprs:
        try:
            tree = env.parse("${" + expr + "}")
        except Exception as exc:  # noqa: BLE001 —— 转成可回喂的文本
            return f"[template_self_check_syntax] 表达式 `{expr}` 无法编译：{exc}"
        # 硬禁止先于 undefined 判、且跨全部表达式先扫一遍：结论与表达式
        # 顺序无关，模型拿到的错误稳定可回喂。
        for node in tree.find_all(_jinja_nodes.Name):
            if node.name in C4_FORBIDDEN_FUNCTIONS:
                return (
                    f"[template_self_check_forbidden] C4 生成期禁止 "
                    f"{node.name}，请改用 {C4_FORBIDDEN_REPLACEMENT}"
                    "（失败不抛错，返回 ok=false）。"
                )
        parsed.append((tree, extra))
    for tree, extra in parsed:
        for name in _jinja_meta.find_undeclared_variables(tree):
            if name in known or name in extra:
                continue
            return (
                f"[template_self_check_undefined] 模板引用了未定义的变量 `{name}`"
                "（含 http_* 的模板跳过真实渲染，静态检查不会放行未知名字）。"
            )
    return None


def template_self_check(
    text: str | None, *, mode: str = "json",
) -> TemplateSelfCheck:
    """C4 生成期自检：含 ``http_*`` 的模板**不真实渲染**（0 外呼）。

    - 无副作用：``render_state is None``，交给调用方按既有子进程链路渲染；
    - 有副作用且静态检查通过：``render_deferred``（语法/编译通过，但真实
      执行未验证，不得显示为完整成功）；
    - 有副作用但静态检查失败：``render_failed``（含扫描截断，fail-closed）。

    静态检查与引擎同口径：占位符用 ``scan_placeholders_ex``，表达式解析用
    沙箱自身的 Jinja env（``meta.find_undeclared_variables``）。
    """
    if not isinstance(text, str) or not text:
        return TemplateSelfCheck(None)
    effects = template_runtime_effects(text)
    if not effects:
        return TemplateSelfCheck(None)
    error = _deferred_static_error(text, mode)
    if error:
        return TemplateSelfCheck(RENDER_FAILED, effects, error)
    return TemplateSelfCheck(RENDER_DEFERRED, effects, None)


def _raise_runtime_effect_not_allowed(
    what: str, effects: tuple[str, ...],
) -> None:
    raise WorkflowError(
        "runtime_effect_not_allowed",
        f"{what}含运行期副作用（{', '.join(effects)}），默认禁止挂载；"
        f"请先在系统设置开启 {ALLOW_RUNTIME_EFFECTS_SETTING}。",
    )


async def _assert_operation_mount_allowed(session, ops) -> tuple[str, ...]:
    """前置/后置挂载闸：按**操作行**判定，不看 ToolDefinition 静态字段。"""
    effects = tuple(sorted({
        effect for op in ops for effect in operation_side_effects(op)
    }))
    if effects and not await runtime_effects_allowed(session):
        targets = "、".join(
            str(getattr(op, "name", None) or getattr(op, "id", "?"))
            for op in ops if is_runtime_effect_operation(op)
        )
        _raise_runtime_effect_not_allowed(f"操作「{targets}」", effects)
    return effects


async def _assert_template_mount_allowed(
    session, text: str | None, *, what: str,
) -> tuple[str, ...]:
    """模板挂载闸：按**本次正文**里实际的 http_* 调用判定。"""
    effects = template_runtime_effects(text)
    if effects and not await runtime_effects_allowed(session):
        _raise_runtime_effect_not_allowed(what, effects)
    return effects


#: 只读工具列表信封的单次返回上限。与现有 50 条上限（对话/任务列表、
#: page_state 采样、context_bundle scope）保持同一数量级；调用方可用更小值。
READ_TOOL_MAX_ITEMS = 50


class ProjectListInput(StrictContract):
    limit: int = Field(READ_TOOL_MAX_ITEMS, ge=1, le=READ_TOOL_MAX_ITEMS)
    search: str | None = Field(None, max_length=100)


# NOTE: 该 executor 暂不注册到 build_registry —— catalog.py 由
# 持有且目前没有 implemented 的 read 条目，先注册会被 _validate_catalog_once
# 拒绝；等 补 (project, list) 后再接线。
async def list_projects_for_ai(
    session, user, data: ProjectListInput,
) -> dict[str, Any]:
    """Read tool: list projects visible to ``user`` with the truncation envelope.

    返回形状固定为 ``{"truncated": bool, "total": int, "items": [...]}``：
    ``truncated`` 始终存在（未超限时为 False），``total`` 是裁剪前的全量计数；
    行查询取 ``limit + 1``，由数据库决定是否还有下一页，绝不先全量再切片。
    """
    conditions = []
    if not bool(getattr(user, "is_admin", False)):
        conditions.append(visible_project_clause(user))
    if data.search:
        like = f"%{data.search}%"
        conditions.append(or_(Project.name.like(like), Project.code.like(like)))

    base = select(Project)
    if conditions:
        base = base.where(*conditions)
    total = (await session.execute(
        select(func.count()).select_from(base.subquery())
    )).scalar_one()
    rows = (await session.execute(
        base.order_by(Project.id.desc()).limit(data.limit + 1)
    )).scalars().all()
    truncated = len(rows) > data.limit
    items = [
        {"id": row.id, "code": row.code, "name": row.name,
         "is_public": row.is_public}
        for row in rows[:data.limit]
    ]
    return {"truncated": truncated, "total": total, "items": items}


def build_registry(session, user, *, locale: str | None = None) -> ToolRegistry:
    """Bind async DB executors to this request; never share a session globally."""

    async def create_project(data: ProjectCreateInput) -> dict[str, Any]:
        payload = ProjectCreate(
            code=data.code, name=data.name, description=data.description,
            is_public=data.is_public,
        )
        # requires_project=False：authorize_step 没有项目锁可持、也不会刷新
        # 身份。创建前必须自己当前读 User —— 请求开始后被删除的用户不能
        # 用旧快照写出 owner 指向不存在用户的孤儿项目（零外键库不报错）。
        from app.deps import refresh_actor_current

        fresh = await refresh_actor_current(session, user)
        if fresh is None:
            raise WorkflowError("project_write_forbidden")
        try:
            row = await create_project_use_case(
                session, body=payload, owner=fresh, accept_language=locale,
            )
        except ProjectCodeExistsError as exc:
            raise ValueError("project_code_exists") from exc
        return {"id": row.id, "code": row.code, "name": row.name}

    async def create_api(data: ApiCreateInput) -> dict[str, Any]:
        project_id = data.project_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise ValueError("project reference was not resolved")
        # H5（发布后加固）：去重是 check-then-insert，没有唯一约束兜底。并发
        # 的两个任务会在各自快照里都看不到对方，双双落库。先用项目行锁把
        # 同一项目的 create_api 串行化——锁序按项目既定协议「Project 首锁」，
        # 本执行器此前不持任何行锁；拿锁后再做查重与插入。
        # 查重必须是**当前读**（FOR UPDATE）：同一事务里若先发生过普通读，
        # REPEATABLE READ 的旧快照不会因为拿到项目锁而刷新，普通 SELECT 仍
        # 看不到对方刚提交的行。
        locked_project = (await session.execute(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update()
        )).scalar_one_or_none()
        if locked_project is None:
            raise WorkflowError("project_not_found")
        payload = ApiCreate(
            method=data.method, path=data.path, name=data.name,
            description=data.description, match_type=data.match_type,
        )
        row = Api(
            project_id=project_id, directory_id=payload.directory_id,
            method=payload.method, path=payload.path, match_type=payload.match_type,
            priority=payload.priority, name=payload.name or payload.path[:100],
            description=payload.description,
        )
        if payload.match_type == "template":
            validate_template_path(payload.path)
        elif payload.match_type == "regex":
            await asyncio.to_thread(validate_regex_path, payload.path)
        # 确定性去重闸门（真实 LLM E2E，项目 82 实测）：模型按裁剪后的清单
        # 续编号时会撞上未看见的既有接口。同一 project 下 method+path 相同
        # 一律拒绝落库，避免「AI 重复建同路径」静默发生；不同 method 与不同
        # 项目不受影响（产品路由保持可建重名的既有行为，本闸只约束 AI）。
        duplicate_id = (await session.execute(
            select(Api.id)
            .where(
                Api.project_id == project_id,
                Api.method == payload.method,
                Api.path == payload.path,
            )
            .order_by(Api.id.asc())
            .limit(1)
            # 当前读：绕开事务的旧 RR 快照；项目 X 锁已把同项目创建串行化，
            # 这里不会与另一个 api.create 互相等待。
            .with_for_update()
        )).scalar_one_or_none()
        if duplicate_id is not None:
            raise WorkflowError(
                "api_exists",
                {
                    "message": (
                        f"项目里已有 {payload.method} {payload.path} 的接口"
                        f"（id={duplicate_id}），未重复创建。"
                    ),
                    "message_en": (
                        f"An API with {payload.method} {payload.path} already "
                        f"exists (id={duplicate_id}); nothing was created."
                    ),
                    "existing_api_id": int(duplicate_id),
                    "method": payload.method,
                    "path": payload.path,
                },
            )
        session.add(row)
        await session.flush()
        snapshot = ApiRead.model_validate(row).model_dump(mode="json")
        await write_audit(
            session, project_id=project_id, user=user, action="create",
            resource_type="api", resource_id=row.id,
            resource_name=f"{row.method} {row.path}",
            snapshot_before=None, snapshot_after=snapshot,
        )
        return {"id": row.id, "project_id": row.project_id,
                "method": row.method, "path": row.path, "name": row.name}

    async def create_template(data: TemplateCreateInput) -> dict[str, Any]:
        api_id = data.api_id
        if not isinstance(api_id, int) or isinstance(api_id, bool):
            raise ValueError("API reference was not resolved")
        response_body = data.response_body or "{}"
        if data.upstream_api_id is not None:
            upstream_api_id = data.upstream_api_id
            if not isinstance(upstream_api_id, int) or isinstance(upstream_api_id, bool):
                raise WorkflowError("invalid_input")
            if not data.response_body:
                if data.response_format != "json":
                    # 与 TemplateCreateInput 同判据：非 JSON 没有可用的
                    # legacy 自动模板，忽略正文格式会丢失兜底语义。
                    raise WorkflowError("invalid_input")
                upstream_expr = "$" + "{upstream.api[" + str(upstream_api_id) + "].body." + data.upstream_response_field + "}"
                response_body = json.dumps({data.output_field: upstream_expr}, ensure_ascii=False)
            else:
                # workflow._resolve_refs replaced the typed reference with the
                # integer before this model was revalidated; reconstruct the
                # same restricted pattern from the original step input field.
                # 计划里直接给字面量 int id + 数字引用是 禁止的
                # 形态；模型校验器已拒绝，这里再挡一次防御层。
                typed_ref = data.upstream_ref_pattern
                if typed_ref is None:
                    raise WorkflowError("invalid_input")
                response_body = _resolved_upstream_body(
                    response_body, upstream_api_id, typed_ref,
                )
        api = await session.get(Api, api_id)
        if api is None:
            raise ValueError("api_not_found")
        if data.upstream_api_id is not None:
            upstream_api_id = data.upstream_api_id
            if not isinstance(upstream_api_id, int) or isinstance(upstream_api_id, bool):
                raise ValueError("upstream API reference was not resolved")
            source_api = await session.get(Api, upstream_api_id)
            if source_api is None or source_api.project_id != api.project_id:
                raise ValueError("upstream_api_must_belong_to_same_project")
        payload = ExampleCreate(
            name=data.name, status_code=data.status_code,
            response_format=data.response_format, response_body=response_body,
            is_default=True,
        )
        # M-8：模板每次 /mock 都会渲染；含 http_* 的正文是运行期副作用，
        # 默认拒绝落库（按本次正文实际函数名判，不按静态 side_effects 声明）。
        template_effects = await _assert_template_mount_allowed(
            session, payload.response_body, what="响应模板",
        )
        await lock_api_for_write(session, api.id)
        await clear_other_defaults(session, api.id, keep_id=None)
        row = ApiExample(
            api_id=api.id, name=payload.name, status_code=payload.status_code,
            response_format=payload.response_format, response_body=payload.response_body,
            response_headers=payload.response_headers, match_headers=payload.match_headers,
            match_query=payload.match_query, match_body=payload.match_body,
            match_mode=payload.match_mode, match_path_params=payload.match_path_params,
            pre_steps=payload.pre_steps, response_delay=payload.response_delay,
            delay_strategy=payload.delay_strategy, delay_min=payload.delay_min,
            delay_max=payload.delay_max, is_default=True,
            asset_delivery=payload.asset_delivery,
        )
        refs = await asyncio.to_thread(
            refs_for_save_template, payload.response_body, payload.response_headers,
            strict=True,
        )
        row.upstream_refs = refs_to_column(refs)
        row._upstream_refs_precomputed = True
        session.add(row)
        await session.flush()
        snapshot = ExampleRead.model_validate(row).model_dump(mode="json")
        await write_audit(
            session, project_id=api.project_id, user=user, action="create",
            resource_type="example", resource_id=row.id, resource_name=row.name,
            snapshot_before=None, snapshot_after=snapshot,
        )
        await record_version(session, row, source="create", user_id=user.id)
        return {"id": row.id, "api_id": row.api_id, "name": row.name,
                "status_code": row.status_code, "response_body": row.response_body,
                "side_effects": list(template_effects)}

    async def update_project(data: ProjectUpdateInput) -> dict[str, Any]:
        from app.deps import refresh_actor_current

        project_id = data.project_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        fresh = await refresh_actor_current(session, user)
        project = (await session.execute(
            select(Project).where(Project.id == project_id)
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        if project is None:
            raise WorkflowError("project_not_found")
        # 用户 裁决：只允许 owner 或全局管理员修改，项目管理员
        # （ProjectMember.role == "admin"）不放开。与 require_owner 同口径。
        if fresh is None or (
            not getattr(fresh, "is_admin", False) and project.owner_id != fresh.id
        ):
            raise WorkflowError("project_write_forbidden")
        await _assert_expected_version(
            session, Project, project.id, data.expected_version,
        )
        changes = {
            key: getattr(data, key) for key in data.model_fields_set
            if key not in {"project_id", "expected_version"}
        }
        payload = ProjectUpdate(**changes)
        provided = payload.model_dump(exclude_unset=True)
        snapshot_before = ProjectRead.model_validate(project).model_dump(mode="json")
        for key, value in provided.items():
            setattr(project, key, value)
        await session.flush()
        await session.refresh(project)
        snapshot_after = ProjectRead.model_validate(project).model_dump(mode="json")
        if snapshot_after != snapshot_before:
            await write_audit(
                session, project_id=project.id, user=fresh, action="update",
                resource_type="project", resource_id=project.id,
                resource_name=project.name,
                snapshot_before=snapshot_before, snapshot_after=snapshot_after,
            )
        return {
            "id": project.id, "name": project.name,
            "is_public": project.is_public,
        }

    async def undo_project_delete(
        data: ProjectUndoDeleteInput,
    ) -> dict[str, Any]:
        """撤销一次 AI 发起的项目删除。

                定位口径：最近一条针对该项目的删除，且快照带 AI 删除标记
                （``RESTORE_BLOCKED_KEY == "ai_assistant_delete"``）。人工删除的
                项目不走本工具——那是产品页的还原面（仅 admin），两类入口的
                判据不能混成一份。

                身份/归属：原项目 owner 或全局管理员。项目行已不存在，做不了成员
                校验；这正是产品 /audit restore 对已删项目「仅 admin」的原因，本
                工具在此基础上放行原 owner（撤销自己的删除）。``requires_project``
                为 False，authorize_step 没有项目锁也不会刷新身份；执行器自己在
                权限判定前当前读 User —— 等待期间被降权的管理员、被删除的用户
                都不能凭请求期快照撤销（否则还会恢复出 owner 指向已删用户的孤儿）。

                恢复范围：只重建项目骨架（目录/接口/模板/成员）。级联删掉的
                数据源、令牌、评论、AI 会话不在快照结构里，不会回来——返回值用
                ``restored_skeleton_only`` 明示，绝不假装完整还原。
        """
        from app.models.audit_log import AuditLog
        from app.services.recycle import (
            RESTORE_BLOCKED_KEY, restore_project_from_snapshot,
        )

        source_id = data.deleted_project_id
        if not isinstance(source_id, int) or isinstance(source_id, bool):
            raise WorkflowError("project reference was not resolved")
        # 锁后当前读身份：本工具没有项目行锁可等，但 authorize_step 的
        # 任务行锁等待同样是窗口（管理员/owner 可能已被降权或删除）。
        from app.deps import refresh_actor_current

        fresh = await refresh_actor_current(session, user)
        if fresh is None:
            raise WorkflowError("project_write_forbidden")
        audit = (await session.execute(
            select(AuditLog).where(
                AuditLog.resource_type == "project",
                AuditLog.action == "delete",
                AuditLog.resource_id == source_id,
            ).order_by(AuditLog.id.desc()).limit(1)
        )).scalars().first()
        if audit is None:
            raise WorkflowError("undo_source_not_found")
        snapshot = audit.snapshot_before
        if (
            not isinstance(snapshot, dict)
            or snapshot.get(RESTORE_BLOCKED_KEY) != "ai_assistant_delete"
        ):
            # 人工删除（无标记）或撤销留痕（ai_undo_marker）：交给页/
            # 人工处理，不在 AI 工具里扩大还原面。
            raise WorkflowError("undo_source_not_ai_delete")
        if not snapshot.get("code") or not snapshot.get("name"):
            raise WorkflowError("undo_snapshot_incomplete")
        if (
            not getattr(fresh, "is_admin", False)
            and snapshot.get("owner_id") != fresh.id
        ):
            raise WorkflowError("project_write_forbidden")
        if (
            data.expected_name is not None
            and snapshot.get("name") != data.expected_name
        ):
            raise WorkflowError("undo_target_mismatch")
        project = await restore_project_from_snapshot(
            session, snapshot, fallback_owner_id=fresh.id,
            # 精确放行 AI 删除标记：产品页路径不传这个参数。
            allow_blocked=("ai_assistant_delete",),
        )
        await write_audit(
            session, project_id=project.id, user=fresh, action="create",
            resource_type="project", resource_id=project.id,
            resource_name=project.name,
            snapshot_before=None,
            # action=create：产品页不支持从 create 还原，这条恢复
            # 留痕不会被当成「可再还原一次」的按钮。
            snapshot_after={
                "id": project.id, "code": project.code,
                "restored_from_audit_id": audit.id,
                "source_project_id": source_id,
            },
        )
        return {
            "id": project.id, "code": project.code, "name": project.name,
            "restored_from_audit_id": audit.id,
            "source_project_id": source_id,
            "restored_skeleton_only": True,
        }

    async def update_api(data: ApiUpdateInput) -> dict[str, Any]:
        api_id = data.api_id
        if not isinstance(api_id, int) or isinstance(api_id, bool):
            raise WorkflowError("api reference was not resolved")
        api = await session.get(Api, api_id)
        if api is None:
            raise WorkflowError("api_not_found")
        project = await session.get(Project, api.project_id)
        if project is None:
            raise WorkflowError("project_not_found")
        # 与产品 PUT /apis/{id} 同源：项目写成员（含 owner/项目管理员）。
        if not await can_write_project(session, project, user):
            raise WorkflowError("project_write_forbidden")
        await _assert_expected_version(
            session, Api, api.id, data.expected_version,
        )
        changes = {
            key: getattr(data, key) for key in data.model_fields_set
            if key not in {"api_id", "expected_version"}
        }
        payload = ApiUpdate(**changes)
        # 与人工 PUT /apis/{id} 共用同一段更新业务（组合路径校验、显式字段
        # 写入、flush 与前后快照）；授权/版本门//事务仍由本执行器保留。
        try:
            snapshot_before, snapshot_after = await api_service.apply_api_update(
                session, api=api, update=payload,
            )
        except api_service.InvalidMatchPath as exc:
            raise WorkflowError("invalid_match_path") from exc
        if snapshot_after != snapshot_before:
            await write_audit(
                session, project_id=api.project_id, user=user, action="update",
                resource_type="api", resource_id=api.id,
                resource_name=f"{api.method} {api.path}",
                snapshot_before=snapshot_before, snapshot_after=snapshot_after,
            )
        return {
            "id": api.id, "project_id": api.project_id,
            "method": api.method, "path": api.path, "name": api.name,
        }

    def _directory_workflow_error(exc: AppError) -> WorkflowError:
        """目录校验复用产品路由的单一实现，只把错误码翻译成 tool 码。"""
        if exc.key == "errors.directory.nameTaken":
            return WorkflowError("directory_name_taken")
        if exc.key == "errors.directory.notFound":
            return WorkflowError("directory_not_found")
        return WorkflowError("invalid_directory_parent")

    async def create_directory(data: DirectoryCreateInput) -> dict[str, Any]:
        project_id = data.project_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        project = await session.get(Project, project_id)
        if project is None:
            raise WorkflowError("project_not_found")
        if not await can_write_project(session, project, user):
            raise WorkflowError("project_write_forbidden")
        # 与产品 POST /projects/{id}/directories 共用同一份校验/创建/快照。
        try:
            row, snapshot = await directory_service.apply_create(
                session, project_id=project_id,
                parent_id=data.parent_id, name=data.name,
            )
        except AppError as exc:
            raise _directory_workflow_error(exc) from exc
        await write_audit(
            session, project_id=project_id, user=user, action="create",
            resource_type="directory", resource_id=row.id,
            resource_name=row.name, snapshot_before=None,
            snapshot_after=snapshot,
        )
        return {
            "id": row.id, "project_id": row.project_id,
            "parent_id": row.parent_id, "name": row.name,
        }

    async def update_directory(data: DirectoryUpdateInput) -> dict[str, Any]:
        directory_id = data.directory_id
        if not isinstance(directory_id, int) or isinstance(directory_id, bool):
            raise WorkflowError("directory reference was not resolved")
        directory = await session.get(Directory, directory_id)
        if directory is None:
            raise WorkflowError("directory_not_found")
        project = await session.get(Project, directory.project_id)
        if project is None:
            raise WorkflowError("project_not_found")
        if not await can_write_project(session, project, user):
            raise WorkflowError("project_write_forbidden")
        try:
            directory, snapshot_before, snapshot_after = (
                await directory_service.apply_update(
                    session, directory=directory, project_id=project.id,
                    name=data.name, parent_id=data.parent_id,
                )
            )
        except directory_service.DirectoryNotFound:
            raise WorkflowError("directory_not_found")
        except AppError as exc:
            raise _directory_workflow_error(exc) from exc
        if snapshot_after != snapshot_before:
            await write_audit(
                session, project_id=project.id, user=user, action="update",
                resource_type="directory", resource_id=directory.id,
                resource_name=directory.name,
                snapshot_before=snapshot_before, snapshot_after=snapshot_after,
            )
        return {
            "id": directory.id, "project_id": directory.project_id,
            "parent_id": directory.parent_id, "name": directory.name,
        }

    async def update_template(data: TemplateUpdateInput) -> dict[str, Any]:
        api_id = data.api_id
        example_id = data.example_id
        if not isinstance(api_id, int) or isinstance(api_id, bool):
            raise WorkflowError("api reference was not resolved")
        if not isinstance(example_id, int) or isinstance(example_id, bool):
            raise WorkflowError("example reference was not resolved")
        api = await session.get(Api, api_id)
        if api is None:
            raise WorkflowError("api_not_found")
        example = await session.get(ApiExample, example_id)
        if example is None or example.api_id != api.id:
            # 不存在与「不属于该接口」同码：跨接口 id 不构成存在性 oracle。
            raise WorkflowError("example_not_in_api")
        project = await session.get(Project, api.project_id)
        if project is None:
            raise WorkflowError("project_not_found")
        if not await can_write_project(session, project, user):
            raise WorkflowError("project_write_forbidden")
        await _assert_expected_version(
            session, ApiExample, example.id, data.expected_version,
        )
        changes = {
            key: getattr(data, key) for key in data.model_fields_set
            if key not in {"api_id", "example_id", "expected_version"}
        }
        payload = ExampleUpdate(**changes)
        provided = payload.model_dump(exclude_unset=True)
        body_changed = (
            "response_body" in provided
            and provided["response_body"] != example.response_body
        )
        if body_changed and len(provided["response_body"]) > MAX_RESPONSE_BODY_CHARS:
            raise WorkflowError("response_body_too_large")
        effective_format = provided.get("response_format", example.response_format)
        if body_changed and effective_format == "asset":
            # 只改正文、不传 response_format 时，模型校验器看不到目标行
            # 现有格式；按执行期有效格式补同一条静态引用校验，避免资产
            # 模板被改成任意 HTML/占位符正文。
            try:
                parse_asset_ref(provided["response_body"])
            except ValueError as exc:
                raise WorkflowError("invalid_response_body") from exc
        if body_changed and (
            "__step_output__" in provided["response_body"]
            or "upstream.api[" in provided["response_body"]
        ):
            # 与 TemplateUpdateInput.body_cannot_carry_upstream_marker 同判据：
            # 执行器重校验层（旧任务绕过模型校验器时的防御面）。
            raise WorkflowError("invalid_response_body")
        if body_changed and effective_format == "json":
            try:
                json.loads(provided["response_body"])
            except (TypeError, ValueError) as exc:
                raise WorkflowError("invalid_response_body") from exc
        # M-8：改正文同样是一次模板挂载；按本次正文实际 http_* 调用重判。
        template_effects: tuple[str, ...] = ()
        if body_changed:
            template_effects = await _assert_template_mount_allowed(
                session, provided["response_body"], what="响应模板",
            )
        # 与人工 PUT /examples 共用版本化更新核心。AI 的变更判据仍只跟踪
        # 正文（track_headers=False），不因复用扩大响应头覆盖；/版本
        # 记录/事务仍由本执行器保留。
        try:
            snapshot_before, snapshot_after, _body_changed, _headers_changed = (
                await example_service.apply_example_update(
                    session, example=example, update=payload,
                    user=user, track_headers=False,
                )
            )
        except example_service.ExampleBodyTooLarge as exc:
            raise WorkflowError("response_body_too_large") from exc
        except example_service.InvalidExampleBody as exc:
            raise WorkflowError("invalid_response_body") from exc
        if snapshot_after != snapshot_before:
            await write_audit(
                session, project_id=project.id, user=user, action="update",
                resource_type="example", resource_id=example.id,
                resource_name=example.name,
                snapshot_before=snapshot_before, snapshot_after=snapshot_after,
            )
        await record_version(
            session, example, source="ai_apply", user_id=user.id,
        )
        return {
            "id": example.id, "api_id": example.api_id,
            "name": example.name, "status_code": example.status_code,
            "body_changed": body_changed,
            "side_effects": list(template_effects),
        }

    async def validate_bank_operation_create(
        data: BankOperationCreateInput,
    ) -> tuple[Project, DataSource, list[dict[str, Any]]]:
        """查项目 / 数据源 / 权限并校验载荷，不写库。

        prefill 与 direct 共用同一条校验路径：代填不是「跳过校验」，只是把
        落库推迟到用户在前端保存时。
        """
        project_id = data.project_id
        datasource_id = data.datasource_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if not isinstance(datasource_id, int) or isinstance(datasource_id, bool):
            raise WorkflowError("datasource reference was not resolved")
        project = await session.get(Project, project_id)
        if project is None:
            raise WorkflowError("project_not_found")
        if not await can_write_project(session, project, user):
            # executor 也可能被直接调用（不经过 execute_next_step 的
            # authorize_step）；写入口必须自己再判一次项目写权限。
            raise WorkflowError("project_write_forbidden")
        ds = (await session.execute(
            select(DataSource).where(
                DataSource.id == datasource_id,
                DataSource.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if ds is None:
            # 不区分「不存在」与「不属于本项目」：分开报就是跨项目 id 的
            # 存在性 oracle（与 _build_pre_steps_or_400 同口径）。
            raise WorkflowError("datasource_not_in_project")
        await check_datasource_configure_access(session, project, ds, user)
        eff_ds = await resolve_datasource(session, ds)
        rules = [rule.model_dump(exclude_none=True) for rule in data.capture_rules]
        try:
            validate_operation_payload(
                "db_query", ds.id, data.sql_text, None, False,
                db_type=getattr(eff_ds, "db_type", None),
                allowed_db=getattr(eff_ds, "database_name", None),
            )
            await validate_capture_rules_payload(rules)
        except Exception as exc:  # AppError: 只读 SQL / 捕获规则不合法
            raise WorkflowError("invalid_operation") from exc
        return project, ds, rules

    async def create_bank_operation(data: BankOperationCreateInput) -> dict[str, Any]:
        project, ds, rules = await validate_bank_operation_create(data)
        if data.apply_mode == "prefill":
            # prefill：只生成代填载荷，不建行 / 不写/ 不动版本计数。
            fields: BankOpPrefillFields = {
                "name": data.name,
                "datasource_id": ds.id,
                "sql_text": data.sql_text,
                "timeout_ms": data.timeout_ms,
                "max_rows": data.max_rows,
                "description": data.description,
                "capture_rules": rules,
            }
            return build_prefill_payload(
                kind="bank_op",
                identity={"project_id": project.id, "operation_id": None},
                # 数据源名称用于批准卡片展示；内部 id 只留在 fields 里。
                display={"name": data.name, "datasource": ds.name},
                fields=fields,
            )

        project_id = project.id
        op = BankOperation(
            project_id=project_id, name=data.name, op_type="db_query",
            datasource_id=ds.id, sql_text=data.sql_text,
            capture_rules=rules or None,
            timeout_ms=data.timeout_ms, max_rows=data.max_rows,
            is_write=False, description=data.description,
        )
        refs = await asyncio.to_thread(refs_for_save_sql, op.sql_text)
        op.upstream_refs = refs_to_column(refs)
        op._upstream_refs_precomputed = True
        session.add(op)
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="create",
            resource_type="bank_operation", resource_id=op.id,
            resource_name=op.name, snapshot_before=None,
            snapshot_after={
                "id": op.id, "name": op.name, "op_type": op.op_type,
                "datasource_id": op.datasource_id,
                "capture_rules": op.capture_rules,
            },
        )
        return {
            "id": op.id, "name": op.name, "project_id": project_id,
            "op_type": op.op_type, "datasource_id": op.datasource_id,
        }

    async def validate_bank_operation_update(
        data: BankOperationUpdateInput,
    ) -> tuple[
        Project, BankOperation, DataSource, list[dict[str, Any]],
        dict[str, Any],
    ]:
        """查项目 / 操作 / 数据源 / 权限并校验**合并后**的载荷，不写库。

        prefill 与 direct 共用这条路径；update 的目标表单是「操作现值 +
        本次改动」的完整合并态，只校验改动的增量会放过「单独看都合法、
        合起来不合法（例如换数据源但 SQL 引用旧库表）」的组合。
        """
        project_id = data.project_id
        operation_id = data.operation_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if not isinstance(operation_id, int) or isinstance(operation_id, bool):
            raise WorkflowError("operation reference was not resolved")
        project = await session.get(Project, project_id)
        if project is None:
            raise WorkflowError("project_not_found")
        # 权限必须先于「操作是否存在/归属」判断：否则非成员可以用
        # operation_not_in_project / 成功响应探测别的项目里的操作 id。
        if not await can_write_project(session, project, user):
            raise WorkflowError("project_write_forbidden")
        op = (await session.execute(
            select(BankOperation).where(
                BankOperation.id == operation_id,
                BankOperation.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if op is None:
            # 不区分「不存在」与「不属于本项目」：跨项目 id 不构成
            # 存在性 oracle（与 create / api_steps.update 同口径）。
            raise WorkflowError("operation_not_in_project")
        if op.op_type != "db_query":
            # 本工具的表单只有 db_query 字段；显式拒绝并给出可诊断原因，
            # 不让「改个名」静默落到 http_request 操作上。
            raise WorkflowError(
                "invalid_operation",
                "该操作不是数据库查询（db_query），本工具只能修改只读 SQL 操作。",
            )
        changes = {
            key: getattr(data, key) for key in data.model_fields_set
            if key not in {
                "project_id", "operation_id", "apply_mode", "expected_version",
            }
        }
        if "name" in changes and changes["name"] is None:
            # name 是 NOT NULL 列；显式 null 只会把行写坏。
            raise WorkflowError("name_required")
        for key in ("timeout_ms", "max_rows"):
            # NOT NULL 列显式传 null = 不修改（与 UI PUT 的既有处置一致）。
            if changes.get(key) is None and key in changes:
                changes.pop(key)
        effective_ds_id = changes.get("datasource_id", op.datasource_id)
        effective_sql = changes.get("sql_text", op.sql_text)
        if not isinstance(effective_ds_id, int) or isinstance(effective_ds_id, bool):
            raise WorkflowError("datasource reference was not resolved")
        if "capture_rules" in changes:
            raw_rules = changes["capture_rules"] or []
            rules = [rule.model_dump(exclude_none=True) for rule in raw_rules]
        else:
            rules = list(op.capture_rules or [])
        ds = (await session.execute(
            select(DataSource).where(
                DataSource.id == effective_ds_id,
                DataSource.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if ds is None:
            raise WorkflowError("datasource_not_in_project")
        await check_datasource_configure_access(session, project, ds, user)
        eff_ds = await resolve_datasource(session, ds)
        try:
            validate_operation_payload(
                "db_query", ds.id, effective_sql, None, False,
                db_type=getattr(eff_ds, "db_type", None),
                allowed_db=getattr(eff_ds, "database_name", None),
            )
            # 只校验本次提交的规则：capture_rules 缺省时会把库里读出的
            # 存量规则一并校验，历史脏数据会让「只改名」也失败——而 UI
            # 的「不提交规则」路径能改，两条入口必须同口径。
            if "capture_rules" in changes:
                await validate_capture_rules_payload(rules)
        except Exception as exc:  # AppError: 只读 SQL / 捕获规则不合法
            raise WorkflowError("invalid_operation") from exc
        return project, op, ds, rules, changes

    async def update_bank_operation(data: BankOperationUpdateInput) -> dict[str, Any]:
        project, op, ds, rules, changes = await validate_bank_operation_update(data)
        if data.apply_mode != "prefill":
            # prefill 只回显表单、不写库，不做版本门；direct 必须在任何
            # setattr / 之前比对。
            await _assert_expected_version(
                session, BankOperation, op.id, data.expected_version,
            )
        effective: dict[str, Any] = {
            "name": changes.get("name", op.name),
            "datasource_id": ds.id,
            "sql_text": changes.get("sql_text", op.sql_text),
            "timeout_ms": changes.get("timeout_ms", op.timeout_ms),
            "max_rows": changes.get("max_rows", op.max_rows),
            "description": changes.get("description", op.description),
        }
        if data.apply_mode == "prefill":
            # prefill：只生成代填载荷，不改行 / 不写/ 不动版本计数。
            # fields 是**完整表单**（未改字段回显现值），前端据此合并差异。
            fields: BankOpPrefillFields = {
                "name": effective["name"],
                "datasource_id": effective["datasource_id"],
                "sql_text": effective["sql_text"],
                "timeout_ms": effective["timeout_ms"],
                "max_rows": effective["max_rows"],
                "description": effective["description"],
                "capture_rules": rules,
            }
            return build_prefill_payload(
                kind="bank_op",
                identity={"project_id": project.id, "operation_id": op.id},
                display={"name": effective["name"], "datasource": ds.name},
                fields=fields,
            )

        snapshot_before = _bank_operation_snapshot(op)
        for key in (
            "name", "datasource_id", "sql_text",
            "timeout_ms", "max_rows", "description",
        ):
            if key in changes:
                setattr(op, key, changes[key])
        if "capture_rules" in changes:
            op.capture_rules = rules or None
        if "sql_text" in changes:
            # 与 create / UI PUT 同口径：只有 SQL 真变化才重算上游引用。
            refs = await asyncio.to_thread(refs_for_save_sql, op.sql_text)
            op.upstream_refs = refs_to_column(refs)
            op._upstream_refs_precomputed = True
        await session.flush()
        snapshot_after = _bank_operation_snapshot(op)
        if snapshot_after != snapshot_before:
            await write_audit(
                session, project_id=project.id, user=user, action="update",
                resource_type="bank_operation", resource_id=op.id,
                resource_name=op.name,
                snapshot_before=snapshot_before, snapshot_after=snapshot_after,
            )
        return {
            "id": op.id, "name": op.name, "project_id": op.project_id,
            "datasource_id": op.datasource_id,
        }

    async def update_api_steps(data: ApiStepsUpdateInput) -> dict[str, Any]:
        project_id = data.project_id
        api_id = data.api_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if not isinstance(api_id, int) or isinstance(api_id, bool):
            raise WorkflowError("api reference was not resolved")
        api = await session.get(Api, api_id)
        if api is None or api.project_id != project_id:
            raise WorkflowError("api_not_in_project")
        op_ids: list[int] = []
        for raw in data.op_ids:
            if not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
                raise WorkflowError("operation reference was not resolved")
            op_ids.append(raw)
        ops_by_id: dict[int, BankOperation] = {}
        if op_ids:
            rows = (await session.execute(
                select(BankOperation).where(
                    BankOperation.project_id == project_id,
                    BankOperation.id.in_(op_ids),
                )
            )).scalars().all()
            if {op.id for op in rows} != set(op_ids):
                raise WorkflowError("operation_not_in_project")
            ops_by_id = {op.id: op for op in rows}
        if data.mode != "remove" and not op_ids:
            raise WorkflowError("steps_required")
        # M-8：挂载前按操作行重判（不读 ToolDefinition 静态声明）。
        # remove 只是摘除，不产生新的运行期副作用，因此不过闸。
        mounted_ops = (
            [ops_by_id[op_id] for op_id in op_ids]
            if data.mode != "remove" else []
        )
        effects = await _assert_operation_mount_allowed(session, mounted_ops)
        operations = [
            describe_operation(ops_by_id[op_id])
            for op_id in op_ids if op_id in ops_by_id
        ]

        if data.target == "example_pre":
            if data.example_id is not None:
                if not isinstance(data.example_id, int) or isinstance(data.example_id, bool):
                    raise WorkflowError("example reference was not resolved")
                example = await session.get(ApiExample, data.example_id)
                if example is None or example.api_id != api.id:
                    raise WorkflowError("example_not_in_api")
            else:
                example = (await session.execute(
                    select(ApiExample).where(ApiExample.api_id == api.id)
                    .order_by(ApiExample.is_default.desc(), ApiExample.id)
                    .limit(1)
                )).scalars().first()
                if example is None:
                    raise WorkflowError("example_not_found")
            await lock_api_for_write(session, api.id)
            await session.refresh(example)
            await _assert_expected_version(
                session, ApiExample, example.id, data.expected_version,
            )
            before = list(example.pre_steps or [])
            after = _merge_steps(before, op_ids, data.mode)
            example.pre_steps = after or None
            session.add(example)
            await session.flush()
            await record_version(
                session, example, source="ai_v2_steps", user_id=user.id,
            )
            await write_audit(
                session, project_id=project_id, user=user, action="update",
                resource_type="example", resource_id=example.id,
                resource_name=example.name,
                snapshot_before={"pre_steps": before},
                snapshot_after={"pre_steps": after},
            )
            return {
                "target": "example_pre", "api_id": api.id,
                "example_id": example.id, "before": before, "after": after,
                "operations": operations,
                "is_write": any(
                    bool(getattr(op, "is_write", False)) for op in mounted_ops
                ),
                "side_effects": list(effects),
            }

        await lock_api_for_write(session, api.id)
        await session.refresh(api)
        await _assert_expected_version(
            session, Api, api.id, data.expected_version,
        )
        attr = "pre_steps" if data.target == "api_pre" else "post_steps"
        before = list(getattr(api, attr) or [])
        after = _merge_steps(before, op_ids, data.mode)
        setattr(api, attr, after or None)
        session.add(api)
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="update",
            resource_type="api", resource_id=api.id,
            resource_name=f"{api.method} {api.path}",
            snapshot_before={attr: before},
            snapshot_after={attr: after},
        )
        return {
            "target": data.target, "api_id": api.id,
            "before": before, "after": after,
            "operations": operations,
            "is_write": any(
                bool(getattr(op, "is_write", False)) for op in mounted_ops
            ),
            "side_effects": list(effects),
        }

    async def create_bank_variable(data: BankVariableCreateInput) -> dict[str, Any]:
        project_id = data.project_id
        api_id = data.api_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if api_id is not None and (
            not isinstance(api_id, int) or isinstance(api_id, bool)
        ):
            raise WorkflowError("api reference was not resolved")
        if await session.get(Project, project_id) is None:
            raise WorkflowError("project_not_found")
        try:
            scope, api_id = await validate_create_slot(
                session, project_id, data.scope, api_id,
            )
        except VariableSlotError as exc:
            raise WorkflowError(exc.code) from exc
        if await find_slot_conflict(
            session, project_id, api_id, data.name,
        ) is not None:
            raise WorkflowError("variable_exists")
        _ensure_variable_value(data.name, data.value)
        row = BankVariable(
            project_id=project_id, name=data.name, value=data.value,
            scope=scope, api_id=api_id, description=data.description,
        )
        session.add(row)
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="create",
            resource_type="bank_variable", resource_id=row.id,
            resource_name=row.name, snapshot_before=None,
            # 变量值可能存 token/口令：只记元数据，绝不落值。
            snapshot_after={
                "id": row.id, "name": row.name,
                "scope": row.scope, "api_id": row.api_id,
            },
        )
        return {
            "id": row.id, "name": row.name,
            "scope": row.scope, "api_id": row.api_id,
        }

    async def update_bank_variable(data: BankVariableUpdateInput) -> dict[str, Any]:
        project_id = data.project_id
        var_id = data.var_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if not isinstance(var_id, int) or isinstance(var_id, bool):
            raise WorkflowError("variable reference was not resolved")
        var = (await session.execute(
            select(BankVariable).where(
                BankVariable.id == var_id,
                BankVariable.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if var is None:
            # 与「不存在」同码：跨项目 id 不构成存在性 oracle。
            raise WorkflowError("variable_not_found")
        await _assert_expected_version(
            session, BankVariable, var.id, data.expected_version,
        )
        # 用 model_fields_set 保留「显式传 null」与「没传」的区别：
        # 显式 api_id=null 表示摘掉接口（合法的降级），没传才沿用原值。
        changes = {
            key: getattr(data, key) for key in data.model_fields_set
            if key not in {"project_id", "var_id", "expected_version"}
        }
        if "name" in changes and changes["name"] is None:
            raise WorkflowError("name_required")
        effective_name = changes.get("name") or var.name
        if "value" in changes:
            _ensure_variable_value(effective_name, changes["value"])
        try:
            new_scope, new_api_id = resolve_update_slot(
                var.scope, var.api_id, changes,
            )
            await validate_update_slot(
                session, project_id, new_scope, new_api_id,
            )
        except VariableSlotError as exc:
            raise WorkflowError(exc.code) from exc
        if await find_slot_conflict(
            session, project_id, new_api_id, effective_name, exclude_id=var.id,
        ) is not None:
            raise WorkflowError("variable_exists")
        snapshot_before = {
            "name": var.name, "scope": var.scope, "api_id": var.api_id,
        }
        for key, value in changes.items():
            if key in ("scope", "api_id"):
                continue
            setattr(var, key, value)
        var.scope = new_scope
        var.api_id = new_api_id
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="update",
            resource_type="bank_variable", resource_id=var.id,
            resource_name=var.name,
            # 与创建同口径：只记元数据与「值是否变过」，不落值。
            snapshot_before=snapshot_before,
            snapshot_after={
                "name": var.name, "scope": var.scope, "api_id": var.api_id,
                "value_changed": "value" in changes,
            },
        )
        return {
            "id": var.id, "name": var.name,
            "scope": var.scope, "api_id": var.api_id,
        }

    async def delete_bank_variable(data: BankVariableDeleteInput) -> dict[str, Any]:
        project_id = data.project_id
        var_id = data.var_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if not isinstance(var_id, int) or isinstance(var_id, bool):
            raise WorkflowError("variable reference was not resolved")
        var = (await session.execute(
            select(BankVariable).where(
                BankVariable.id == var_id,
                BankVariable.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if var is None:
            raise WorkflowError("variable_not_found")
        snapshot = {
            "id": var.id, "name": var.name,
            "scope": var.scope, "api_id": var.api_id,
        }
        await session.delete(var)
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="delete",
            resource_type="bank_variable", resource_id=var_id,
            resource_name=snapshot["name"], snapshot_before=snapshot,
            snapshot_after=None,
        )
        return {"id": var_id, "deleted": True}

    async def create_asset(data: AssetCreateInput) -> dict[str, Any]:
        project_id = data.project_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if await session.get(Project, project_id) is None:
            raise WorkflowError("project_not_found")
        try:
            name = sanitize_asset_name(data.name)
        except ValueError as exc:
            raise WorkflowError("invalid_asset_name") from exc
        url = _normalize_asset_url(data.url)
        if (await session.execute(
            select(Asset.id).where(
                Asset.project_id == project_id, Asset.name == name,
            ).limit(1)
        )).first() is not None:
            raise WorkflowError("asset_name_taken")
        # 只做 URL 型：文件上传走二进制，不经 planner；风险面也更小
        # （URL 型不代抓，没有 SSRF 面）。
        row = Asset(
            project_id=project_id, kind="url", name=name,
            mime="application/octet-stream",
            filename=url[:255], size_bytes=0, url=url,
            delivery="inline", created_by=user.id,
        )
        session.add(row)
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="create",
            resource_type="asset", resource_id=row.id, resource_name=row.name,
            snapshot_before=None,
            snapshot_after={
                "id": row.id, "name": row.name,
                "kind": row.kind, "url": row.url,
            },
        )
        return {
            "id": row.id, "name": row.name,
            "kind": row.kind, "delivery": row.delivery, "url": row.url,
        }

    async def update_asset(data: AssetUpdateInput) -> dict[str, Any]:
        project_id = data.project_id
        asset_id = data.asset_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if not isinstance(asset_id, int) or isinstance(asset_id, bool):
            raise WorkflowError("asset reference was not resolved")
        row = (await session.execute(
            select(Asset).where(
                Asset.id == asset_id, Asset.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if row is None:
            # 不存在与跨项目同码，不构成存在性 oracle。
            raise WorkflowError("asset_not_found")
        await _assert_expected_version(
            session, Asset, row.id, data.expected_version,
        )
        before = {
            "name": row.name, "delivery": row.delivery, "url": row.url,
        }
        if data.name is not None:
            try:
                name = sanitize_asset_name(data.name)
            except ValueError as exc:
                raise WorkflowError("invalid_asset_name") from exc
            if (await session.execute(
                select(Asset.id).where(
                    Asset.project_id == project_id,
                    Asset.name == name,
                    Asset.id != row.id,
                ).limit(1)
            )).first() is not None:
                raise WorkflowError("asset_name_taken")
            row.name = name
        if data.delivery is not None:
            # 与路由同一条 mime 配对守卫：非位图不允许 inline（mock 端点公开）。
            if (
                data.delivery == "inline"
                and row.kind != "url"
                and not is_bitmap_mime(row.mime)
            ):
                raise WorkflowError("non_image_download_only")
            row.delivery = data.delivery
        if data.url is not None:
            if row.kind != "url":
                raise WorkflowError("url_edit_needs_url_kind")
            url = _normalize_asset_url(data.url)
            row.url = url
            row.filename = url[:255]
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="update",
            resource_type="asset", resource_id=row.id, resource_name=row.name,
            snapshot_before=before,
            snapshot_after={
                "name": row.name, "delivery": row.delivery, "url": row.url,
            },
        )
        return {
            "id": row.id, "name": row.name,
            "kind": row.kind, "delivery": row.delivery, "url": row.url,
        }

    async def delete_asset(data: AssetDeleteInput) -> dict[str, Any]:
        project_id = data.project_id
        asset_id = data.asset_id
        if not isinstance(project_id, int) or isinstance(project_id, bool):
            raise WorkflowError("project reference was not resolved")
        if not isinstance(asset_id, int) or isinstance(asset_id, bool):
            raise WorkflowError("asset reference was not resolved")
        row = (await session.execute(
            select(Asset).where(
                Asset.id == asset_id, Asset.project_id == project_id,
            ).limit(1)
        )).scalars().first()
        if row is None:
            raise WorkflowError("asset_not_found")
        # 与路由单删同一条引用判定：删掉被引用的资源 = 那个模板运行时直接坏掉。
        if await referencing_operations(session, project_id, asset_id):
            raise WorkflowError("in_use_by_request_body")
        if await referencing_examples(session, project_id, asset_id):
            raise WorkflowError("in_use_by_responses")
        snapshot = {
            "id": row.id, "name": row.name,
            "kind": row.kind, "url": row.url,
        }
        await session.delete(row)
        await session.flush()
        await write_audit(
            session, project_id=project_id, user=user, action="delete",
            resource_type="asset", resource_id=asset_id,
            resource_name=snapshot["name"], snapshot_before=snapshot,
            snapshot_after=None,
        )
        return {"id": asset_id, "deleted": True}

    registry = ToolRegistry()
    async def try_send_api(data: ApiTrySendInput) -> dict[str, Any]:
        from urllib.parse import urlencode

        from starlette.requests import Request

        from app.db import SessionLocal
        from app.routers.mock import mock_entry
        from app.services.ai_assistant.v2.execution_context import bind_step_actor
        from app.services.log_writer import redact_body

        api_id = data.api_id
        if not isinstance(api_id, int) or isinstance(api_id, bool):
            raise ValueError("api reference was not resolved")
        api = await session.get(Api, api_id)
        if api is None:
            raise WorkflowError("api_not_found")
        project = await session.get(Project, api.project_id)
        if project is None or not await can_write_project(session, project, user):
            raise WorkflowError("project_write_forbidden")

        method = (data.method or api.method or "GET").upper()
        raw_path = data.path if data.path is not None else re.sub(
            r"\{[^{}/]+\}", "1", api.path or "/",
        )
        concrete_path = raw_path if raw_path.startswith("/") else "/" + raw_path
        query_bytes = urlencode(list((data.query or {}).items())).encode("utf-8")
        req_headers = [
            (k.lower().encode("latin-1", "ignore"), v.encode("latin-1", "ignore"))
            for k, v in (data.headers or {}).items()
        ]
        body_bytes = (
            data.body.encode("utf-8") if data.body is not None else b""
        )
        sent_body = False

        async def _receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        full_mock_path = f"/mock/{project.code}{concrete_path}"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": full_mock_path,
            "raw_path": full_mock_path.encode("utf-8"),
            "query_string": query_bytes,
            "headers": req_headers,
            "client": ("ai-assistant", 0),
            "server": ("simmock", 80),
        }
        req = Request(scope, receive=_receive)
        actor_name = getattr(user, "username", None)
        try:
            with bind_step_actor(actor_name):
                async with SessionLocal() as mock_session:
                    resp = await asyncio.wait_for(
                        mock_entry(
                            project.code, concrete_path.lstrip("/"), req, mock_session,
                        ),
                        timeout=15.0,
                    )
        except asyncio.TimeoutError as exc:
            raise WorkflowError("try_send_timeout") from exc
        resp_headers = {k: v for k, v in resp.headers.items()}
        ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        raw_bytes = (
            bytes(resp.body)
            if isinstance(getattr(resp, "body", None), (bytes, bytearray))
            else b""
        )
        if ct.startswith(("image/", "audio/", "video/", "font/")) or ct in (
            "application/pdf", "application/octet-stream", "application/zip",
        ):
            safe_body = f"<binary {ct}, {len(raw_bytes)} bytes>"
        else:
            # 先完整脱敏再截断：若先截断再脱敏，合法 JSON 会被截成畸形文本并跳过 AST 脱敏，
            # 导致嵌套敏感对象漏掩。
            raw_resp_body = raw_bytes[:262144].decode("utf-8", errors="replace")
            safe_body = redact_body(raw_resp_body, resp_headers) or ""
        return {
            "api_id": api.id,
            "project_id": project.id,
            "method": method,
            "path": concrete_path,
            "status_code": int(resp.status_code),
            "matched_rule": resp.headers.get("x-mock-matched-rule"),
            "response_preview": safe_body[:500],
        }

    registry.register(ToolDefinition(
        name="project.create", description="Create a project owned by the current user.",
        input_model=ProjectCreateInput, action="create", required_rbac="project.create",
        capability="project", grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=False, executor=create_project,
        output_fields=("id", "code", "name"),
    ))
    registry.register(ToolDefinition(
        name="api.create", description="Create an API endpoint inside an authorized project.",
        input_model=ApiCreateInput, action="create", required_rbac="project.write",
        capability="project", grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=True, executor=create_api,
        output_fields=("id", "project_id", "method", "path", "name"),
    ))
    registry.register(ToolDefinition(
        name="api_example.create", description="Create a response template for an API. Use ${faker.user_name()} for a random username. For response_format in {json, xml, html, text} with an explicit response_body, use exactly one ${default(upstream.api[__step_output__:<step_id>:/id].body.<field>, '访客')} expression and set upstream_api_id to the typed step-output reference; the server replaces only that placeholder with the resolved id and keeps the rest verbatim. The default() fallback must be exactly 访客. Omit response_body with upstream_api_id for the upstream-backed template; the server generates that JSON body itself. Calls must share X-Mock-Session; a JSON response_body must be valid JSON text. For response_format=asset, response_body must be one whole static asset:<positive integer> reference: no ${...}, no step-output reference, no prefix or suffix besides surrounding whitespace, no larger than 2147483647, and no upstream_api_id. Dynamic HTML belongs to response_format=html.",
        input_model=TemplateCreateInput, action="create", required_rbac="project.write",
        capability="response_template", grant_mode="conversation_grant",
        grant_action="create", approval="per_step", requires_project=True,
        executor=create_template,
        output_fields=("id", "api_id", "name", "status_code", "response_body"),
    ))
    registry.register(ToolDefinition(
        name="project.update",
        description=(
            "Update an existing project's name, description or "
            "visibility. Only the project owner or a global administrator may "
            "modify it. code cannot be changed (it is the routing identifier). "
            "Prefer this over create when the user asks to change an existing "
            "project; project_id must come from page_context. Pass expected_version "
            "exactly as shown in project_resources.project.version to guard "
            "against a concurrent edit; omit it only when no version is shown."
        ),
        input_model=ProjectUpdateInput, action="update",
        required_rbac="project.update", capability="project",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True,
        executor=update_project,
        output_fields=("id", "name", "is_public"),
    ))
    registry.register(ToolDefinition(
        name="api.update",
        description=(
            "Update an existing API's method, path, name, description or "
            "match_type by api_id (from page_context.project_resources.apis). "
            "Omitted fields keep their values. Prefer this over create when "
            "the user asks to change an existing API. Pass expected_version from "
            "page_scope.api.version or the bundle version when you saw the "
            "API in context."
        ),
        input_model=ApiUpdateInput, action="update",
        required_rbac="project.write", capability="project",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True,
        executor=update_api,
        output_fields=("id", "project_id", "method", "path", "name"),
    ))
    registry.register(ToolDefinition(
        name="api.try_send",
        description=(
            "Send one in-process try-it mock request to an API and record an "
            "AI-attributed call log. Omit method/path to use the API's own."
        ),
        input_model=ApiTrySendInput, action="create",
        required_rbac="project.write", capability="project",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=True,
        side_effects=("request_log_row",),
        executor=try_send_api,
        output_fields=(
            "api_id", "project_id", "method", "path",
            "status_code", "matched_rule", "response_preview",
        ),
    ))
    registry.register(ToolDefinition(
        name="directory.create",
        description=(
            "Create a directory inside an authorized project. parent_id=0 means "
            "the project root; a non-zero parent must belong to the same "
            "project. Directory names are unique among siblings. Returns id, "
            "project_id, parent_id and name; later steps may reference the new "
            "/id through a typed step-output reference."
        ),
        input_model=DirectoryCreateInput, action="create",
        required_rbac="project.write", capability="project",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=True,
        executor=create_directory,
        output_fields=("id", "project_id", "parent_id", "name"),
    ))
    registry.register(ToolDefinition(
        name="directory.update",
        description=(
            "Rename or move an existing directory by directory_id. Omitted "
            "fields keep their values. A move must stay inside the same project "
            "and cannot create a cycle (moving a directory under its own "
            "descendant is rejected); sibling names stay unique."
        ),
        input_model=DirectoryUpdateInput, action="update",
        required_rbac="project.write", capability="project",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True,
        executor=update_directory,
        output_fields=("id", "project_id", "parent_id", "name"),
    ))
    registry.register(ToolDefinition(
        name="api_example.update",
        description=(
            "Update an existing response template's name, status_code, "
            "response_format or response_body by example_id. Omitted fields "
            "keep their values. response_body must be valid JSON text when the "
            "effective response_format is json. Prefer this over create when "
            "the user asks to change or enrich an existing template; "
            "api_id and example_id must come from the api's bundle or "
            "page_state / page_scope.api.id and page_scope.example.id; "
            "pass its version from the same bundle entry (or "
            "page_scope.example.version) as expected_version."
        ),
        input_model=TemplateUpdateInput, action="update",
        required_rbac="project.write", capability="response_template",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True,
        executor=update_template,
        output_fields=("id", "api_id", "name", "status_code", "body_changed"),
    ))
    registry.register(ToolDefinition(
        name="project.delete",
        description=(
            "Delete an existing project by project_id. Only the project owner "
            "or a global administrator may delete it; a project still "
            "referenced by AI workflow tasks cannot be deleted. The user must "
            "approve the exact impact scope per step; deletion is irreversible."
        ),
        input_model=ProjectDeleteInput, action="delete",
        required_rbac="project.delete", capability="delete",
        grant_mode="per_action", approval="per_step",
        requires_project=True, enabled_for_initial_plan=False,
        requires_impact=True,
        output_fields=("target_type", "target_ids", "deleted_ids", "deleted"),
    ))
    registry.register(ToolDefinition(
        name="project.undo_delete",
        description=(
            "Undo an AI-originated deletion of a whole project. "
            "deleted_project_id is the id of the project that was deleted "
            "(from the delete step's target_ids); never guess it. Only the "
            "original owner or a global administrator may undo, and only AI "
            "deletions are undoable (human deletions use the audit page). The "
            "project is recreated with a NEW id; code is kept unless it "
            "conflicts (then suffixed -restored). "
            "Only the skeleton comes back (directories, APIs, templates, "
            "members); datasources, tokens, comments, call logs and AI "
            "conversations removed by the cascade are NOT recoverable - tell "
            "the user this explicitly. Pass expected_name when the user named "
            "the project so a reused id cannot restore the wrong project."
        ),
        input_model=ProjectUndoDeleteInput, action="create",
        required_rbac="project.create", capability="project",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=False,
        enabled_for_initial_plan=False,
        side_effects=("project_row",),
        executor=undo_project_delete,
        output_fields=(
            "id", "code", "name", "restored_from_audit_id",
            "source_project_id", "restored_skeleton_only",
        ),
    ))
    registry.register(ToolDefinition(
        name="api.delete",
        description=(
            "Delete an existing API and its response templates by api_id. "
            "The user must approve the exact impact scope per step; deletion "
            "is irreversible. Cannot delete the API's project."
        ),
        input_model=ApiDeleteInput, action="delete",
        required_rbac="project.write", capability="delete",
        grant_mode="per_action", approval="per_step",
        requires_project=True, enabled_for_initial_plan=False,
        requires_impact=True,
        output_fields=("target_type", "target_ids", "deleted_ids", "deleted"),
    ))
    registry.register(ToolDefinition(
        name="directory.delete",
        description=(
            "Delete a directory and everything under it (subdirectories, APIs "
            "and their response templates) by directory_id. The user must "
            "approve the exact impact scope per step; deletion is irreversible."
        ),
        input_model=DirectoryDeleteInput, action="delete",
        required_rbac="project.write", capability="delete",
        grant_mode="per_action", approval="per_step",
        requires_project=True, enabled_for_initial_plan=False,
        requires_impact=True,
        output_fields=("target_type", "target_ids", "deleted_ids", "deleted"),
    ))
    registry.register(ToolDefinition(
        name="api_example.delete",
        description=(
            "Delete one response template by example_id. The user must approve "
            "the exact impact scope per step; deletion removes the template's "
            "versions, comments and upstream snapshots and is irreversible."
        ),
        input_model=ExampleDeleteInput, action="delete",
        required_rbac="project.write", capability="delete",
        grant_mode="per_action", approval="per_step",
        requires_project=True, enabled_for_initial_plan=False,
        requires_impact=True,
        output_fields=("target_type", "target_ids", "deleted_ids", "deleted"),
    ))
    registry.register(ToolDefinition(
        name="bank_operation.delete",
        description=(
            "Delete one bank operation by op_id. The user must approve the "
            "exact impact scope per step; deletion also purges AI conversations "
            "bound to the operation and is irreversible. Pre/post step "
            "references to the operation are reported in the impact but are "
            "not modified - dependent mocks will fail until the user updates "
            "their steps."
        ),
        input_model=BankOperationDeleteInput, action="delete",
        required_rbac="project.write", capability="delete",
        grant_mode="per_action", approval="per_step",
        requires_project=True, enabled_for_initial_plan=False,
        requires_impact=True,
        output_fields=("target_type", "target_ids", "deleted_ids", "deleted"),
    ))
    registry.register(ToolDefinition(
        name="bank_operation.create",
        description=(
            "Create a read-only database query operation in the project's data "
            "bank. Use only datasource ids listed in project_resources.datasources. "
            "sql_text must be a single SELECT. capture_rules extract columns via "
            "JSONPath into variables: scope=interface exposes ${vars.interface.<var>} "
            "to the current API template, scope=global exposes ${vars.global.<var>}. "
            "The operation is stored but not executed by this step."
        ),
        input_model=BankOperationCreateInput, action="create",
        required_rbac="project.write", capability="pre_steps",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=True,
        executor=create_bank_operation,
    ))
    registry.register(ToolDefinition(
        name="bank_operation.update",
        description=(
            "Update an existing read-only database query operation in the "
            "project's data bank by operation_id. Omitted fields keep their "
            "current values. datasource_id must be listed in "
            "project_resources.datasources. sql_text must be a single SELECT. "
            "capture_rules replace the whole list when provided; "
            "scope=interface exposes ${vars.interface.<var>} to the current "
            "API template, scope=global exposes ${vars.global.<var>}. "
            "The operation is stored but not executed by this step. Pass "
            "expected_version from the step summary entry (pre_steps/"
            "post_steps) when you saw the operation in context."
        ),
        input_model=BankOperationUpdateInput, action="update",
        required_rbac="project.write", capability="pre_steps",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True,
        executor=update_bank_operation,
    ))
    registry.register(ToolDefinition(
        name="api_steps.update",
        description=(
            "Attach or remove pre/post steps that reference existing bank "
            "operations. target=example_pre edits the response template's "
            "pre_steps (default the template's default example), api_pre/api_post "
            "edit the API-level lists. mode=append (default) de-duplicates by "
            "op_id, replace overwrites the whole list, remove deletes the given "
            "op_ids. At most 10 steps. op_ids may reference the output of a "
            "previous bank_operation.create step. Pass expected_version from "
            "page_scope.api.version (api_pre/api_post) or the target "
            "example's version (example_pre)."
        ),
        input_model=ApiStepsUpdateInput, action="update",
        required_rbac="project.write", capability="pre_steps",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True,
        executor=update_api_steps,
    ))
    registry.register(ToolDefinition(
        name="bank_variable.create",
        description=(
            "Create a data-bank variable. scope=global (default) is project-level; "
            "scope=interface requires api_id of an API in the same project. "
            "Templates read it as ${vars.global.<name>} or "
            "${vars.interface.<name>}. The value is user-supplied; never invent "
            "secrets and never repeat stored values."
        ),
        input_model=BankVariableCreateInput, action="create",
        required_rbac="project.write", capability="variables",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=True,
        executor=create_bank_variable,
    ))
    registry.register(ToolDefinition(
        name="bank_variable.update",
        description=(
            "Update a data-bank variable by var_id (from "
            "page_context.project_resources.variables). Omitted fields keep their "
            "current values; sending api_id=null with scope=global detaches an "
            "interface variable back to project level. Pass expected_version from "
            "project_resources.variables or the api bundle variables."
        ),
        input_model=BankVariableUpdateInput, action="update",
        required_rbac="project.write", capability="variables",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True,
        executor=update_bank_variable,
    ))
    registry.register(ToolDefinition(
        name="bank_variable.delete",
        description=(
            "Delete a data-bank variable by var_id. Deletion is confirmed per "
            "step; it never uses a conversation-wide grant."
        ),
        input_model=BankVariableDeleteInput, action="delete",
        required_rbac="project.write", capability="delete",
        grant_mode="per_action", approval="per_step", requires_project=True,
        executor=delete_bank_variable,
    ))
    registry.register(ToolDefinition(
        name="asset.create",
        description=(
            "Create a URL-type asset in the project's asset library. Only http(s) "
            "URLs are accepted; the server stores the address (never fetches it) "
            "and redirects at runtime. Asset names are unique within a project. "
            "Returns id, name, delivery and url; later steps may reference the "
            "new /id through a typed step-output reference, but an asset-format "
            "response body must stay a static asset:<id> copied from the asset "
            "library, never an embedded step-output expression."
        ),
        input_model=AssetCreateInput, action="create",
        required_rbac="project.write", capability="assets",
        grant_mode="conversation_grant", grant_action="create",
        approval="per_step", requires_project=True, executor=create_asset,
        output_fields=("id", "name", "delivery", "url"),
    ))
    registry.register(ToolDefinition(
        name="asset.update",
        description=(
            "Rename an asset, change its display mode (inline/attachment), or "
            "change the URL of an existing URL-type asset. Uploaded assets cannot "
            "change their URL. Choose asset_id from "
            "page_context.project_resources.assets; pass that entry's version as "
            "expected_version."
        ),
        input_model=AssetUpdateInput, action="update",
        required_rbac="project.write", capability="assets",
        grant_mode="conversation_grant", grant_action="update",
        approval="per_step", requires_project=True, executor=update_asset,
    ))
    async def execute_manual_checkpoint(
        *, context, payload: ManualCheckpointInput,
    ) -> dict[str, Any]:
        """人工接力检查点占位执行器（零写库，实际状态流转由 workflow 管理）。"""
        return {
            "checkpoint": True,
            "title": payload.title,
            "instruction": payload.instruction,
            "action_kind": payload.action_kind,
            "project_id": payload.project_id if isinstance(payload.project_id, int) else None,
            "resume_goal": payload.resume_goal,
            "skippable": payload.skippable,
            "resolution": "waiting_manual",
        }

    registry.register(ToolDefinition(
        name="asset.delete",
        description=(
            "Delete an asset. Refused when a response template or a bank "
            "operation still references it. Deletion is confirmed per step and "
            "never uses a conversation-wide grant."
        ),
        input_model=AssetDeleteInput, action="delete",
        required_rbac="project.write", capability="delete",
        grant_mode="per_action", approval="per_step", requires_project=True,
        executor=delete_asset,
    ))
    registry.register(ToolDefinition(
        name="workflow.manual_checkpoint",
        description=(
            "Pause the workflow at a human-in-the-loop manual checkpoint when a "
            "multi-step request includes an action without an AI write tool "
            "(such as configuring a database datasource or uploading a local "
            "binary file). Performs zero DB writes; once the user finishes or "
            "skips the manual action, the workflow resumes or dynamically "
            "compiles follow-up steps from resume_goal."
        ),
        input_model=ManualCheckpointInput,
        action="read",
        required_rbac="project.read",
        grant_mode="none",
        approval="none",
        approval_mode="auto",
        effect_class="none",
        requires_project=False,
        side_effects=("manual_checkpoint",),
        executor=execute_manual_checkpoint,
        output_fields=("checkpoint", "project_id", "action_kind", "resolution"),
    ))
    registry.freeze()
    _validate_catalog_once(registry)
    return registry


# ---------------------------------------------------------------------------
# 数据银行资产：新建只读查询操作 + 挂载前置/后置步骤
#
# 规划 C5 写的是「可新建数据银行操作再挂上」，此前只实现了「从已有操作里
# 挑」。这里补两件事：
#   bank_operation.create  建一条只读 db_query（可带 capture_rules 捕获变量）
#   api_steps.update       把 op_id 追加/替换/移除到模板或接口的前后置步骤
# 两步可以在同一任务里用 StepOutputReference 串起来：
#   {"tool":"api_steps.update","input":{"op_ids":[{"$ref":"step_output",
#     "step_id":"create_op","path":"/id"}]}}
# SQL 只读与捕获规则走 app/services/bank_operations 的同一道闸（与 UI 建
# 操作同源）；is_write 不开放给模型——对话里建可写操作的风险不值得。
# ---------------------------------------------------------------------------


class NewCaptureRule(StrictContract):
    """捕获规则（与 schemas/bank.CaptureRule 同字段；这里必须 strict）。"""

    var: str = Field(
        min_length=1, max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$",
        description="变量名（裸名，不带命名空间）",
    )
    path: str | None = Field(default=None, max_length=512, description="JSONPath，如 $.user_id")
    regex: str | None = Field(default=None, max_length=512)
    scope: Literal["interface", "global"] = "interface"


class BankOpPrefillFields(TypedDict):
    """数据银行操作弹窗的完整待填字段（与 BankOpDialog 表单同构）。"""

    name: str
    datasource_id: int
    sql_text: str
    timeout_ms: int
    max_rows: int
    description: str | None
    capture_rules: list[dict[str, Any]]


def build_prefill_payload(
    *,
    kind: str,
    identity: dict[str, Any],
    display: dict[str, Any],
    fields: dict[str, Any],
) -> dict[str, Any]:
    """prefill 协议的唯一构造入口。

        输出的 ``prefill`` 只描述「将填入什么」，不含任何落库结果；执行器负责
        保证走到这里之前已完成与 direct 相同的权限与载荷校验。
    """
    return {
        "prefill": {
            "kind": kind,
            "identity": dict(identity),
            "display": dict(display),
            "fields": dict(fields),
        },
    }


def _bank_operation_snapshot(op: BankOperation) -> dict[str, Any]:
    """update 的 before/after 形状（只含可编辑列，不含时间戳）。"""
    return {
        "id": op.id,
        "name": op.name,
        "op_type": op.op_type,
        "datasource_id": op.datasource_id,
        "sql_text": op.sql_text,
        "capture_rules": op.capture_rules,
        "timeout_ms": op.timeout_ms,
        "max_rows": op.max_rows,
        "description": op.description,
    }


class BankOperationCreateInput(StrictContract):
    project_id: int | StepOutputReference
    name: str = Field(min_length=1, max_length=100)
    datasource_id: int | StepOutputReference
    sql_text: str = Field(min_length=1, max_length=20_000)
    capture_rules: list[NewCaptureRule] = Field(default_factory=list, max_length=50)
    timeout_ms: int = Field(default=5000, ge=100, le=30_000)
    max_rows: int = Field(default=100, ge=1, le=1000)
    description: str | None = Field(default=None, max_length=500)
    # 服务端在计划规范化时按 page_state + 计划形状重写；缺省 direct 保持
    # 旧行为，模型自己写 prefill 也要过计划校验。
    apply_mode: Literal["direct", "prefill"] = "direct"


class BankOperationUpdateInput(StrictContract):
    project_id: int | StepOutputReference
    operation_id: int | StepOutputReference
    # 目标操作（BankOperation）的版本：updated_at + 名称。
    expected_version: str | None = Field(default=None, max_length=512)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    datasource_id: int | StepOutputReference | None = None
    sql_text: str | None = Field(default=None, min_length=1, max_length=20_000)
    # 与 UI/API schema 同一上限（200）：运行期对 >200 直接 400，若在这里
    # 放行，direct update 会持久化「每次 /mock 必 400」的坏数据。
    capture_rules: list[NewCaptureRule] | None = Field(
        default=None, max_length=MAX_CAPTURE_RULES,
    )
    # 显式 null 在服务端按「不修改」处理（NOT NULL 列，与 UI PUT 同口径）。
    timeout_ms: int | None = Field(default=None, ge=100, le=30_000)
    max_rows: int | None = Field(default=None, ge=1, le=1000)
    description: str | None = Field(default=None, max_length=500)
    # 同 create：系统在计划规范化时按 page_state 与计划形状重写。
    apply_mode: Literal["direct", "prefill"] = "direct"

    @model_validator(mode="after")
    def at_least_one_editable(self):
        changed = self.model_fields_set - {
            "project_id", "operation_id", "apply_mode", "expected_version",
        }
        if not changed:
            raise ValueError("at least one editable field is required")
        return self


class ApiStepsUpdateInput(StrictContract):
    project_id: int | StepOutputReference
    api_id: int | StepOutputReference
    # 被编辑对象（example_pre → 示例；api_pre/api_post → 接口）的版本。
    expected_version: str | None = Field(default=None, max_length=512)
    target: Literal["example_pre", "api_pre", "api_post"] = "example_pre"
    example_id: int | StepOutputReference | None = None
    op_ids: list[int | StepOutputReference] = Field(default_factory=list, max_length=10)
    mode: Literal["append", "replace", "remove"] = "append"


#: 前后置步骤上限，与 ApiStepIn 的 max_length=10 同口径。
MAX_API_STEPS = 10


def _merge_steps(
    before: list[Any], op_ids: list[int], mode: str,
) -> list[dict[str, Any]]:
    """按 mode 合并步骤列表；只保留 op_id 去重，不碰已有步骤的可选字段。"""
    existing = [dict(step) for step in (before or []) if isinstance(step, dict)]
    if mode == "remove":
        remove = set(op_ids)
        return [step for step in existing if step.get("op_id") not in remove]
    if mode == "replace":
        merged = [{"op_id": op_id} for op_id in dict.fromkeys(op_ids)]
    else:  # append
        seen = {step.get("op_id") for step in existing}
        merged = existing + [
            {"op_id": op_id} for op_id in dict.fromkeys(op_ids)
            if op_id not in seen
        ]
    if len(merged) > MAX_API_STEPS:
        raise WorkflowError("too_many_steps")
    return merged


# ---------------------------------------------------------------------------
# 数据银行变量（global / interface 两命名空间）
#
# UI 与 AI 共用 services.bank_variables 的 scope↔api_id 与槽位查重判据；
# 这里只补输入契约与落库。变量值可能含 token/口令：只记元数据，
# 返回值不回显值。
# ---------------------------------------------------------------------------


class BankVariableCreateInput(StrictContract):
    project_id: int | StepOutputReference
    name: str = Field(
        min_length=1, max_length=_VAR_NAME_MAX, pattern=_VAR_NAME_PATTERN,
    )
    value: str | None = None
    scope: Literal["global", "interface"] = "global"
    api_id: int | StepOutputReference | None = None
    description: str | None = Field(default=None, max_length=500)


class BankVariableUpdateInput(StrictContract):
    project_id: int | StepOutputReference
    var_id: int | StepOutputReference
    # 目标变量的版本：updated_at + 名称（值变化不会进版本事实）。
    expected_version: str | None = Field(default=None, max_length=512)
    name: str | None = Field(
        default=None, min_length=1, max_length=_VAR_NAME_MAX,
        pattern=_VAR_NAME_PATTERN,
    )
    value: str | None = None
    scope: Literal["global", "interface"] | None = None
    api_id: int | StepOutputReference | None = None
    description: str | None = Field(default=None, max_length=500)


class BankVariableDeleteInput(StrictContract):
    project_id: int | StepOutputReference
    var_id: int | StepOutputReference


def _ensure_variable_value(name: str, value: str | None) -> None:
    """值容量判据与 UI 建变量同源（按 UTF-8 **字节**，不是字符）。"""
    if value is None or value_fits_column(value):
        return
    raise WorkflowError(
        "value_unencodable" if utf8_size(value) is None else "value_too_large"
    )


# ---------------------------------------------------------------------------
# 资源库（URL 型）
#
# 文件上传走二进制，不经 planner；URL 型不代抓、没有 SSRF 面，适合对话创建。
# 形状判据复用 services.asset_urls，响应头字符集判据复用
# asset_store.url_header_problem（与 UI 三条写路径同一套）；这里只做错误码映射。
# ---------------------------------------------------------------------------


class AssetCreateInput(StrictContract):
    project_id: int | StepOutputReference
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2048)


class AssetUpdateInput(StrictContract):
    project_id: int | StepOutputReference
    asset_id: int | StepOutputReference
    # 目标资源的版本：updated_at + 名称。
    expected_version: str | None = Field(default=None, max_length=512)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    delivery: Literal["inline", "attachment"] | None = None
    url: str | None = Field(default=None, max_length=2048)


class AssetDeleteInput(StrictContract):
    project_id: int | StepOutputReference
    asset_id: int | StepOutputReference


def _normalize_asset_url(raw: str) -> str:
    """URL 型资源的入库前体检；返回可用于存储与 302 的地址。"""
    url = raw.strip()
    if len(url) > 2048:
        raise WorkflowError("url_too_long")
    if not URL_RE.match(url):
        raise WorkflowError("invalid_url_shape")
    problem = url_header_problem(url)
    if problem == "non_ascii":
        raise WorkflowError("url_non_ascii")
    if problem == "control":
        raise WorkflowError("url_control_char")
    if problem == "empty":
        raise WorkflowError("url_empty")
    return url
