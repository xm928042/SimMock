"""MySQL ``GET_LOCK`` 锁名的唯一派生实现。

规则（两个清理任务共用）：

- 历史形态 ``simmock:{prefix}:{database}`` 总长 ≤ ``LOCK_NAME_MAX_LEN``
  （MySQL 上限 64）时逐字返回，保证滚动升级期间新旧进程争同一把锁；
- 超长时返回 ``simmock:{prefix}:h:{sha256(database) 前 24 位}``，
  总长受限、可诊断，且不同库名不会映射到同一锁名。
- 显式传入空库名时回落 ``default``（与历史公式的 ``or "default"`` 一致）。
- 前缀长到哈希形态也放不下时抛 ``ValueError``，不产生超长锁名。
"""

from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable

from sqlalchemy import text

from app.db import engine

_lock_logger = logging.getLogger(__name__)

#: MySQL GET_LOCK 名称上限 64 字符（8.0.44 实测 64 可用、65 报 4163）。
LOCK_NAME_MAX_LEN = 64

#: 超长库名使用的 sha256 十六进制前缀长度。
LONG_LOCK_HASH_CHARS = 24


def derive_lock_name(prefix: str, database: str | None = None) -> str:
    """按库名派生锁名；``database`` 缺省取当前 engine 的库名。"""
    if database is None:
        database = getattr(engine.url, "database", None) or "default"
    database = database or "default"
    legacy = f"simmock:{prefix}:{database}"
    if len(legacy) <= LOCK_NAME_MAX_LEN:
        return legacy
    head = f"simmock:{prefix}:h:"
    if len(head) + LONG_LOCK_HASH_CHARS > LOCK_NAME_MAX_LEN:
        raise ValueError(
            f"锁名前缀过长，无法在 {LOCK_NAME_MAX_LEN} 字符内派生: {prefix!r}"
        )
    digest = hashlib.sha256(database.encode("utf-8")).hexdigest()
    return f"{head}{digest[:LONG_LOCK_HASH_CHARS]}"


async def acquire_named_lock(conn: Any, name: str, timeout_s: int = 0) -> int:
    """在专用连接上取 MySQL 连接级互斥锁；返回 1=成功，0=被占用/超时。"""
    return int(
        (
            await conn.execute(
                text("SELECT GET_LOCK(:name, :timeout)"),
                {"name": name, "timeout": int(timeout_s)},
            )
        ).scalar()
        or 0
    )


async def release_named_lock(conn: Any, name: str) -> None:
    """在同一条连接上释放 MySQL 连接级互斥锁（事务边界由调用方提交）。"""
    await conn.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": name})


@asynccontextmanager
async def mysql_named_lock(
    name: str,
    *,
    timeout_s: int = 0,
    bind_engine: Any = None,
    on_busy: Callable[[], BaseException] | None = None,
) -> AsyncIterator[bool]:
    """独立连接持有 MySQL GET_LOCK，yield 是否成功抢锁（或由 on_busy 抛业务异常）。"""
    eng = bind_engine or engine
    async with eng.connect() as conn:
        got = await acquire_named_lock(conn, name, timeout_s=timeout_s)
        if got != 1:
            if on_busy is not None:
                raise on_busy()
            yield False
            return
        try:
            yield True
        finally:
            try:
                await release_named_lock(conn, name)
                await conn.commit()
            except Exception:  # noqa: BLE001 —— 连接已断时锁会随连接释放
                _lock_logger.warning("释放 MySQL 命名锁失败：%s", name, exc_info=True)
