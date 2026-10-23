"""Alembic 迁移回归测试。

目的：防止"模型与迁移脚本字段定义漂移"。conftest 默认用
``Base.metadata.create_all`` 建表，会跳过 alembic 脚本里的真实 DDL，因此
曾经发生过：模型里 ``id`` 声明了类型变体、迁移脚本里却写的是裸类型，
第一次 INSERT 就撞 NOT NULL（当年那起是 SQLite rowid 别名那条）。

方言基线：**MySQL 8**。应用自身存储 2026-10-13 起不再支持 SQLite（迁移链自
0051 起遇到非 MySQL dialect 直接 RuntimeError），所以"跑真迁移"的用例一律
在 MySQL 临时库上跑（``_recreate_mysql_db`` / ``_mysql_urls`` 系列，库名以
``mockapi_*`` 开头，用完即删，不碰开发/生产库）。

仍碰 SQLite 的用例只剩 tests/test_migration_0051.py 的
``test_sqlite_is_refused_loudly`` —— 它验的是"拒绝"，不是迁移结果。
"""

from __future__ import annotations

import json
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

# MySQL 临时库脚手架（host/port/root 口令/mockuser 口令）与另两个文件共用一份
# —— 那里有 C-1 的幂等自建用户逻辑（CI service 不带 MYSQL_USER 时裸 GRANT 会
# 撞 1410）。本文件自身不再直接用这三个常量（函数体都委托 _mysql_probe），
# 但 test_migration_0051.py / test_bank_variable_cascade.py 历史上是从这里
# import 它们的，故同名再导出、保持既有 import 路径可用。
from tests._mysql_probe import (  # noqa: F401
    MYSQL_HOST,
    MYSQL_PORT,
    MYSQL_ROOT_PASSWORD,
)


REPO_ROOT = Path(__file__).resolve().parents[1]


def _current_head_revision() -> str:
    """从脚本目录取当前 head，不写死版本号。

    原来这里硬编码 "0037"，每加一条迁移就得跟着改一次——已经因此错过两轮
    （0038_ai_timeout、0039_grant_indexes 进来后接连变红）。downgrade 门禁
    本来就与具体版本无关，只要求"从当前 head 退"，所以动态取更贴合断言本意。
    """
    from alembic.script import ScriptDirectory

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def _make_alembic_cfg(db_url: str) -> Config:
    """生成一个临时 alembic Config，sqlalchemy.url 指向给定 db。"""
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    # 同步连接串：alembic env.py 用的是 ``async_engine_from_config``，会自己
    # 处理 aiosqlite；这里覆盖 url 让升级跑在我们的临时库上。
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_migration_head_keeps_request_logs_id_bigint_autoincrement():
    """alembic upgrade 到 **head** 后，mockplat_request_logs.id 必须是 BIGINT AUTO_INCREMENT 主键。

    守的是本文件 docstring 里那个原始不变量：**模型声明与迁移产出不许漂移**。
    原版在临时 SQLite 文件库上跑全链、断言 id 是 rowid 别名（INTEGER PRIMARY
    KEY）；SQLite 从应用自身存储退役后（2026-10-13，0051 起非 MySQL dialect
    直接 RuntimeError，全链 SQLite 已跑不通），这条改为在 MySQL 临时库上验
    同一件事的 MySQL 形态，并把**模型侧**的类型一并断进来 —— 只断迁移不断
    模型，就只剩半句"不漂移"（迁移改坏、模型没改时照样绿）：

      - 迁移产出：DATA_TYPE=bigint、EXTRA 带 auto_increment、COLUMN_KEY=PRI
      - 模型声明：``RequestLog.__table__.c.id`` 编译到 MySQL 也是 BIGINT
      - 真插一条不带 id 的日志能拿回自增值（自增可用才是最后的实证）

    ⚠️ 钉 head 而不是某个版本号：本用例顺带覆盖"全链能升到 head"（原版钉
    0050 只是因为 0051 之后 SQLite 不可用；MySQL 上没有这个限制）。

    临时库 mockapi_reqlogtmp，不碰开发/生产库。
    """
    from sqlalchemy.dialects import mysql as _mysql_dialect

    from app.db import Base  # noqa: F401  (确保 ORM 模型已注册)
    from app.models.request_log import RequestLog

    db = "mockapi_reqlogtmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        command.upgrade(_make_alembic_cfg(async_url), "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT DATA_TYPE, EXTRA, COLUMN_KEY "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_request_logs' AND COLUMN_NAME='id'"
            )).mappings().one()
            assert row["DATA_TYPE"] == "bigint", dict(row)
            assert "auto_increment" in row["EXTRA"], dict(row)
            assert row["COLUMN_KEY"] == "PRI", dict(row)

            # 真正插一条，无显式 id，验证自增可用
            conn.execute(text(
                "INSERT INTO mockplat_request_logs(project_id, request_method, "
                "request_path, response_status, matched_rule) "
                "VALUES (1, 'GET', '/x', 200, 'exact')"
            ))
            last = conn.execute(
                text("SELECT id FROM mockplat_request_logs LIMIT 1")
            ).scalar()
            assert isinstance(last, int) and last > 0
        engine.dispose()

        # 模型侧：与迁移产出同一条断言里的另一半（见 docstring）
        compiled = RequestLog.__table__.c.id.type.compile(
            dialect=_mysql_dialect.dialect())
        assert compiled.upper() == "BIGINT", (
            f"模型侧 mockplat_request_logs.id 编译到 MySQL 是 {compiled}，"
            "迁移侧是 BIGINT —— 模型与迁移漂移了")
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))

def _set_async_db_url(async_url: str):
    """把 MOCKAPI_DB_URL 切到给定库（调用方负责恢复）。"""
    import os as _os

    from app.config import get_settings as _gs

    old = _os.environ.get("MOCKAPI_DB_URL")
    _os.environ["MOCKAPI_DB_URL"] = async_url
    _gs.cache_clear()  # type: ignore[attr-defined]
    return old


def _restore_db_url(old_url: str | None):
    import os as _os

    from app.config import get_settings as _gs

    if old_url is None:
        _os.environ.pop("MOCKAPI_DB_URL", None)
    else:
        _os.environ["MOCKAPI_DB_URL"] = old_url
    _gs.cache_clear()  # type: ignore[attr-defined]


# ---- 0035 拍平：MySQL 临时库（禁 sqlite，方言差异 sqlite 会漏检） ----

def _run(coro):
    """同步测试内跑异步脚手架（无运行中 loop，与 alembic env.py 同模式）。"""
    import asyncio as _asyncio

    return _asyncio.run(coro)


async def _recreate_mysql_db(db: str) -> None:
    """root 重建临时库并授权 mockuser（测试脚手架）。

    实现已抽到 ``tests/_mysql_probe.py``（建库/授权逻辑的唯一落点，另两个
    需要的文件也从那里取；C-1 —— 裸 GRANT 在没有 ``MYSQL_USER`` 的 CI 环境
    里撞 1410 —— 的记录也在那边）。此处保留同名再导出，是为了让本文件与
    另外两个文件的既有 import 写法不变。
    """
    from tests._mysql_probe import _recreate_mysql_db as _impl

    await _impl(db)


def _mysql_urls(db: str) -> tuple[str, str]:
    """临时库的 (async, sync) 连接串（实现见 tests/_mysql_probe.py）。"""
    from tests._mysql_probe import _mysql_urls as _impl

    return _impl(db)


def _precreate_system_settings_mysql(sync_url: str) -> None:
    """MySQL 下预建 system_settings 表（终态：value 无 TEXT 默认值）。

    0023 原版 `value TEXT DEFAULT ''` 在 MySQL 8.0 报 1101，历史文件已冻结
    （终审阻塞-1，不改）；真实库（dev mockapi / 生产 DDL）早已是无默认值
    终态，0023 自带"表存在即跳过"守卫，此处预建即模拟该状态，0036 负责归一。
    """
    engine = create_engine(sync_url)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE mockplat_system_settings ("
            "`key` VARCHAR(100) PRIMARY KEY, `value` TEXT NOT NULL, "
            "updated_by INT NULL, updated_at DATETIME NULL)"
        ))
    engine.dispose()


def _mysql_tables(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        text("SHOW TABLES")).fetchall()}


def _mysql_nullable(conn, table: str, column: str) -> str:
    return conn.execute(text(
        "SELECT IS_NULLABLE FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t AND COLUMN_NAME=:c"
    ), {"t": table, "c": column}).scalar()


def _seed_0034_base(conn) -> dict:
    """0034 时代基础数据：用户 + 项目（owner=admin）。返回 id 映射。"""
    conn.execute(text(
        "INSERT INTO mockplat_users(username, password_hash) "
        "VALUES ('admin', 'x'), ('bob', 'x')"
    ))
    conn.execute(text(
        "INSERT INTO mockplat_projects(code, name, owner_id) "
        "VALUES ('p1', 'p1', 1), ('p2', 'p2', 1)"
    ))
    return {"admin": 1, "bob": 2, "p1": 1, "p2": 2}


