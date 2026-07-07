from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。SQLAlchemy 2.x 风格的 DeclarativeBase。"""
    pass


# 全局唯一的异步引擎；进程内复用，依靠 connection pool 调度连接
# pool_recycle=1800：主动回收连接（30 分钟），远小于 MySQL 默认 wait_timeout（8 小时），
#   避免拿到被服务端因空闲超时悄悄关闭的死连接，从而修复偶现 500
#   （"MySQL server has gone away" / Lost connection）。
#   注意：不启用 pool_pre_ping——aiomysql 异步连接的 ping 签名与 SQLAlchemy 的
#   pymysql 同步 do_ping 不匹配，启用后第二次 checkout 会抛
#   "AsyncAdapt_aiomysql_connection.ping() missing argument 'reconnect'"，
#   反而引入新问题。改用 pool_recycle 主动回收即可等效避免死连接。
settings = get_settings()
engine = create_async_engine(
    settings.db_url,
    echo=False,
    pool_recycle=1800,
)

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
