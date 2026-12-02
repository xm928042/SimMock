"""AI 图片清理锁名：共享 helper 的 64 边界、精确哈希与互异。

MySQL GET_LOCK 名称上限 64 字符（8.0.44 实测 64 可获取、65 报 4163）。
总长 ≤64 必须保持历史锁名逐字不变，滚动升级时新旧进程才能争同一把锁。
"""

from __future__ import annotations

import types

from app.services.ai_image_cleanup import _lock_name
from app.services.db_lock_name import LOCK_NAME_MAX_LEN, derive_lock_name

_PREFIX = "simmock:ai_image_cleanup:"

_LONG_A = "simmock_lockname_long_012345678901234567890123"
_LONG_B = "simmock_lockname_long_012345678901234567890124"
_DIGEST_A = "f7282540f869bafd7486b741"
_DIGEST_B = "b70e2ed10579562b1720b06e"


def _ai(db: str) -> str:
    return derive_lock_name("ai_image_cleanup", db)


def test_max_len_contract_is_64():
    assert LOCK_NAME_MAX_LEN == 64


def test_short_database_name_keeps_legacy_lock_name_byte_identical():
    assert _ai("simmock_test_gw0") == "simmock:ai_image_cleanup:simmock_test_gw0"


def test_63_char_lock_name_keeps_legacy_name():
    db = "d" * (63 - len(_PREFIX))
    name = _ai(db)
    assert name == _PREFIX + db
    assert len(name) == 63


def test_64_char_lock_name_keeps_legacy_name():
    db = "d" * (64 - len(_PREFIX))
    name = _ai(db)
    assert name == _PREFIX + db
    assert len(name) == 64


def test_65_char_lock_name_switches_to_hashed_name():
    db = "d" * (65 - len(_PREFIX))
    name = _ai(db)
    assert name.startswith(_PREFIX + "h:")
    assert len(name) <= 64
    assert name != _PREFIX + db


def test_long_name_uses_exact_sha256_prefix():
    assert _ai(_LONG_A) == _PREFIX + "h:" + _DIGEST_A
    assert _ai(_LONG_B) == _PREFIX + "h:" + _DIGEST_B
    assert _ai(_LONG_A) != _ai(_LONG_B)


def test_sample_long_database_names_do_not_collide():
    dbs = [f"simmock_lockname_long_{i:04d}" + "x" * 20 for i in range(32)]
    names = [_ai(db) for db in dbs]
    assert len(set(names)) == len(dbs)
    assert all(len(name) <= 64 for name in names)


def test_lock_name_uses_bounded_derivation_for_current_engine(monkeypatch):
    """获取/释放锁共用的 ``_lock_name`` 也走同一派生，长库名不超限。"""
    import app.services.db_lock_name as db_lock

    monkeypatch.setattr(
        db_lock,
        "engine",
        types.SimpleNamespace(url=types.SimpleNamespace(database=_LONG_A)),
    )

    assert _lock_name() == _PREFIX + "h:" + _DIGEST_A
    assert len(_lock_name()) <= 64
