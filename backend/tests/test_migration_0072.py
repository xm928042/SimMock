"""0072 迁移行为（**MySQL-only**，与 test_migration_0071.py 同一套基建）。

0072 给 ``mockplat_api_examples`` 加 ``latest_version_no`` 计数器（ETag /
If-Match 的唯一真源）。验证面：

- 结构：列存在、NOT NULL、默认 0；
- 回填：升级前已有版本行的 example 取 MAX(version_no)，没有版本的保持 0；
- 可重入：重复 upgrade 不报错、不把已前进的计数器拉回；
- 回退：降回 0071 时列被删掉。

本机无 MySQL 时 skip（不是 pass），见 ``_skip_if_no_mysql``。
"""
from __future__ import annotations

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import create_engine, text

EXAMPLES = "mockplat_api_examples"


def _skip_if_no_mysql() -> None:
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——MySQL 侧迁移行为未实跑")


def _seed(sync_url: str) -> None:
    """两个 example：id=1 有 v1/v3，id=2 没有任何版本。"""
    engine = sa.create_engine(sync_url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO mockplat_users(username, password_hash) VALUES ('u1','x')"))
        conn.execute(text(
            "INSERT INTO mockplat_projects(code, name, owner_id) VALUES ('p1','p1',1)"))
        conn.execute(text(
            "INSERT INTO mockplat_apis(project_id, method, path) VALUES (1,'GET','/a')"))
        conn.execute(text(
            f"INSERT INTO {EXAMPLES}(api_id, name) VALUES (1,'e1'),(1,'e2')"))
        conn.execute(text(
            "INSERT INTO mockplat_example_versions"
            "(example_id, version_no, snapshot, source) VALUES "
            "(1,1,'{}','create'),(1,3,'{}','manual')"))
    engine.dispose()


def _latest_no(sync_url: str, example_id: int) -> int:
    engine = create_engine(sync_url)
    with engine.begin() as conn:
        value = conn.execute(text(
            f"SELECT latest_version_no FROM {EXAMPLES} WHERE id=:i"),
            {"i": example_id}).scalar()
    engine.dispose()
    return value


def test_0072_backfill_and_roundtrip():
    _skip_if_no_mysql()
    from tests._mysql_probe import _drop_mysql_db, _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_0072tmp"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0071")
        _seed(sync_url)
        command.upgrade(cfg, "0072")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0072"
            col = conn.execute(text(
                "SELECT IS_NULLABLE, COLUMN_DEFAULT FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                "AND COLUMN_NAME='latest_version_no'"), {"t": EXAMPLES}).mappings().one()
            assert col["IS_NULLABLE"] == "NO", dict(col)
            assert str(col["COLUMN_DEFAULT"]) == "0", dict(col)
        engine.dispose()

        # 回填：有版本的取 MAX，没有版本的是 0
        assert _latest_no(sync_url, 1) == 3
        assert _latest_no(sync_url, 2) == 0

        # 可重入：重复 upgrade 不报错、不拉回已前进的计数器
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                f"UPDATE {EXAMPLES} SET latest_version_no=5 WHERE id=1"))
        engine.dispose()
        command.upgrade(cfg, "0072")
        assert _latest_no(sync_url, 1) == 5, "重复升级不能把计数器拉回 MAX(版本表)"

        # 回退：列被删掉
        command.downgrade(cfg, "0071")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            exists = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                "AND COLUMN_NAME='latest_version_no'"), {"t": EXAMPLES}).scalar()
        engine.dispose()
        assert exists == 0
    finally:
        _restore_db_url(old_url)
        asyncio.run(_drop_mysql_db(db))
