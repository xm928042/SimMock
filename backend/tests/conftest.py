"""pytest 全局 fixtures。

设计要点：
- 全部测试默认用内存 SQLite，启动飞快，互不干扰
- 必须在 import app.* 之前先把 MOCKAPI_* 环境变量设好
- 每个测试函数自动跑 _init_db fixture，保证干净状态

_init_db 的两种模式（2026-10-09 起）：
- 默认「清空模式」：首次建表走 drop+create，之后每个测试只 DELETE 全部表
  + 仅对 auto_increment>1 的脏表重置自增。MySQL 下 DDL 每次都 fsync 落盘
  （innodb_flush_log_at_trx_commit=1 + sync_binlog=1），实测单次 2465ms →
  49ms，全量 2200 个测试的 DDL 开销从 90 分钟降到 1.8 分钟。
- 「重建模式」：设MOCKAPI_TEST_RESET=drop 即退回每个测试都 drop+create
  的老行为，迁移试跑等依赖「表结构全新」的场景用它。

清空模式必须自己重置自增：DELETE 不重置 AUTO_INCREMENT，而测试里写死了
具体 id（test_asset_refs_edge.py 的 assert asset.id == 12、test_audit.py 的
out["id"] == 1），不重置会红。

xdist 并行（2026-10-09 起）：
- SQLite 无需处理——``:memory:`` 天然按worker 进程隔离，各跑各的。
- MySQL 必须每worker 一个独立库，否则多进程同时 DROP/CREATE 同一批表会撞
  1684「concurrent DDL」。检测到 PYTEST_XDIST_WORKER 就把库名改成
  ``<原库名>_<worker>``（mockapi_test -> mockapi_test_gw0）。
  库要先用 scripts/prepare_test_dbs.sh 建好——``mockuser`` 没有
  CREATE DATABASE 权限，得用 root。
"""

import os

# 关键：必须在 import app.config 之前设环境变量，否则 Settings() 会因缺字段直接报错
os.environ.setdefault("MOCKAPI_DB_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("MOCKAPI_JWT_SECRET", "x" * 32)
os.environ.setdefault("MOCKAPI_JWT_EXPIRES_MIN", "60")
os.environ.setdefault("MOCKAPI_LOGIN_RATE_LIMIT", "10000/minute")

# xdist worker 隔离：必须早于 app.config 被 import（Settings 读环境变量）。
# 只改 MySQL；:memory: 改出来是废串且本就按进程隔离，跳过。
_worker = os.environ.get("PYTEST_XDIST_WORKER")
if _worker and os.environ["MOCKAPI_DB_URL"].startswith("mysql"):
    from sqlalchemy.engine import make_url as _make_url

    _u = _make_url(os.environ["MOCKAPI_DB_URL"])
    os.environ["MOCKAPI_DB_URL"] = _u.set(
        database=f"{_u.database}_{_worker}"
    ).render_as_string(hide_password=False)

import pytest_asyncio  # noqa: E402

# 触发 ORM 模型注册到 Base.metadata
from app.db import Base, engine, SessionLocal  # noqa: E402
import app.models  # noqa: F401, E402
from sqlalchemy import text  # noqa: E402


# MySQL 基线可复现前提（实测沉淀，2026-08-30）：
# - 使用全新空库（建议 root 账号；mockuser 在部分 MySQL 8.0.44 版本对
#   高频 DDL 会触发 1684 concurrent-DDL 误报）+ 单进程独占运行
# - 并发多个进程跑同一库会大面积假失败（连接抖动 → 跨 loop RuntimeError
#   → 外键 drop 级联缺表），非代码回归
# - 推荐命令：MOCKAPI_DB_URL=mysql+aiomysql://root:<pwd>@127.0.0.1:13306/<新库> pytest


# MySQL 结构指纹：表/列/约束/外键引用四项计数。
# 用它检测「某个测试改了表结构且没还原」的漂移（实测 test_ai_conversation_op_id.py
# 的 _drop_fk 会 DROP FOREIGN KEY 且从不恢复，老方案靠「每测试重建表」隐式兜住，
# 换成清空模式后必须自己兜）。任一项变化即触发整库重建。
_MYSQL_FINGERPRINT_SQL = text(
    "SELECT (SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE()),"
    "       (SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE()),"
    "       (SELECT COUNT(*) FROM information_schema.table_constraints"
    "         WHERE constraint_schema=DATABASE()),"
    "       (SELECT COUNT(*) FROM information_schema.key_column_usage"
    "         WHERE table_schema=DATABASE())"
)

# 记录「本会话建表时的结构指纹」，与每测试实测值比对。
# 仅 MySQL 需要：它的库跨连接存活，可以用指纹判断结构有没有被改过。
_baseline_fingerprint: tuple | None = None


async def _sqlite_tables_present(conn, tables: list[str]) -> bool:
    """SQLite：表是否都在。

    不能像 MySQL 那样用会话级标志位判断「建过表没有」——内存库走 StaticPool，
    每个测试结束的 engine.dispose() 会把整个内存库销毁掉（实测：
    dispose 后 DELETE 直接报 no such table）。所以每次都问一次库本身，
    这条查询是sqlite_master 上的count，亚毫秒级。
    """
    found = {
        row[0]
        for row in (
            await conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            )
        ).all()
    }
    return all(name in found for name in tables)


