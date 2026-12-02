"""pytest 全局 fixtures。

设计要点：
- 测试基线只有一个方言：**MySQL 8**。应用自身存储 2026-10-13 起不再支持
  SQLite（`app/config.py` 的 db_url 校验会直接拒绝 sqlite 连接串），默认库
  ``simmock_test@127.0.0.1:13306``。MySQL 不可达时在**启动期**给一句能照做
  的报错（见 pytest_configure），而不是让两千个用例集体报驱动栈。
- 必须在 import app.* 之前先把 simmock_* 环境变量设好
- 每个测试函数自动跑 _init_db fixture，保证干净状态

_init_db 的两种模式（2026-10-09 起）：
- 默认「清空模式」：首次建表走 drop+create，之后每个测试只 DELETE 全部表
  + 仅对 auto_increment>1 的脏表重置自增。MySQL 下 DDL 每次都 fsync 落盘
  （innodb_flush_log_at_trx_commit=1 + sync_binlog=1），实测单次 2465ms →
  49ms，全量 2200 个测试的 DDL 开销从 90 分钟降到 1.8 分钟。
- 「重建模式」：设SIMMOCK_TEST_RESET=drop 即退回每个测试都 drop+create
  的老行为，迁移试跑等依赖「表结构全新」的场景用它。

清空模式必须自己重置自增：DELETE 不重置 AUTO_INCREMENT，而测试里写死了
具体 id（test_asset_refs_edge.py 的 assert asset.id == 12、test_audit.py 的
out["id"] == 1），不重置会红。

xdist 并行（2026-10-09 起）：
- MySQL 必须每worker 一个独立库，否则多进程同时 DROP/CREATE 同一批表会撞
  1684「concurrent DDL」。检测到 PYTEST_XDIST_WORKER 就把库名改成
  ``<原库名>_<worker>``（simmock_test -> simmock_test_gw0）。
  库要先用 scripts/prepare_test_dbs.sh 建好——``mockuser`` 没有
  CREATE DATABASE 权限，得用 root。
"""

import os
import socket

# 关键：必须在 import app.config 之前设环境变量，否则 Settings() 会因缺字段直接报错。
#
# ⚠️⚠️ 测试库的解析规则（2026-10-15 事故后加固）⚠️⚠️
# 事故：某次 pytest 的 shell 里已 export 了 backend/.env 的开发库连接串
# （SIMMOCK_DB_URL=…/simmock），而 setdefault **不覆盖已存在的环境变量** →
# 测试的「每用例清库」（首例走 drop_all+create_all）打在了**开发库**上，
# DROP TABLE 抹掉了开发库全部数据，且 DDL 在 binlog 里没有行前像、无法回放恢复。
# 因此：
#   1) 测试库**只认 `SIMMOCK_TEST_DB_URL`**；刻意**忽略** `SIMMOCK_DB_URL`
#      （它可能来自 .env / shell，指向开发库）——这样"泄漏"从机制上不可能。
#   2) 解析出的库名若命中**受保护的开发库名**（.env 里的库名 + 常见名字），
#      直接拒绝运行（见下方 _reject_if_protected）。
#   3) 并行会话要各自独立的库时，用 `SIMMOCK_TEST_DB_URL=…/simmock_xxx`。
_DEFAULT_TEST_DB_URL = "mysql+aiomysql://root:root@127.0.0.1:13306/simmock_test"
_test_db_url = os.environ.get("SIMMOCK_TEST_DB_URL") or _DEFAULT_TEST_DB_URL


def _protected_dev_db_names() -> set[str]:
    """受保护的开发库名：绝不允测试清库。

    从 backend/.env 的 SIMMOCK_DB_URL 推导（换库名也保护得到），再兜几个常见名字。
    """
    from pathlib import Path

    from sqlalchemy.engine import make_url

    # 新旧库名并存：shell 里可能还挂着旧 .env（…/mockapi），旧名也必须受保护，
    # 否则每用例清库会打在旧开发库上（2026-10-15 事故的机械重复）。
    names = {
        "simmock", "simmock_dev", "simmock_prod", "simmock_production",
        "mockapi", "mockapi_dev", "mockapi_prod", "mockapi_production",
    }
    env_file = Path(__file__).resolve().parents[1] / ".env"
    try:
        if env_file.exists():
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line.startswith(("SIMMOCK_DB_URL=", "MOCKAPI_DB_URL=")):
                    url = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if url.startswith("mysql"):
                        names.add(make_url(url).database or "")
    except Exception:  # noqa: BLE001 — 读不到 .env 不该拦住测试
        pass
    return {n for n in names if n}


