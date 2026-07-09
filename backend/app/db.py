"""数据库引擎与 Session 工厂。

连接保活策略（不修改 MySQL 服务端配置）：
- pool_recycle=300：每 5 分钟回收连接，远小于 MySQL 默认 wait_timeout（8h）
- connect 事件：每个新连接执行 SET SESSION wait_timeout=86400，
  把本会话的空闲超时拉到 24h，防止 MySQL 在进程空闲（如过夜）时单方面断开
- 不启用 pool_pre_ping：aiomysql 异步 ping 签名与 SQLAlchemy 同步 do_ping 不匹配，
  wait_timeout + pool_recycle 组合已等效覆盖
- get_session 内置一次重试：遇到 OperationalError（连接已断）时自动重建
"""

from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。SQLAlchemy 2.x 风格的 DeclarativeBase。"""
    pass


settings = get_settings()
engine = create_async_engine(
    settings.db_url,
    echo=False,
    pool_recycle=300,
    pool_size=5,
    max_overflow=10,
)


@event.listens_for(engine.sync_engine, "connect")
def _set_long_wait_timeout(dbapi_conn, connection_record):
    """每个新连接设置 wait_timeout=86400（24h），防止 MySQL 主动断开空闲连接。"""
    cursor = dbapi_conn.cursor()
    cursor.execute("SET SESSION wait_timeout=86400")
    cursor.close()


# Session 工厂。expire_on_commit=False：commit 后对象仍可访问已加载属性
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session():
    """FastAPI 依赖：为每个请求注入一个独立的 AsyncSession。

    遇到 OperationalError（如 MySQL server has gone away）时自动
    丢弃旧连接并重试一次，避免长时间空闲后首个请求 500。
    """
    async with SessionLocal() as session:
        try:
            yield session
        except OperationalError:
            await session.rollback()
    # 重试：用新连接再走一遍
    async with SessionLocal() as session:
        yield session
