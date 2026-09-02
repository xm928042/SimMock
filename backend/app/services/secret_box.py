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


def _master_keys() -> list[str]:
    """当前主密钥 + 有序 legacy 密钥。主密钥用于加密，全部用于尝试解密。

    顺序 = [enc_master_key 或 jwt_secret] + enc_legacy_keys。
    未配置 enc_master_key 时回退 jwt_secret，与既有密文完全兼容（零迁移）。
    """
    s = get_settings()
    master = s.enc_master_key or s.jwt_secret
    legacy = [x.strip() for x in s.enc_legacy_keys.split(",") if x.strip()]
    return [master] + legacy


def _fernet_for(master: str) -> Fernet:
    key = hashlib.sha256(master.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(plaintext: str) -> str:
    """明文 → Fernet 密文（UTF-8 安全 base64 字符串，可直接落库）。用当前主密钥。"""
    return _fernet_for(_master_keys()[0]).encrypt(plaintext.encode("utf-8")).decode(
        "ascii"
    )


def decrypt_secret(ciphertext: str) -> str:
    """密文 → 明文；依次尝试当前主密钥与 legacy 密钥。

    当前主密钥已换但旧密钥留在 enc_legacy_keys 时可解历史密文 →
    密钥轮换无需重录数据源。所有密钥都失败抛 ValueError。
    """
    last: Exception | None = None
    for master in _master_keys():
        try:
            return _fernet_for(master).decrypt(ciphertext.encode("ascii")).decode(
                "utf-8"
            )
        except (InvalidToken, UnicodeDecodeError, ValueError) as e:
            last = e
    raise ValueError(
        "解密失败：加密主密钥已变更且无匹配的 legacy 密钥，请重新保存该密码"
    ) from last
