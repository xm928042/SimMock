"""认证相关 schemas - 登录请求/响应。"""

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    """POST /api/v1/auth/login 的请求体。"""

    username: str = Field(..., min_length=1, max_length=50, description="用户名")
    password: str = Field(..., min_length=1, description="明文密码（HTTPS 传输）")


class LoginResponse(BaseModel):
    """POST /api/v1/auth/login 的响应体。

    客户端拿到 access_token 后，需在后续请求的 Header 里带：
        Authorization: Bearer <access_token>
    """

    access_token: str = Field(..., description="JWT token 字符串")
    token_type: str = Field(default="bearer", description="固定为 bearer")
    expires_in: int = Field(..., description="token 有效期（秒）")