def test_0035_flatten_full_data_and_downgrade_gate():
    """0035 全量数据（MySQL）：显式 id 延续 / 碰撞退化 / 授权不断链 /
    跟随删+默认清 / 快照保留 / downgrade 门禁拦截。

    临时库 mockapi_0035tmp_a，不碰开发/生产库。
    """
    db = "mockapi_0035tmp_a"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "0034")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            _seed_0034_base(conn)
            # 先插预设 H（托管，显式 id=100，无碰撞→延续）/
            # T（纯模板，id=101）；ai_configs.provider_id 有 FK 指向预设表。
            # DANGLE 行引用不存在的预设 999（遗留脏数据），种子期关 FK 检查。
            conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            conn.execute(text(
                "INSERT INTO mockplat_ai_providers(id, name, api_format, "
                "base_url, model, default_timeout_s, default_proxy_url, "
                "api_key_enc, is_enabled, sort_order, remark) VALUES "
                "(100, 'H', 'anthropic', 'https://h/v1', 'hm', 90, "
                "'http://proxy:8080', 'ENC-HOSTED', 1, 3, 'r1'), "
                "(101, 'T', 'openai_chat', 'https://t/v1', 'tm', 60, NULL, "
                "NULL, 1, 7, NULL)"
            ))
            # 跟随/快照/悬空/自建行
            conn.execute(text(
                "INSERT INTO mockplat_ai_configs(scope, project_id, name, "
                "base_url, api_key_enc, model, timeout_s, provider_id, "
                "priority, is_enabled, follow_preset) VALUES "
                "('public', NULL, 'PUB', 'https://pub/v1', 'ENC-PUB', "
                "'pubm', 60, NULL, NULL, 1, 0), "
                "('project', 1, 'F1', 'https://old/v1', 'ENC-F1', 'old', "
                "60, 100, 0, 1, 1), "
                "('project', 1, 'S1', 'https://s/v1', 'ENC-S1', 'sm', "
                "60, 100, 5, 1, 0), "
                "('project', 1, 'DANGLE', 'https://d/v1', 'ENC-D', 'dm', "
                "60, 999, 0, 1, 1), "
                "('project', 1, 'OWN', 'https://o/v1', 'ENC-O', 'om', "
                "60, NULL, 1, 1, 0)"
            ))
            f1_id = conn.execute(text(
                "SELECT id FROM mockplat_ai_configs WHERE name='F1'"
            )).scalar()
            # C 预设 id 取现存绑定行 id（必碰撞→退化自增，不断链）
            conn.execute(text(
                "INSERT INTO mockplat_ai_providers(id, name, api_format, "
                "base_url, model, default_timeout_s, default_proxy_url, "
                "api_key_enc, is_enabled, sort_order, remark) VALUES "
                f"({int(f1_id)}, 'C', 'openai_chat', 'https://c/v1', 'cm', "
                "60, NULL, 'ENC-C', 1, 9, NULL)"
            ))
            conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
            # 授权齐全（前置检查放行）：H→p1 + C→p2 + 用户授权 H→p1→admin
            conn.execute(text(
                "INSERT INTO mockplat_ai_provider_grants(provider_id, "
                "project_id, is_enabled, granted_by) "
                "VALUES (100, 1, 1, 1), "
                f"({int(f1_id)}, 2, 1, 1)"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_ai_provider_user_grants(provider_id, "
                "project_id, user_id, granted_by) VALUES (100, 1, 1, 1)"
            ))
            # 默认指针指向跟随行 F1
            conn.execute(text(
                "UPDATE mockplat_projects SET default_ai_binding_id=:f "
                "WHERE id=1"
            ), {"f": int(f1_id)})

        command.upgrade(cfg, "head")

        with engine.begin() as conn:
            # H 行：id 显式延续 100，字段一一映射
            h = conn.execute(text(
                "SELECT id, scope, project_id, name, api_format, base_url, "
                "model, timeout_s, proxy_url, api_key_enc, priority, "
                "is_enabled, remark, probe_mode FROM mockplat_ai_configs "
                "WHERE name='H'"
            )).mappings().one()
            assert h["id"] == 100, h["id"]  # 显式 id 延续
            assert h["scope"] == "system" and h["project_id"] is None
            assert h["api_format"] == "anthropic"
            assert h["timeout_s"] == 90
            assert h["proxy_url"] == "http://proxy:8080"
            assert h["api_key_enc"] == "ENC-HOSTED"
            assert h["priority"] == 3 and h["remark"] == "r1"
            assert h["is_enabled"] == 1 and h["probe_mode"] == "auto"
            # T 纯模板行：id 延续 101，Key 为 NULL（0035 放行可空）
            t = conn.execute(text(
                "SELECT id, api_key_enc FROM mockplat_ai_configs "
                "WHERE name='T'"
            )).mappings().one()
            assert t["id"] == 101 and t["api_key_enc"] is None
            # C 行：碰撞退化自增（新 id 不等于被占的跟随行 id）
            c = conn.execute(text(
                "SELECT id, scope FROM mockplat_ai_configs WHERE name='C'"
            )).mappings().one()
            assert c["id"] != f1_id and c["scope"] == "system", dict(c)
            # public 行转 system
            pub = conn.execute(text(
                "SELECT scope, api_key_enc FROM mockplat_ai_configs "
                "WHERE name='PUB'"
            )).mappings().one()
            assert pub["scope"] == "system" and pub["api_key_enc"] == "ENC-PUB"
            # 跟随行已删；默认指针已置空
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs WHERE name='F1'"
            )).scalar() == 0
            assert conn.execute(text(
                "SELECT default_ai_binding_id FROM mockplat_projects "
                "WHERE id=1"
            )).scalar() is None
            # 授权不断链：H→p1 原样（含 granted_by=1），C→p2 经映射表指新 id
            grants = conn.execute(text(
                "SELECT system_config_id, project_id, granted_by "
                "FROM mockplat_ai_config_grants ORDER BY project_id"
            )).mappings().all()
            assert len(grants) == 2, [dict(g) for g in grants]
            assert grants[0]["system_config_id"] == 100
            assert grants[0]["granted_by"] == 1
            assert grants[1]["system_config_id"] == c["id"], dict(c)
            # 用户授权搬运（含 granted_by）
            u = conn.execute(text(
                "SELECT system_config_id, project_id, user_id, granted_by "
                "FROM mockplat_ai_config_user_grants"
            )).mappings().all()
            assert len(u) == 1 and u[0]["granted_by"] == 1
            assert (u[0]["system_config_id"], u[0]["project_id"],
                    u[0]["user_id"]) == (100, 1, 1)
            # 快照/悬空保留且 Key 不动
            assert conn.execute(text(
                "SELECT api_key_enc FROM mockplat_ai_configs WHERE name='S1'"
            )).scalar() == "ENC-S1"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs WHERE name='DANGLE'"
            )).scalar() == 1
            # 引用列已删；旧表已删，新表在
            tables = _mysql_tables(conn)
            assert "mockplat_ai_providers" not in tables
            assert "mockplat_ai_provider_grants" not in tables
            assert "mockplat_ai_provider_user_grants" not in tables
            assert "mockplat_ai_config_grants" in tables
            assert "mockplat_ai_config_user_grants" in tables
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM mockplat_ai_configs")).fetchall()}
            assert "provider_id" not in cols and "follow_preset" not in cols
            # 0036：granted_by 已收紧非空
            assert _mysql_nullable(
                conn, "mockplat_ai_config_grants", "granted_by") == "NO"

        # downgrade 门禁：系统域行 + NULL Key 行存在 → 中断并指引备份恢复
        with engine.begin() as conn:
            ver = conn.execute(
                text("SELECT version_num FROM alembic_version")).scalar()
            assert ver == _current_head_revision(), ver
        try:
            command.downgrade(cfg, "0034")
        except RuntimeError as e:
            assert "备份" in str(e), str(e)
        else:
            raise AssertionError("downgrade 门禁未拦截（应存在系统域行/NULL Key）")
        # 门禁中断后（0038 在位）：0037/0036 的结构逆转已执行（版本 0035），0035 的破坏性
        # 结构回退被拦下，数据无损（0037 在本库无可丢失数据：接口级步骤、日志
        # steps_detail、数据源授权行三类皆空——注意日志表是空的，别只写前两类），
        # 故 0037 自身门禁放行
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")).scalar() == "0035"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs WHERE name IN "
                "('H', 'T', 'C', 'PUB')"
            )).scalar() == 4
            assert "mockplat_ai_providers" not in _mysql_tables(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0035_flatten_clean_structural_cycle():
    """0035 干净结构循环（MySQL）：无预设/无跟随/无 NULL Key 时
    downgrade 结构可逆（api_key_enc 恢复 NOT NULL），可重升。

    临时库 mockapi_0035tmp_b，不碰开发/生产库。
    """
    db = "mockapi_0035tmp_b"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "0034")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            _seed_0034_base(conn)
            # 仅普通项目行（有 Key，无引用）：预设表空着
            conn.execute(text(
                "INSERT INTO mockplat_ai_configs(scope, project_id, name, "
                "base_url, api_key_enc, model, timeout_s, provider_id, "
                "priority, is_enabled, follow_preset) VALUES "
                "('project', 1, 'OWN1', 'https://o/v1', 'ENC-O1', 'om', "
                "60, NULL, 1, 1, 0), "
                "('project', 2, 'OWN2', 'https://o2/v1', 'ENC-O2', 'om2', "
                "60, NULL, 2, 1, 0)"
            ))

        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs")).scalar() == 2

        # 无不可恢复数据 → downgrade 结构恢复
        command.downgrade(cfg, "0034")
        with engine.begin() as conn:
            tables = _mysql_tables(conn)
            assert "mockplat_ai_providers" in tables
            assert "mockplat_ai_provider_grants" in tables
            assert "mockplat_ai_provider_user_grants" in tables
            assert "mockplat_ai_config_grants" not in tables
            assert "mockplat_ai_config_user_grants" not in tables
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM mockplat_ai_configs")).fetchall()}
            assert "provider_id" in cols and "follow_preset" in cols
            # api_key_enc 恢复 NOT NULL
            assert _mysql_nullable(
                conn, "mockplat_ai_configs", "api_key_enc") == "NO"
            # 项目行数据保留
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs")).scalar() == 2

        # 再 upgrade head：可重跑
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            tables = _mysql_tables(conn)
            assert "mockplat_ai_providers" not in tables
            assert "mockplat_ai_config_grants" in tables
            assert _mysql_nullable(
                conn, "mockplat_ai_configs", "api_key_enc") == "YES"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0035_flatten_missing_grant_aborts():
    """0035 前置检查（MySQL）：预设仍存在的跟随行缺项目授权 → 中断升级
    并列出配置 id，不做任何数据搬运。

    临时库 mockapi_0035tmp_c，不碰开发/生产库。
    """
    db = "mockapi_0035tmp_c"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "0034")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            _seed_0034_base(conn)
            conn.execute(text(
                "INSERT INTO mockplat_ai_providers(id, name, api_format, "
                "base_url, model, default_timeout_s, default_proxy_url, "
                "api_key_enc, is_enabled, sort_order, remark) VALUES "
                "(50, 'H', 'openai_chat', 'https://h/v1', 'hm', 60, NULL, "
                "'ENC-H', 1, 0, NULL)"
            ))
            # 跟随行 F1（H→p1）故意不建授权
            conn.execute(text(
                "INSERT INTO mockplat_ai_configs(scope, project_id, name, "
                "base_url, api_key_enc, model, timeout_s, provider_id, "
                "priority, is_enabled, follow_preset) VALUES "
                "('project', 1, 'F1', 'https://old/v1', 'ENC-F1', 'old', "
                "60, 50, 0, 1, 1)"
            ))
            f1_id = conn.execute(text(
                "SELECT id FROM mockplat_ai_configs WHERE name='F1'"
            )).scalar()

        try:
            command.upgrade(cfg, "head")
        except RuntimeError as e:
            assert str(f1_id) in str(e), str(e)  # 列出配置 id
            assert "granted_by=NULL" in str(e) or "补授权" in str(e), str(e)
        else:
            raise AssertionError("前置检查未中断（跟随行缺授权应报错）")
        # 中断后：版本仍在 0034，跟随行与预设行都在（无数据搬运）
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")).scalar() == "0034"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs WHERE name='F1'"
            )).scalar() == 1
            assert "mockplat_ai_providers" in _mysql_tables(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


async def _drop_mysql_db(db: str) -> None:
    """root 删临时库（实现见 tests/_mysql_probe.py，此处同名再导出）。"""
    from tests._mysql_probe import _drop_mysql_db as _impl

    await _impl(db)


def _load_0037_module():
    """按文件路径加载 0037 迁移模块（版本号开头，常规 import 语法进不来）。"""
    import importlib.util as _ilu

    path = REPO_ROOT / "alembic" / "versions" / "0037_prestep_poststep.py"
    spec = _ilu.spec_from_file_location("mig_0037", path)
    assert spec is not None and spec.loader is not None
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_0037_merge_keeps_first_template_fields():
    """0037 搬迁保字段：去重保留首个模板的 required/fallback（_merge_step_fields）。"""
    mod = _load_0037_module()

    first = {"op_id": 5, "required": False, "fallback": {"tk": "x"}}
    dup = {"op_id": 5, "required": True}
    assert mod._merge_step_fields(first) == first
    assert mod._merge_step_fields({"op_id": 7}) == {"op_id": 7}
    # 去重语义：首个胜出，后续同 op_id 丢弃（含其 required/fallback）
    merged, seen = [], set()
    for st in (first, dup, {"op_id": 9}):
        oid = st.get("op_id")
        if oid and oid not in seen:
            seen.add(oid)
            merged.append(mod._merge_step_fields(st))
    assert merged == [first, {"op_id": 9}]


def test_0037_parse_steps_rejects_scalar():
    """0037 脏容忍：标量 JSON（数字/字符串/对象）一律跳过返 []。"""
    mod = _load_0037_module()

    assert mod._parse_steps("5") == []
    assert mod._parse_steps('"op"') == []
    assert mod._parse_steps('{"op_id": 1}') == []
    assert mod._parse_steps("not json{{") == []
    assert mod._parse_steps(None) == []
    assert mod._parse_steps([{"op_id": 1}]) == [{"op_id": 1}]


def test_0037_new_columns_exist_mysql():
    """0037 新增列/表存在断言（MySQL）：apis pre/post、logs steps_detail、
    variables source、operations is_write、presets last_test_ok/at、user_grants 表。

    临时库 mockapi_0037tmp，不碰开发/生产库。
    """
    db = "mockapi_0037tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            def _cols(table: str) -> set[str]:
                return {r[0] for r in conn.execute(text(
                    f"SHOW COLUMNS FROM `{table}`")).fetchall()}

            assert {"pre_steps", "post_steps"} <= _cols("mockplat_apis")
            assert "steps_detail" in _cols("mockplat_request_logs")
            assert "source" in _cols("mockplat_bank_variables")
            assert "is_write" in _cols("mockplat_bank_operations")
            assert {"last_test_ok", "last_test_at"} <= _cols(
                "mockplat_datasource_presets")
            assert "mockplat_datasource_user_grants" in _mysql_tables(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0037_downgrade_gate_blocks_when_steps_configured():
    """0037 downgrade 门禁：接口级步骤配置 / 日志 steps_detail / 数据源个人授权
    三类不可恢复数据存在时必须拦下并指向备份；逐类清空后才放行，版本落到 0036。

    对齐 0035 的同款约定（有数据就拦、先备份），并验证门禁是"按数据"而非
    "无条件"拦截：清到没有数据时 downgrade 仍要能跑完。
    临时库 mockapi_0037tmp_g，不碰开发/生产库。
    """
    db = "mockapi_0037tmp_g"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            ids = _seed_0034_base(conn)  # admin=1, bob=2, p1=1, p2=2
            # 接口级前后置步骤：整个特性的产出，降级后无处可去
            conn.execute(text(
                "INSERT INTO mockplat_apis(project_id, method, path, name, "
                "pre_steps, post_steps) VALUES "
                "(1, 'GET', '/stepped', 'STEP', :pre, :post)"
            ), {"pre": '[{"op_id": 11}]', "post": '[{"op_id": 12}]'})
            # 日志步骤明细历史
            conn.execute(text(
                "INSERT INTO mockplat_request_logs(project_id, request_method, "
                "request_path, steps_detail) VALUES (1, 'GET', '/stepped', :d)"
            ), {"d": '[{"op_id": 11, "status": "ok"}]'})
            # 数据源个人授权：FK 指向 预设/项目/用户，三行都得先在
            conn.execute(text(
                "INSERT INTO mockplat_datasource_presets(name) VALUES ('P1')"))
            preset_id = conn.execute(text(
                "SELECT id FROM mockplat_datasource_presets WHERE name='P1'"
            )).scalar()
            conn.execute(text(
                "INSERT INTO mockplat_datasource_user_grants"
                "(preset_id, project_id, user_id) VALUES (:p, 1, :u)"
            ), {"p": preset_id, "u": ids["bob"]})

        def _expect_blocked() -> str:
            """downgrade 必须抛 RuntimeError 且消息指向备份，返回消息供细断言。"""
            try:
                command.downgrade(cfg, "0036")
            except RuntimeError as e:
                msg = str(e)
                assert "备份" in msg, msg
                return msg
            raise AssertionError(
                "0037 downgrade 门禁未拦截（此时仍有不可恢复数据）")

        # 0038/0039 无损降完 → 0037 门禁拦下，版本停在 0037，7 列 + 授权表原样
        msg = _expect_blocked()
        assert "步骤" in msg, msg
        # 同一 api 配了 pre+post 两列，按行计只算 1 行（与要备份的 api 数一致）
        assert "1 行接口级前后置步骤配置" in msg, msg
        assert "1 行数据源个人授权" in msg, msg
        assert "1 行请求日志 steps_detail 明细" in msg, msg
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0037"
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert {"pre_steps", "post_steps"} <= cols
            assert "mockplat_datasource_user_grants" in _mysql_tables(conn)
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_datasource_user_grants"
            )).scalar() == 1

        # 清掉授权行 → 仍拦（接口步骤 + 日志明细还在），但消息里不再报授权
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM mockplat_datasource_user_grants"))
        msg = _expect_blocked()
        assert "授权" not in msg, msg
        assert "步骤" in msg, msg
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0037"

        # 再清掉日志 steps_detail → 仍拦（接口级步骤配置还在）
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE mockplat_request_logs SET steps_detail=NULL"))
        msg = _expect_blocked()
        assert "步骤" in msg, msg

        # 最后清掉接口级步骤配置 → 无不可恢复数据，放行并真的降到 0036
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE mockplat_apis SET pre_steps=NULL, post_steps=NULL"))
        command.downgrade(cfg, "0036")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0036"
            tables = _mysql_tables(conn)
            assert "mockplat_datasource_user_grants" not in tables
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert "pre_steps" not in cols and "post_steps" not in cols
            assert "steps_detail" not in {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_request_logs`")).fetchall()}
            # 降级只丢 0037 的结构与上述数据，其他行原样保留
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_apis WHERE path='/stepped'"
            )).scalar() == 1
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_request_logs"
            )).scalar() == 1

        # 结构可逆：再 upgrade head，7 列 + 授权表原样回来（门禁不碰 upgrade 路径）
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == _current_head_revision()
            tables = _mysql_tables(conn)
            assert "mockplat_datasource_user_grants" in tables
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert {"pre_steps", "post_steps"} <= cols
            assert "steps_detail" in {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_request_logs`")).fetchall()}
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


# JSON 列的「无数据」形态：应用把 Python None / [] 落库后，列里存的是这些
# 字面量（不是 SQL NULL）——pre_steps/post_steps/steps_detail 都是裸
# Column(JSON)，没开 none_as_null。读路径 `pre_steps or None` 也把空当未配置。
_JSON_EMPTY_FORMS = ("null", "[]", "{}")
_JSON_CONTENT_FORMS = ('[{"op_id": 11}]', '{"a": 1}')


def _seed_0037_json_forms(conn, *, content: bool) -> tuple[int, int]:
    """造 0037 三个 JSON 列的形态行，返回本次插入的 (api 行数, log 行数)。

    调用前需已有 _seed_0034_base 造的 admin/bob/p1（apis.project_id 指向 p1=1）。
    content=False：只造「无数据」形态（JSON null / [] / {}），门禁应放行。
    content=True ：再各加一行真内容形态，门禁应拦下且计数只算真内容那些行。
    """
    for i, form in enumerate(_JSON_EMPTY_FORMS):
        conn.execute(text(
            "INSERT INTO mockplat_apis(project_id, method, path, name, "
            "pre_steps, post_steps) VALUES "
            "(1, 'GET', :p, 'E', :a, :b)"
        ), {"p": f"/empty{i}", "a": form,
            "b": _JSON_EMPTY_FORMS[(i + 1) % len(_JSON_EMPTY_FORMS)]})
        conn.execute(text(
            "INSERT INTO mockplat_request_logs(project_id, request_method, "
            "request_path, steps_detail) VALUES (1, 'GET', :p, :d)"
        ), {"p": f"/empty{i}", "d": form})
    n_api = n_log = len(_JSON_EMPTY_FORMS)
    if content:
        for i, form in enumerate(_JSON_CONTENT_FORMS):
            conn.execute(text(
                "INSERT INTO mockplat_apis(project_id, method, path, name, "
                "pre_steps) VALUES (1, 'GET', :p, 'C', :a)"
            ), {"p": f"/content{i}", "a": form})
            conn.execute(text(
                "INSERT INTO mockplat_request_logs(project_id, request_method, "
                "request_path, steps_detail) VALUES (1, 'GET', :p, :d)"
            ), {"p": f"/content{i}", "d": form})
            n_api += 1
            n_log += 1
    return n_api, n_log


def test_0037_downgrade_gate_ignores_empty_json_forms_mysql():
    """0037 downgrade 门禁：JSON 列的「无数据」形态必须放行（MySQL 实测）。

    0037 的三个 JSON 列是裸 Column(JSON)（未开 none_as_null），应用写
    Python None → 落库 JSON 字面量 `null`，写 [] → `[]`；且应用自己的语义
    就是「空=未配置」（schemas/api.py 注释 + 读路径 `pre_steps or None`）。
    门禁若只判 `IS NOT NULL`，这些行会被算成"有数据"→ 门禁退化为恒拦 +
    数字造假（开发库实测：steps_detail 有 2 行 JSON null，真内容 0 行）。

    临时库 mockapi_0037tmp_h，不碰开发/生产库。
    """
    db = "mockapi_0037tmp_h"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            _seed_0034_base(conn)  # admin=1, bob=2, p1=1, p2=2
        # 阶段一：只有空形态行（JSON null / [] / {}）→ 必须放行
        with engine.begin() as conn:
            assert _seed_0037_json_forms(conn, content=False) == (3, 3)
        command.downgrade(cfg, "0036")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0036"
            assert "mockplat_datasource_user_grants" not in _mysql_tables(conn)
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert "pre_steps" not in cols and "post_steps" not in cols
            # 行本身没丢（只丢列）
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_apis")).scalar() == 3
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_request_logs")).scalar() == 3

        # 阶段二：重升后同时造空形态 + 真内容形态 → 必须拦，且只计真内容行
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            assert _seed_0037_json_forms(conn, content=True) == (5, 5)
        try:
            command.downgrade(cfg, "0036")
        except RuntimeError as e:
            msg = str(e)
            assert "备份" in msg, msg
            # 空形态那 3 行不算数：3 空 + 2 真内容 = 5 行，只报真内容那 2 行
            assert "2 行接口级前后置步骤配置" in msg, msg
            assert "2 行请求日志 steps_detail 明细" in msg, msg
            assert "3 行" not in msg and "5 行" not in msg, msg
        else:
            raise AssertionError(
                "0037 downgrade 门禁未拦截（存在真内容 JSON 形态行）")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0037"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0040_op_id_column_fk_and_cascade_mysql():
    """0040 列+约束检查（MySQL）：op_id 列存在且可空；FK
    fk_ai_conversations_op_id 真实存在并指向 bank_operations(id)
    ON DELETE CASCADE；删操作级联清会话（防孤儿行）。

    背景：模型声明 ForeignKey(ondelete=CASCADE) 是唯一真源，迁移必须
    把约束建出来——只加列不加约束会让"删操作清会话" silently 不成立。
    临时库 mockapi_0040tmp，不碰开发/生产库。
    """
    db = "mockapi_0040tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _mysql_nullable(
                conn, "mockplat_ai_conversations", "op_id") == "YES"
            fk = conn.execute(text(
                "SELECT REFERENCED_TABLE_NAME, DELETE_RULE "
                "FROM information_schema.REFERENTIAL_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_ai_conversations' "
                "AND CONSTRAINT_NAME='fk_ai_conversations_op_id'"
            )).mappings().one()
            assert fk["REFERENCED_TABLE_NAME"] == "mockplat_bank_operations", dict(fk)
            assert fk["DELETE_RULE"] == "CASCADE", dict(fk)
            # 功能验证：删操作 → 其 op_id 会话被级联删除，不留孤儿
            _seed_0034_base(conn)  # admin=1, bob=2, p1=1, p2=2
            conn.execute(text(
                "INSERT INTO mockplat_bank_operations(project_id, name, op_type, "
                "timeout_ms, max_rows) "
                "VALUES (1, 'OP', 'db_query', 5000, 100)"
            ))
            op_id = conn.execute(text(
                "SELECT id FROM mockplat_bank_operations WHERE name='OP'"
            )).scalar()
            conn.execute(text(
                "INSERT INTO mockplat_ai_conversations(project_id, kind, title, op_id) "
                "VALUES (1, 'sql', 't', :o)"
            ), {"o": int(op_id)})
            conn.execute(text(
                "DELETE FROM mockplat_bank_operations WHERE id=:o"
            ), {"o": int(op_id)})
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_conversations"
            )).scalar() == 0
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0041_confirm_token_uses_unique_index_mysql():
    """0041 表+索引检查（MySQL）：消费表存在、唯一索引真实存在且真的拦重复。

    背景：一次性消费**全部**实现在这个唯一索引上（进程内 dict 做不到跨
    worker）。只建表不建唯一索引 = 静默双写，正是审计场景2 的成因。
    同时验 downgrade 可逆（表被真的 drop 掉），以及消费态是 BIGINT 而非
    DATETIME（GC 靠它做整数比较，双库口径一致）。
    临时库 mockapi_0041tmp，不碰开发/生产库。
    """
    db = "mockapi_0041tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            col = conn.execute(text(
                "SELECT DATA_TYPE, IS_NULLABLE, CHARACTER_MAXIMUM_LENGTH "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses' "
                "AND COLUMN_NAME='token'"
            )).mappings().one()
            assert col["DATA_TYPE"] == "varchar", dict(col)
            assert col["CHARACTER_MAXIMUM_LENGTH"] == 200, dict(col)
            assert col["IS_NULLABLE"] == "NO", dict(col)
            assert conn.execute(text(
                "SELECT DATA_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses' "
                "AND COLUMN_NAME='consumed_at'"
            )).scalar() == "bigint"

            idx = conn.execute(text(
                "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME "
                "FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses' "
                "AND INDEX_NAME='uq_mockplat_confirm_token_uses_token'"
            )).mappings().one()
            assert idx["NON_UNIQUE"] == 0, "唯一索引建成了普通索引 = 可重复消费"
            assert idx["COLUMN_NAME"] == "token", dict(idx)
        engine.dispose()

        # 功能验证：同一张票插第二次必须被唯一索引拒绝（= 单次消费）
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_confirm_token_uses(token, consumed_at) "
                "VALUES ('tk1.ck1.1.abc.def', 1000)"))
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO mockplat_confirm_token_uses"
                    "(token, consumed_at) VALUES ('tk1.ck1.1.abc.def', 1001)"))
        except IntegrityError:
            pass
        else:
            raise AssertionError("重复消费没有被唯一索引拦下 = 同一张票能写两次")
        engine.dispose()

        # downgrade 可逆：表被真的 drop 掉
        command.downgrade(cfg, "0040")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0040"
            gone = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses'"
            )).scalar()
            assert gone == 0, "downgrade 后表还在 = 迁移不可逆"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


