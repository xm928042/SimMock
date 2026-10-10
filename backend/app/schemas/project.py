"""项目相关 schemas：创建/读取/修改/成员。"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# 日志保留天数默认值（REQ-023）：新建项目默认 90 天；显式传 null = 永久保留。
# 抽成模块级常量是给 recycle 还原路径用的 —— 创建与还原两处默认值必须同源，
# 否则「删了再还原」会把 90 天的项目还原成永久保留（或反过来）。
DEFAULT_LOG_RETENTION_DAYS = 90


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
    is_public: bool = Field(default=False, description="是否公开给所有登录用户")
    # 调用日志保留天数。**新建项目默认 90 天**；显式传 null 才是「永久保留」。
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
    is_public: bool | None = None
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
    role: Literal["member", "viewer"] = Field(default="member", description="成员角色")


class MemberRoleUpdate(BaseModel):
    role: Literal["member", "viewer"] = Field(..., description="目标角色")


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
