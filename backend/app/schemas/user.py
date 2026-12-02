"""用户相关 schemas - 用户信息读取/创建/改密。"""

import re
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.crypto import decrypt_credential_fields


# ----------------------------------------------------------------------
# 密码强度规则（V1 简化）
# - 长度 8-128
# - 必须同时含：大写字母、小写字母、数字
# - 不含任何空白字符（空格/制表符/换行，防止首尾空格误输入导致登录失败）
# - 暂不强制特殊字符（容易劝退测试同学），但允许；不引入字典攻击检测
# 这是显式产品要求，写一遍函数让 PasswordReset / UserCreate / PasswordChange 共用，
# 避免每个 schema 各写一份正则、口径漂移。
# ----------------------------------------------------------------------

_PW_LEN_MIN = 8
_PW_LEN_MAX = 128
_PW_PATTERNS = (
    (re.compile(r"[A-Z]"), "必须包含大写字母"),
    (re.compile(r"[a-z]"), "必须包含小写字母"),
    (re.compile(r"\d"), "必须包含数字"),
)


def _validate_password_strength(v: str) -> str:
    """统一的密码强度校验，失败抛 ValueError（pydantic 会包成 422）。"""
    if not isinstance(v, str):
        raise ValueError("密码必须是字符串")
    if len(v) < _PW_LEN_MIN or len(v) > _PW_LEN_MAX:
        raise ValueError(f"长度需在 {_PW_LEN_MIN}-{_PW_LEN_MAX} 位")
    if re.search(r"\s", v):
        raise ValueError("不能包含空格或其它空白字符")
    for pat, msg in _PW_PATTERNS:
        if not pat.search(v):
            raise ValueError(msg)
    return v


class UserRead(BaseModel):
    """对外暴露的用户信息。永远不返回 password_hash。"""

    # from_attributes=True 让 pydantic 能从 ORM 对象直接构造（FastAPI 自动调用 model_validate）
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str | None = None
    # （项目 C）：个人资料。avatar_url 是模型属性，不是列。
    email: str | None = None
    avatar_url: str | None = None
    locale: str | None = None
    is_admin: bool = False
    is_disabled: bool = False
    must_change_password: bool = False
    created_at: datetime
    updated_at: datetime


# ----------------------------------------------------------------------
# 个人资料校验（PATCH /users/me）
# 刻意不走 pydantic 的 max_length / EmailStr：
# - max_length 失败是 422 的英文 pydantic 文案，英文界面混中文、中文界面混英文；
# - EmailStr 需要 email-validator 包，本仓依赖清单没有它（装上即部署面变化）。
# 路由层判失败后抛 AppError，中英目录都有同一把钥匙。
# ----------------------------------------------------------------------
DISPLAY_NAME_MAX_LEN = 100
EMAIL_MAX_LEN = 255
# 保守规则：单个 @、本地段无空白、域名至少一个点。exotic 合法地址可能被拒，
# 但这是资料字段而非登录凭据，宁可收紧。
_EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+")


def is_valid_email(value: str) -> bool:
    return len(value) <= EMAIL_MAX_LEN and _EMAIL_RE.fullmatch(value) is not None


class ProfileUpdate(BaseModel):
    """PATCH /users/me 的请求体（个人中心）。字段可选；不传即不改。"""

    display_name: str | None = None
    # None 或空串 = 清空邮箱；字符串 = 校验后落库
    email: str | None = None
    # None 或空串 = 清空（回落跟随浏览器）；'zh-CN' / 'en' = 显式设置
    locale: str | None = None


class UserCreate(BaseModel):
    """POST /api/v1/users 的请求体 - 由已登录用户创建新用户。"""

    username: str = Field(..., min_length=1, max_length=50, description="新用户名")
    # 昵称：必填（会显示在评论、操作日志等位置）；长度校验在路由层统一为 400
    display_name: str | None = Field(None, description="昵称（必填）")
    password: str = Field(default="", description="初始密码（明文，兼容）")
    password_cipher: str | None = Field(None, description="RSA-OAEP 加密的初始密码")
    key_id: str | None = Field(None, description="公钥 ID")
    # 是否管理员。仅 admin 可调创建接口；普通用户被路由层 require_admin 挡掉。
    is_admin: bool = Field(False, description="是否为管理员")

    @model_validator(mode="before")
    @classmethod
    def _decrypt(cls, data):
        return decrypt_credential_fields(data)

    @field_validator("password")
    @classmethod
    def _strong_password(cls, v: str) -> str:
        return _validate_password_strength(v)


