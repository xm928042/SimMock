"""数据库引擎与 Session 工厂。

约定：
- 所有 ORM 模型继承自这里的 Base
- 业务代码通过 FastAPI 依赖注入获取 AsyncSession：`session: AsyncSession = Depends(get_session)`
- 测试代码直接 import SessionLocal 自行管理 Session 生命周期
"""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。SQLAlchemy 2.x 风格的 DeclarativeBase。"""
    pass


# 全局唯一的异步引擎；进程内复用，依靠 connection pool 调度连接
# pool_pre_ping=True：每次从池里取连接前先发一个 ping，避免拿到已断开的连接
settings = get_settings()
engine = create_async_engine(settings.db_url, echo=False, pool_pre_ping=True)

# Session 工厂。expire_on_commit=False：commit 后对象仍可访问已加载属性，避免 await session.refresh
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session():
    """FastAPI 依赖：为每个请求注入一个独立的 AsyncSession。

    使用方法（在路由里）：
        async def some_endpoint(session: AsyncSession = Depends(get_session)):
            ...
    """
    async with SessionLocal() as session:
        yield session
