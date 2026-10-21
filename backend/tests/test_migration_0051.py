"""0051 迁移行为（**MySQL-only**）。

**为什么只有 MySQL**（2026-10-13 裁决）：生产即 MySQL（DEPLOY.md 的唯一 DB
要求），SQLite 不再是受支持的迁移目标 —— 0051 的 SQLite 分支（整表重建）
已整段删除。所以本文件**不再验证 SQLite 侧的迁移结果**：

- SQLite 上跑到 0051 会**明确 RuntimeError**（`test_sqlite_is_refused_loudly`
  守着，防「静默跳过 → 版本号推进了但结构没改」的 schema 漂移）；
- SQLite 上**连历史迁移都跑不完整**了（Task 2c，2026-10-13）：0007a 的建 FK、
  0010/0014 的改列与约束原本都带「仅 MySQL」分支，那些 SQLite 分支已随应用自身
  存储退场整段删除，SQLite 链走到 0007a 就撞 ``NotImplementedError: No support
  for ALTER of constraints in SQLite dialect``。所以本文件末尾的
  ``test_sqlite_is_refused_loudly`` 不再跑 SQLite 全链，改为把版本号 **stamp**
  到 0050 再往上撞 0051（0051 的守卫在任何 DDL 之前抛，空库足以验证「拒绝」）。
  （tests/test_migrations.py 里原有那条 SQLite 全链用例已随测试基线退役改造为
  MySQL 版，见其 ``test_migration_head_keeps_request_logs_id_bigint_autoincrement``。）

**为什么必须造存量行**：0051 不只改结构，还回填 scope 与重写 capture_rules
JSON —— 空库跑通证明不了任何一条回填逻辑（「迁移能跑完」不算通过）。所以
MySQL 用例先升到 0042 造行，再升到 head。

MySQL 侧需本地实跑验证，本机无 MySQL 时本文件会 skip（不是 pass）——见
`_skip_if_no_mysql`。实跑命令：

    cd backend && MOCKAPI_MYSQL_ROOT_PASSWORD=<pwd> \\
      .venv/bin/python -m pytest tests/test_migration_0051.py -q -k mysql
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[1]

_SNAP_TBL = "mockplat_bank_operation_capture_cache"
_VAR_TBL = "mockplat_bank_variables"
# 与 models/bank_variable.py 的 __table_args__ 逐字同构（Task 1 reviewer 的
# Cannot-verify 项：迁移建错一个字符，MySQL 就静默建出另一套约束）。
_UQ_NEW = "uq_bank_variables_project_api_name"


def _skip_if_no_mysql() -> None:
    """本机没有可达的 MySQL 就 skip，别让环境缺失长成测试失败。

    ``pytest.skip`` 而不是让 ``aiomysql.connect`` 抛
    ``OperationalError(2003)``：失败会让「迁移写错了」和「本机没起 MySQL」
    共用同一个红色信号，而后者不是代码回归。

    探活用 socket 直连（``_mysql_probe.mysql_reachable``，host/port 读同一组
    环境变量），不走 ORM、也不建连接：这里只问「服务在不在」。端口通不等于
    能跑（还可能缺账号/授权），但那时的失败是真的代码问题。
    """
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——MySQL 侧迁移行为未实跑，"
            "需本地起 MySQL 8 后重跑，见 docstring 里的实跑命令")


@pytest.fixture
def alembic_cfg() -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    return cfg


def _seed_mysql(sync_url: str) -> None:
    """造用户/项目/接口 + 2 行 global 变量 + 1 条带 capture_rules 的操作。

    存量行是硬要求：scope 回填、capture_rules 重写、downgrade 的同名撞车
    删行三条都只在「有行」时才被真正执行到。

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
            "VALUES (1, 0, 'GET', '/a'), (1, 0, 'POST', '/b')"))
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


