"""0070 迁移行为（**MySQL-only**，与 test_migration_0051.py 同一套基建）。

0070 新增两张表：``mockplat_ai_capability_grants``（AI 代办授权，spec §7.2）
与 ``mockplat_ai_actions``（代办动作生命周期）。验证面：

- **upgrade → downgrade → upgrade 三轮**结构一致（列、索引名与列序、FK
  与删除规则）——迁移建错一个字符 MySQL 就静默建出另一套约束；
- **存量行往返**：upgrade 前造 user/conversation/project，授权与动作行
  在 downgrade 后消失、重建后表是空的（downgrade 是收回，不是保留）；
- **级联行为**：项目删除 → 该项目授权与动作行消失（应用层删除项目时
  FK 级联是最后的保险丝）；
- 版本戳往返 0069 ↔ 0070。

本机无 MySQL 时 skip（不是 pass），见 `_skip_if_no_mysql`。
"""

from __future__ import annotations

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import create_engine, text

GRANTS = "mockplat_ai_capability_grants"
ACTIONS = "mockplat_ai_actions"


def _skip_if_no_mysql() -> None:
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——MySQL 侧迁移行为未实跑")


_GRANT_COLS = {
    "id", "user_id", "conversation_id", "project_id",
    "capability", "action", "created_at",
}
_ACTION_COLS = {
    "id", "user_id", "conversation_id", "project_id", "capability",
    "action_type", "status", "target_type", "target_id", "payload_digest",
    "payload", "snapshot_before", "snapshot_after", "applied_at",
    "undone_at", "created_at",
}


def _grant_indexes(conn) -> set[tuple]:
    rows = conn.execute(text(
        "SELECT INDEX_NAME, COLUMN_NAME FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
        "AND INDEX_NAME != 'PRIMARY' ORDER BY INDEX_NAME, SEQ_IN_INDEX"),
        {"t": GRANTS}).fetchall()
    return {(r[0], r[1]) for r in rows}


def _action_indexes(conn) -> set[tuple]:
    rows = conn.execute(text(
        "SELECT INDEX_NAME, COLUMN_NAME FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
        "AND INDEX_NAME != 'PRIMARY' ORDER BY INDEX_NAME, SEQ_IN_INDEX"),
        {"t": ACTIONS}).fetchall()
    return {(r[0], r[1]) for r in rows}


def _fks(conn, table: str) -> list[tuple]:
    rows = conn.execute(text(
        "SELECT k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, r.DELETE_RULE "
        "FROM information_schema.KEY_COLUMN_USAGE k "
        "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
        "  ON r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
        " AND r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA "
        "WHERE k.TABLE_SCHEMA=DATABASE() AND k.TABLE_NAME=:t "
        "AND k.REFERENCED_TABLE_NAME IS NOT NULL"), {"t": table}).fetchall()
    return sorted((r[0], r[1], r[2]) for r in rows)