async def _mysql_fingerprint(conn) -> tuple:
    """读当前库结构指纹（MySQL 专用）。

    注意必须先 SET SESSION information_schema_stats_expiry=0：MySQL 8 的
    information_schema 统计默认缓存 86400 秒，不关掉会读到陈旧值。
    """
    await conn.execute(text("SET SESSION information_schema_stats_expiry = 0"))
    return tuple((await conn.execute(_MYSQL_FINGERPRINT_SQL)).one())


async def _rebuild_all(conn, dialect: str) -> None:
    """drop + create 全部表（首次建表 / schema漂移 / MOCKAPI_TEST_RESET=drop）。"""
    if dialect == "sqlite":
        await conn.execute(text("PRAGMA foreign_keys = ON"))
    if dialect == "mysql":
        # 外键存在时 drop_all 可能被引用关系挡住（级联缺表），会话级关闭
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    await conn.run_sync(Base.metadata.drop_all)
    await conn.run_sync(Base.metadata.create_all)
    if dialect == "mysql":
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


async def _truncate_all_data(conn, dialect: str) -> None:
    """清空全部表数据，并把自增计数器归位。

    MySQL：先查哪些表 auto_increment>1（本轮被写过），只 ALTER 那几张——
    典型测试只碰 2~5 张表，全量 ALTER 要 669ms，按需只要 49ms。
    SQLite：INTEGER PRIMARY KEY 是 rowid 别名（无 AUTOINCREMENT 关键字），
    空表插入自动从 1 开始，无需额外处理（已实测 last_insert_rowid() 归 1）。

    删除顺序按「先子后父」（reversed(sorted_tables)）。当前不是必需的——
    实测 31 条外键里26 条 ON DELETE CASCADE、5 条 SET NULL，两种都能优雅处理
    父行消失，照Base.metadata.tables 的插入顺序删也不会报约束错误。留着这个
    顺序是防御性的：以后若有人加一条 RESTRICT/NO ACTION 外键，子表优先才不会
    半夜炸 FOREIGN KEY constraint failed。
    """
    if dialect == "mysql":
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    for table in reversed(Base.metadata.sorted_tables):
        await conn.execute(text(f"DELETE FROM `{table.name}`"))
    if dialect == "mysql":
        await conn.execute(text("SET SESSION information_schema_stats_expiry = 0"))
        dirty = [
            row[0]
            for row in (
                await conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema=DATABASE() AND auto_increment > 1"
                    )
                )
            ).all()
        ]
        for name in dirty:
            await conn.execute(text(f"ALTER TABLE `{name}` AUTO_INCREMENT = 1"))
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


