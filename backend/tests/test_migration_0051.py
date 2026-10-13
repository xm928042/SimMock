"""0051 双库行为：SQLite 整表重建 + 捕获快照表退役。

**为什么每条 SQLite 用例都先造存量行**：spec §4.1/v3.3 的实证结论是
``ALTER TABLE ADD`` 一个 STORED 生成列只在**空表**上可行，有行时直接报错，
``batch_alter_table`` 拷贝 generated 列被 SQLite 拒——两条捷径都实测封死，
只能整表重建。空库验证曾让整张迁移处方全错，所以这里建完旧形状库后必须
INSERT 再 upgrade：「迁移能跑完」不算通过。

覆盖的两条旧库路径（brief Step 3 要求）：
- **迁移链建出来的**（``upgrade 0042`` 再插行）：SQLite 侧 0014 跳过建唯一
  约束，所以这张旧表**没有** ``uq_bank_variables_project_name``；
- **downgrade 重建出来的**（含旧唯一约束 + 有行）：再 upgrade 回去，
  证明「带约束的旧表」也能整表重建（test_sqlite_upgrade_after_downgrade）。

MySQL 侧同结构一条（函数名带 mysql，用 `-k mysql` 筛）；CI 的 MySQL job 是 ``if: false``
（ci.yml:27-32），双库 DoD 靠本地实跑（spec §11）。本机（2026-10-13）
127.0.0.1:13306 不可达，该用例由 ``_skip_if_no_mysql`` **skip** —— skip
只代表「未实跑」，不代表「验过」，实跑命令见该用例的 docstring。
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import _sqlite_tables_present

REPO_ROOT = Path(__file__).resolve().parents[1]

_SNAP_TBL = "mockplat_bank_operation_capture_cache"
_VAR_TBL = "mockplat_bank_variables"
# 与 models/bank_variable.py 的 __table_args__ 逐字同构（Task 1 reviewer 的
# Cannot-verify 项：迁移建错一个字符，SQLite 就静默建出另一套约束）。
_MODEL_COLS = [
    "id", "project_id", "name", "value", "scope",
    "api_id", "api_key", "source", "description",
    "created_at", "updated_at",
]


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def alembic_cfg() -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    return cfg


@pytest_asyncio.fixture
async def sqlite_file_engine(tmp_path):
    """文件型 SQLite 异步引擎，并把 MOCKAPI_DB_URL 指过去。

    必须是文件库：alembic 在自己的连接上跑迁移，``:memory:`` 每个连接一个库，
    迁移建的表在测试连接上根本看不见（test_bank.py:618 的同款理由）。

    还必须切环境变量：alembic 的 env.py 第 24 行
    ``config.set_main_option("sqlalchemy.url", get_settings().db_url)``
    无条件覆盖 cfg 里的 url，所以传给 alembic 的 url 是死路，活的通道只有
    ``get_settings()`` 读的这个环境变量（test_migrations.py:76-78 同款做法）。
    """
    db_path = tmp_path / "mig0051.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    old = os.environ.get("MOCKAPI_DB_URL")
    os.environ["MOCKAPI_DB_URL"] = url
    from app.config import get_settings

    get_settings.cache_clear()
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        if old is None:
            os.environ.pop("MOCKAPI_DB_URL", None)
        else:
            os.environ["MOCKAPI_DB_URL"] = old
        get_settings.cache_clear()


async def _run(cfg: Config, engine, action: str, rev: str) -> None:
    """跑一步 alembic。``engine`` 只为可读性带着，见 fixture 里的说明。"""
    await asyncio.to_thread(getattr(command, action), cfg, rev)


def _sync_url(engine) -> str:
    """异步 URL 换同步驱动（0033 的 SQLite 补丁要同步引擎）。"""
    return engine.url.render_as_string(hide_password=False).replace(
        "+aiosqlite", "")


async def _upgrade_to_old_shape(cfg, engine) -> None:
    """把库搬到 0042 的旧形状（0011 建表 + 0037 加 source 的列集）。

    必须先停在 0032 再打补丁：0033 原版在 SQLite 下是裸
    ``ALTER TABLE ... ALTER COLUMN``（near "ALTER" 语法错误），历史文件已
    冻结不改，test_migrations.py:83-90 的同款做法是等效置可空后继续升。
    """
    from tests.test_migrations import _sqlite_batch_nullable

    await _run(cfg, engine, "upgrade", "0032")
    _sqlite_batch_nullable(_sync_url(engine), "mockplat_audit_logs",
                           "project_id")
    await _run(cfg, engine, "upgrade", "0042")


async def _upgrade_to_head(cfg, engine) -> None:
    """从空库一路升到 head（SQLite 侧要先绕 0033 的裸 ALTER COLUMN）。"""
    from tests.test_migrations import _sqlite_batch_nullable

    await _run(cfg, engine, "upgrade", "0032")
    _sqlite_batch_nullable(_sync_url(engine), "mockplat_audit_logs",
                           "project_id")
    await _run(cfg, engine, "upgrade", "head")


async def _tables_present(engine, tables: list[str]) -> bool:
    """表是否都在。复用 conftest 的判据，它收连接、这里收引擎，包一层。"""
    async with engine.connect() as conn:
        return await _sqlite_tables_present(conn, tables)


async def _cols(engine, table: str) -> list[tuple]:
    """按物理顺序取 (列名, hidden 标志)。

    必须用 ``table_xinfo`` 而不是 ``table_info``：实测 SQLite 3.45 的
    ``table_info`` **不列生成列**（hidden=3 的 STORED 列整行消失），
    用它会得出「api_key 没建上」的假结论。
    """
    async with engine.connect() as conn:
        rows = (
            await conn.execute(text(f"PRAGMA table_xinfo({table})"))
        ).fetchall()
    return [(r[1], r[6]) for r in rows]


async def _scalar(engine, sql: str) -> object:
    async with engine.connect() as conn:
        return (await conn.execute(text(sql))).scalar()


def _skip_if_no_mysql() -> None:
    """本机没有可达的 MySQL 就 skip，别让环境缺失长成测试失败。

    ``pytest.skip`` 而不是让 ``aiomysql.connect`` 抛
    ``OperationalError(2003)``：失败会让「迁移写错了」和「本机没起 MySQL」
    共用同一个红色信号，而后者不是代码回归。spec §11 的双库 DoD 靠本地
    实跑，没有 MySQL 的机器上 skip 才是诚实的中间态。

    探活用 socket 直连（host/port 与 test_migrations 的 _recreate_mysql_db
    同源，读同一组环境变量），不走 ORM、也不建连接：这里只问「服务在不在」。
    端口通不等于能跑（还可能缺 mockuser 授权），但那时的失败是真的代码问题。
    """
    import socket

    from tests.test_migrations import MYSQL_HOST, MYSQL_PORT

    try:
        with socket.create_connection((MYSQL_HOST, MYSQL_PORT), timeout=3):
            pass
    except OSError as exc:
        pytest.skip(
            f"本机 MySQL 不可达（{MYSQL_HOST}:{MYSQL_PORT}，{exc.__class__.__name__}）"
            f"——MySQL 侧迁移行为未实跑，需本地起 MySQL 8 后重跑，"
            f"见 docstring 里的实跑命令")


# ---------------------------------------------------------------------------
# SQLite：upgrade（有存量行）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sqlite_upgrade_with_existing_rows(alembic_cfg, sqlite_file_engine):
    """造 3 行存量（含同名不同 scope 前身）+ 旧约束库，upgrade 后：列在、
    约束换、行不丢、scope 回填。"""
    # 1) 迁移链建旧形状库：0042 之后 bank_variables 还是 0011+0037 的老列集
    #    （id/project_id/name/value/scope/source/description/created_at/updated_at），
    #    且 SQLite 侧 0014 跳过了唯一约束 —— 这正是「迁移链建出来的旧库」长相。
    await _upgrade_to_old_shape(alembic_cfg, sqlite_file_engine)
    async with sqlite_file_engine.begin() as c:
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables "
            "(project_id,name,value,scope,source) VALUES "
            "(1,'a','1','project','手动'),(1,'b','2','project','手动')"))
        await c.execute(text(
            "INSERT INTO mockplat_bank_operations (project_id,name,op_type,capture_rules) "
            "VALUES (1,'op1','http_request',:rules)"),
            {"rules": json.dumps(
                [{"var": "tk", "path": "$.tk", "scope": "bank"},
                 {"var": "uid", "path": "$.uid", "scope": "project"}],
                ensure_ascii=False)})

    await _run(alembic_cfg, sqlite_file_engine, "upgrade", "head")

    async with sqlite_file_engine.begin() as c:
        # 列齐，且 api_id 必须排在 api_key 之前（生成列按名字引用它）；
        # api_key 必须是 STORED 生成列（hidden=3），不是普通列
        cols = await _cols(sqlite_file_engine, _VAR_TBL)
        assert {n for n, _ in cols} == set(_MODEL_COLS), cols
        names = [n for n, _ in cols]
        assert names.index("api_id") < names.index("api_key"), names
        assert dict(cols)["api_key"] == 3, cols
        # 行不丢，scope 回填成 global
        rows = (await c.execute(text(
            "SELECT name, scope FROM mockplat_bank_variables ORDER BY name")
        )).fetchall()
        assert rows == [("a", "global"), ("b", "global")]
        # 生成列算出来了：api_id 全 NULL → api_key=0
        assert (await c.execute(text(
            "SELECT api_id, api_key FROM mockplat_bank_variables ORDER BY id")
        )).fetchall() == [(None, 0), (None, 0)]
        # 新约束生效：global 槽位同名再插必拒
        with pytest.raises(Exception):
            await c.execute(text(
                "INSERT INTO mockplat_bank_variables "
                "(project_id,name,value,scope,source) VALUES (1,'a','x','global','手动')"))
        # 生成列禁写（直接塞 api_key 要被数据库拒）
        with pytest.raises(Exception):
            await c.execute(text(
                "INSERT INTO mockplat_bank_variables "
                "(project_id,name,value,scope,source,api_key) VALUES (1,'z','y','global','手动',5)"))
        # scope 的 DB 层默认值换成 global 了
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables (project_id,name,value,source) "
            "VALUES (1,'d','4','手动')"))
        assert (await c.execute(text(
            "SELECT scope FROM mockplat_bank_variables WHERE name='d'")
        )).scalar() == "global"
        # 二级索引还在（整表重建最容易丢的就是它）
        idx = {r[1] for r in (await c.execute(text(
            f"PRAGMA index_list({_VAR_TBL})")
        )).fetchall()}
        assert "ix_mockplat_bank_variables_project_id" in idx
        # 约束名与列序必须逐字同构，否则 SQLite 静默建出另一套约束
        ddl = (await c.execute(text(
            "SELECT sql FROM sqlite_master WHERE name=:n"), {"n": _VAR_TBL})).scalar()
        assert "CONSTRAINT uq_bank_variables_project_api_name UNIQUE (project_id, api_key, name)" in ddl
        assert "FOREIGN KEY(api_id) REFERENCES mockplat_apis (id) ON DELETE CASCADE" in ddl
        # capture_rules 的 scope 被逐行重写
        rules = json.loads((await c.execute(text(
            "SELECT capture_rules FROM mockplat_bank_operations WHERE name='op1'")
        )).scalar())
        assert [r["scope"] for r in rules] == ["interface", "global"]
    assert not await _tables_present(sqlite_file_engine, [_SNAP_TBL])


# ---------------------------------------------------------------------------
# SQLite：downgrade 往返
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sqlite_downgrade_roundtrip(alembic_cfg, sqlite_file_engine):
    """downgrade 后：列消失、scope 回 'project'、行保留（interface 行退化为
    project=已知损失）；快照表重建**空表**（历史快照不恢复，spec §9.4）。"""
    await _upgrade_to_head(alembic_cfg, sqlite_file_engine)
    async with sqlite_file_engine.begin() as c:
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables "
            "(project_id,name,value,scope,source) VALUES "
            "(1,'a','1','global','手动'),(1,'b','2','global','手动')"))
        await c.execute(text(
            "INSERT INTO mockplat_bank_operations (project_id,name,op_type,capture_rules) "
            "VALUES (1,'op1','http_request',:rules)"),
            {"rules": json.dumps(
                [{"var": "tk", "path": "$.tk", "scope": "interface"},
                 {"var": "uid", "path": "$.uid", "scope": "global"}],
                ensure_ascii=False)})

    await _run(alembic_cfg, sqlite_file_engine, "downgrade", "0042")

    async with sqlite_file_engine.begin() as c:
        cols = {n for n, _ in await _cols(sqlite_file_engine, _VAR_TBL)}
        assert "api_id" not in cols and "api_key" not in cols, cols
        assert cols == {"id", "project_id", "name", "value", "scope", "source",
                        "description", "created_at", "updated_at"}
        rows = (await c.execute(text(
            "SELECT name, scope FROM mockplat_bank_variables ORDER BY name")
        )).fetchall()
        assert rows == [("a", "project"), ("b", "project")]
        # 旧约束回来了：global 槽位（已回 project）同名再插必拒
        with pytest.raises(Exception):
            await c.execute(text(
                "INSERT INTO mockplat_bank_variables "
                "(project_id,name,value,scope,source) VALUES (1,'a','x','project','手动')"))
        # scope 的 DB 层默认值回到 project
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables (project_id,name,value,source) "
            "VALUES (1,'d','4','手动')"))
        assert (await c.execute(text(
            "SELECT scope FROM mockplat_bank_variables WHERE name='d'")
        )).scalar() == "project"
        ddl = (await c.execute(text(
            "SELECT sql FROM sqlite_master WHERE name=:n"), {"n": _VAR_TBL})).scalar()
        assert "CONSTRAINT uq_bank_variables_project_name UNIQUE (project_id, name)" in ddl
        # capture_rules 反向重写
        rules = json.loads((await c.execute(text(
            "SELECT capture_rules FROM mockplat_bank_operations WHERE name='op1'")
        )).scalar())
        assert [r["scope"] for r in rules] == ["bank", "project"]
    assert await _tables_present(sqlite_file_engine, [_SNAP_TBL])
    # 快照表是**空表**重建，不是历史快照恢复
    assert await _scalar(sqlite_file_engine, f"SELECT COUNT(*) FROM {_SNAP_TBL}") == 0


@pytest.mark.asyncio
async def test_sqlite_downgrade_name_collision_keeps_global(
    alembic_cfg, sqlite_file_engine
):
    """同名跨 scope 共存时 downgrade 留谁：**留 global 行**（spec §9.6）。

    旧唯一约束是二元的 (project_id, name)，比新的三元严 —— 新约束下
    「global 与 interface 同名」「两个接口各自同名」都合法，回到旧约束必须
    二选一。规则定死为「同组有 global 行就只留 global 行」，没有 global
    的组留 id 最小的 interface 行（退化为 project 行，归属信息丢失 =
    已知损失）。不写这条测试，这段删行逻辑就是没人守的暗逻辑。
    """
    await _upgrade_to_head(alembic_cfg, sqlite_file_engine)
    async with sqlite_file_engine.begin() as c:
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables "
            "(project_id,name,value,scope,source) VALUES (1,'x','G','global','手动')"))
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables "
            "(project_id,name,value,scope,source,api_id) VALUES "
            "(1,'x','I1','interface','自动写入',7),(1,'x','I2','interface','自动写入',8)"))
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables "
            "(project_id,name,value,scope,source,api_id) VALUES "
            "(1,'y','ONLY_IFACE','interface','自动写入',7),(1,'y','IFACE2','interface','自动写入',9)"))

    await _run(alembic_cfg, sqlite_file_engine, "downgrade", "0042")

    async with sqlite_file_engine.begin() as c:
        rows = (await c.execute(text(
            "SELECT name, value, scope FROM mockplat_bank_variables ORDER BY name, id")
        )).fetchall()
        # x：global 行留下（值是 G），两个 interface 行丢
        # y：没有 global 行，留 id 最小的 interface 行（值 ONLY_IFACE）
        assert rows == [("x", "G", "project"), ("y", "ONLY_IFACE", "project")]


@pytest.mark.asyncio
async def test_sqlite_upgrade_after_downgrade(alembic_cfg, sqlite_file_engine):
    """downgrade 出来的「带旧唯一约束 + 有行」的库，必须还能再 upgrade。

    这是 brief Step 3 要求的第二条旧库路径：迁移链建的旧库没有唯一约束
    （SQLite 侧 0014 跳过），downgrade 重建的旧库**有**。整表重建要两条都通。
    """
    await _upgrade_to_head(alembic_cfg, sqlite_file_engine)
    async with sqlite_file_engine.begin() as c:
        await c.execute(text(
            "INSERT INTO mockplat_bank_variables "
            "(project_id,name,value,scope,source) VALUES (1,'a','1','global','手动')"))
    await _run(alembic_cfg, sqlite_file_engine, "downgrade", "0042")
    await _upgrade_to_head(alembic_cfg, sqlite_file_engine)

    async with sqlite_file_engine.begin() as c:
        cols = await _cols(sqlite_file_engine, _VAR_TBL)
        assert {n for n, _ in cols} == set(_MODEL_COLS), cols
        names = [n for n, _ in cols]
        assert names.index("api_id") < names.index("api_key"), names
        assert (await c.execute(text(
            "SELECT name, scope, api_key FROM mockplat_bank_variables")
        )).fetchall() == [("a", "global", 0)]
        ddl = (await c.execute(text(
            "SELECT sql FROM sqlite_master WHERE name=:n"), {"n": _VAR_TBL})).scalar()
        assert "uq_bank_variables_project_api_name" in ddl
    assert not await _tables_present(sqlite_file_engine, [_SNAP_TBL])


# ---------------------------------------------------------------------------
# MySQL：同结构一条（本地实跑，CI 的 MySQL job 是 if: false）
# ---------------------------------------------------------------------------


# 不加 @pytest.mark.mysql：mark 在 import 期求值，注册它要动全项目共享的
# pyproject.toml [tool.pytest.ini_options] markers（别的会话的地盘）。筛选
# 走函数名（-k mysql 即可），隔离走函数体第一行的 _skip_if_no_mysql()。
def test_mysql_upgrade_downgrade_with_existing_rows():
    """MySQL 侧 add_column 路线（不整表重建）+ 生成列 + 三元唯一约束 + FK。

    与 SQLite 分支同结构断言：列在、生成列算得出值、约束名与列序同构、
    FK 在、scope 回填、capture_rules 重写、快照表 DROP；downgrade 全反向。
    临时库 mockapi_0051tmp，不碰开发/生产库。

    ⚠️ **MySQL 侧需本地实跑验证，本机无 MySQL 时本用例 skip（不是 pass）**：
    skip 只代表「没验」，不代表「验过」。本机（2026-10-13）127.0.0.1:13306
    连不上，所以这条**未实跑**。实跑命令（需本地起 MySQL 8 on 13306，
    且 scripts/prepare_test_dbs.sh 已授权 mockuser）：

        cd backend && MOCKAPI_MYSQL_ROOT_PASSWORD=<pwd> \
          .venv/bin/python -m pytest tests/test_migration_0051.py -q -k mysql

    CI 的 MySQL job 是 ``if: false``（ci.yml:27-32），双库 DoD 靠本地实跑
    （spec §11）——没有 MySQL 的机器上，这条用例的 skip 是唯一正确状态。
    """
    _skip_if_no_mysql()
    from tests.test_migrations import (
        _drop_mysql_db,
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
        _recreate_mysql_db,
        _restore_db_url,
        _set_async_db_url,
    )

    db = "mockapi_0051tmp"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    _precreate_system_settings_mysql(sync_url)
    old_url = _set_async_db_url(async_url)
    cfg = _make_alembic_cfg(async_url)
    try:
        # 与 SQLite 侧同构：先搬到 0051 之前的旧形状再造存量行，再升到 head
        command.upgrade(cfg, "0042")
        _seed_mysql(sync_url)
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        with engine.begin() as conn:
            cols = [r[0] for r in conn.execute(
                text("SHOW COLUMNS FROM mockplat_bank_variables")).fetchall()]
            for name in ("api_id", "api_key"):
                assert name in cols, f"缺列 {name}：{cols}"
            # 生成列：MySQL 侧 EXTRA 报 STORED GENERATED
            extra = conn.execute(text(
                "SELECT EXTRA FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_bank_variables' "
                "AND COLUMN_NAME='api_key'")).scalar()
            assert "GENERATED" in (extra or "").upper(), extra
            # 生成列真的算值：api_id 全 NULL → api_key=0
            assert conn.execute(text(
                "SELECT api_id, api_key FROM mockplat_bank_variables ORDER BY id")
            ).fetchall() == [(None, 0), (None, 0)]
            # 三元唯一约束：名字 + **列序**都必须与模型同构
            uq = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_bank_variables' "
                "AND CONSTRAINT_NAME='uq_bank_variables_project_api_name' "
                "ORDER BY ORDINAL_POSITION")).scalars().all()
            assert uq == ["project_id", "api_key", "name"], uq
            # 旧二元约束已 drop
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_bank_variables' "
                "AND CONSTRAINT_NAME='uq_bank_variables_project_name'")).scalar() == 0
            # ⚠️ MySQL 上**没有** fk_bank_variables_api，这是实测硬限制不是漏写：
            # MySQL 8.0 禁止给 STORED 生成列的基列加外键（ERROR 3192
            # "Cannot add foreign key on the base column of stored column"）。
            # 若哪天文模型把 api_key 改成 VIRTUAL（persisted=False）或去掉 api_id
            # 的 ForeignKey，这条断言必须跟着改回 CASCADE / 仍然没有。
            rule = conn.execute(text(
                "SELECT DELETE_RULE FROM information_schema.REFERENTIAL_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA=DATABASE() "
                "AND CONSTRAINT_NAME='fk_bank_variables_api'")).scalar()
            assert rule is None, (
                "MySQL 上出现了 fk_bank_variables_api：要么模型已改成 VIRTUAL/去掉 FK"
                "（同步改这条断言），要么迁移建出了不该建的约束")
            # 新约束真的拦人：global 槽位同名必拒
            with pytest.raises(Exception):
                conn.execute(text(
                    "INSERT INTO mockplat_bank_variables "
                    "(project_id,name,value,scope,source) VALUES (1,'a','x','global','手动')"))
            # 新约束真的放行：interface 槽位同名可以共存
            conn.execute(text(
                "INSERT INTO mockplat_bank_variables "
                "(project_id,name,value,scope,source,api_id) "
                "VALUES (1,'a','y','interface','手动',1)"))
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_bank_variables")).scalar() == 3
            # scope 回填 + DB 默认值换 global
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_bank_variables WHERE scope='global'"
            )).scalar() == 2
            assert conn.execute(text(
                "SELECT COLUMN_DEFAULT FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_bank_variables' "
                "AND COLUMN_NAME='scope'")).scalar() == "global"
            # capture_rules 重写
            rules = json.loads(conn.execute(text(
                "SELECT capture_rules FROM mockplat_bank_operations WHERE name='op1'"
            )).scalar())
            assert [r["scope"] for r in rules] == ["interface", "global"]
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_bank_operation_capture_cache'")).scalar() == 0
        engine.dispose()

        # ---- downgrade 全反向 ----
        command.downgrade(cfg, "0042")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            cols = [r[0] for r in conn.execute(
                text("SHOW COLUMNS FROM mockplat_bank_variables")).fetchall()]
            assert "api_id" not in cols and "api_key" not in cols, cols
            # interface 行退化后与 global 同名撞车 → 只留 global 行
            assert conn.execute(text(
                "SELECT name, value, scope FROM mockplat_bank_variables ORDER BY id"
            )).fetchall() == [("a", "1", "project"), ("b", "2", "project")]
            assert conn.execute(text(
                "SELECT COLUMN_DEFAULT FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_bank_variables' "
                "AND COLUMN_NAME='scope'")).scalar() == "project"
            uq = conn.execute(text(
                "SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='mockplat_bank_variables' "
                "AND CONSTRAINT_NAME='uq_bank_variables_project_name' "
                "ORDER BY ORDINAL_POSITION")).scalars().all()
            assert uq == ["project_id", "name"], uq
            rules = json.loads(conn.execute(text(
                "SELECT capture_rules FROM mockplat_bank_operations WHERE name='op1'"
            )).scalar())
            assert [r["scope"] for r in rules] == ["bank", "project"]
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_bank_operation_capture_cache'")).scalar() == 1
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        asyncio.run(_drop_mysql_db(db))


def _seed_mysql(sync_url: str) -> None:
    """造用户/项目/接口 + 2 行 global 变量 + 1 条带 capture_rules 的操作。

    同步函数：里面全是同步 SQLAlchemy，不需要事件循环。
    """
    engine = sa.create_engine(sync_url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO mockplat_users(username, password_hash) VALUES ('u1','x')"))
        conn.execute(text(
            "INSERT INTO mockplat_projects(code, name, owner_id) VALUES ('p1','p1',1)"))
        conn.execute(text(
            "INSERT INTO mockplat_apis(project_id, directory_id, method, path) "
            "VALUES (1, 0, 'GET', '/a')"))
        conn.execute(text(
            "INSERT INTO mockplat_bank_variables (project_id,name,value,scope,source) "
            "VALUES (1,'a','1','project','手动'),(1,'b','2','project','手动')"))
        conn.execute(text(
            "INSERT INTO mockplat_bank_operations (project_id,name,op_type,capture_rules) "
            "VALUES (1,'op1','http_request',:rules)"),
            {"rules": json.dumps(
                [{"var": "tk", "path": "$.tk", "scope": "bank"},
                 {"var": "uid", "path": "$.uid", "scope": "project"}],
                ensure_ascii=False)})
    engine.dispose()
