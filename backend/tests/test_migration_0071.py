"""0071 迁移行为（**MySQL-only**，与 test_migration_0070.py 同一套基建）。

0071 把 ``mockplat_ai_actions`` 的两个归属外键从 CASCADE 改成 SET NULL，
并把 ``conversation_id`` 改为可空。验证面：

- 结构：``conversation_id`` 可空、FK 删除规则 SET NULL；
- 行为：删项目（级联删项目内会话）后审计行**存活**，两个归属键为 NULL
  —— 审计记录必须比被审计对象活得久；
- 回退：降回 0070 时孤儿审计被清掉（旧语义下本来就会随会话消失），
  NOT NULL 与 CASCADE 恢复，不会因为 NULL 行撞 ALTER。

本机无 MySQL 时 skip（不是 pass），见 ``_skip_if_no_mysql``。
"""
from __future__ import annotations

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import create_engine, text

ACTIONS = "mockplat_ai_actions"


def _skip_if_no_mysql() -> None:
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——MySQL 侧迁移行为未实跑")


def _fks(conn) -> list[tuple]:
    rows = conn.execute(text(
        "SELECT k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, r.DELETE_RULE "
        "FROM information_schema.KEY_COLUMN_USAGE k "
        "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
        "  ON r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
        " AND r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA "
        "WHERE k.TABLE_SCHEMA=DATABASE() AND k.TABLE_NAME=:t "
        "AND k.REFERENCED_TABLE_NAME IS NOT NULL"), {"t": ACTIONS}).fetchall()
    return sorted((r[0], r[1], r[2]) for r in rows)


def _conversation_nullable(conn) -> str:
    return conn.execute(text(
        "SELECT IS_NULLABLE FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
        "AND COLUMN_NAME='conversation_id'"), {"t": ACTIONS}).scalar()


def _seed(sync_url: str) -> None:
    engine = sa.create_engine(sync_url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO mockplat_users(username, password_hash) VALUES ('u1','x')"))
        conn.execute(text(
            "INSERT INTO mockplat_projects(code, name, owner_id) VALUES ('p1','p1',1)"))
        conn.execute(text(
            "INSERT INTO mockplat_ai_conversations(project_id, user_id, scope, kind, title) "
            "VALUES (1, 1, 'global', 'assistant', 't')"))
        conn.execute(text(
            f"INSERT INTO `{ACTIONS}` "
            "(user_id, conversation_id, project_id, capability, action_type, "
            " status, target_type, target_id, payload_digest) "
            "VALUES (1, 1, 1, 'delete', 'applied', 'applied', 'project', 1, 'ab')"))
    engine.dispose()


def test_0071_roundtrip_set_null_and_downgrade():
    _skip_if_no_mysql()
    from tests._mysql_probe import _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_0071tmp"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0070")
        _seed(sync_url)
        command.upgrade(cfg, "0071")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0071"
            assert _conversation_nullable(conn) == "YES"
            assert _fks(conn) == [
                ("conversation_id", "mockplat_ai_conversations", "SET NULL"),
                ("project_id", "mockplat_projects", "SET NULL"),
                ("user_id", "mockplat_users", "CASCADE"),
            ], _fks(conn)

            # 删项目 → 项目内会话级联消失；审计行必须存活且归属键为 NULL
            conn.execute(text("DELETE FROM mockplat_projects WHERE id = 1"))
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_conversations")).scalar() == 0
            row = conn.execute(text(
                f"SELECT user_id, project_id, conversation_id FROM `{ACTIONS}`"
            )).mappings().one()
            assert row["user_id"] == 1, "审计行不能随被审计对象消失"
            assert row["project_id"] is None
            assert row["conversation_id"] is None
        engine.dispose()

        # ---- 回退：孤儿审计清掉，NOT NULL + CASCADE 恢复 ----
        command.downgrade(cfg, "0070")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0070"
            assert conn.execute(text(
                f"SELECT COUNT(*) FROM `{ACTIONS}`")).scalar() == 0
            assert _conversation_nullable(conn) == "NO"
            assert _fks(conn) == [
                ("conversation_id", "mockplat_ai_conversations", "CASCADE"),
                ("project_id", "mockplat_projects", "CASCADE"),
                ("user_id", "mockplat_users", "CASCADE"),
            ], _fks(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        from tests._mysql_probe import _drop_mysql_db
        asyncio.run(_drop_mysql_db(db))


def test_0071_zero_fk_db_keeps_zero_fk_contract():
    """零外键部署（mockapi_schema.sql）升级 0071 只改可空性，不新建外键。

    共享库账号可能没有 REFERENCES 权限（DEPLOY.md 的部署契约）：给这种库
    建外键会 1142 半迁移。迁移按 actions 表现有外键数判断走哪条路径。
    """
    _skip_if_no_mysql()
    from tests._mysql_probe import _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_0071nofk"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0070")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            # 模拟 schema.sql 建库：删掉 actions 上的全部外键
            names = [r[0] for r in conn.execute(text(
                "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                "AND REFERENCED_TABLE_NAME IS NOT NULL"), {"t": ACTIONS})]
            for name in names:
                conn.execute(text(
                    f"ALTER TABLE `{ACTIONS}` DROP FOREIGN KEY `{name}`"))
            assert _fks(conn) == []
        engine.dispose()

        command.upgrade(cfg, "0071")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _conversation_nullable(conn) == "YES"
            assert _fks(conn) == [], "零外键部署上不允许新建外键（1142/契约）"
        engine.dispose()

        command.downgrade(cfg, "0070")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _conversation_nullable(conn) == "NO"
            assert _fks(conn) == []
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        from tests._mysql_probe import _drop_mysql_db
        asyncio.run(_drop_mysql_db(db))


def test_0071_partial_fk_rebuilds_only_existing_fks():
    """只有一条归属外键存在时，只重建那一条，不补建缺失的那条（审计 P2-3）。

    ``has_fks = 任意外键存在`` 会把「只剩 user_id 外键」的库误判成
    可建外键的部署；在无 REFERENCES 权限的账号上直接 1142 半迁移。
    反过来，缺失的那条也不该被凭空补上——零外键部署必须保持零外键。
    """
    _skip_if_no_mysql()
    from tests._mysql_probe import _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_0071partial"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0070")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            name = conn.execute(text(
                "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                "AND COLUMN_NAME='conversation_id' "
                "AND REFERENCED_TABLE_NAME IS NOT NULL"), {"t": ACTIONS}).scalar()
            assert name, "0070 应建出 conversation_id 外键"
            conn.execute(text(
                f"ALTER TABLE `{ACTIONS}` DROP FOREIGN KEY `{name}`"))
            assert _fks(conn) == [
                ("project_id", "mockplat_projects", "CASCADE"),
                ("user_id", "mockplat_users", "CASCADE"),
            ], _fks(conn)
        engine.dispose()

        command.upgrade(cfg, "0071")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _conversation_nullable(conn) == "YES"
            assert _fks(conn) == [
                ("project_id", "mockplat_projects", "SET NULL"),
                ("user_id", "mockplat_users", "CASCADE"),
            ], _fks(conn)
        engine.dispose()

        command.downgrade(cfg, "0070")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _conversation_nullable(conn) == "NO"
            assert _fks(conn) == [
                ("project_id", "mockplat_projects", "CASCADE"),
                ("user_id", "mockplat_users", "CASCADE"),
            ], _fks(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        from tests._mysql_probe import _drop_mysql_db
        asyncio.run(_drop_mysql_db(db))
