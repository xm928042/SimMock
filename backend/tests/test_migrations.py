"""Alembic 迁移回归测试。

目的：防止"模型与迁移脚本字段定义漂移"。conftest 默认用
``Base.metadata.create_all`` 建表，会跳过 alembic 脚本里的真实 DDL，因此
曾经发生过：模型里 ``id`` 用 ``BigInteger().with_variant(SQLITE_INTEGER, "sqlite")``
能在 SQLite 上拿到 rowid 自增，迁移脚本里却写的是裸 ``sa.BigInteger``，
导致生产/联调环境跑迁移建出的 ``mockplat_request_logs.id`` 不是 rowid 别名，
第一次 INSERT 就触发 ``NOT NULL constraint failed: mockplat_request_logs.id``。

本测试用临时文件 SQLite 执行真实 alembic 升级，然后插一条日志，断言
主键能自增。任何破坏该不变性的迁移修改都会让本测试立即变红。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text


REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_alembic_cfg(db_url: str) -> Config:
    """生成一个临时 alembic Config，sqlalchemy.url 指向给定 db。"""
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    # 同步连接串：alembic env.py 用的是 ``async_engine_from_config``，会自己
    # 处理 aiosqlite；这里覆盖 url 让升级跑在我们的临时库上。
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_alembic_upgrade_head_creates_autoincrement_pk_for_mockplat_request_logs():
    """alembic upgrade head 后，mockplat_request_logs.id 必须是可自增主键。

    这条测试同时验证两件事：
      1. 全套迁移可以从 0 一路跑到 head
      2. SQLite 下 ``mockplat_request_logs.id`` 是 rowid 别名（INTEGER PRIMARY KEY）
         所以 INSERT 不带 id 也不会触发 NOT NULL 约束。
    """
    # 用独立临时文件 SQLite，避免影响开发库
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "mig_test.db"
        # alembic env.py 需要 aiosqlite，但同时我们读取 MOCKAPI_DB_URL
        # 被 conftest 设成了 ``sqlite+aiosqlite:///:memory:``；alembic 内部
        # 走 async_engine_from_config 时取的是 alembic.ini 的 sqlalchemy.url，
        # 这里我们直接覆盖。
        async_url = f"sqlite+aiosqlite:///{db_path}"
        # alembic env.py 显式 ``config.set_main_option(... get_settings().db_url)``
        # 覆盖了我们传入的 url，所以这里同时通过环境变量改 settings。
        # 但 get_settings 是 lru_cache，已经被 conftest 缓存过；这里只能
        # monkey-patch 后清缓存：
        from app.config import get_settings
        old_url = os.environ.get("MOCKAPI_DB_URL")
        os.environ["MOCKAPI_DB_URL"] = async_url
        get_settings.cache_clear()  # type: ignore[attr-defined]
        try:
            cfg = _make_alembic_cfg(async_url)
            command.upgrade(cfg, "head")

            # 用同步连接验证 schema 与 INSERT 行为
            sync_url = f"sqlite:///{db_path}"
            engine = create_engine(sync_url)
            with engine.begin() as conn:
                # PRAGMA 校验 id 列类型 == INTEGER（rowid 别名条件）
                info = conn.execute(text("PRAGMA table_info(mockplat_request_logs)")).fetchall()
                id_col = next(row for row in info if row[1] == "id")
                # row: (cid, name, type, notnull, dflt_value, pk)
                assert id_col[2].upper() == "INTEGER", (
                    "mockplat_request_logs.id 在 SQLite 上必须是 INTEGER（rowid 别名），"
                    f"当前是 {id_col[2]}；BIGINT 会导致 NOT NULL 自增失败。"
                )
                assert id_col[5] == 1, "id 列必须是主键"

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
        finally:
            # 恢复环境，避免污染后续测试
            if old_url is None:
                os.environ.pop("MOCKAPI_DB_URL", None)
            else:
                os.environ["MOCKAPI_DB_URL"] = old_url
            get_settings.cache_clear()  # type: ignore[attr-defined]