@pytest_asyncio.fixture(autouse=True)
async def _init_db():
    """每个测试前把库清成干净状态。

    autouse=True 表示自动应用到每个测试函数，无需显式声明依赖。
    """
    global _baseline_fingerprint

    dialect = engine.dialect.name
    force_rebuild = os.environ.get("MOCKAPI_TEST_RESET", "").lower() == "drop"
    tables = list(Base.metadata.tables)

    async with engine.begin() as conn:
        if dialect == "mysql":
            fingerprint = await _mysql_fingerprint(conn)
            # 首次（指纹还没记）或有测试改过表结构 → 重建
            need_rebuild = _baseline_fingerprint is None or fingerprint != _baseline_fingerprint
        else:
            need_rebuild = not await _sqlite_tables_present(conn, tables)

        if force_rebuild or need_rebuild:
            await _rebuild_all(conn, dialect)
            if dialect == "mysql":
                _baseline_fingerprint = await _mysql_fingerprint(conn)
        else:
            await _truncate_all_data(conn, dialect)

    yield
    # 关键：每个测试结束后清空连接池。pytest-asyncio 每个测试用独立事件循环，
    # aiomysql 连接绑定创建时的 loop，不清理会让下一个测试拿到跨 loop 的坏连接
    # （SQLite 无此问题，MySQL 下表现为大面积 RuntimeError）
    #
    # SQLite 例外（2026-10-09）：内存库走 StaticPool，dispose 会把整个内存库销毁，
    # 下一个测试就变成「表都没了」，清空模式完全失效。aiosqlite 的连接跑在自己的
    # 线程里、不绑定事件循环，跨 loop 复用是安全的，故SQLite 不 dispose。
    if dialect == "mysql":
        await engine.dispose()


@pytest_asyncio.fixture
async def session():
    """提供独立 AsyncSession 给测试函数。

    用法：
        async def test_xxx(session):
            session.add(User(...))
            await session.commit()

    MySQL 说明：REPEATABLE READ 下，测试 session 在 seed 后的 refresh/select
    会开启一个快照事务，导致后续读不到 HTTP 请求中 app 提交的数据（SQLite
    无此语义）。因此 MySQL 下测试 session 使用独立的 AUTOCOMMIT 引擎——
    每条语句立即可见最新已提交数据；app 自身（被测事务）仍用默认引擎，
    事务原子性不受影响。
    """
    if engine.dialect.name == "mysql":
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        from app.config import get_settings

        test_engine = create_async_engine(
            get_settings().db_url, isolation_level="AUTOCOMMIT"
        )
        try:
            async with async_sessionmaker(test_engine, expire_on_commit=False)() as s:
                yield s
        finally:
            await test_engine.dispose()
    else:
        async with SessionLocal() as s:
            yield s


import pytest as _pytest  # noqa: E402
from app.config import get_settings as _get_settings  # noqa: E402


@_pytest.fixture(autouse=True)
def _db_outbound_open_for_tests(monkeypatch):
    """把数据源出站守门的策略读取打桩成"全放行"。

    为什么必须打桩：测试夹具清一色用 127.0.0.1 / localhost 假数据源（免外部服务），
    而出站守门的安全默认就该拦下这些地址——不桩就会把半个测试套件变成
    "守门拦住了"的断言，而不是在测被测逻辑。

    为什么桩在 _db_outbound_policy 这一个函数上：它是守门进意的唯一入口，
    桩它既能让既有夹具照常跑，又不掩盖"判定逻辑本身"——纯函数层与
    step_runner 接入层的用例（tests/test_outbound_guard.py）各自覆盖，
    需要验拦截时用例会自己覆盖回严格策略。
    """
    monkeypatch.setattr(
        "app.services.step_runner._db_outbound_policy",
        lambda: (True, ["0.0.0.0/0", "::/0"], ""),
    )


@_pytest.fixture
def ai_env(monkeypatch):
    """AI 环境变量兜底（与 test_ai_assist.py 的同名 fixture 同义，提升到 conftest 供全套 AI 测试复用）。"""
    monkeypatch.setenv("MOCKAPI_AI_BASE_URL", "http://fake-ai.local/v1")
    monkeypatch.setenv("MOCKAPI_AI_API_KEY", "test-key")
    monkeypatch.setenv("MOCKAPI_AI_MODEL", "fake-model")
    _get_settings.cache_clear()
    yield
    _get_settings.cache_clear()
