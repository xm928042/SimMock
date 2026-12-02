"""共享锁名 helper 的 64 边界/契约，以及 log_retention 的迁移契约。"""

from __future__ import annotations

import types

import pytest

from app.services.ai_image_cleanup import _lock_name as ai_lock_name
from app.services.db_lock_name import (
    LOCK_NAME_MAX_LEN,
    LONG_LOCK_HASH_CHARS,
    derive_lock_name,
)
from app.services.log_retention import _lock_name as log_lock_name

_HELPER_PREFIX = "simmock:audit_demo:"
_LOG_PREFIX = "simmock:log_cleanup:"

_LONG_A = "simmock_lockname_long_012345678901234567890123"
_LONG_B = "simmock_lockname_long_012345678901234567890124"
_DIGEST_A = "f7282540f869bafd7486b741"
_DIGEST_B = "b70e2ed10579562b1720b06e"


def _pin_database(monkeypatch, database: str) -> None:
    import app.services.db_lock_name as db_lock

    monkeypatch.setattr(
        db_lock,
        "engine",
        types.SimpleNamespace(url=types.SimpleNamespace(database=database)),
    )


# --- 共享 helper 本身 ---


def test_max_len_contract_is_64():
    assert LOCK_NAME_MAX_LEN == 64


def test_helper_short_name_byte_identical():
    assert derive_lock_name("audit_demo", "simmock_test") == (
        "simmock:audit_demo:simmock_test"
    )


def test_helper_63_boundary_keeps_legacy_name():
    db = "d" * (63 - len(_HELPER_PREFIX))
    name = derive_lock_name("audit_demo", db)
    assert name == _HELPER_PREFIX + db
    assert len(name) == 63


def test_helper_64_boundary_keeps_legacy_name():
    db = "d" * (64 - len(_HELPER_PREFIX))
    name = derive_lock_name("audit_demo", db)
    assert name == _HELPER_PREFIX + db
    assert len(name) == 64


def test_helper_65_boundary_switches_to_hashed_name():
    name = derive_lock_name("audit_demo", _LONG_A)
    assert name == _HELPER_PREFIX + "h:" + _DIGEST_A
    assert len(name) == len(_HELPER_PREFIX) + 2 + LONG_LOCK_HASH_CHARS
    assert len(name) <= 64


def test_helper_empty_database_falls_back_to_default():
    assert derive_lock_name("audit_demo", "") == "simmock:audit_demo:default"


def test_helper_empty_engine_database_falls_back_to_default(monkeypatch):
    _pin_database(monkeypatch, "")
    assert derive_lock_name("audit_demo") == "simmock:audit_demo:default"


def test_helper_default_uses_current_engine(monkeypatch):
    _pin_database(monkeypatch, "simmock_test")
    assert derive_lock_name("audit_demo") == "simmock:audit_demo:simmock_test"


def test_helper_max_prefix_fits_exactly_64():
    prefix = "p" * 29
    name = derive_lock_name(prefix, "d" * 40)
    assert name.startswith(f"simmock:{prefix}:h:")
    assert len(name) == 64


def test_helper_rejects_prefix_that_cannot_fit_hashed_name():
    with pytest.raises(ValueError):
        derive_lock_name("p" * 30, "d" * 40)


# --- log_retention 迁移后 ---


def test_log_retention_short_name_byte_identical(monkeypatch):
    _pin_database(monkeypatch, "simmock_test")
    assert log_lock_name() == "simmock:log_cleanup:simmock_test"


def test_log_retention_63_boundary_keeps_legacy_name(monkeypatch):
    db = "d" * (63 - len(_LOG_PREFIX))
    _pin_database(monkeypatch, db)
    assert log_lock_name() == _LOG_PREFIX + db


def test_log_retention_64_boundary_keeps_legacy_name(monkeypatch):
    db = "d" * (64 - len(_LOG_PREFIX))
    _pin_database(monkeypatch, db)
    name = log_lock_name()
    assert name == _LOG_PREFIX + db
    assert len(name) == 64


def test_log_retention_65_boundary_switches_to_hashed_name(monkeypatch):
    _pin_database(monkeypatch, _LONG_A)
    name = log_lock_name()
    assert name == _LOG_PREFIX + "h:" + _DIGEST_A
    assert len(name) <= 64


def test_log_retention_long_names_bounded_and_distinct(monkeypatch):
    dbs = [f"simmock_lockname_long_{i:04d}" + "x" * 20 for i in range(16)]
    names = []
    for db in dbs:
        _pin_database(monkeypatch, db)
        name = log_lock_name()
        assert len(name) <= 64
        names.append(name)
    assert all(name.startswith(_LOG_PREFIX + "h:") for name in names)
    assert len(set(names)) == len(dbs)


def test_long_names_use_exact_sha256_prefix(monkeypatch):
    _pin_database(monkeypatch, _LONG_B)
    assert log_lock_name() == _LOG_PREFIX + "h:" + _DIGEST_B


# --- 两个调用点各用自己的前缀 ---


def test_ai_module_uses_ai_prefix(monkeypatch):
    _pin_database(monkeypatch, "simmock_test")
    assert ai_lock_name() == "simmock:ai_image_cleanup:simmock_test"


def test_log_module_uses_log_prefix(monkeypatch):
    _pin_database(monkeypatch, "simmock_test")
    assert log_lock_name() == "simmock:log_cleanup:simmock_test"
