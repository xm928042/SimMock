"""验证 app.db 在 pytest 进程下的开发库防误连护栏。"""

from __future__ import annotations

import pytest

from app.db import _guard_dev_db_in_pytest


def test_guard_blocks_protected_dev_dbs(monkeypatch):
    monkeypatch.delenv("SIMMOCK_ALLOW_DEV_DB_IN_PYTEST", raising=False)
    for bad in (
        "mysql+aiomysql://u:p@127.0.0.1:13306/simmock",
        "mysql+aiomysql://u:p@127.0.0.1:13306/SIMMOCK",
        "mysql+aiomysql://u:p@127.0.0.1:13306/simmock_dev",
        "mysql+aiomysql://u:p@127.0.0.1:13306/simmock_prod?charset=utf8mb4",
    ):
        with pytest.raises(RuntimeError, match="受保护开发库"):
            _guard_dev_db_in_pytest(bad)


def test_guard_allows_test_dbs_and_explicit_override(monkeypatch):
    monkeypatch.delenv("SIMMOCK_ALLOW_DEV_DB_IN_PYTEST", raising=False)
    _guard_dev_db_in_pytest("mysql+aiomysql://root:root@127.0.0.1:13306/simmock_test")
    _guard_dev_db_in_pytest("mysql+aiomysql://root:root@127.0.0.1:13306/simmock_0104tmp")

    monkeypatch.setenv("SIMMOCK_ALLOW_DEV_DB_IN_PYTEST", "1")
    _guard_dev_db_in_pytest("mysql+aiomysql://u:p@127.0.0.1:13306/simmock")
