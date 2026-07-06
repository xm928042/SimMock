"""用户相关 schemas - 用户信息读取/创建/改密。"""

import re
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.crypto import decrypt_credential_fields


# ----------------------------------------------------------------------
# 密码强度规则（V1 简化）
# - 长度 8-128
# - 必须同时含：大写字母、小写字母、数字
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
    is_admin: bool = False
    created_at: datetime


class UserCreate(BaseModel):
    """POST /api/v1/users 的请求体 - 由已登录用户创建新用户。"""

    username: str = Field(..., min_length=1, max_length=50, description="新用户名")
    # 「姓名」字段，便于区分同名账号；可选
    display_name: str | None = Field(None, max_length=100, description="姓名 / 显示名")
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
    - 不在这里改密码（密码走单独的 reset 接口，让职责清晰）
    - 不在这里改 username（用户名是登录账号，改了会影响 token / 审计 / 日志，
      V1 不开放；如需「改名」让管理员删除后新建即可）
    - 所有字段都是可选；未传则不动，传 None 也按"不修改"处理（避免误清空）
    """

    # 姓名 / 显示名；可空字符串视为「清空」，None 视为「不修改」
    display_name: str | None = Field(None, max_length=100, description="姓名 / 显示名")
    # 是否管理员；None 表示不修改
    is_admin: bool | None = Field(None, description="是否为管理员")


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