def test_mysql_upgrade_downgrade_with_existing_rows():
    """MySQL 端到端：add_column 路线 + 生成列 + 三元唯一约束 + 存量回填 + 往返。

    断言面（与 spec §9.2/§9.5 对应）：
    - 列在且生成列是 **STORED**（``information_schema`` 的 EXTRA 含 GENERATED）；
    - 生成列**真的算得出值**：api_id 全 NULL → api_key=0；
    - 三元唯一约束的**名字与列序**都与模型逐字同构（从 information_schema 读
      列序，不读 DDL 文本 —— 文本比对会被 MySQL 的格式化差异骗）；
    - 旧二元约束已 drop；
    - **api_id 无外键**、project_id 的外键原样保留（0011 建表时带的，本迁移的
      add_column/drop_column 不重建表，故它原地不动）；
    - 新约束**行为**：global 槽位同名必拒、interface 槽位同名可共存；
    - downgrade 撞车的**两条分支**都有覆盖（有 global 行 → 留 global；
      只有 interface 行 → 留 id 最小的那个），见 §9.6；
    - scope 回填成 global + DB 默认值换成 global；
    - **快照表仍在**（0051 不 DROP 它，该动作已移到三期 Task 11 的 0052）；
    - **升到 head（0052）后快照表没了** —— 那张 DROP 与 capture_cache 代码层
      删除同批进退，这条边界两侧都要钉住；
      downgrade 全部反向（结构、scope、capture_rules JSON）。

    临时库 mockapi_0051tmp，不碰开发/生产库。
    """
    _skip_if_no_mysql()
    from tests._mysql_probe import _drop_mysql_db, _recreate_mysql_db
    from tests.test_migrations import (
        _make_alembic_cfg,
        _mysql_urls,
        _precreate_system_settings_mysql,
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
        # 先搬到 0051 之前的形状再造存量行，再升到 0051（本用例验的那一版）
        command.upgrade(cfg, "0042")
        _seed_mysql(sync_url)
        command.upgrade(cfg, "0051")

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
                "AND CONSTRAINT_NAME=:n ORDER BY ORDINAL_POSITION"),
                {"n": _UQ_NEW}).scalars().all()
            assert uq == ["project_id", "api_key", "name"], uq
            # 旧二元约束已 drop
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA=DATABASE() "
                "AND TABLE_NAME='mockplat_bank_variables' "
                "AND CONSTRAINT_NAME='uq_bank_variables_project_name'")).scalar() == 0
            # ⚠️ 外键全景断言（实测 2026-08-13，MySQL 8.0.44）：这张表 upgrade
            # 前后都**只有一条**外键，就是 0011 建表时带的 project_id →
            # mockplat_projects ON DELETE CASCADE；api_id **没有**外键。
            # 「api_id 无 FK」不是"MySQL 绕法"，是 2026-10-13 裁决后的**稳态**：
            # 模型/迁移/mockapi_schema.sql 三面一致地不给 api_id 建外键（去 FK 保
            # STORED）。理由：MySQL 拒绝「STORED 生成列基列 + CASCADE 外键」(1215)，
            # 而 conftest 的 create_all 在 MySQL 模式用同一份模型建表，声明 FK
            # 会让整条 MySQL 测试路径 error（实测 93 errors）。
            # 反向断言：多出 api_id 那条就说明三面又不一致了（模型被改回带 FK？）。
            fks = conn.execute(text(
                "SELECT k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, "
                "       k.REFERENCED_COLUMN_NAME, r.DELETE_RULE "
                "FROM information_schema.KEY_COLUMN_USAGE k "
                "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
                "  ON r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
                " AND r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA "
                "WHERE k.TABLE_SCHEMA=DATABASE() "
                "  AND k.TABLE_NAME='mockplat_bank_variables' "
                "  AND k.REFERENCED_TABLE_NAME IS NOT NULL")).fetchall()
            assert [(r[0], r[1], r[2], r[3]) for r in fks] == [
                ("project_id", "mockplat_projects", "id", "CASCADE")], fks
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
            # 同名 'c'、同项目、**只有 interface 行且跨两个 api**：downgrade 撞车
            # 的第二条分支（同组无 global 行 → 留 id 最小的 interface 行）。
            # 不造这条，`_drop_legacy_name_collisions` 的 else 分支就没有任何覆盖。
            conn.execute(text(
                "INSERT INTO mockplat_bank_variables "
                "(project_id,name,value,scope,source,api_id) VALUES "
                "(1,'c','c1','interface','手动',1),(1,'c','c2','interface','手动',2)"))
            assert conn.execute(text(
                "SELECT COUNT(*) FROM mockplat_bank_variables")).scalar() == 5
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
            # ⚠️ **快照表在 0051 必须还在**：0051 **不** DROP 它（2026-10-13 裁决，
            # spec §9.4 改判）。DDL 与「碰这张表的代码」（capture_cache.py 的
            # record_capture、capture-snapshot 端点、cascade.py 的清理行）必须
            # 同一批进退 —— DROP 已随那些代码一起移到 **三期 Task 11 的 0052**
            # （本用例升到 0051 为止，故这里应当**在**）。
            # 这条断言守着那个边界：谁要是把 DROP 挪回 0051，这里立刻红。
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME=:t"), {"t": _SNAP_TBL}).scalar() == 1, (
                "0051 把快照表 DROP 了：该 DROP 已裁决移到 Task 11 的 0052，"
                "与 capture_cache 代码层删除同批。挪回来会让 alembic 建的 MySQL 库"
                "出现破损窗口（删项目 1146 / capture-snapshot 端点 500）")
        engine.dispose()

        # ---- 升到 head：0052 已 DROP 快照表，它必须真的没了 ----
        # 边界的另一侧。判据是「代码不再引用它 + 表不存在」两侧同时成立 ——
        # 只删代码不 DROP 表，全新部署仍会建一张没有任何代码读写的死表；
        # 只 DROP 表不删代码，就是 0051 那次事故（alembic 库上删项目 1146）。
        command.upgrade(cfg, "head")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() >= "0052"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME=:t"), {"t": _SNAP_TBL}).scalar() == 0, (
                "0052 没把快照表 DROP 掉：那张 DROP 与 capture_cache 代码层删除"
                "同批（Task 11），代码删了表还在 = 全新部署仍会建一张死表，"
                "且 schema 与模型不再逐字段对齐（AGENTS.md 的建表脚本口径）")
        engine.dispose()

        # ---- downgrade 全反向 ----
        command.downgrade(cfg, "0042")
        engine = create_engine(sync_url)
        with engine.begin() as conn:
            cols = [r[0] for r in conn.execute(
                text("SHOW COLUMNS FROM mockplat_bank_variables")).fetchall()]
            assert "api_id" not in cols and "api_key" not in cols, cols
            # ⚠️ **同名撞车的删行语义（spec §9.6，用户已签字接受）**：旧唯一约束
            # 是二元的 (project_id, name)，比新的三元严；新约束下「global 与
            # interface 同名」合法，回到旧约束必须二选一。规则定死为**两条分支**：
            #   ① 同组**有 global 行** → 只留 global 行，interface 行整组删
            #      （接口级归属信息丢失 = 已知损失）；
            #   ② 同组**没有 global 行** → 留 **id 最小的 interface 行**（退化为
            #      project 行），其余删。
            # 三种形态各覆盖一条：'a' = global 行 + interface 行（走分支 ①，
            # interface 的 'y' 被删，留 value='1'）；'b' = 只有 global 行（两条
            # 分支都不触发，原样留下）；'c' = 只有 interface 行且跨两个 api
            # （走分支 ②，c1 的 id 更小 → 留 'c1'，'c2' 被删）。
            assert conn.execute(text(
                "SELECT name, value, scope FROM mockplat_bank_variables ORDER BY id"
            )).fetchall() == [
                ("a", "1", "project"), ("b", "2", "project"), ("c", "c1", "project"),
            ], ("downgrade 的撞车删行不对：'a' 应只剩 global 行（value='1'）、"
                "'c' 应只剩 id 最小的 interface 行（value='c1'）。"
                "若看到重复 name 或 interface 行胜出，说明 §9.6 的两条分支被改了")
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
            # 退到 0042 之后快照表**在**：0052 的 downgrade 会把它重建回来
            # （空表，历史数据不恢复 —— 见 0052 模块 docstring 的裁决），
            # 而 0042 这一版本来就该有它。
            assert conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME=:t"), {"t": _SNAP_TBL}).scalar() == 1
        engine.dispose()
    finally:
        _restore_db_url(old_url)
        asyncio.run(_drop_mysql_db(db))


