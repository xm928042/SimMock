"""认证相关 schemas - 登录请求/响应。"""

from pydantic import BaseModel, Field, model_validator

from app.crypto import decrypt_credential_fields


class PubKeyResponse(BaseModel):
    """GET /api/v1/auth/pubkey 的响应体 - 供前端加密敏感字段。"""

    key_id: str = Field(..., description="公钥 ID（提交时回传）")
    public_key: str = Field(..., description="SPKI DER 的 base64，RSA-2048 公钥")
    alg: str = Field(default="RSA-OAEP", description="加密算法")
    hash: str = Field(default="SHA-256", description="OAEP / MGF1 哈希")


class LoginRequest(BaseModel):
    """POST /api/v1/auth/login 的请求体。

    支持两种提交方式：
    - 加密：password_cipher + key_id（推荐，过线为密文，与 TLS 无关）
    - 明文：password（兼容 API 客户端 / 测试）
    """

    username: str = Field(..., min_length=1, max_length=50, description="用户名")
    password: str = Field(default="", description="明文密码（兼容；优先 password_cipher）")
    password_cipher: str | None = Field(None, description="RSA-OAEP 加密的密码密文")
    key_id: str | None = Field(None, description="公钥 ID")

    @model_validator(mode="before")
    @classmethod
    def _decrypt(cls, data):
        return decrypt_credential_fields(data)

    @model_validator(mode="after")
    def _require_password(self):
        if not self.password:
            raise ValueError("password 或 password_cipher 必填")
        return self


class LoginResponse(BaseModel):
    """POST /api/v1/auth/login 的响应体。

    客户端拿到 access_token 后，需在后续请求的 Header 里带：
        Authorization: Bearer <access_token>
    """

    access_token: str = Field(..., description="JWT token 字符串")
    token_type: str = Field(default="bearer", description="固定为 bearer")
    expires_in: int = Field(..., description="token 有效期（秒）")
    must_change_password: bool = Field(
        default=False, description="是否必须先改密（新建/被重置后为 True）")
    locale: str | None = Field(
        default=None, description="用户已保存的界面语言偏好（NULL=未设置，跟随浏览器）")
