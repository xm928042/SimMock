"""按项目保留期清理请求日志。

**专用连接**：MySQL ``GET_LOCK`` 是连接级的；如果用 ORM session 且每批
  ``commit()``，连接可能被归还/切换，``RELEASE_LOCK`` 就释放不到原锁。
  这里直接 ``engine.connect()``，锁与所有 DELETE 都在同一条连接上。
**分批删除**：``DELETE ... ORDER BY id LIMIT n``，每批 commit，避免一条大
  DELETE 长时间持锁、undo 膨胀。
**NULL 不猜**：``created_at IS NULL`` 的行无法判定年龄，本函数不删；
  迁移会先把 NULL 回填成迁移时刻。
**可重入**：多实例同时跑时只有一个拿到锁，其余返回 ``locked=True``。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from app.db import engine
from app.services.db_lock_name import (
    acquire_named_lock as acquire_lock,
    derive_lock_name,
    release_named_lock as release_lock,
)

logger = logging.getLogger(__name__)

#: 多 worker 互斥锁名（MySQL GET_LOCK 是按库隔离的连接级锁）。
LOCK_NAME = "log_cleanup"

#: 默认每批删除条数；系统设置 log_cleanup_batch 可覆盖（100–50000）。
DEFAULT_BATCH_SIZE = 5000


def _lock_name() -> str:
    return derive_lock_name(LOCK_NAME)


async def cleanup_once(
    *,
    project_id: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行一次清理，返回统计信息。

    ``project_id`` 为空时清理所有设置了保留期的项目；指定时只清该项目。
    项目保留期为 NULL（永久保留）时跳过。
    """
    if batch_size < 1:
        raise ValueError("batch_size 必须 >= 1")
    current = now or datetime.now(timezone.utc).replace(tzinfo=None)
    lock_name = _lock_name()
    result: dict[str, Any] = {
        "locked": False,
        "deleted": 0,
        "projects": 0,
        "batches": 0,
        "cutoff": None,
    }

    cleaned_pids: set[int] = set()
    async with engine.connect() as conn:
        got = await acquire_lock(conn, lock_name)
        if got != 1:
            result["locked"] = True
            return result
        try:
            sql = (
                "SELECT id, log_retention_days FROM simmock_projects "
                "WHERE log_retention_days IS NOT NULL"
            )
            params: dict[str, Any] = {}
            if project_id is not None:
                sql += " AND id = :pid"
                params["pid"] = project_id
            rows = (await conn.execute(text(sql), params)).all()

            for pid, days in rows:
                if not days or int(days) < 1:
                    continue
                cutoff = current - timedelta(days=int(days))
                result["cutoff"] = cutoff.isoformat(timespec="seconds")
                result["projects"] += 1
                while True:
                    res = await conn.execute(
                        text(
                            "DELETE FROM simmock_request_logs "
                            "WHERE project_id = :pid "
                            "  AND created_at IS NOT NULL "
                            "  AND created_at < :cutoff "
                            "ORDER BY created_at ASC, id ASC LIMIT :n"
                        ),
                        {"pid": pid, "cutoff": cutoff, "n": batch_size},
                    )
                    await conn.commit()
                    n = int(res.rowcount or 0)
                    if n > 0:
                        cleaned_pids.add(int(pid))
                    result["deleted"] += n
                    result["batches"] += 1
                    if n < batch_size:
                        break
                    # 让出事件循环，避免长清理把 API 饿死
                    await asyncio.sleep(0)
        finally:
            try:
                await release_lock(conn, lock_name)
                await conn.commit()
            except Exception:  # noqa: BLE001 —— 连接已断时锁会随连接释放
                logger.warning("释放日志清理锁失败（连接可能已断）", exc_info=True)
            if cleaned_pids:
                from app.services import log_stats

                for pid in cleaned_pids:
                    log_stats.clear_cache(pid)

    if result["deleted"]:
        logger.info(
            "日志清理完成：projects=%s deleted=%s batches=%s",
            result["projects"], result["deleted"], result["batches"],
        )
    return result
