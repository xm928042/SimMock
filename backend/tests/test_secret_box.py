"""secret_box 密钥版本化（legacy 兼容）测试。

验证：默认回退 jwt_secret 向后兼容既有密文；enc_master_key 轮换后，
把旧密钥填入 enc_legacy_keys 即可解密历史密文（无需重录数据源）。
"""

from __future__ import annotations

import base64
import hashlib

import pytest
from cryptography.fernet import Fernet

from app.services import secret_box


class _FakeSettings:
    jwt_secret = "S" * 40  # >=32
    enc_master_key = ""
    enc_legacy_keys = ""


def _fernet(secret: str) -> Fernet:
    key = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _set(monkeypatch, **kw):
    fs = _FakeSettings()
    for k, v in kw.items():
        setattr(fs, k, v)
    monkeypatch.setattr(secret_box, "get_settings", lambda: fs)
    return fs


def test_roundtrip_default_master(monkeypatch):
    """默认（无 enc_master_key）：主密钥=jwt_secret，加密解密闭环。"""
    _set(monkeypatch)
    ct = secret_box.encrypt_secret("p@ss")
    assert secret_box.decrypt_secret(ct) == "p@ss"


def test_default_fallback_compatible_with_legacy_format(monkeypatch):
    """既有（旧版本用 jwt_secret 派生的无前缀密文）仍可直接解，零迁移。"""
    _set(monkeypatch)
    legacy_ct = _fernet("S" * 40).encrypt(b"old-pass").decode("ascii")
    assert secret_box.decrypt_secret(legacy_ct) == "old-pass"


def test_rotation_with_legacy_decrypts_historical(monkeypatch):
    """轮换：改用独立 master，把旧 jwt_secret 加入 legacy 后历史密文仍可解。"""
    _set(monkeypatch, enc_master_key="")
    legacy_ct = secret_box.encrypt_secret("old-pass")  # 以 jwt_secret 加密的历史数据

    # 轮换到独立主密钥，保留旧密钥到 legacy
    _set(monkeypatch, enc_master_key="NEW-MASTER-" + "K" * 30, enc_legacy_keys="S" * 40)
    assert secret_box.decrypt_secret(legacy_ct) == "old-pass"

    # 新数据用新主密钥加密，仍可解密
    new_ct = secret_box.encrypt_secret("new-pass")
    assert secret_box.decrypt_secret(new_ct) == "new-pass"
    # 用旧主密钥应解不开新密文（新数据由当前 master 加密）
    with pytest.raises((ValueError, Exception)):
        _fernet("S" * 40).decrypt(new_ct.encode("ascii"))


def test_rotation_without_legacy_fails(monkeypatch):
    """轮换后未配置 legacy：历史密文解密失败并给出明确错误。"""
    _set(monkeypatch, enc_master_key="")
    legacy_ct = secret_box.encrypt_secret("old-pass")

    _set(monkeypatch, enc_master_key="NEW-MASTER-" + "K" * 30, enc_legacy_keys="")
    with pytest.raises(ValueError):
        secret_box.decrypt_secret(legacy_ct)


def test_legacy_attempt_uses_order(monkeypatch):
    """legacy 列表含多个旧密钥，逐个尝试直至匹配。"""
    fs = _set(monkeypatch, enc_master_key="")
    old2 = "T" * 40  # 更早一代密钥
    old2_ct = _fernet(old2).encrypt(b"ancestor").decode("ascii")

    # 当前 master + 两个 legacy；old2 在后仍应被命中
    _set(
        monkeypatch,
        enc_master_key="NEW-MASTER-" + "K" * 30,
        enc_legacy_keys=f"{fs.jwt_secret},{old2}",
    )
    assert secret_box.decrypt_secret(old2_ct) == "ancestor"