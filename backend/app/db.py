"""数据库引擎与 Session 工厂。

连接保活策略（不修改 MySQL 服务端配置）：
- pool_recycle=300：每 5 分钟回收连接，远小于 MySQL 默认 wait_timeout（8h）
- connect 事件：每个新连接执行 SET SESSION wait_timeout=86400，
  把本会话的空闲超时拉到 24h，防止 MySQL 在进程空闲（如过夜）时单方面断开
- 不启用 pool_pre_ping：aiomysql 异步 ping 签名与 SQLAlchemy 同步 do_ping 不匹配，
  wait_timeout + pool_recycle 组合已等效覆盖
"""

import logging
import os
import sys
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。SQLAlchemy 2.x 风格的 DeclarativeBase。"""
    pass


def _protected_dev_db_names() -> set[str]:
    names = {
        "simmock", "simmock_dev", "simmock_prod", "simmock_production",
    }
    env_file = Path(__file__).resolve().parents[1] / ".env"
    try:
        if env_file.exists():
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line.startswith("SIMMOCK_DB_URL="):
                    url = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if url.startswith("mysql"):
                        db_name = make_url(url).database
                        if db_name:
                            names.add(db_name.lower())
    except Exception:  # noqa: BLE001 — 读取 .env 异常不阻断启动
        pass
    return names


def _guard_dev_db_in_pytest(db_url: str) -> None:
    """pytest 进程严禁直连开发库，避免跳过 conftest 时误删开发数据。"""
    in_pytest = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if not in_pytest or os.environ.get("SIMMOCK_ALLOW_DEV_DB_IN_PYTEST") == "1":
        return
    try:
        db_name = (make_url(db_url).database or "").strip().lower()
    except Exception:  # noqa: BLE001
        return
    if db_name in _protected_dev_db_names():
        raise RuntimeError(
            f"拒绝在 pytest 进程中连接受保护开发库 {db_name!r}，"
            "请先设置 SIMMOCK_DB_URL/SIMMOCK_TEST_DB_URL 指向测试库"
        )


settings = get_settings()
_guard_dev_db_in_pytest(settings.db_url)
# 应用自身存储只支持 MySQL（config.py 的 db_url 校验拒绝 sqlite），所以连接池
# 调优与会话保活无条件启用。历史上这里按 `db_url.startswith("sqlite")` 分过
# 两档：内存 SQLite 不支持 pool_size/max_overflow，也不需要 wait_timeout。
engine = create_async_engine(
    settings.db_url,
    echo=False,
    pool_recycle=settings.db_pool_recycle,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout,
)


@event.listens_for(engine.sync_engine, "connect")
def _set_long_wait_timeout(dbapi_conn, connection_record):
    """每个新连接设置 wait_timeout=86400（24h），防止 MySQL 主动断开空闲连接。"""
    cursor = dbapi_conn.cursor()
    cursor.execute("SET SESSION wait_timeout=86400")
    cursor.close()


class SimMockAsyncSession(AsyncSession):
    """支持在事务 commit 成功后统一清理已脱钩存储对象的 AsyncSession。"""

    _supports_post_commit_purge = True

    async def commit(self) -> None:
        pending_objs = set(self.info.pop("_pending_purge_object_ids", ()) or ())
        await super().commit()
        if pending_objs:
            from app.services.ai_image_cleanup import drain_pending_image_purges

            try:
                await drain_pending_image_purges(pending_objs, bind=self.bind)
            except Exception:  # noqa: BLE001 — 物理/孤儿对象兜底由 cleanup_once/_orphan_gc 覆盖
                logger.exception("commit 后清理待回收图片存储对象失败")

    async def rollback(self) -> None:
        self.info.pop("_pending_purge_object_ids", None)
        await super().rollback()


# Session 工厂。expire_on_commit=False：commit 后对象仍可访问已加载属性
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=SimMockAsyncSession)


async def get_session():
    """FastAPI 依赖：为每个请求注入一个独立的 AsyncSession。"""
    async with SessionLocal() as session:
        yield session