_0042_TBL = "mockplat_bank_operation_capture_cache"
_0042_COLS = {
    "project_id", "operation_id", "captures", "captured_at",
    "config_fp", "updated_at",
}


def test_0042_capture_cache_table_reversible_mysql():
    """0042 表+主键+可逆（MySQL）：复合主键 (project_id, operation_id)、
    无外键（与 mockapi_schema.sql 口径一致）、captured_at 是 BIGINT；
    **upgrade → downgrade → upgrade 三轮**每轮核对结构。

    三项都是承重的：
    - 复合主键就是「一个操作一行、做一次 update」这条需求的全部实现。
      换成自增 id + 唯一索引也行，但主键更直白，且少一次索引查找。
    - **不建外键**：mockapi_schema.sql 第 4 行明文「本脚本不创建外键约束」，
      两侧长得不一样的话两套环境的表就不是同一张表。
    - captured_at 用 BIGINT epoch 秒而非 DATETIME：节流窗口要做整数比较，
      与 mockplat_confirm_token_uses.consumed_at 同一口径。
    临时库 mockapi_0042snap，不碰开发/生产库。

    ⚠️ **三轮都钉在 0042，不升到 head**（2026-10-14 三期 Task 11 订正）：本用例
    验的是 0042 这一版迁移**自身**的可逆性，而 head 已经走到 0052 —— 0052 把这张
    表 DROP 掉了（快照层整体退役），继续用 ``upgrade("head")`` 会让下面所有
    ``_0042_TBL`` 的结构断言在 head 上撞「表不存在」。钉版本号与
    ``test_migration_head_keeps_request_logs_id_bigint_autoincrement`` 的
    「钉 head」是同一条道理的反面用法：那条要覆盖全链，这条只覆盖 0042。
    """
    db = "mockapi_0042snap"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)

    def _struct(conn) -> tuple[set[str], list[str], int]:
        cols = {r[0] for r in conn.execute(
            text(f"SHOW COLUMNS FROM `{_0042_TBL}`")).fetchall()}
        pk = conn.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
            "AND CONSTRAINT_NAME='PRIMARY' ORDER BY ORDINAL_POSITION"
        ), {"t": _0042_TBL}).scalars().all()
        n_fk = conn.execute(text(
            "SELECT COUNT(*) FROM information_schema.REFERENTIAL_CONSTRAINTS "
            "WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME=:t"
        ), {"t": _0042_TBL}).scalar()
        return cols, list(pk), int(n_fk)

    try:
        cfg = _make_alembic_cfg(async_url)
        # ---- 轮 1：upgrade 到 0042（本用例验的就是这一版，不往 head 走）----
        command.upgrade(cfg, "0042")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            cols, pk, n_fk = _struct(conn)
            assert cols == _0042_COLS, f"列不齐：缺 {_0042_COLS - cols}，多 {cols - _0042_COLS}"
            assert pk == ["project_id", "operation_id"], pk
            assert n_fk == 0, "建出了外键，与 mockapi_schema.sql「不建外键」口径不一致"
            assert conn.execute(text(
                "SELECT DATA_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
                "AND COLUMN_NAME='captured_at'"
            ), {"t": _0042_TBL}).scalar() == "bigint"
            # 真插一行再读回：JSON 列要能往返
            conn.execute(
                text(f"INSERT INTO `{_0042_TBL}`(project_id, operation_id, "
                     "captures, captured_at, config_fp) "
                     "VALUES (1, 1, :cap, 100, 'fp')"),
                {"cap": '[{"var":"uid","type":"number","sample":"42"}]'})
            row = conn.execute(text(
                f"SELECT captures, captured_at FROM `{_0042_TBL}`"
            )).mappings().one()
            assert row["captured_at"] == 100
            assert '"sample": "42"' in row["captures"]
        # 同键再插必须被复合主键拒下 —— 这就是「一个操作一行」
        engine = create_engine(sync_url)
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"INSERT INTO `{_0042_TBL}`(project_id, operation_id, "
                    "captures, captured_at, config_fp) "
                    "VALUES (1, 1, '[]', 101, 'fp2')"))
        except IntegrityError:
            pass
        else:
            raise AssertionError(
                "复合主键没拦住重复行 = 一个操作不止一行，"
                "每次调用插一行的老做法又回来了")
        engine.dispose()

        # ---- 轮 2：downgrade 到 0041，表必须真的没了 ----
        command.downgrade(cfg, "0041")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")).scalar() == "0041"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t"
            ), {"t": _0042_TBL}).scalar() == 0, "downgrade 后表还在 = 迁移不可逆"
        engine.dispose()

        # ---- 轮 3：再 upgrade 到 0042，结构必须与首轮逐字一致 ----
        command.upgrade(cfg, "0042")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0042"
            cols, pk, n_fk = _struct(conn)
            assert cols == _0042_COLS, "重升后列与首轮不一致"
            assert pk == ["project_id", "operation_id"], pk
            assert n_fk == 0
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0035_flatten_clean_structural_cycle():
    """0035 干净结构循环（MySQL）：无预设/无跟随/无 NULL Key 时
    downgrade 结构可逆（api_key_enc 恢复 NOT NULL），可重升。

    临时库 mockapi_0035tmp_b，不碰开发/生产库。
    """
    db = "mockapi_0035tmp_b"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "0034")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            _seed_0034_base(conn)
            # 仅普通项目行（有 Key，无引用）：预设表空着
            conn.execute(text(
                "INSERT INTO mockplat_ai_configs(scope, project_id, name, "
                "base_url, api_key_enc, model, timeout_s, provider_id, "
                "priority, is_enabled, follow_preset) VALUES "
                "('project', 1, 'OWN1', 'https://o/v1', 'ENC-O1', 'om', "
                "60, NULL, 1, 1, 0), "
                "('project', 2, 'OWN2', 'https://o2/v1', 'ENC-O2', 'om2', "
                "60, NULL, 2, 1, 0)"
            ))

        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs")).scalar() == 2

        # 无不可恢复数据 → downgrade 结构恢复
        command.downgrade(cfg, "0034")
        with engine.begin() as conn:
            tables = _mysql_tables(conn)
            assert "mockplat_ai_providers" in tables
            assert "mockplat_ai_provider_grants" in tables
            assert "mockplat_ai_provider_user_grants" in tables
            assert "mockplat_ai_config_grants" not in tables
            assert "mockplat_ai_config_user_grants" not in tables
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM mockplat_ai_configs")).fetchall()}
            assert "provider_id" in cols and "follow_preset" in cols
            # api_key_enc 恢复 NOT NULL
            assert _mysql_nullable(
                conn, "mockplat_ai_configs", "api_key_enc") == "NO"
            # 项目行数据保留
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs")).scalar() == 2

        # 再 upgrade head：可重跑
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            tables = _mysql_tables(conn)
            assert "mockplat_ai_providers" not in tables
            assert "mockplat_ai_config_grants" in tables
            assert _mysql_nullable(
                conn, "mockplat_ai_configs", "api_key_enc") == "YES"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0035_flatten_missing_grant_aborts():
    """0035 前置检查（MySQL）：预设仍存在的跟随行缺项目授权 → 中断升级
    并列出配置 id，不做任何数据搬运。

    临时库 mockapi_0035tmp_c，不碰开发/生产库。
    """
    db = "mockapi_0035tmp_c"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "0034")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            _seed_0034_base(conn)
            conn.execute(text(
                "INSERT INTO mockplat_ai_providers(id, name, api_format, "
                "base_url, model, default_timeout_s, default_proxy_url, "
                "api_key_enc, is_enabled, sort_order, remark) VALUES "
                "(50, 'H', 'openai_chat', 'https://h/v1', 'hm', 60, NULL, "
                "'ENC-H', 1, 0, NULL)"
            ))
            # 跟随行 F1（H→p1）故意不建授权
            conn.execute(text(
                "INSERT INTO mockplat_ai_configs(scope, project_id, name, "
                "base_url, api_key_enc, model, timeout_s, provider_id, "
                "priority, is_enabled, follow_preset) VALUES "
                "('project', 1, 'F1', 'https://old/v1', 'ENC-F1', 'old', "
                "60, 50, 0, 1, 1)"
            ))
            f1_id = conn.execute(text(
                "SELECT id FROM mockplat_ai_configs WHERE name='F1'"
            )).scalar()

        try:
            command.upgrade(cfg, "head")
        except RuntimeError as e:
            assert str(f1_id) in str(e), str(e)  # 列出配置 id
            assert "granted_by=NULL" in str(e) or "补授权" in str(e), str(e)
        else:
            raise AssertionError("前置检查未中断（跟随行缺授权应报错）")
        # 中断后：版本仍在 0034，跟随行与预设行都在（无数据搬运）
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")).scalar() == "0034"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_configs WHERE name='F1'"
            )).scalar() == 1
            assert "mockplat_ai_providers" in _mysql_tables(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


async def _drop_mysql_db(db: str) -> None:
    """root 删临时库（实现见 tests/_mysql_probe.py，此处同名再导出）。"""
    from tests._mysql_probe import _drop_mysql_db as _impl

    await _impl(db)


def _load_0037_module():
    """按文件路径加载 0037 迁移模块（版本号开头，常规 import 语法进不来）。"""
    import importlib.util as _ilu

    path = REPO_ROOT / "alembic" / "versions" / "0037_prestep_poststep.py"
    spec = _ilu.spec_from_file_location("mig_0037", path)
    assert spec is not None and spec.loader is not None
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_0037_merge_keeps_first_template_fields():
    """0037 搬迁保字段：去重保留首个模板的 required/fallback（_merge_step_fields）。"""
    mod = _load_0037_module()

    first = {"op_id": 5, "required": False, "fallback": {"tk": "x"}}
    dup = {"op_id": 5, "required": True}
    assert mod._merge_step_fields(first) == first
    assert mod._merge_step_fields({"op_id": 7}) == {"op_id": 7}
    # 去重语义：首个胜出，后续同 op_id 丢弃（含其 required/fallback）
    merged, seen = [], set()
    for st in (first, dup, {"op_id": 9}):
        oid = st.get("op_id")
        if oid and oid not in seen:
            seen.add(oid)
            merged.append(mod._merge_step_fields(st))
    assert merged == [first, {"op_id": 9}]


def test_0037_parse_steps_rejects_scalar():
    """0037 脏容忍：标量 JSON（数字/字符串/对象）一律跳过返 []。"""
    mod = _load_0037_module()

    assert mod._parse_steps("5") == []
    assert mod._parse_steps('"op"') == []
    assert mod._parse_steps('{"op_id": 1}') == []
    assert mod._parse_steps("not json{{") == []
    assert mod._parse_steps(None) == []
    assert mod._parse_steps([{"op_id": 1}]) == [{"op_id": 1}]


def test_0037_new_columns_exist_mysql():
    """0037 新增列/表存在断言（MySQL）：apis pre/post、logs steps_detail、
    variables source、operations is_write、presets last_test_ok/at、user_grants 表。

    临时库 mockapi_0037tmp，不碰开发/生产库。
    """
    db = "mockapi_0037tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            def _cols(table: str) -> set[str]:
                return {r[0] for r in conn.execute(text(
                    f"SHOW COLUMNS FROM `{table}`")).fetchall()}

            assert {"pre_steps", "post_steps"} <= _cols("mockplat_apis")
            assert "steps_detail" in _cols("mockplat_request_logs")
            assert "source" in _cols("mockplat_bank_variables")
            assert "is_write" in _cols("mockplat_bank_operations")
            assert {"last_test_ok", "last_test_at"} <= _cols(
                "mockplat_datasource_presets")
            assert "mockplat_datasource_user_grants" in _mysql_tables(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0037_downgrade_gate_blocks_when_steps_configured():
    """0037 downgrade 门禁：接口级步骤配置 / 日志 steps_detail / 数据源个人授权
    三类不可恢复数据存在时必须拦下并指向备份；逐类清空后才放行，版本落到 0036。

    对齐 0035 的同款约定（有数据就拦、先备份），并验证门禁是"按数据"而非
    "无条件"拦截：清到没有数据时 downgrade 仍要能跑完。
    临时库 mockapi_0037tmp_g，不碰开发/生产库。
    """
    db = "mockapi_0037tmp_g"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            ids = _seed_0034_base(conn)  # admin=1, bob=2, p1=1, p2=2
            # 接口级前后置步骤：整个特性的产出，降级后无处可去
            conn.execute(text(
                "INSERT INTO mockplat_apis(project_id, method, path, name, "
                "pre_steps, post_steps) VALUES "
                "(1, 'GET', '/stepped', 'STEP', :pre, :post)"
            ), {"pre": '[{"op_id": 11}]', "post": '[{"op_id": 12}]'})
            # 日志步骤明细历史
            conn.execute(text(
                "INSERT INTO mockplat_request_logs(project_id, request_method, "
                "request_path, steps_detail) VALUES (1, 'GET', '/stepped', :d)"
            ), {"d": '[{"op_id": 11, "status": "ok"}]'})
            # 数据源个人授权：FK 指向 预设/项目/用户，三行都得先在
            conn.execute(text(
                "INSERT INTO mockplat_datasource_presets(name) VALUES ('P1')"))
            preset_id = conn.execute(text(
                "SELECT id FROM mockplat_datasource_presets WHERE name='P1'"
            )).scalar()
            conn.execute(text(
                "INSERT INTO mockplat_datasource_user_grants"
                "(preset_id, project_id, user_id) VALUES (:p, 1, :u)"
            ), {"p": preset_id, "u": ids["bob"]})

        def _expect_blocked() -> str:
            """downgrade 必须抛 RuntimeError 且消息指向备份，返回消息供细断言。"""
            try:
                command.downgrade(cfg, "0036")
            except RuntimeError as e:
                msg = str(e)
                assert "备份" in msg, msg
                return msg
            raise AssertionError(
                "0037 downgrade 门禁未拦截（此时仍有不可恢复数据）")

        # 0038/0039 无损降完 → 0037 门禁拦下，版本停在 0037，7 列 + 授权表原样
        msg = _expect_blocked()
        assert "步骤" in msg, msg
        # 同一 api 配了 pre+post 两列，按行计只算 1 行（与要备份的 api 数一致）
        assert "1 行接口级前后置步骤配置" in msg, msg
        assert "1 行数据源个人授权" in msg, msg
        assert "1 行请求日志 steps_detail 明细" in msg, msg
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0037"
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert {"pre_steps", "post_steps"} <= cols
            assert "mockplat_datasource_user_grants" in _mysql_tables(conn)
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_datasource_user_grants"
            )).scalar() == 1

        # 清掉授权行 → 仍拦（接口步骤 + 日志明细还在），但消息里不再报授权
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM mockplat_datasource_user_grants"))
        msg = _expect_blocked()
        assert "授权" not in msg, msg
        assert "步骤" in msg, msg
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0037"

        # 再清掉日志 steps_detail → 仍拦（接口级步骤配置还在）
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE mockplat_request_logs SET steps_detail=NULL"))
        msg = _expect_blocked()
        assert "步骤" in msg, msg

        # 最后清掉接口级步骤配置 → 无不可恢复数据，放行并真的降到 0036
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE mockplat_apis SET pre_steps=NULL, post_steps=NULL"))
        command.downgrade(cfg, "0036")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0036"
            tables = _mysql_tables(conn)
            assert "mockplat_datasource_user_grants" not in tables
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert "pre_steps" not in cols and "post_steps" not in cols
            assert "steps_detail" not in {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_request_logs`")).fetchall()}
            # 降级只丢 0037 的结构与上述数据，其他行原样保留
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_apis WHERE path='/stepped'"
            )).scalar() == 1
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_request_logs"
            )).scalar() == 1

        # 结构可逆：再 upgrade head，7 列 + 授权表原样回来（门禁不碰 upgrade 路径）
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == _current_head_revision()
            tables = _mysql_tables(conn)
            assert "mockplat_datasource_user_grants" in tables
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert {"pre_steps", "post_steps"} <= cols
            assert "steps_detail" in {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_request_logs`")).fetchall()}
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


# JSON 列的「无数据」形态：应用把 Python None / [] 落库后，列里存的是这些
# 字面量（不是 SQL NULL）——pre_steps/post_steps/steps_detail 都是裸
# Column(JSON)，没开 none_as_null。读路径 `pre_steps or None` 也把空当未配置。
_JSON_EMPTY_FORMS = ("null", "[]", "{}")
_JSON_CONTENT_FORMS = ('[{"op_id": 11}]', '{"a": 1}')


def _seed_0037_json_forms(conn, *, content: bool) -> tuple[int, int]:
    """造 0037 三个 JSON 列的形态行，返回本次插入的 (api 行数, log 行数)。

    调用前需已有 _seed_0034_base 造的 admin/bob/p1（apis.project_id 指向 p1=1）。
    content=False：只造「无数据」形态（JSON null / [] / {}），门禁应放行。
    content=True ：再各加一行真内容形态，门禁应拦下且计数只算真内容那些行。
    """
    for i, form in enumerate(_JSON_EMPTY_FORMS):
        conn.execute(text(
            "INSERT INTO mockplat_apis(project_id, method, path, name, "
            "pre_steps, post_steps) VALUES "
            "(1, 'GET', :p, 'E', :a, :b)"
        ), {"p": f"/empty{i}", "a": form,
            "b": _JSON_EMPTY_FORMS[(i + 1) % len(_JSON_EMPTY_FORMS)]})
        conn.execute(text(
            "INSERT INTO mockplat_request_logs(project_id, request_method, "
            "request_path, steps_detail) VALUES (1, 'GET', :p, :d)"
        ), {"p": f"/empty{i}", "d": form})
    n_api = n_log = len(_JSON_EMPTY_FORMS)
    if content:
        for i, form in enumerate(_JSON_CONTENT_FORMS):
            conn.execute(text(
                "INSERT INTO mockplat_apis(project_id, method, path, name, "
                "pre_steps) VALUES (1, 'GET', :p, 'C', :a)"
            ), {"p": f"/content{i}", "a": form})
            conn.execute(text(
                "INSERT INTO mockplat_request_logs(project_id, request_method, "
                "request_path, steps_detail) VALUES (1, 'GET', :p, :d)"
            ), {"p": f"/content{i}", "d": form})
            n_api += 1
            n_log += 1
    return n_api, n_log


def test_0037_downgrade_gate_ignores_empty_json_forms_mysql():
    """0037 downgrade 门禁：JSON 列的「无数据」形态必须放行（MySQL 实测）。

    0037 的三个 JSON 列是裸 Column(JSON)（未开 none_as_null），应用写
    Python None → 落库 JSON 字面量 `null`，写 [] → `[]`；且应用自己的语义
    就是「空=未配置」（schemas/api.py 注释 + 读路径 `pre_steps or None`）。
    门禁若只判 `IS NOT NULL`，这些行会被算成"有数据"→ 门禁退化为恒拦 +
    数字造假（开发库实测：steps_detail 有 2 行 JSON null，真内容 0 行）。

    临时库 mockapi_0037tmp_h，不碰开发/生产库。
    """
    db = "mockapi_0037tmp_h"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            _seed_0034_base(conn)  # admin=1, bob=2, p1=1, p2=2
        # 阶段一：只有空形态行（JSON null / [] / {}）→ 必须放行
        with engine.begin() as conn:
            assert _seed_0037_json_forms(conn, content=False) == (3, 3)
        command.downgrade(cfg, "0036")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0036"
            assert "mockplat_datasource_user_grants" not in _mysql_tables(conn)
            cols = {r[0] for r in conn.execute(text(
                "SHOW COLUMNS FROM `mockplat_apis`")).fetchall()}
            assert "pre_steps" not in cols and "post_steps" not in cols
            # 行本身没丢（只丢列）
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_apis")).scalar() == 3
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_request_logs")).scalar() == 3

        # 阶段二：重升后同时造空形态 + 真内容形态 → 必须拦，且只计真内容行
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            assert _seed_0037_json_forms(conn, content=True) == (5, 5)
        try:
            command.downgrade(cfg, "0036")
        except RuntimeError as e:
            msg = str(e)
            assert "备份" in msg, msg
            # 空形态那 3 行不算数：3 空 + 2 真内容 = 5 行，只报真内容那 2 行
            assert "2 行接口级前后置步骤配置" in msg, msg
            assert "2 行请求日志 steps_detail 明细" in msg, msg
            assert "3 行" not in msg and "5 行" not in msg, msg
        else:
            raise AssertionError(
                "0037 downgrade 门禁未拦截（存在真内容 JSON 形态行）")
        with engine.begin() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar() == "0037"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0040_op_id_column_fk_and_cascade_mysql():
    """0040 列+约束检查（MySQL）：op_id 列存在且可空；FK
    fk_ai_conversations_op_id 真实存在并指向 bank_operations(id)
    ON DELETE CASCADE；删操作级联清会话（防孤儿行）。

    背景：模型声明 ForeignKey(ondelete=CASCADE) 是唯一真源，迁移必须
    把约束建出来——只加列不加约束会让"删操作清会话" silently 不成立。
    临时库 mockapi_0040tmp，不碰开发/生产库。
    """
    db = "mockapi_0040tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert _mysql_nullable(
                conn, "mockplat_ai_conversations", "op_id") == "YES"
            fk = conn.execute(text(
                "SELECT REFERENCED_TABLE_NAME, DELETE_RULE "
                "FROM information_schema.REFERENTIAL_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_ai_conversations' "
                "AND CONSTRAINT_NAME='fk_ai_conversations_op_id'"
            )).mappings().one()
            assert fk["REFERENCED_TABLE_NAME"] == "mockplat_bank_operations", dict(fk)
            assert fk["DELETE_RULE"] == "CASCADE", dict(fk)
            # 功能验证：删操作 → 其 op_id 会话被级联删除，不留孤儿
            _seed_0034_base(conn)  # admin=1, bob=2, p1=1, p2=2
            conn.execute(text(
                "INSERT INTO mockplat_bank_operations(project_id, name, op_type, "
                "timeout_ms, max_rows) "
                "VALUES (1, 'OP', 'db_query', 5000, 100)"
            ))
            op_id = conn.execute(text(
                "SELECT id FROM mockplat_bank_operations WHERE name='OP'"
            )).scalar()
            conn.execute(text(
                "INSERT INTO mockplat_ai_conversations(project_id, kind, title, op_id) "
                "VALUES (1, 'sql', 't', :o)"
            ), {"o": int(op_id)})
            conn.execute(text(
                "DELETE FROM mockplat_bank_operations WHERE id=:o"
            ), {"o": int(op_id)})
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_ai_conversations"
            )).scalar() == 0
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0041_confirm_token_uses_unique_index_mysql():
    """0041 表+索引检查（MySQL）：消费表存在、唯一索引真实存在且真的拦重复。

    背景：一次性消费**全部**实现在这个唯一索引上（进程内 dict 做不到跨
    worker）。只建表不建唯一索引 = 静默双写，正是审计场景2 的成因。
    同时验 downgrade 可逆（表被真的 drop 掉），以及消费态是 BIGINT 而非
    DATETIME（GC 靠它做整数比较，双库口径一致）。
    临时库 mockapi_0041tmp，不碰开发/生产库。
    """
    db = "mockapi_0041tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            col = conn.execute(text(
                "SELECT DATA_TYPE, IS_NULLABLE, CHARACTER_MAXIMUM_LENGTH "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses' "
                "AND COLUMN_NAME='token'"
            )).mappings().one()
            assert col["DATA_TYPE"] == "varchar", dict(col)
            assert col["CHARACTER_MAXIMUM_LENGTH"] == 200, dict(col)
            assert col["IS_NULLABLE"] == "NO", dict(col)
            assert conn.execute(text(
                "SELECT DATA_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses' "
                "AND COLUMN_NAME='consumed_at'"
            )).scalar() == "bigint"

            idx = conn.execute(text(
                "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME "
                "FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses' "
                "AND INDEX_NAME='uq_mockplat_confirm_token_uses_token'"
            )).mappings().one()
            assert idx["NON_UNIQUE"] == 0, "唯一索引建成了普通索引 = 可重复消费"
            assert idx["COLUMN_NAME"] == "token", dict(idx)
        engine.dispose()

        # 功能验证：同一张票插第二次必须被唯一索引拒绝（= 单次消费）
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_confirm_token_uses(token, consumed_at) "
                "VALUES ('tk1.ck1.1.abc.def', 1000)"))
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO mockplat_confirm_token_uses"
                    "(token, consumed_at) VALUES ('tk1.ck1.1.abc.def', 1001)"))
        except IntegrityError:
            pass
        else:
            raise AssertionError("重复消费没有被唯一索引拦下 = 同一张票能写两次")
        engine.dispose()

        # downgrade 可逆：表被真的 drop 掉
        command.downgrade(cfg, "0040")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0040"
            gone = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_confirm_token_uses'"
            )).scalar()
            assert gone == 0, "downgrade 后表还在 = 迁移不可逆"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


