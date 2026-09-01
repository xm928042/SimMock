"""应用层凭证加密：RSA-OAEP 非对称加密。

用途：即使 TLS 关闭（HTTP），登录 / 改密等敏感字段也不以明文过线。前端用服务端
公钥加密密码，服务端用私钥解密后走原有 bcrypt 流程。

说明：
- 这是纵深防御，不替代 TLS（无法防主动 MITM 替换公钥），但能消除"明文过线"。
- 密钥对进程内生成，重启即换；登录是即时"取公钥→加密→提交"流程，不受影响。
- RSA-OAEP + SHA-256，2048 位，单次可加密 ~190 字节，足够覆盖密码长度。
"""
from __future__ import annotations

import base64
import threading
import uuid

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


class _KeyRing:
    """进程内 RSA 密钥对（懒生成，线程安全）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._priv = None
        self._pub_spki = None
        self._key_id = None

    def _ensure(self) -> None:
        if self._priv is None:
            with self._lock:
                if self._priv is None:
                    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
                    pub_spki = priv.public_key().public_bytes(
                        encoding=serialization.Encoding.DER,
                        format=serialization.PublicFormat.SubjectPublicKeyInfo,
                    )
                    self._priv = priv
                    self._pub_spki = pub_spki
                    self._key_id = uuid.uuid4().hex

    @property
    def key_id(self) -> str:
        self._ensure()
        return self._key_id

    @property
    def public_key_b64(self) -> str:
        self._ensure()
        return base64.b64encode(self._pub_spki).decode("ascii")

    def decrypt(self, cipher_b64: str) -> str:
        self._ensure()
        ct = base64.b64decode(cipher_b64)
        pt = self._priv.decrypt(
            ct,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        return pt.decode("utf-8")


_KEYRING = _KeyRing()

# 密文字段 → 明文字段 的映射（before-validator 通用解密用）
_CIPHER_MAP = (
    ("password_cipher", "password"),
    ("old_password_cipher", "old_password"),
    ("new_password_cipher", "new_password"),
    # 数据银行（2026-08-31）：AI 配置 api_key 与数据源密码传输加密
    ("api_key_cipher", "api_key"),
)


def public_key_info() -> dict:
    """返回公钥信息供前端加密。"""
    return {
        "key_id": _KEYRING.key_id,
        "public_key": _KEYRING.public_key_b64,
        "alg": "RSA-OAEP",
        "hash": "SHA-256",
    }


def decrypt_credential(cipher_b64: str, key_id: str) -> str:
    """用私钥解密单个凭证密文。"""
    if not cipher_b64 or not key_id:
        raise ValueError("缺少 cipher 或 key_id")
    if key_id != _KEYRING.key_id:
        raise ValueError("key_id 不匹配或已过期，请重新获取公钥")
    try:
        return _KEYRING.decrypt(cipher_b64)
    except Exception:
        raise ValueError("凭证解密失败")


def decrypt_credential_fields(data) -> dict:
    """Pydantic before-validator：把 *_cipher 解密回明文字段。

    同时支持明文回退（未带 key_id 时原样返回），便于 API 客户端 / 测试。
    """
    if not isinstance(data, dict):
        return data
    key_id = data.get("key_id")
    if not key_id:
        return data
    for cipher_field, plain_field in _CIPHER_MAP:
        c = data.get(cipher_field)
        if c:
            data[plain_field] = decrypt_credential(c, key_id)
    return data