def _reject_if_protected(db_url: str) -> None:
    from sqlalchemy.engine import make_url

    name = make_url(db_url).database or ""
    if name in _protected_dev_db_names():
        import pytest as _pytest

        _pytest.exit(
            f"拒绝在受保护的开发库 `{name}` 上运行测试：\n"
            f"  测试的每用例清库（首例 drop_all+create_all）会**删掉开发库全部数据**。\n"
            f"  要跑测试请用测试库：SIMMOCK_TEST_DB_URL=mysql+aiomysql://root:root@127.0.0.1:13306/simmock_test\n"
            f"  要并行隔离，请换一个**测试专用**库名（如 simmock_test_gw0）。",
            returncode=4,
        )


_reject_if_protected(_test_db_url)
# 只认测试库：显式覆盖 SIMMOCK_DB_URL，杜绝 .env / shell 的开发库串泄漏进来
os.environ["SIMMOCK_DB_URL"] = _test_db_url
os.environ.setdefault("SIMMOCK_JWT_SECRET", "x" * 32)
os.environ.setdefault("SIMMOCK_JWT_EXPIRES_MIN", "60")
os.environ.setdefault("SIMMOCK_LOGIN_RATE_LIMIT", "10000/minute")

# xdist worker 隔离：必须早于 app.config 被 import（Settings 读环境变量）。
_worker = os.environ.get("PYTEST_XDIST_WORKER")
if _worker:
    from sqlalchemy.engine import make_url as _make_url

    _u = _make_url(os.environ["SIMMOCK_DB_URL"])
    os.environ["SIMMOCK_DB_URL"] = _u.set(
        database=f"{_u.database}_{_worker}"
    ).render_as_string(hide_password=False)

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

# 触发 ORM 模型注册到 Base.metadata
from app.db import Base, engine  # noqa: E402  (SessionLocal 已无调用方：测试 session 走独立 AUTOCOMMIT 引擎)
import app.models  # noqa: F401, E402
from sqlalchemy import text  # noqa: E402


# MySQL 基线可复现前提（实测沉淀，2026-08-30）：
# - 使用全新空库（建议 root 账号；mockuser 在部分 MySQL 8.0.44 版本对
#   高频 DDL 会触发 1684 concurrent-DDL 误报）+ 单进程独占运行
# - 并发多个进程跑同一库会大面积假失败（连接抖动 → 跨 loop RuntimeError
#   → 外键 drop 级联缺表），非代码回归
# - 推荐命令：SIMMOCK_DB_URL=mysql+aiomysql://root:<pwd>@127.0.0.1:13306/<新库> pytest