# ---- 0042 资源库：mockplat_assets 表 + api_examples.asset_refs 派生列 ----


def _mysql_column(conn, table: str, column: str) -> dict:
    return conn.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
        "IS_NULLABLE, COLUMN_DEFAULT FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t AND COLUMN_NAME=:c"
    ), {"t": table, "c": column}).mappings().one()


def _mysql_indexes(conn, table: str) -> dict:
    """{索引名: (NON_UNIQUE, 按 SEQ_IN_INDEX 排好的列名列表)}。

    NON_UNIQUE=0 即唯一索引。只建了索引名却没 unique=1（0041 的教训：
    「只建表不建唯一索引 = 静默双写」）时，这里能看出来。
    """
    out: dict = {}
    for row in conn.execute(text(
        "SELECT INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME "
        "FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
        "ORDER BY INDEX_NAME, SEQ_IN_INDEX"
    ), {"t": table}).mappings():
        entry = out.setdefault(row["INDEX_NAME"], (row["NON_UNIQUE"], []))
        entry[1].append(row["COLUMN_NAME"])
    return out


# 0042 契约：(DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE)
# 与 app/models/asset.py + mockapi_schema.sql 三处逐字段对齐。
_ASSET_COLUMNS = {
    "id": ("int", None, "NO"),
    "project_id": ("int", None, "NO"),
    "kind": ("varchar", 8, "NO"),
    "name": ("varchar", 100, "NO"),
    "mime": ("varchar", 100, "NO"),
    "filename": ("varchar", 255, "NO"),
    "size_bytes": ("bigint", None, "NO"),
    # base64 存 MEDIUMTEXT：MySQL 报上限 16,777,215 字节，正是规格 §4
    # 反推「原文件 ≤11MB」（12MB 恰好超 1 字节）的那个数
    "content_b64": ("mediumtext", 16777215, "YES"),
    "url": ("varchar", 2048, "YES"),
    "delivery": ("varchar", 10, "NO"),
    "width": ("int", None, "YES"),
    "height": ("int", None, "YES"),
    "created_by": ("int", None, "YES"),
    "created_at": ("datetime", None, "NO"),
    "updated_at": ("datetime", None, "NO"),
}


