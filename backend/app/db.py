"""数据库引擎与 Session 工厂。

连接保活策略（不修改 MySQL 服务端配置）：
- pool_recycle=300：每 5 分钟回收连接，远小于 MySQL 默认 wait_timeout（8h）
- connect 事件：每个新连接执行 SET SESSION wait_timeout=86400，
  把本会话的空闲超时拉到 24h，防止 MySQL 在进程空闲（如过夜）时单方面断开
- 不启用 pool_pre_ping：aiomysql 异步 ping 签名与 SQLAlchemy 同步 do_ping 不匹配，
  wait_timeout + pool_recycle 组合已等效覆盖
"""

from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。SQLAlchemy 2.x 风格的 DeclarativeBase。"""
    pass


settings = get_settings()
# SQLite（测试用内存库）不支持 pool_size / max_overflow，且无需 SET wait_timeout，
# 仅对 MySQL 等服务端库启用连接池调优与会话保活。
_is_sqlite = settings.db_url.startswith("sqlite")
_engine_kwargs: dict[str, Any] = {"echo": False, "pool_recycle": 300}
if not _is_sqlite:
    _engine_kwargs.update(pool_size=5, max_overflow=10)
engine = create_async_engine(settings.db_url, **_engine_kwargs)

# SQLite 生产场景默认关闭外键约束，导致 ON DELETE SET NULL/CASCADE 语义
# （如审计留存、数据源解绑操作）在 docs 手册承诺的行为不成立——显式开启。
# MySQL 无需此步（InnoDB 外键默认生效）。
if _is_sqlite:
    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_fk_on(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()



@event.listens_for(engine.sync_engine, "connect")
def _set_long_wait_timeout(dbapi_conn, connection_record):
    """每个新连接设置 wait_timeout=86400（24h），防止 MySQL 主动断开空闲连接。"""
    if _is_sqlite:
        return
    cursor = dbapi_conn.cursor()
    cursor.execute("SET SESSION wait_timeout=86400")
    cursor.close()


# Session 工厂。expire_on_commit=False：commit 后对象仍可访问已加载属性
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session():
    """FastAPI 依赖：为每个请求注入一个独立的 AsyncSession。"""
    async with SessionLocal() as session:
        yield session