def test_sqlite_is_refused_loudly(alembic_cfg, tmp_path, monkeypatch):
    """SQLite 上跑 0051 必须**明确报错**，不能静默跳过。

    静默 return 会让 alembic 把版本号推到 0051 而结构一动不动 —— 库"看起来
    升完了"，实际 api_id / api_key / 三元唯一约束一个都没建，等请求期才炸。

    这是本文件**唯一**碰 SQLite 的用例，而且它验的是「拒绝」而不是「结果」：
    0051 之后的 SQLite 迁移结果不再被验证（2026-10-13 裁决）。

    ⚠️ **为什么不跑 SQLite 全链，改用 ``stamp``**（Task 2c，2026-10-13）：原版
    是「SQLite 跑到 0032 → 打补丁 → 跑到 0050 → 撞 0051」，靠的是历史迁移里
    还留着的 SQLite 分支。Task 2c 把 0007a/0010/0014/0035/0036 的 SQLite 分支
    按裁决删净后，SQLite 连 0007a 都过不去（建 FK 在 SQLite 上必须整表重建，
    裸 ``op.create_foreign_key`` 直接 ``NotImplementedError``）——「钉在 0050」
    这条路本身没了。而本用例要守的两条（**拒绝要 loud** / **版本号不许推进**）
    都不依赖 0050 的真实结构：``_require_mysql()`` 是 ``upgrade()`` 的第一行，
    任何 DDL 之前就抛。所以改成 ``stamp`` 出「版本号=0050 的空库」再往上撞，
    守的东西一字未变（守卫被挪到 DDL 之后、或改成静默 return，本用例照样红）。

    ⚠️ **URL 为什么是"注入"而不是设环境变量**（2026-10-13 改）：应用自身存储
    已只支持 MySQL，`MOCKAPI_DB_URL=sqlite+...` 在 `app/config.py` 的 db_url
    校验处就被拒了（那层有它自己的用例：test_config.py 的
    test_settings_rejects_sqlite_url）。而本用例验的是**0051 迁移自己**的守卫
    （dialect 非 MySQL 必须明确 RuntimeError，不许静默跳过一行 DDL），它不是从
    应用配置进来的 —— `alembic/env.py:24` 无条件用 `get_settings().db_url`
    覆盖 Config 里的 url，所以这里就在**那一层**换成 sqlite：patch
    `app.config.get_settings`（env.py 每次 `command` 重跑都重新
    `from app.config import get_settings` 取属性，patch 模块属性有效），返回
    真实 Settings 的副本、只把 db_url 换掉。用 `model_copy` 绕开校验是**刻意**
    的：本用例要的就是"绕过 config 那道门，直接看迁移那道门"。
    """
    from app.config import get_settings as _real_get_settings

    db = tmp_path / "refuse_0051.db"
    # 注入到 alembic 那一层（见 docstring）：绕开 config 的 sqlite 校验
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: _real_get_settings().model_copy(
            update={"db_url": f"sqlite+aiosqlite:///{db}"}),
    )
    # 只推版本号，不跑 DDL（见 docstring：SQLite 上全链已跑不通）。
    command.stamp(alembic_cfg, "0050")
    with pytest.raises(RuntimeError, match="仅支持 MySQL"):
        command.upgrade(alembic_cfg, "0051")
    # 版本号**必须停在 0050**：抛错却把 version_num 推进了，就是"看起来
    # 升完了、结构没改"的 schema 漂移——只断言抛错会漏掉这一半。
    engine = create_engine(f"sqlite:///{db}")
    try:
        with engine.begin() as conn:
            assert conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar() == "0050"
    finally:
        engine.dispose()