def _seed(sync_url: str) -> None:
    """升到 0069 造存量行：user/project/conversation，动作目标挂在项目上。

    会话造两条：项目会话（project_id=1）与无项目会话（project_id=NULL）——
    账户级授权挂在无项目会话下，才能与项目删除的级联链隔离。
    """
    engine = sa.create_engine(sync_url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO mockplat_users(username, password_hash) VALUES ('u1','x')"))
        conn.execute(text(
            "INSERT INTO mockplat_projects(code, name, owner_id) VALUES ('p1','p1',1)"))
        conn.execute(text(
            "INSERT INTO mockplat_ai_conversations(project_id, user_id, scope, kind, title) "
            "VALUES (1, 1, 'global', 'assistant', 't'), "
            "(NULL, 1, 'global', 'assistant', 'acct')"))
    engine.dispose()


def test_0070_roundtrip_structure_rows_and_cascade():
    _skip_if_no_mysql()
    from tests._mysql_probe import _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_0070tmp"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        # ---- 轮 1：升到 0069 造存量行，再升 0070 ----
        command.upgrade(cfg, "0069")
        _seed(sync_url)
        command.upgrade(cfg, "0070")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            # 版本戳
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0070"
            # 列集合与模型一致
            gcols = {r[0] for r in conn.execute(
                text(f"SHOW COLUMNS FROM `{GRANTS}`")).fetchall()}
            assert gcols == _GRANT_COLS, f"grants 列不齐：{gcols ^ _GRANT_COLS}"
            acols = {r[0] for r in conn.execute(
                text(f"SHOW COLUMNS FROM `{ACTIONS}`")).fetchall()}
            assert acols == _ACTION_COLS, f"actions 列不齐：{acols ^ _ACTION_COLS}"
            # 索引：单列 + 复合（conv, target_type, target_id）
            gidx = _grant_indexes(conn)
            for want in [
                ("ix_mockplat_ai_capability_grants_user_id", "user_id"),
                ("ix_mockplat_ai_capability_grants_conversation_id", "conversation_id"),
                ("ix_mockplat_ai_capability_grants_project_id", "project_id"),
            ]:
                assert want in gidx, f"缺索引 {want}，实际 {sorted(gidx)}"
            aidx = _action_indexes(conn)
            for want in [
                ("ix_mockplat_ai_actions_conv_target", "conversation_id"),
                ("ix_mockplat_ai_actions_conv_target", "target_type"),
                ("ix_mockplat_ai_actions_conv_target", "target_id"),
                ("ix_mockplat_ai_actions_payload_digest", "payload_digest"),
                ("ix_mockplat_ai_actions_target_id", "target_id"),
            ]:
                assert want in aidx, f"缺索引 {want}，实际 {sorted(aidx)}"
            # FK 与删除规则：两张表同构（user/conversation/project 都 CASCADE）
            assert _fks(conn, GRANTS) == [
                ("conversation_id", "mockplat_ai_conversations", "CASCADE"),
                ("project_id", "mockplat_projects", "CASCADE"),
                ("user_id", "mockplat_users", "CASCADE"),
            ], _fks(conn, GRANTS)
            assert _fks(conn, ACTIONS) == _fks(conn, GRANTS)

            # 写入两行真实数据（账户级授权挂无项目会话 conv=2）
            conn.execute(text(
                f"INSERT INTO `{GRANTS}` "
                "(user_id, conversation_id, project_id, capability, action) "
                "VALUES (1, 1, 1, 'response_template', 'update'),"
                "(1, 2, NULL, 'project', 'create')"))
            conn.execute(text(
                f"INSERT INTO `{ACTIONS}` "
                "(user_id, conversation_id, project_id, capability, action_type, "
                " status, target_type, target_id, payload_digest) "
                "VALUES (1, 1, 1, 'response_template', 'proposal', 'proposal', "
                "'example', 5, :digest)"),
                {"digest": "ab" * 16})
        engine.dispose()

        # ---- 轮 2：downgrade 回 0069 —— 数据收回、结构消失 ----
        command.downgrade(cfg, "0069")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0069"
            names = {r[0] for r in conn.execute(text("SHOW TABLES")).fetchall()}
            assert GRANTS not in names and ACTIONS not in names
        engine.dispose()

        # ---- 轮 3：再 upgrade 0070，结构齐、行是空的 ----
        command.upgrade(cfg, "0070")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM `{}`".format(GRANTS))).scalar() == 0
            assert conn.execute(text(
                "SELECT COUNT(*) FROM `{}`".format(ACTIONS))).scalar() == 0
            # 结构与轮 1 完全一致（三轮等价）
            assert {r[0] for r in conn.execute(
                text(f"SHOW COLUMNS FROM `{GRANTS}`")).fetchall()} == _GRANT_COLS
            assert {r[0] for r in conn.execute(
                text(f"SHOW COLUMNS FROM `{ACTIONS}`")).fetchall()} == _ACTION_COLS

            # ---- 级联：删项目 → 项目级授权/动作行消失，账户级行存活 ----
            # （删项目 → 项目会话 conv=1 级联消失 → 挂在它下面的授权一起消失；
            #   账户级授权挂无项目会话 conv=2，与这条级联链隔离）
            conn.execute(text(
                f"INSERT INTO `{GRANTS}` "
                "(user_id, conversation_id, project_id, capability, action) "
                "VALUES (1, 1, 1, 'response_template', 'update'),"
                "(1, 2, NULL, 'project', 'create')"))
            conn.execute(text("DELETE FROM mockplat_projects WHERE id = 1"))
            n_project_scoped = conn.execute(text(
                f"SELECT COUNT(*) FROM `{GRANTS}` WHERE project_id = 1")).scalar()
            n_account = conn.execute(text(
                f"SELECT COUNT(*) FROM `{GRANTS}` "
                "WHERE project_id IS NULL AND capability = 'project'")).scalar()
            assert n_project_scoped == 0, "项目删除后项目级授权应级联消失"
            assert n_account == 1, "账户级授权（挂无项目会话）不应受项目删除影响"
            # 删会话 → 授权自然失效（M5）
            conn.execute(text("DELETE FROM mockplat_ai_conversations WHERE id = 2"))
            assert conn.execute(text(
                f"SELECT COUNT(*) FROM `{GRANTS}`")).scalar() == 0, (
                "会话删除后授权应级联消失（M5 新开会话即失效的 DB 侧保证）")
        engine.dispose()
    finally:
        _restore_db_url(old_url)


def test_0070_zero_fk_db_creates_tables_without_fks():
    """旧脚本库（零外键）升级 0070/0071 不得引入外键（第二轮审计未验证项）。

    schema.sql 建的生产库零外键，共享库账号可能没有 REFERENCES 权限；
    0070 若无条件建 FK，旧库按 DEPLOY 的「stamp 0067 → upgrade head」路径
    会在 0070 直接 1142，0071 的零外键保护根本轮不到执行。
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

    db = "mockapi_0070nofk"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0069")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            # 模拟 schema.sql 建库：0069 及之前的表全部没有外键
            rows = conn.execute(text(
                "SELECT TABLE_NAME, CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME LIKE 'mockplat_%' "
                "AND REFERENCED_TABLE_NAME IS NOT NULL")).fetchall()
            for table, name in rows:
                conn.execute(text(
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"))
        engine.dispose()

        command.upgrade(cfg, "0070")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _fks(conn, GRANTS) == [], _fks(conn, GRANTS)
            assert _fks(conn, ACTIONS) == [], _fks(conn, ACTIONS)
        engine.dispose()

        command.upgrade(cfg, "0071")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _fks(conn, ACTIONS) == [], "0071 在零外键库上补建了外键"
            assert conn.execute(text(
                "SELECT IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                "AND COLUMN_NAME='conversation_id'"), {"t": ACTIONS}).scalar() == "YES"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        from tests._mysql_probe import _drop_mysql_db
        asyncio.run(_drop_mysql_db(db))