def pytest_configure(config) -> None:
    """启动期把「MySQL 不可达」讲清楚，别让整个套件报驱动栈。

    从前默认库是内存 SQLite，MySQL 没起时只有几条 MySQL 专有用例会红；现在
    MySQL 是唯一方言，连不上就是**全量红**。裸的 OperationalError 或者
    pydantic 的 ``db_url is required`` 都读不出「该做什么」，这里换成人话：
    说清是连不上服务、还是库不存在，并给出可直接粘的命令。

    唯一放行的是 ``--collect-only``（见下方注释的理由）：收集不碰库。
    """
    config.addinivalue_line(
        "markers",
        "pre_migration_v1(*domains): 把已迁移域的 V1 开关代码默认临时置回 "
        "legacy，用于测迁移前的旧写路径（B6-02）",
    )
    # 注：sqlite URL 会更早被 app/config.py 的 db_url 校验拒掉（那时的报错是
    # pydantic 的 ValidationError 包在 conftest import 回溯里）。这条检查覆盖的是
    # "config.py 放行、但本套件不支持"的其它方言（例如 postgres URL）。
    # 它纯读环境变量、不碰网络，所以收集期（--collect-only）也照常执行：
    # sqlite URL 连"只想看看有哪些用例"都进不来。
    url = os.environ["SIMMOCK_DB_URL"]
    if not url.startswith("mysql"):
        raise pytest.UsageError(
            f"测试基线只支持 MySQL，当前 SIMMOCK_DB_URL={url!r}。"
            "应用自身存储已不支持 SQLite（SQLite 仅作为数据银行的数据源保留）。"
            "改回 mysql+aiomysql://root:root@127.0.0.1:13306/simmock_test 后重跑；"
            "直接 unset SIMMOCK_DB_URL 即用该默认值。"
        )

    # 收集期到此为止：--collect-only 只 import 测试模块、不建任何连接（实测
    # AST 扫过 tests/*.py 顶层：没有 create_engine / get_settings /
    # asyncio.run 一类动作），所以那种模式下放行下面的连通性/库存在探针 ——
    # 否则"我想看看有哪些用例"这件与 DB 无关的事也被绑上 MySQL 可达性。
    # 这不破坏"无 SQLite 回退"的语义：放过的只是"不碰库的操作"，真跑用例时
    # 探针照常生效（上面那条方言检查同样照常）。
    if config.getoption("collectonly", False):
        return

    from sqlalchemy.engine import make_url

    u = make_url(url)
    host, port = u.host or "127.0.0.1", int(u.port or 3306)
    try:
        with socket.create_connection((host, port), timeout=3):
            pass
    except OSError as exc:
        raise pytest.UsageError(
            f"连不上 MySQL 测试基线 {host}:{port}（{exc.__class__.__name__}）——"
            "整个测试套件都跑在真库上，没有 SQLite 回退。\n"
            "  启动：docker start simmock-mysql\n"
            f"  当前 SIMMOCK_DB_URL={url}"
        ) from None

    # 服务在，库却可能还没建（新机器上第二种常见失败）：用驱动真连一次，
    # 把「登录失败」和「Unknown database」分别翻译成能照做的命令。
    try:
        import pymysql
    except ImportError:  # pragma: no cover - aiomysql 依赖 PyMySQL，正常都在
        return
    try:
        conn = pymysql.connect(
            host=host, port=port,
            user=u.username or "root", password=u.password or "",
            connect_timeout=3,
        )
    except Exception as exc:
        raise pytest.UsageError(
            f"MySQL {host}:{port} 能连通，但登录失败"
            f"（{exc.__class__.__name__}: {exc}）——检查 SIMMOCK_DB_URL 里的账号/密码。\n"
            f"  当前 SIMMOCK_DB_URL={url}"
        ) from None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
                "WHERE SCHEMA_NAME=%s", (u.database or "",))
            exists = cur.fetchone() is not None
    finally:
        conn.close()
    if not exists:
        raise pytest.UsageError(
            f"测试库 `{u.database}` 不存在（MySQL {host}:{port} 已连通）——"
            "测试库要预先建好，用 root（mockuser 没有 CREATE DATABASE 权限）：\n"
            f"  docker exec simmock-mysql mysql -uroot -proot "
            f"-e \"CREATE DATABASE IF NOT EXISTS \\`{u.database}\\`;\"\n"
            "  或换一个已存在的库："
            f"SIMMOCK_DB_URL=mysql+aiomysql://{u.username}:<pwd>@{host}:{port}/<库名>"
        )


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


async def _mysql_fingerprint(conn) -> tuple:
    """读当前库结构指纹（MySQL 专用）。

    注意必须先 SET SESSION information_schema_stats_expiry=0：MySQL 8 的
    information_schema 统计默认缓存 86400 秒，不关掉会读到陈旧值。
    """
    await conn.execute(text("SET SESSION information_schema_stats_expiry = 0"))
    return tuple((await conn.execute(_MYSQL_FINGERPRINT_SQL)).one())


async def _rebuild_all(conn) -> None:
    """drop + create 全部表（首次建表 / schema漂移 / SIMMOCK_TEST_RESET=drop）。"""
    # 外键存在时 drop_all 可能被引用关系挡住（级联缺表），会话级关闭
    await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    await conn.run_sync(Base.metadata.drop_all)
    await conn.run_sync(Base.metadata.create_all)
    await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


async def _truncate_all_data(conn) -> None:
    """清空全部表数据，并把自增计数器归位。

    先查哪些表 auto_increment>1（本轮被写过），只 ALTER 那几张——
    典型测试只碰 2~5 张表，全量 ALTER 要 669ms，按需只要 49ms。

    删除顺序按「先子后父」（reversed(sorted_tables)）。当前不是必需的——
    实测 31 条外键里26 条 ON DELETE CASCADE、5 条 SET NULL，两种都能优雅处理
    父行消失，照Base.metadata.tables 的插入顺序删也不会报约束错误。留着这个
    顺序是防御性的：以后若有人加一条 RESTRICT/NO ACTION 外键，子表优先才不会
    半夜炸 FOREIGN KEY constraint failed。
    """
    await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    for table in reversed(Base.metadata.sorted_tables):
        await conn.execute(text(f"DELETE FROM `{table.name}`"))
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

    force_rebuild = os.environ.get("SIMMOCK_TEST_RESET", "").lower() == "drop"
    from app.services import (
        http_pool,
        log_stats,
        mock_cache,
        static_render_cache,
        system_settings,
    )

    mock_cache.clear()
    log_stats.clear_cache()
    static_render_cache.clear()
    system_settings.clear_cache()

    async with engine.begin() as conn:
        fingerprint = await _mysql_fingerprint(conn)
        # 首次（指纹还没记）或有测试改过表结构 → 重建
        need_rebuild = _baseline_fingerprint is None or fingerprint != _baseline_fingerprint

        if force_rebuild or need_rebuild:
            await _rebuild_all(conn)
            _baseline_fingerprint = await _mysql_fingerprint(conn)
        else:
            await _truncate_all_data(conn)

    yield
    # 关键：每个测试结束后清空连接池。pytest-asyncio 每个测试用独立事件循环，
    # aiomysql 连接绑定创建时的 loop，不清理会让下一个测试拿到跨 loop 的坏连接
    # （表现为大面积 RuntimeError）。
    await http_pool.close_shared_clients(current_loop_only=True)
    await engine.dispose()


