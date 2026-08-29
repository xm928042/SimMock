"""secret_box：数据源密码等敏感配置的对称加解密。

设计（2026-08-29）：
- 平台暂无独立主密钥体系（crypto.py 的 RSA 只做传输加密且密钥易失），
  这里用 Fernet 对称加密，密钥从 MOCKAPI_JWT_SECRET 经 SHA-256 派生。
- 这不是理想安全态（密钥与 JWT 共源、轮换需重录数据源），但满足
  "密码不明文落库、不明文出现在导出/日志" 的 MVP 门禁；独立的
  MOCKAPI_ENC_MASTER_KEY 体系按迭代规划 R1 的「凭据静态加密基座」升级。
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

_FERNET: Fernet | None = None


def _fernet() -> Fernet:
    global _FERNET
    if _FERNET is None:
        secret = get_settings().jwt_secret
        key = hashlib.sha256(secret.encode("utf-8")).digest()
        _FERNET = Fernet(base64.urlsafe_b64encode(key))
    return _FERNET


def encrypt_secret(plaintext: str) -> str:
    """明文 → Fernet 密文（UTF-8 安全 base64 字符串，可直接落库）。"""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """密文 → 明文；解密失败抛 ValueError（密钥变更/数据损坏）。"""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as e:
        raise ValueError("解密失败：加密密钥已变更或密文损坏，请重新保存该密码") from e
