"""pytest 全局 fixtures。

设计要点：
- 全部测试默认用内存 SQLite，启动飞快，互不干扰
- 必须在 import app.* 之前先把 MOCKAPI_* 环境变量设好
- 每个测试函数自动跑 _init_db fixture：drop + create 所有表，保证干净状态
"""

import os

# 关键：必须在 import app.config 之前设环境变量，否则 Settings() 会因缺字段直接报错
os.environ.setdefault("MOCKAPI_DB_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("MOCKAPI_JWT_SECRET", "x" * 32)
os.environ.setdefault("MOCKAPI_JWT_EXPIRES_MIN", "60")
os.environ.setdefault("MOCKAPI_LOGIN_RATE_LIMIT", "10000/minute")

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


@pytest_asyncio.fixture(autouse=True)
async def _init_db():
    """每个测试前后重建所有表，确保干净环境。

    autouse=True 表示自动应用到每个测试函数，无需显式声明依赖。
    """
    async with engine.begin() as conn:
        # SQLite 默认不启用外键约束，需要手动打开，否则 ON DELETE SET NULL 等不生效
        # （MySQL 无需此步；导出 MOCKAPI_DB_URL=mysql+aiomysql://... 即可用 MySQL 跑全量测试）
        if engine.dialect.name == "sqlite":
            await conn.execute(text("PRAGMA foreign_keys = ON"))
        if engine.dialect.name == "mysql":
            # 外键存在时 drop_all 可能被引用关系挡住（级联缺表），会话级关闭
            await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        if engine.dialect.name == "mysql":
            await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    yield
    # 关键：每个测试结束后清空连接池。pytest-asyncio 每个测试用独立事件循环，
    # aiomysql 连接绑定创建时的 loop，不清理会让下一个测试拿到跨 loop 的坏连接
    # （SQLite 无此问题，MySQL 下表现为大面积 RuntimeError）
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