def _assert_assets_shape(conn) -> None:
    """断言 0042 的产物：mockplat_assets 表形状 + asset_refs 派生列。"""
    assert "mockplat_assets" in _mysql_tables(conn), "mockplat_assets 未建"

    actual = {
        r["COLUMN_NAME"]: (r["DATA_TYPE"], r["CHARACTER_MAXIMUM_LENGTH"],
                           r["IS_NULLABLE"])
        for r in conn.execute(text(
            "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
            "IS_NULLABLE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() "
            "AND TABLE_NAME='mockplat_assets'")).mappings()
    }
    both = set(actual) & set(_ASSET_COLUMNS)
    assert actual == _ASSET_COLUMNS, (
        "mockplat_assets 列定义与契约不符 "
        f"多={sorted(set(actual) - set(_ASSET_COLUMNS))} "
        f"缺={sorted(set(_ASSET_COLUMNS) - set(actual))} "
        f"定义不一致={ {k: (actual[k], _ASSET_COLUMNS[k]) for k in both if actual[k] != _ASSET_COLUMNS[k]} }")

    # 项目内名字唯一（撞名给 409 而不是静默覆盖）
    idx = _mysql_indexes(conn, "mockplat_assets")
    assert idx.get("uq_mockplat_assets_project_name") == (
        0, ["project_id", "name"]), idx
    assert idx.get("ix_mockplat_assets_project_id") == (
        1, ["project_id"]), idx

    # 派生列：谁引用了这个资源靠它一次查出来，不能进版本快照
    col = _mysql_column(conn, "mockplat_api_examples", "asset_refs")
    assert col["DATA_TYPE"] == "json", dict(col)
    assert col["IS_NULLABLE"] == "YES", dict(col)


