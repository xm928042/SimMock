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


@pytest_asyncio.fixture(autouse=True)
async def _init_db():
    """每个测试前后重建所有表，确保干净环境。

    autouse=True 表示自动应用到每个测试函数，无需显式声明依赖。
    """
    async with engine.begin() as conn:
        # SQLite 默认不启用外键约束，需要手动打开，否则 ON DELETE SET NULL 等不生效
        await conn.execute(text("PRAGMA foreign_keys = ON"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield


@pytest_asyncio.fixture
async def session():
    """提供独立 AsyncSession 给测试函数。

    用法：
        async def test_xxx(session):
            session.add(User(...))
            await session.commit()
    """
    async with SessionLocal() as s:
        yield s
