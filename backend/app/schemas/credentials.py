"""凭证密文字段 mixin（2026-08-31 数据银行传输加密）。

前端用服务端 RSA 公钥（/api/v1/auth/pubkey）加密敏感字段后提交
{*_cipher, key_id}；before-validator 解密回明文字段，schema 其余
校验不变。明文直传仍兼容（无 key_id 时原样返回，便于测试/客户端）。
"""

from pydantic import BaseModel, Field, model_validator

from app.crypto import decrypt_credential_fields


class ApiKeyCipherFields(BaseModel):
    """AI 配置：api_key_cipher → api_key。"""

    api_key_cipher: str | None = Field(None, description="RSA-OAEP 加密的 api_key 密文")
    key_id: str | None = Field(None, description="公钥 ID")

    @model_validator(mode="before")
    @classmethod
    def _decrypt_cred(cls, data):
        return decrypt_credential_fields(data)


class PasswordCipherFields(BaseModel):
    """数据源：password_cipher → password。"""

    password_cipher: str | None = Field(None, description="RSA-OAEP 加密的密码密文")
    key_id: str | None = Field(None, description="公钥 ID")

    @model_validator(mode="before")
    @classmethod
    def _decrypt_cred(cls, data):
        return decrypt_credential_fields(data)