def test_0043_assets_table_and_asset_refs_column():
    """0043：mockplat_assets 表 + api_examples.asset_refs 列，三轮可逆。

    0043 而非 0042：与 bank 捕获快照迁移重号。alembic 对重复 revision id 只发
    UserWarning、不报错，会让 `upgrade head` 静默跳过其中一份。让位理由与方向
    见 0043_assets.py 的 docstring（已应用进目标库的那个保持不动）。

    三轮 = upgrade → 断言 → downgrade → 断言 → upgrade → 再断言。
    第三轮才是「可逆」的真正证据：只跑两轮时，一个写了一半的 downgrade
    （drop 了列没 drop 表）不会在第一轮 upgrade 时报错。

    临时库 mockapi_0043tmp，不碰开发/生产库。
    """
    db = "mockapi_0043tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)

        # ---- 第 1 轮 upgrade ----
        # ⚠️ 钉到 **"0043"** 而不是 "head"（2026-10-09 改）：本条验的是 0043
        # 自己的结构可逆性，用 head 会让它随**后面每一条迁移**一起变红 ——
        # 0044 一来就红了，而 0044 与资源表毫无关系（实测踩过）。钉版本号
        # 才让「哪条迁移弄坏了它」一眼可见。
        command.upgrade(cfg, "0043")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0043"
            _assert_assets_shape(conn)

            # 时间戳有服务端默认值：不带 created_at 裸插也该成功。
            # 少了 server_default 的话，alembic 建出来的库和
            # mockapi_schema.sql 建出来的库行为会分叉（后者有
            # DEFAULT CURRENT_TIMESTAMP），裸 SQL 播种只在后者能跑。
            conn.execute(text(
                "INSERT INTO mockplat_assets(project_id, kind, name, mime, "
                "filename, size_bytes, delivery) "
                "VALUES (1, 'upload', 'logo', 'image/png', 'logo.png', "
                "1024, 'attachment')"))
            assert conn.execute(text(
                "SELECT created_at IS NOT NULL FROM mockplat_assets"
            )).scalar() == 1
        engine.dispose()

        # 唯一索引真的拦重复（只建索引名没 unique = 静默覆盖）
        engine = create_engine(sync_url)
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO mockplat_assets(project_id, kind, name, mime, "
                    "filename, size_bytes, delivery) "
                    "VALUES (1, 'upload', 'logo', 'image/png', 'logo2.png', "
                    "2048, 'attachment')"))
        except IntegrityError:
            pass
        else:
            raise AssertionError(
                "同项目重名没有被 uq_mockplat_assets_project_name 拦下 "
                "= 资源被静默覆盖")
        engine.dispose()

        # ---- 第 2 轮 downgrade：表与列都必须真的消失 ----
        command.downgrade(cfg, "0041")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0041"
            assert "mockplat_assets" not in _mysql_tables(conn), (
                "downgrade 后表还在 = 迁移不可逆")
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_api_examples' "
                "AND COLUMN_NAME='asset_refs'"
            )).scalar() == 0, "downgrade 后 asset_refs 列还在 = 迁移不可逆"
        engine.dispose()

        # ---- 第 3 轮 upgrade：结构必须能重建回原样 ----
        command.upgrade(cfg, "0043")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0043"
            _assert_assets_shape(conn)
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0044_normalizes_legacy_image_rows():
    """0044：`response_format='image'` 归一为 `'text'`，**正文一字不动**。

    ## 为什么正文必须留着

    归一只改格式那一列。被归一的行正文还是那段 base64 —— 用户可能只是
    把它当文本用（base64 串本身也是合法文本），也可能想从历史版本里捞回来
    重新配。删正文是不可逆的产品决定，不该由一条迁移顺手做掉。

    ## 为什么测「不误伤」而不只测「改对了」

    只断 `image → text` 的话，一条写成 `WHERE 1=1` 的 UPDATE 也能通过。
    所以这里同时放三行对照：一条 `text`、一条 `asset`、一条 `json`，
    逐条断它们**原样未动** —— 归一的 WHERE 子句漏了条件（漏 `= 'image'`）
    是这类迁移最常见的事故。

    ## downgrade 钉成 no-op，且必须**不抛**

    这不是「忘了写」而是刻意的（理由见 0044 的 downgrade docstring）：
    「哪些 text 行原本是 image」在 upgrade 时就丢了，硬还原会把用户自己写的
    文本模板也改成 image。而 `raise` 会堵死 `downgrade -1` 整条链。
    这里断的是「回滚**能跑完**」+「跑完后那些行仍是可用的 text」。

    临时库 mockapi_0044tmp，不碰开发/生产库。
    """
    db = "mockapi_0044tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)

        # ---- 播种：四条样例，各自一种格式 ----
        command.upgrade(cfg, "0043")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_users(id, username, password_hash) "
                "VALUES (1, 'u', 'x')"))
            conn.execute(text(
                "INSERT INTO mockplat_projects(id, code, name, owner_id) "
                "VALUES (1, 'p1', 'p1', 1)"))
            conn.execute(text(
                "INSERT INTO mockplat_apis(id, project_id, name, method, path) "
                "VALUES (9001, 1, 't', 'GET', '/__m44')"))
            for eid, fmt, body in (
                (9001, "image", "aGVsbG8="),      # 该被归一
                (9002, "text", "plain"),           # 不该被动
                (9003, "asset", "asset:12"),       # 不该被动
                (9004, "json", '{"a":1}'),        # 不该被动
                (9005, "IMAGE", "aGVsbG8="),      # 大写：MySQL 默认排序规则
                                                    # 不区分大小写，也要归一
            ):
                conn.execute(text(
                    "INSERT INTO mockplat_api_examples"
                    "(id, api_id, name, response_body, response_format) "
                    "VALUES (:i, 9001, :n, :b, :f)"),
                    {"i": eid, "n": f"e{eid}", "b": body, "f": fmt})

            # 两处 JSON 快照：版本回滚 / 审计还原 / 回收站还原的唯一来源。
            # 播种时 examples 表里那些行的格式已归一，但快照里还是 image ——
            # 这正是「只归一 examples 表」会漏掉的那张脸。
            conn.execute(text(
                "INSERT INTO mockplat_example_versions"
                "(example_id, version_no, snapshot, source) "
                "VALUES (9001, 1, :s, 'manual')"),
                {"s": json.dumps({"name": "v", "response_format": "image",
                                 "response_body": "aGVsbG8="})})
            conn.execute(text(
                "INSERT INTO mockplat_example_versions"
                "(example_id, version_no, snapshot, source) "
                "VALUES (9002, 1, :s, 'manual')"),
                {"s": json.dumps({"name": "v", "response_format": "text",
                                 "response_body": "plain"})})
            # 承重：正文里**含 image 字样**的快照不该被误伤。
            # 若归一条件写成「文档里出现 image 这个子串」（JSON_SEARCH/
            # JSON_CONTAINS 那条路），这条会被改掉 —— 而它的格式本来就是
            # json，一格都不该动。
            conn.execute(text(
                "INSERT INTO mockplat_audit_logs"
                "(username, action, resource_type, resource_id, snapshot_before,"
                " created_at) VALUES ('u', 'update', 'example', 9004, :s, NOW())"),
                {"s": json.dumps({"response_format": "json",
                                 "response_body": '{"note":"image 格式的说明"}'})})
            conn.execute(text(
                "INSERT INTO mockplat_audit_logs"
                "(username, action, resource_type, resource_id, snapshot_before,"
                " created_at) VALUES ('u', 'update', 'example', 9001, :s, NOW())"),
                {"s": json.dumps({"response_format": "image",
                                 "response_body": "aGVsbG8="})})
            # snapshot_before 可空：JSON_SET(NULL) 是 NULL，不会炸，但种子
            # 里放一条 NULL 行，确保 WHERE 不把它算进去
            conn.execute(text(
                "INSERT INTO mockplat_audit_logs"
                "(username, action, resource_type, resource_id, snapshot_before,"
                " created_at) VALUES ('u', 'update', 'example', 9002, NULL, NOW())"))
        engine.dispose()

        # ---- upgrade 到 0044 ----
        command.upgrade(cfg, "0044")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0044"
            rows = dict(conn.execute(text(
                "SELECT id, response_format FROM mockplat_api_examples")).all())
        engine.dispose()

        assert rows[9001] == "text", f"image 行没被归一：{rows}"
        assert rows[9002] == "text", f"原有 text 行被误伤：{rows}"
        assert rows[9003] == "asset", f"asset 行被误伤：{rows}"
        assert rows[9004] == "json", f"json 行被误伤：{rows}"
        # 大写也要归一：MySQL 的 utf8mb4_unicode_ci 默认不区分大小写比较，
        # 所以 `= 'image'` 会命中 'IMAGE'。这是**依赖 collation 的巧合**，
        # 断出来是为了让人看见 —— 若哪天把库换成区分大小写的 collation，
        # 这条会红，而那时 9005 就成了漏网的 image 行。
        assert rows[9005] == "text", f"大写 IMAGE 没被归一：{rows}"

        # ---- 快照表：版本回滚 / 审计还原 / 回收站还原的来源 ----
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            vers = list(conn.execute(text(
                "SELECT example_id, JSON_UNQUOTE(JSON_EXTRACT("
                "snapshot, '$.response_format')) FROM mockplat_example_versions "
                "ORDER BY example_id")).all())
            auds = list(conn.execute(text(
                "SELECT resource_id, JSON_UNQUOTE(JSON_EXTRACT("
                "snapshot_before, '$.response_format')) FROM mockplat_audit_logs "
                "ORDER BY resource_id")).all())
        engine.dispose()
        assert vers == [(9001, "text"), (9002, "text")], (
            f"版本快照里的 image 没被归一 = 点一次「回滚」就复活：{vers}")
        assert auds == [(9001, "text"), (9002, None), (9004, "json")], (
            f"审计快照归一错了（正文含 image 字样的那条不该被动）：{auds}")

        # 承重：正文里带 image 字样的快照，其 response_body 一字未动
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            kept = conn.execute(text(
                "SELECT JSON_UNQUOTE(JSON_EXTRACT(snapshot_before, "
                "'$.response_body')) FROM mockplat_audit_logs "
                "WHERE resource_id = 9004")).scalar()
        engine.dispose()
        assert kept == '{"note":"image 格式的说明"}', f"正文被误改：{kept!r}"

        # 正文一字未动（迁移只 UPDATE 格式列）
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            body = conn.execute(text(
                "SELECT response_body FROM mockplat_api_examples "
                "WHERE id = 9001")).scalar()
        engine.dispose()
        assert body == "aGVsbG8=", f"正文被迁移动了：{body!r}"

        # ---- downgrade：必须跑完，且不抛 ----
        command.downgrade(cfg, "0043")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0043"
            after = dict(conn.execute(text(
                "SELECT id, response_format FROM mockplat_api_examples")).all())
        engine.dispose()
        # no-op 的语义：行保持 text（一个**正确可用**的状态），不被错改成 image
        assert after[9001] == "text", f"downgrade 把行错改成了 image：{after}"
        assert after[9003] == "asset", f"downgrade 动到了别的行：{after}"

        # ---- 再 upgrade 一次：可重复执行（幂等）----
        command.upgrade(cfg, "0044")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0044"
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))
def test_0046_asset_delivery_column_reversible_mysql():
    """0046：模板级资源展示方式列，**upgrade/downgrade 都跑得完**且语义正确。

    临时库 mockapi_0046tmp，不碰开发/生产库（AGENTS.md）。

    ## 为什么必须断 downgrade

    AGENTS.md 要求迁移「upgrade/downgrade 可逆，临时库试跑」。本列的 downgrade
    是 DROP COLUMN，而 DROP COLUMN 会**静默丢数据** —— 丢掉的是模板级覆盖，
    回落成「继承资源库」。这个语义是安全且明确的（不是把用户拉回某个错误的档位），
    但「安全」不等于「不用测」：一条写成 `drop_column` 打错表名的 downgrade
    同样能跑完，而列还在，一切看起来正常。

    ## 为什么断「存量行为 NULL」

    刻意**不**用 server_default（0046 的 docstring 写了理由）：任何默认值都等于
    替全部存量行做一次决定，而 NULL 才是「继承」的语义。所以升级后每一条存量行
    都必须是 NULL —— 若有人后来「顺手补个 server_default='attachment'」，
    全部存量模板会**静默变成强制下载**，而界面上看不出任何变化。这条断的就是它。

    ## 对照行：别的列一个都不许动

    只断「新列存在」的话，一条 `ADD COLUMN asset_delivery VARCHAR(10)`（长度错、
    NOT NULL 错）也能通过。所以同时断列定义、存量行取值，以及 response_format /
    response_body 这些**同表邻列**逐字未变。
    """
    db = "mockapi_0046tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)

        command.upgrade(cfg, "0045")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_users(id, username, password_hash) "
                "VALUES (1, 'u', 'x')"))
            conn.execute(text(
                "INSERT INTO mockplat_projects(id, code, name, owner_id) "
                "VALUES (1, 'p1', 'p1', 1)"))
            conn.execute(text(
                "INSERT INTO mockplat_apis(id, project_id, name, method, path) "
                "VALUES (9001, 1, 't', 'GET', '/__m46')"))
            # 存量行：一条 asset 格式（真正会用到这一列的），一条 json（用不到）
            for eid, fmt, body in ((9001, "asset", "asset:12"),
                                   (9002, "json", '{"a":1}')):
                conn.execute(text(
                    "INSERT INTO mockplat_api_examples"
                    "(id, api_id, name, response_body, response_format) "
                    "VALUES (:i, 9001, :n, :b, :f)"),
                    {"i": eid, "n": f"e{eid}", "b": body, "f": fmt})
        engine.dispose()

        # ---- upgrade 到 0046 ----
        command.upgrade(cfg, "0046")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0046"
            col = conn.execute(text(
                "SELECT column_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = :db AND table_name = 'mockplat_api_examples' "
                "AND column_name = 'asset_delivery'"), {"db": db}).first()
        engine.dispose()
        assert col is not None, "0046 upgrade 后 asset_delivery 列不存在"
        # VARCHAR(10)：'attachment' 恰好 10 字符，短了截断、长了是误导
        assert col[0].lower() == "varchar(10)", f"列宽错：{col[0]}"
        assert col[1] == "YES", f"可空性没断：{col}"
        assert col[2] is None, (
            f"不该有默认值 —— 任何默认值都是替存量行做决定：{col[2]!r}")

        # 存量行必须是 NULL（继承），一条都不能被替成某个具体档位
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            vals = dict(conn.execute(text(
                "SELECT id, asset_delivery FROM mockplat_api_examples")).all())
            neighbours = dict(conn.execute(text(
                "SELECT id, CONCAT(response_format, '|', response_body) "
                "FROM mockplat_api_examples")).all())
        engine.dispose()
        assert vals == {9001: None, 9002: None}, (
            f"存量行没拿到 NULL（=继承）：{vals}")
        # 同表邻列逐字未动 —— 一条只 ADD COLUMN 的迁移不该碰它们
        assert neighbours == {9001: "asset|asset:12", 9002: 'json|{"a":1}'}, (
            f"邻列被动过：{neighbours}")

        # ---- 三态都能写进去，且长度边界成立 ----
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            for eid, want in ((9001, "attachment"), (9002, "inline")):
                conn.execute(text(
                    "UPDATE mockplat_api_examples SET asset_delivery = :v "
                    "WHERE id = :i"), {"v": want, "i": eid})
            got = dict(conn.execute(text(
                "SELECT id, asset_delivery FROM mockplat_api_examples")).all())
        engine.dispose()
        assert got == {9001: "attachment", 9002: "inline"}, (
            f"两个显式档位写不进去：{got}")
        # 'attachment' 恰好 10 字符，塞进 VARCHAR(10) 不能被截断
        assert len("attachment") == 10

        # ---- downgrade：列消失、版本回退、**同表邻列不动** ----
        command.downgrade(cfg, "0045")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0045"
            left = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.columns "
                "WHERE table_schema = :db "
                "AND table_name = 'mockplat_api_examples' "
                "AND column_name = 'asset_delivery'"), {"db": db}).scalar()
            after = dict(conn.execute(text(
                "SELECT id, CONCAT(response_format, '|', response_body) "
                "FROM mockplat_api_examples")).all())
        engine.dispose()
        assert left == 0, "downgrade 后列还在（丢数据但看不出）"
        # 回落成「继承」是安全且明确的语义：模板还在，只是不再带覆盖
        assert after == {9001: "asset|asset:12", 9002: 'json|{"a":1}'}, (
            f"downgrade 动到了模板正文：{after}")

        # ---- 再 upgrade 回来：可反复执行 ----
        command.upgrade(cfg, "0046")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            again = dict(conn.execute(text(
                "SELECT id, asset_delivery FROM mockplat_api_examples")).all())
        engine.dispose()
        assert again == {9001: None, 9002: None}, (
            f"回滚后再升级，存量行应重新是 NULL（继承）：{again}")
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0047_http_body_format_columns_reversible_mysql():
    """0047：接口请求正文格式五列，**upgrade/downgrade 都跑得完**且语义正确。

    临时库 mockapi_0047tmp，不碰开发/生产库（AGENTS.md）。

    ## 为什么必须断 downgrade

    五列的 downgrade 是 DROP COLUMN，会静默丢数据（用户配的格式、键值行、资产
    引用）。回落值 ``http_body``（raw）是改造前的既有形态，语义安全，但「安全」
    不等于「不用测」：一条 drop_column 打错表名的 downgrade 同样能跑完，而列还在。

    ## 为什么断「存量行为 NULL」（本迁移唯一的安全红线）

    ``http_body_format`` 的 NULL 必须等于 raw：否则升级后每一条存量接口请求操作
    的发送行为都会变。所以断 ① 列可空、② 无 server_default、③ 存量行取值全 NULL
    三条同时成立 —— 只断「列存在」的话，一条带默认值的 ADD COLUMN 也能过。

    ## 对照行：同表邻列一个都不许动

    http_body / http_url / capture_rules 这些邻列逐字未变，证明这次真的只是加列。
    """
    db = "mockapi_0047tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)

        command.upgrade(cfg, "0046")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_users(id, username, password_hash) "
                "VALUES (1, 'u', 'x')"))
            conn.execute(text(
                "INSERT INTO mockplat_projects(id, code, name, owner_id) "
                "VALUES (1, 'p1', 'p1', 1)"))
            # 存量行：一条接口请求（真正会用到这些列的），一条数据库查询（用不到）
            for oid, otype, url in ((9101, "http_request", "https://x/api"),
                                    (9102, "db_query", None)):
                # 正文走绑定参数而不是字面量：JSON 里的冒号会被 text() 当成
                # 绑定参数前缀（`:1`），直接写字面量会报「value is required」
                conn.execute(text(
                    "INSERT INTO mockplat_bank_operations"
                    "(id, project_id, name, op_type, http_method, http_url, "
                    " http_body, timeout_ms, max_rows, is_write) "
                    "VALUES (:i, 1, :n, :t, 'POST', :u, :b, "
                    "5000, 100, 0)"),
                    {"i": oid, "n": f"op{oid}", "t": otype, "u": url,
                     "b": '{"a":1}'})
        engine.dispose()

        # ---- upgrade 到 0047 ----
        command.upgrade(cfg, "0047")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0047"
            cols = {r[0]: (r[1], r[2], r[3]) for r in conn.execute(text(
                "SELECT column_name, column_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = :db "
                "AND table_name = 'mockplat_bank_operations'"), {"db": db}).all()}
        engine.dispose()
        want = {
            "http_body_format": ("varchar(16)", "YES", None),
            "http_raw_type": ("varchar(8)", "YES", None),
            # JSON 列在 information_schema 里报成 json 类型
            "http_urlencoded": ("json", "YES", None),
            "http_form_data": ("json", "YES", None),
            "http_body_asset_id": ("int", "YES", None),
        }
        for name, (ctype, nullable, default) in want.items():
            assert name in cols, f"0047 upgrade 后缺列 {name}"
            got = cols[name]
            assert got[0].lower() == ctype, f"{name} 列类型错：{got[0]}"
            assert got[1] == "YES", f"{name} 可空性没断：{got}"
            assert got[2] is None, (
                f"{name} 不该有默认值 —— 任何默认值都是替存量行做决定：{got[2]!r}")

        # 存量行必须全 NULL（NULL = 改造前的 raw），一条都不能被替成具体格式
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            vals = {r[0]: tuple(r[1:]) for r in conn.execute(text(
                "SELECT id, http_body_format, http_raw_type, http_urlencoded, "
                "http_form_data, http_body_asset_id "
                "FROM mockplat_bank_operations")).all()}
            neighbours = {r[0]: tuple(r[1:]) for r in conn.execute(text(
                "SELECT id, http_method, http_url, http_body, capture_rules "
                "FROM mockplat_bank_operations")).all()}
        engine.dispose()
        assert vals == {9101: (None,) * 5, 9102: (None,) * 5}, (
            f"存量行没拿到 NULL（=改造前形态）：{vals}")
        # 同表邻列逐字未动 —— 一条只 ADD COLUMN 的迁移不该碰它们
        assert neighbours[9101] == ("POST", "https://x/api", '{"a":1}', None), (
            f"邻列被动过：{neighbours}")

        # ---- 五种格式都写得进去 ----
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            for oid, fmt in ((9101, "binary"), (9102, "form_data")):
                conn.execute(text(
                    "UPDATE mockplat_bank_operations SET http_body_format = :f, "
                    "http_body_asset_id = 12, http_raw_type = 'xml' "
                    "WHERE id = :i"), {"f": fmt, "i": oid})
            got = dict(conn.execute(text(
                "SELECT id, http_body_format FROM mockplat_bank_operations")).all())
        engine.dispose()
        assert got == {9101: "binary", 9102: "form_data"}, (
            f"格式值写不进去：{got}")
        # 'form_data' 是五个取值里最长的（9 字符），VARCHAR(16) 必须放得下
        assert len("form_data") == 9

        # ---- downgrade：五列消失、版本回退、同表邻列不动 ----
        command.downgrade(cfg, "0046")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0046"
            left = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.columns "
                "WHERE table_schema = :db "
                "AND table_name = 'mockplat_bank_operations' "
                "AND column_name IN ('http_body_format', 'http_raw_type', "
                "'http_urlencoded', 'http_form_data', 'http_body_asset_id')"),
                {"db": db}).scalar()
            after = {r[0]: tuple(r[1:]) for r in conn.execute(text(
                "SELECT id, http_method, http_url, http_body "
                "FROM mockplat_bank_operations")).all()}
        engine.dispose()
        assert left == 0, "downgrade 后列还在（丢配置但看不出）"
        # 回落成 raw 是安全且明确的语义：正文还在，只是不再带格式
        assert after[9101] == ("POST", "https://x/api", '{"a":1}'), (
            f"downgrade 动到了正文：{after}")

        # ---- 再 upgrade 回来：可反复执行 ----
        command.upgrade(cfg, "0047")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            again = {r[0]: tuple(r[1:]) for r in conn.execute(text(
                "SELECT id, http_body_format, http_raw_type, http_urlencoded, "
                "http_form_data, http_body_asset_id "
                "FROM mockplat_bank_operations")).all()}
        engine.dispose()
        assert again == {9101: (None,) * 5, 9102: (None,) * 5}, (
            f"回滚后再升级，存量行应重新是 NULL：{again}")
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0048_drops_http_body_asset_id_mysql():
    """0048：删掉 binary 专用的 asset 列（binary 格式已整块取消）。

    临时库 mockapi_0048tmp，不碰开发/生产库（AGENTS.md）。

    ## 为什么必须断 downgrade

    downgrade 是 ADD COLUMN。一条把列加回来却漏了「可空、无默认值」的 downgrade
    同样能跑完，而列还在但形态不对；更要紧的是加索引——本列刻意**不建索引**
    （0047 的 docstring 写了理由：没有按资产反查的查询，白付写入成本）。

    ## 为什么断「格式取值已退回四种」

    列删了但 schema 的 Literal 还留着 'binary' 的话，用户能存进一个执行端不认的
    格式。这条断的是列与取值域一起退。
    """
    db = "mockapi_0048tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)

        command.upgrade(cfg, "0048")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0048"
            cols = {r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = :db "
                "AND table_name = 'mockplat_bank_operations'"), {"db": db}).all()}
        engine.dispose()
        assert "http_body_asset_id" not in cols, "0048 upgrade 后列还在"
        # 0047 加的五列里，另外四个必须还在（只删 binary 那一根）
        for name in ("http_body_format", "http_raw_type",
                     "http_urlencoded", "http_form_data"):
            assert name in cols, f"误删了 {name}"

        # ---- downgrade：列回来，且可空、无默认值、无索引 ----
        command.downgrade(cfg, "0047")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0047"
            col = conn.execute(text(
                "SELECT column_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = :db "
                "AND table_name = 'mockplat_bank_operations' "
                "AND column_name = 'http_body_asset_id'"), {"db": db}).first()
            idx = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.statistics "
                "WHERE table_schema = :db "
                "AND table_name = 'mockplat_bank_operations' "
                "AND column_name = 'http_body_asset_id'"), {"db": db}).scalar()
        engine.dispose()
        assert col is not None, "downgrade 后列没回来"
        assert col[0].lower() == "int", f"列类型错：{col[0]}"
        assert col[1] == "YES", f"可空性没断：{col}"
        assert col[2] is None, f"不该有默认值：{col[2]!r}"
        assert idx == 0, f"不该有索引（白付写入成本）：{idx} 个"
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0053_upstream_snapshots_reversible_mysql():
    """0053：上游快照表 + request_logs.upstream_refs，upgrade→downgrade→upgrade 可逆。

    临时库 mockapi_0053tmp，不碰开发/生产库（AGENTS.md）。

    断四件事（缺一条，迁移写错都能绿）：
    - 表存在、`updated_at` 是 **DATETIME(6)**：秒精度下同秒多次调用"最近一次"
      会取到最旧一条（对抗审计 S-3 实测）；
    - 唯一键与 5 条查询索引存在：少一条，无 session 回落路径就退化成
      "全项目扫描 + filesort"（审计 S-2 EXPLAIN 实测）；
    - `request_logs.upstream_refs` 是 JSON 列；
    - downgrade 到 0052 后**表与列都消失**——DROP 打错表名不会报错，只会静默
      留表，所以只测 upgrade 是测不出可逆性的。
    """
    db = "mockapi_0053tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        command.upgrade(cfg, "0053")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            prec = conn.execute(text(
                "SELECT DATETIME_PRECISION FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='mockplat_upstream_snapshots' "
                "AND COLUMN_NAME='updated_at'"), {"db": db}).scalar_one()
            indexes = {r[0] for r in conn.execute(text(
                "SELECT DISTINCT INDEX_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='mockplat_upstream_snapshots'"),
                {"db": db})}
            log_col = conn.execute(text(
                "SELECT DATA_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='mockplat_request_logs' "
                "AND COLUMN_NAME='upstream_refs'"), {"db": db}).scalar_one()
            coll = conn.execute(text(
                "SELECT COLLATION_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='mockplat_upstream_snapshots' "
                "AND COLUMN_NAME='session_key'"), {"db": db}).scalar_one()
        engine.dispose()

        assert int(prec) == 6, f"updated_at 精度 {prec}，期望微秒（6）"
        expected = {
            "uq_upstream_snapshots_scope",
            "ix_upstream_snapshots_lookup_api",
            "ix_upstream_snapshots_lookup_example",
            "ix_upstream_snapshots_lookup_api_nosession",
            "ix_upstream_snapshots_lookup_example_nosession",
            "ix_upstream_snapshots_cleanup",
            "ix_upstream_snapshots_api_id",
            "ix_upstream_snapshots_example_id",
        }
        assert expected <= indexes, f"缺索引：{sorted(expected - indexes)}"
        assert str(log_col).lower() == "json", log_col
        # 会话值区分大小写（审计 G-1）：库默认 unicode_ci 会把 ABC/abc 合并
        assert coll == "utf8mb4_bin", coll

        # ---- downgrade：表与列都要消失 ----
        command.downgrade(cfg, "0052")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            tables = {r[0] for r in conn.execute(text("SHOW TABLES"))}
            leftover = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='mockplat_request_logs' "
                "AND COLUMN_NAME='upstream_refs'"), {"db": db}).scalar_one()
        engine.dispose()
        assert "mockplat_upstream_snapshots" not in tables, "downgrade 没删表"
        assert leftover == 0, "downgrade 没删 request_logs.upstream_refs 列"

        # ---- 再 upgrade：可逆性闭环 ----
        command.upgrade(cfg, "0053")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            tables = {r[0] for r in conn.execute(text("SHOW TABLES"))}
        engine.dispose()
        assert "mockplat_upstream_snapshots" in tables, "再 upgrade 后表没回来"
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_0054_upstream_refs_columns_reversible_mysql():
    """0054：api_examples / bank_operations 加 upstream_refs 列并可逆。

    临时库 mockapi_0054tmp。断 upgrade 后两列存在、downgrade 后消失；
    回填逻辑在迁移里 best-effort（此处只验结构可逆，不验回填内容）。
    """
    db = "mockapi_0054tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    try:
        cfg = _make_alembic_cfg(async_url)
        # 先在 0053 造存量行（含 >1MB 模板末尾引用 / >64KB SQL 末尾引用），
        # 验证 0054 回填用**全量扫描**、不会写残缺结果。
        command.upgrade(cfg, "0053")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_users(id, username, password_hash) "
                "VALUES (1, 'u', 'x')"))
            conn.execute(text(
                "INSERT INTO mockplat_projects(id, code, name, owner_id) "
                "VALUES (1, 'p1', 'p1', 1)"))
            conn.execute(text(
                "INSERT INTO mockplat_apis(id, project_id, method, path) "
                "VALUES (1, 1, 'GET', '/a')"))
            big_body = '{"pad": "' + "x" * 1_200_000 + '", "v": "${upstream.api[12].body.x}"}'
            conn.execute(text(
                "INSERT INTO mockplat_api_examples(id, api_id, name, response_body) "
                "VALUES (1, 1, 'e', :b)"), {"b": big_body})
            big_sql = "SELECT 1 WHERE a = 1 -- " + "x" * 70_000 + "\nAND b = :upstream.api.9.body.x"
            conn.execute(text(
                "INSERT INTO mockplat_bank_operations(id, project_id, name, op_type, sql_text) "
                "VALUES (1, 1, 'op', 'db_query', :s)"), {"s": big_sql})
        engine.dispose()
        command.upgrade(cfg, "0054")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            refs = conn.execute(text(
                "SELECT upstream_refs FROM mockplat_api_examples WHERE id=1"
            )).scalar_one()
            op_refs = conn.execute(text(
                "SELECT upstream_refs FROM mockplat_bank_operations WHERE id=1"
            )).scalar_one()
        engine.dispose()
        assert refs and '"id": 12' in refs, refs
        assert op_refs and '"id": 9' in op_refs, op_refs

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            cols = {
                (r[0], r[1]) for r in conn.execute(text(
                    "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=:db AND COLUMN_NAME='upstream_refs'"
                ), {"db": db})
            }
            ver = conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar()
        engine.dispose()
        assert ("mockplat_api_examples", "upstream_refs") in cols, cols
        assert ("mockplat_bank_operations", "upstream_refs") in cols, cols
        assert ver == "0054", ver

        command.downgrade(cfg, "0053")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            cols = {
                (r[0], r[1]) for r in conn.execute(text(
                    "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=:db AND COLUMN_NAME='upstream_refs'"
                ), {"db": db})
            }
            ver = conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar()
        engine.dispose()
        assert ("mockplat_api_examples", "upstream_refs") not in cols
        assert ("mockplat_bank_operations", "upstream_refs") not in cols
        assert ("mockplat_request_logs", "upstream_refs") in cols
        assert ver == "0053", ver
    finally:
        _restore_db_url(old_url)
        _run(_drop_mysql_db(db))