@pytest_asyncio.fixture
async def session():
    """提供独立 AsyncSession 给测试函数。

    用法：
        async def test_xxx(session):
            session.add(User(...))
            await session.commit()

    REPEATABLE READ 下，测试 session 在 seed 后的 refresh/select 会开启一个
    快照事务，导致后续读不到 HTTP 请求中 app 提交的数据。因此测试 session 使用
    独立的 AUTOCOMMIT 引擎——每条语句立即可见最新已提交数据；app 自身（被测
    事务）仍用默认引擎，事务原子性不受影响。
    """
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


from app.config import get_settings as _get_settings  # noqa: E402


@pytest.fixture(autouse=True)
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
        lambda: (
            True,
            [
                "127.0.0.0/8",
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
                "169.254.0.0/16",
                "::1/128",
                "fc00::/7",
                "fe80::/10",
            ],
            [],
            "",
        ),
    )


@pytest_asyncio.fixture
async def ai_env(session, monkeypatch):
    """AI 测试基线配置（2026-11-03 两级化后环境变量兜底已删除）。

    保留同名 fixture 表达「AI 已配置」：种一条系统默认行（Key 可解密），
    同时保留 SIMMOCK_AI_* 环境变量仅供仍读取 Settings 的旧断言使用。
    """
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    monkeypatch.setenv("SIMMOCK_AI_BASE_URL", "http://fake-ai.local/v1")
    monkeypatch.setenv("SIMMOCK_AI_API_KEY", "test-key")
    monkeypatch.setenv("SIMMOCK_AI_MODEL", "fake-model")
    _get_settings.cache_clear()
    session.add(AIConfig(
        name="test-system", scope="system",
        base_url="http://fake-ai.local/v1", model="fake-model",
        api_key_enc=encrypt_secret("test-key"),
        is_enabled=True, is_default=True, default_all=True,
    ))
    await session.commit()
    yield
    _get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _sync_low_load_logs_for_tests(monkeypatch):
    """测试大量使用 ASGITransport 且不跑 lifespan，测试期间保持低峰同步写穿以便立即查库。"""
    from app.services import log_writer

    monkeypatch.setattr(log_writer, "_SYNC_LOW_LOAD", True)


@pytest.fixture(autouse=True)
def _clear_expression_syntax_cache():
    """每个用例前后清掉 `find_syntax_error` 的 lru_cache。

    ⚠️ 2026-10-17 第 6 轮守卫质量审计的潜伏风险：那个缓存**不随 `_SAFE_ENV` 变化失效**
    （实测把 `_SAFE_ENV` 换成全新 `Environment` 后，同一表达式仍返回旧环境的结论）。
    当前没有任何测试写 `_SAFE_ENV`（它只在 import 期配置一次），所以没有守卫因此假绿/假红
    —— 但将来谁用它加过滤器/白名单，就会拿到陈旧结论。这里加一道保险。
    """
    from app.template.sandbox import find_syntax_error

    find_syntax_error.cache_clear()
    yield
    find_syntax_error.cache_clear()


@pytest.fixture(autouse=True)
def _pre_migration_v1_defaults(request, monkeypatch):
    """``pytest.mark.pre_migration_v1(*domains)``：模拟迁移前的 V1 写路径。

    B6-02 的 P1 规则下 legacy 配置覆盖不能重开 v2_only 代码默认，所以旧写
    路径测试只能临时把 DEFAULT_MODES 置回 legacy（而不是写库配置）。新默认
    下的 409 行为由 tests/test_ai_assistant_v1_shutdown.py 的门测试钉住，
    旧测试因此仍然走真实的 legacy 分支，不是恒过。
    """
    marker = request.node.get_closest_marker("pre_migration_v1")
    if marker is None:
        return
    from app.services.ai_assistant import v1_shutdown

    domains = marker.args or ("bank_variable", "workbench")
    for domain in domains:
        monkeypatch.setitem(
            v1_shutdown.DEFAULT_MODES, domain, v1_shutdown.MODE_LEGACY,
        )
