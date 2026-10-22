"""进程内轻量定时任务（WP2）。

不引入 APScheduler/Celery：单容器定位下，一个 asyncio task 足够。
多 worker 时每个进程都会启动，但清理任务用 MySQL ``GET_LOCK`` 互斥，
不会重复删除。
"""

from __future__ import annotations

import asyncio
import logging

from app.db import SessionLocal
from app.services import log_writer
from app.services.log_retention import DEFAULT_BATCH_SIZE, cleanup_once
from app.services.system_settings import get_bool_setting, get_int_setting

logger = logging.getLogger(__name__)

_task: asyncio.Task | None = None

#: 启动后先等一会儿再跑，避免和启动期 DB 连接/体检抢资源。
_FIRST_DELAY_S = 60.0


async def _read_settings() -> tuple[bool, int, int]:
    async with SessionLocal() as session:
        enabled = await get_bool_setting(session, "log_cleanup_enabled", True)
        interval_h = await get_int_setting(session, "log_cleanup_interval_h", 24)
        batch = await get_int_setting(session, "log_cleanup_batch", DEFAULT_BATCH_SIZE)
    return enabled, max(1, min(168, interval_h)), max(100, min(50000, batch))


async def _loop() -> None:
    await asyncio.sleep(_FIRST_DELAY_S)
    while True:
        interval_h = 24
        try:
            enabled, interval_h, batch = await _read_settings()
            if enabled:
                await cleanup_once(batch_size=batch)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— 定时任务失败不能拖垮进程
            logger.exception("日志保留清理失败，下个周期重试")
        await asyncio.sleep(interval_h * 3600)


async def start() -> None:
    global _task
    if _task is not None and not _task.done():
        return
    _task = asyncio.create_task(_loop(), name="log-retention-cleanup")
    await log_writer.start()
    logger.info("日志保留清理定时任务已启动（首次延迟 %.0fs）", _FIRST_DELAY_S)


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    # 先停定时清理，再 flush 日志队列；顺序反了会在 flush 期间继续触发清理。
    await log_writer.stop()
    logger.info("日志保留清理定时任务已停止")