def test_migration_0056_request_logs_partitioned():
    """0056：created_at 回填+NOT NULL、复合主键、月分区、example_id 索引，可逆。

    临时库 mockapi_0056tmp。先升到 0055（此时迁移链里 created_at 已是 NOT NULL，
    但 schema.sql 历史版本可空），手动改回 NULL 并插入 NULL 行，模拟「存量库/
    历史 DDL」两种来源，再升 0056，确认回填、主键、分区与索引。
    """
    db = "mockapi_0056tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0055")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            # 模拟历史可空列 + NULL 存量
            conn.execute(text(
                "ALTER TABLE mockplat_request_logs "
                "MODIFY created_at DATETIME NULL DEFAULT CURRENT_TIMESTAMP"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_request_logs "
                "(project_id, request_path, response_status, created_at) VALUES "
                "(1, '/old-null', 200, NULL),"
                "(1, '/old-2026', 200, '2026-10-01 12:00:00')"
            ))
            # 模拟存量库/历史 schema.sql 已建好三个单列索引（生产升级时真实
            # 踩过 1061 Duplicate key name）；0056 必须幂等，不能重复建。
            for name, col in (
                ("ix_mockplat_request_logs_project_id", "project_id"),
                ("ix_mockplat_request_logs_api_id", "api_id"),
                ("ix_mockplat_request_logs_created_at", "created_at"),
            ):
                conn.execute(text(
                    f"CREATE INDEX {name} ON mockplat_request_logs ({col})"
                ))

        command.upgrade(cfg, "head")

        with engine.begin() as conn:
            col = conn.execute(text(
                "SELECT IS_NULLABLE, COLUMN_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND COLUMN_NAME='created_at'"
            )).mappings().one()
            assert col["IS_NULLABLE"] == "NO", dict(col)
            assert col["COLUMN_TYPE"] == "datetime(6)", dict(col)

            pk = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND CONSTRAINT_NAME='PRIMARY' ORDER BY ORDINAL_POSITION"
            )).scalars().all()
            assert pk == ["id", "created_at"], pk

            idx = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND INDEX_NAME='ix_mockplat_request_logs_example_id'"
            )).scalar_one()
            assert idx >= 1

            parts = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.PARTITIONS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND PARTITION_NAME IS NOT NULL"
            )).scalar_one()
            assert parts == 49, parts

            nulls = conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_request_logs WHERE created_at IS NULL"
            )).scalar_one()
            assert nulls == 0

            total = conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_request_logs"
            )).scalar_one()
            assert total == 2

            # 分区裁剪：< cutoff 只扫 2026-10 之前的分区，不扫未来分区
            plan = conn.execute(text(
                "EXPLAIN SELECT * FROM mockplat_request_logs "
                "WHERE created_at < '2026-10-01'"
            )).mappings().all()
            used = plan[0]["partitions"] or ""
            assert "p202610" not in used, used
            assert "p202501" in used, used

        command.downgrade(cfg, "0055")
        with engine.begin() as conn:
            col = conn.execute(text(
                "SELECT IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND COLUMN_NAME='created_at'"
            )).scalar_one()
            assert col == "YES"
            pk = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND CONSTRAINT_NAME='PRIMARY' ORDER BY ORDINAL_POSITION"
            )).scalars().all()
            assert pk == ["id"], pk
            parts = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.PARTITIONS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND PARTITION_NAME IS NOT NULL"
            )).scalar_one()
            assert parts == 0
            total = conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_request_logs"
            )).scalar_one()
            assert total == 2, "downgrade 不应丢数据"
            kept = conn.execute(text(
                "SELECT DISTINCT INDEX_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_request_logs' "
                "AND INDEX_NAME IN ('ix_mockplat_request_logs_project_id',"
                "'ix_mockplat_request_logs_api_id','ix_mockplat_request_logs_created_at')"
            )).scalars().all()
            assert len(kept) == 3, kept  # 存量索引不能被降级误删

        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)