class UserUpdate(BaseModel):
    """PATCH /api/v1/users/{id} 的请求体 - 管理员修改用户基础信息。

        设计取舍：
        不在这里改密码（密码走单独的 reset 接口，让职责清晰）
        不在这里改 username
        所有字段都是可选；未传则不动，传 None 也按"不修改"处理（避免误清空）
    """

    # 昵称：必填；None 视为「不修改」，传值必须 1-100 字符（路由层统一 400，
    # 起空串不再表示「清空」）
    display_name: str | None = Field(None, description="昵称（1-100 字符）")
    # 是否管理员；None 表示不修改
    is_admin: bool | None = Field(None, description="是否为管理员")
    # 是否禁用；None 表示不修改（禁用≠删除，数据保留、可恢复）
    is_disabled: bool | None = Field(None, description="是否禁用")


class PasswordChange(BaseModel):
    """PUT /api/v1/users/me/password 的请求体。

    old/new_password 均支持 *_cipher + key_id 加密提交（推荐）或明文（兼容）。
    """

    old_password: str = Field(default="")
    new_password: str = Field(default="")
    old_password_cipher: str | None = Field(None)
    new_password_cipher: str | None = Field(None)
    key_id: str | None = Field(None)

    @model_validator(mode="before")
    @classmethod
    def _decrypt(cls, data):
        return decrypt_credential_fields(data)

    @field_validator("new_password")
    @classmethod
    def _strong_password(cls, v: str) -> str:
        return _validate_password_strength(v)


class PasswordChangeResponse(BaseModel):
    """PUT /api/v1/users/me/password 响应：返回续期后的新 JWT，旧会话立即作废。"""

    access_token: str
    token_type: str = "bearer"


class PasswordReset(BaseModel):
    """PUT /api/v1/users/{id}/password 的请求体 - 管理员重置任意用户密码。

    与 PasswordChange 的差异：不需要旧密码（管理员动作，跳过验证）。
    支持 new_password_cipher + key_id 加密提交（推荐）或明文（兼容）。
    """

    new_password: str = Field(default="")
    new_password_cipher: str | None = Field(None)
    key_id: str | None = Field(None)

    @model_validator(mode="before")
    @classmethod
    def _decrypt(cls, data):
        return decrypt_credential_fields(data)

    @field_validator("new_password")
    @classmethod
    def _strong_password(cls, v: str) -> str:
        return _validate_password_strength(v)


class UserBatchRequest(BaseModel):
    """POST /api/v1/users/batch 的请求体 - 统一批量操作，一次请求处理多个用户。

    action：
    - reset_password：重置密码（需 new_password，强度规则与单用户重置一致）
    - disable：批量禁用（跳过自己和管理员，逐条说明）
    - delete：批量删除（跳过自己和管理员；名下项目保留并转给操作人）
    """

    action: str = Field(..., description="reset_password / disable / delete")
    user_ids: list[int] = Field(..., min_length=1, max_length=100, description="目标用户 ID")
    new_password: str = Field(default="", description="reset_password 时的新密码（明文兼容）")
    new_password_cipher: str | None = Field(None, description="RSA-OAEP 加密的新密码")
    key_id: str | None = Field(None, description="公钥 ID")

    @model_validator(mode="before")
    @classmethod
    def _decrypt(cls, data):
        return decrypt_credential_fields(data)

    @model_validator(mode="after")
    def _check(self):
        if self.action not in ("reset_password", "disable", "delete"):
            raise ValueError("action 仅支持 reset_password / disable / delete")
        if self.action == "reset_password":
            _validate_password_strength(self.new_password)
        return self


class BatchFailure(BaseModel):
    """批量操作中单条失败的原因。"""

    user_id: int
    username: str | None = None
    message: str


class UserBatchResult(BaseModel):
    """批量操作结果：成功计数 + 逐条失败原因。"""

    total: int
    success: int
    failed: list[BatchFailure] = Field(default_factory=list)
