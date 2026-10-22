"""项目相关 schemas：创建/读取/修改/成员。"""

from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 日志保留天数默认值（REQ-023）：新建项目默认 30 天；显式传 null = 永久保留。
# 还原老快照（没有该键）仍退回 90 —— 那是当年创建时的默认值，不能因为今天
# 把新建默认改成 30 就让「删除→还原」静默缩短保留期。
DEFAULT_LOG_RETENTION_DAYS = 30
LEGACY_DEFAULT_LOG_RETENTION_DAYS = 90

# 场景请求头名：只允许 RFC 7230 token 字符；默认 X-Mock-Scenario。
SCENARIO_HEADER_DEFAULT = "X-Mock-Scenario"
_SCENARIO_HEADER_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")


def _normalize_cors_origins(value: list[str] | None) -> list[str] | None:
    """校验并规范化项目级 CORS 来源。

    - 最多 20 条；必须是 ``http(s)://host[:port]``，不允许路径/查询/片段/账号；
    - **不允许 ``*``**：mock 端点是公开的，通配来源等于把响应暴露给任意站点；
    - 去重（保留首次出现顺序），scheme/host 小写。
    """
    if value is None:
        return None
    if len(value) > 20:
        raise ValueError("跨域来源最多 20 条")
    out: list[str] = []
    for raw in value:
        text = (raw or "").strip()
        if not text:
            raise ValueError("跨域来源不能为空")
        if "*" in text:
            raise ValueError("跨域来源不支持通配符 *，请填写完整 origin")
        parsed = urlsplit(text)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"跨域来源必须是 http(s):// 开头：{text!r}")
        if not parsed.hostname:
            raise ValueError(f"跨域来源缺少主机名：{text!r}")
        if parsed.username or parsed.password:
            raise ValueError(f"跨域来源不能包含账号信息：{text!r}")
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError(f"跨域来源只能是 scheme://host[:port]：{text!r}")
        normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        if normalized not in out:
            out.append(normalized)
    return out


class ProjectCreate(BaseModel):
    """POST /api/v1/projects 请求体。"""

    code: str = Field(
        ...,
        min_length=3,
        max_length=50,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="项目唯一编码（URL 路由用），仅允许字母数字下划线连字符",
    )
    name: str = Field(..., min_length=1, max_length=100, description="项目显示名称")
    description: str | None = Field(default=None, max_length=2000, description="可选描述")
    base_path: str = Field(default="/", pattern=r"^/.*$", description="项目统一路径前缀")
    global_headers: dict[str, str] | None = None
    cors_origins: list[str] | None = Field(
        default=None, description="项目级跨域来源（仅 /mock/*；不支持 *）"
    )
    active_scenario: str | None = Field(
        default=None, max_length=50, description="项目默认场景；NULL=不启用"
    )
    scenario_header: str = Field(
        default=SCENARIO_HEADER_DEFAULT,
        max_length=64,
        description="场景请求头名（默认 X-Mock-Scenario）",
    )
    is_public: bool = Field(default=False, description="是否公开给所有登录用户")

    @field_validator("scenario_header")
    @classmethod
    def _check_scenario_header(cls, v: str) -> str:
        text = (v or "").strip()
        if not _SCENARIO_HEADER_RE.match(text):
            raise ValueError("场景请求头名只能包含字母数字和 -!#$%&'*+.^_`|~，且不超过 64 字符")
        return text

    @field_validator("active_scenario")
    @classmethod
    def _check_active_scenario(cls, v: str | None) -> str | None:
        if v is None:
            return None
        text = v.strip()
        return text or None

    @field_validator("cors_origins")
    @classmethod
    def _check_cors_origins(cls, v: list[str] | None) -> list[str] | None:
        return _normalize_cors_origins(v)
    # 调用日志保留天数。**新建项目默认 30 天**；显式传 null 才是「永久保留」。
    # 存量项目不受影响（NULL 仍是 NULL，仍表示永久保留，需手动改）。
    log_retention_days: int | None = Field(
        default=DEFAULT_LOG_RETENTION_DAYS, ge=1, le=3650
    )