def test_migration_0057_scenario_fault_state():
    """0057：场景/故障/状态列与 mockplat_counters，可逆且默认值正确。"""
    db = "mockapi_0057tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0056")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_users (username, password_hash) VALUES ('u', 'x')"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_projects (code, name, owner_id) "
                "VALUES ('p', 'p', 1)"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_apis (project_id, method, path) VALUES (1, 'GET', '/x')"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_api_examples (api_id, name, status_code) "
                "VALUES (1, 'old', 200)"
            ))

        command.upgrade(cfg, "0057")
        with engine.begin() as conn:
            header = conn.execute(text(
                "SELECT COLUMN_DEFAULT, IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_projects' "
                "AND COLUMN_NAME='scenario_header'"
            )).mappings().one()
            assert header["COLUMN_DEFAULT"] == "X-Mock-Scenario", dict(header)
            assert header["IS_NULLABLE"] == "NO"

            fault = conn.execute(text(
                "SELECT COLUMN_DEFAULT, IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_api_examples' "
                "AND COLUMN_NAME='fault_type'"
            )).mappings().one()
            assert fault["COLUMN_DEFAULT"] == "none", dict(fault)
            assert fault["IS_NULLABLE"] == "NO"

            old = conn.execute(text(
                "SELECT scenario, fault_type FROM mockplat_api_examples WHERE id=1"
            )).mappings().one()
            assert old["scenario"] is None
            assert old["fault_type"] == "none"

            pk = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_counters' "
                "AND CONSTRAINT_NAME='PRIMARY' ORDER BY ORDINAL_POSITION"
            )).scalars().all()
            assert pk == ["project_id", "scenario", "name"], pk

        command.downgrade(cfg, "0056")
        with engine.begin() as conn:
            tables = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_counters'"
            )).scalar_one()
            assert tables == 0
            cols = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_api_examples' "
                "AND COLUMN_NAME IN ('scenario','fault_type','fault_config','state_ops')"
            )).scalar_one()
            assert cols == 0

        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)


def test_migration_0058_example_assertions():
    """0058：断言 / 校验请求 JSON 列，可逆。"""
    db = "mockapi_0058tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0057")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_users (username, password_hash) VALUES ('u', 'x')"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_projects (code, name, owner_id) VALUES ('p', 'p', 1)"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_apis (project_id, method, path) VALUES (1, 'GET', '/x')"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_api_examples (api_id, name, status_code) "
                "VALUES (1, 'old', 200)"
            ))
        command.upgrade(cfg, "0058")
        with engine.begin() as conn:
            cols = conn.execute(text(
                "SELECT COLUMN_NAME, IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_api_examples' "
                "AND COLUMN_NAME IN ('assertions','test_request') ORDER BY COLUMN_NAME"
            )).mappings().all()
            assert [c["COLUMN_NAME"] for c in cols] == ["assertions", "test_request"], cols
            assert all(c["IS_NULLABLE"] == "YES" for c in cols), cols
            old = conn.execute(text(
                "SELECT assertions, test_request FROM mockplat_api_examples WHERE id=1"
            )).mappings().one()
            assert old["assertions"] is None and old["test_request"] is None
        command.downgrade(cfg, "0057")
        with engine.begin() as conn:
            cols = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_api_examples' "
                "AND COLUMN_NAME IN ('assertions','test_request')"
            )).scalar_one()
            assert cols == 0
        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)


def test_migration_0059_fallback_upstream():
    """0059：透传配置/录制标记，可逆。"""
    db = "mockapi_0059tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0058")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mockplat_users (username, password_hash) VALUES ('u', 'x')"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_projects (code, name, owner_id) VALUES ('p', 'p', 1)"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_apis (project_id, method, path) VALUES (1, 'GET', '/x')"
            ))
            conn.execute(text(
                "INSERT INTO mockplat_api_examples (api_id, name, status_code) "
                "VALUES (1, 'old', 200)"
            ))
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            pcols = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_projects' "
                "AND COLUMN_NAME IN ('fallback_upstream','record_misses')"
            )).scalars().all()
            assert set(pcols) == {"fallback_upstream", "record_misses"}, pcols
            rec = conn.execute(text(
                "SELECT is_recorded FROM mockplat_api_examples WHERE id=1"
            )).scalar_one()
            assert rec == 0
        command.downgrade(cfg, "0058")
        with engine.begin() as conn:
            count = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_projects' "
                "AND COLUMN_NAME IN ('fallback_upstream','record_misses')"
            )).scalar_one()
            assert count == 0
            count = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_api_examples' "
                "AND COLUMN_NAME='is_recorded'"
            )).scalar_one()
            assert count == 0
        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)


def test_migration_0060_ai_usage():
    """0060：AI 用量表与单价列，可逆。"""
    db = "mockapi_0060tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0059")
        command.upgrade(cfg, "head")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            cols = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_ai_configs' "
                "AND COLUMN_NAME IN ('input_price_per_1m','output_price_per_1m')"
            )).scalars().all()
            assert set(cols) == {"input_price_per_1m", "output_price_per_1m"}, cols
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_ai_usage'"
            )).scalar_one() == 1
        command.downgrade(cfg, "0059")
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_ai_usage'"
            )).scalar_one() == 0
            cols = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_ai_configs' "
                "AND COLUMN_NAME IN ('input_price_per_1m','output_price_per_1m')"
            )).scalars().all()
            assert cols == []
        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)


def test_migration_0061_comments():
    db = "mockapi_0061tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0060")
        command.upgrade(cfg, "head")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_comments'"
            )).scalar_one() == 1
        command.downgrade(cfg, "0060")
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_comments'"
            )).scalar_one() == 0
        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)


def test_migration_0062_webhooks():
    db = "mockapi_0062tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        command.upgrade(cfg, "0061")
        command.upgrade(cfg, "0062")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_webhooks'"
            )).scalar_one() == 1
        command.downgrade(cfg, "0061")
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_webhooks'"
            )).scalar_one() == 0
        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)


def test_migration_0063_to_0065_drop_features_reversible():
    """0063-0065：场景/故障/断言/Webhook 从最终 schema 移除，降级可恢复。"""
    db = "mockapi_0065tmp"
    _run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    engine = create_engine(sync_url)

    def _feature_columns(conn):
        rows = conn.execute(text(
            "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND ("
            " (TABLE_NAME='mockplat_projects' AND COLUMN_NAME IN ('active_scenario','scenario_header'))"
            " OR (TABLE_NAME='mockplat_api_examples' AND COLUMN_NAME IN "
            "     ('scenario','fault_type','fault_config','state_ops','assertions','test_request'))"
            ") ORDER BY TABLE_NAME, COLUMN_NAME"
        )).mappings().all()
        return {(r["TABLE_NAME"], r["COLUMN_NAME"]) for r in rows}

    def _feature_tables(conn):
        return {
            r[0] for r in conn.execute(text(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
                "('mockplat_counters','mockplat_webhooks')"
            )).all()
        }

    try:
        command.upgrade(cfg, "0062")
        with engine.begin() as conn:
            assert len(_feature_columns(conn)) == 8
            assert _feature_tables(conn) == {"mockplat_counters", "mockplat_webhooks"}

        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            assert _feature_columns(conn) == set()
            assert _feature_tables(conn) == set()

        command.downgrade(cfg, "0062")
        with engine.begin() as conn:
            assert len(_feature_columns(conn)) == 8
            assert _feature_tables(conn) == {"mockplat_counters", "mockplat_webhooks"}

        command.upgrade(cfg, "head")
        engine.dispose()
    finally:
        _set_async_db_url(old_url)
