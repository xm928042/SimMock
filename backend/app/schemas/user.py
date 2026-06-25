"""用户相关 schemas - 用户信息读取/创建/改密。"""

from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class UserRead(BaseModel):
    """对外暴露的用户信息。永远不返回 password_hash。"""

    # from_attributes=True 让 pydantic 能从 ORM 对象直接构造（FastAPI 自动调用 model_validate）
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    created_at: datetime


class UserCreate(BaseModel):
    """POST /api/v1/users 的请求体 - 由已登录用户创建新用户。"""

    username: str = Field(..., min_length=1, max_length=50, description="新用户名")
    password: str = Field(..., min_length=6, max_length=128, description="初始密码，至少 6 位")


class PasswordChange(BaseModel):
    """PUT /api/v1/users/me/password 的请求体。"""

    old_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=6, max_length=128)


class PasswordReset(BaseModel):
    """PUT /api/v1/users/{id}/password 的请求体 - 管理员重置任意用户密码。

    与 PasswordChange 的差异：不需要旧密码（管理员动作，跳过验证）。
    """

    new_password: str = Field(..., min_length=6, max_length=128)