class ProjectRead(BaseModel):
    """项目详情响应。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    description: str | None
    base_path: str
    global_headers: dict[str, Any] | None
    cors_origins: list[str] | None = None
    active_scenario: str | None = None
    scenario_header: str = SCENARIO_HEADER_DEFAULT
    owner_id: int
    is_public: bool
    is_disabled: bool = False
    log_retention_days: int | None = None
    # 假数据语言（0045）。⚠️ **必须加在这里**，不能只加到 ProjectUpdate：
    # update_project 用 ProjectRead 做审计快照 before/after 比对，
    # 两侧相等才写审计日志。漏了这个字段 → 用户改了语言但审计里没有记录。
    faker_locale: str = "zh_CN"
    # 授权模型（0032）：项目默认源（助手切换器默认位；NULL=未设置走队列）
    default_ai_binding_id: int | None = None
    default_datasource_id: int | None = None
    created_at: datetime
    updated_at: datetime


class ProjectUpdate(BaseModel):
    """PUT /api/v1/projects/{id} 请求体。所有字段可选，只改传了的。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    base_path: str | None = Field(default=None, pattern=r"^/.*$")
    global_headers: dict[str, str] | None = None
    cors_origins: list[str] | None = Field(
        default=None, description="项目级跨域来源（仅 /mock/*；不支持 *）"
    )
    active_scenario: str | None = Field(default=None, max_length=50)
    scenario_header: str | None = Field(default=None, max_length=64)
    is_public: bool | None = None

    @field_validator("scenario_header")
    @classmethod
    def _check_scenario_header(cls, v: str | None) -> str | None:
        if v is None:
            raise ValueError("场景请求头名不能为 null；不修改请省略该字段")
        text = v.strip()
        if not _SCENARIO_HEADER_RE.match(text):
            raise ValueError("场景请求头名只能包含字母数字和 -!#$%&'*+.^_`|~，且不超过 64 字符")
        return text

    @field_validator("active_scenario")
    @classmethod
    def _check_active_scenario(cls, v: str | None) -> str | None:
        if v is None:
            return None
        text = v.strip()
        return text or None

    @field_validator("cors_origins")
    @classmethod
    def _check_cors_origins(cls, v: list[str] | None) -> list[str] | None:
        return _normalize_cors_origins(v)
    is_disabled: bool | None = None
    log_retention_days: int | None = Field(default=None, ge=1, le=3650)
    # 假数据语言（0045）。合法值由 `faker_locales.is_supported` 在路由层校验，
    # 非法值 422 —— 与 `page: int = Query(1, ge=1)` 同一哲学：宁可报错也不
    # 静默忽略（静默忽略会让用户以为改生效了，实际拿到全量列表）。
    faker_locale: str | None = Field(default=None, min_length=2, max_length=10)
    # 授权模型（0032）：仅 owner 可改；归属/可用性由 update_project 校验
    default_ai_binding_id: int | None = Field(default=None, description="项目默认 AI 源；NULL=清除")
    default_datasource_id: int | None = Field(default=None, description="项目默认数据源；NULL=清除")


class MemberAdd(BaseModel):
    """添加成员请求体。"""

    username: str = Field(..., min_length=1, max_length=50, description="要添加成员的用户名")
    role: Literal["member", "viewer", "admin"] = Field(default="member", description="成员角色：member 可编辑、viewer 只读、admin 可管理成员")


class MemberRoleUpdate(BaseModel):
    role: Literal["member", "viewer", "admin"] = Field(..., description="目标角色：member/viewer/admin")


class MemberBatchFailure(BaseModel):
    username: str
    message: str


class MemberBatchAdd(BaseModel):
    """批量添加成员请求体（一行一个用户名，也支持逗号分隔）。"""

    usernames: list[str] = Field(default_factory=list, max_length=100)


class MemberBatchResult(BaseModel):
    added: list[str] = Field(default_factory=list)
    failed: list[MemberBatchFailure] = Field(default_factory=list)


class OwnerTransfer(BaseModel):
    """转让负责人请求体。仅项目成员可接任（先加为成员再转让）。"""

    user_id: int = Field(..., description="新负责人的用户 ID")


class ProjectMemberRead(BaseModel):
    """成员列表响应。"""

    model_config = ConfigDict(from_attributes=True)

    user_id: int
    username: str
    display_name: str | None = None
    role: str
    joined_at: datetime
