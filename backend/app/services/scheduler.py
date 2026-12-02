"""进程内轻量定时任务。

不引入 APScheduler/Celery：单容器定位下，一个 asyncio task per loop 足够。
多 worker 时每个进程都会启动，但日志与图片清理任务各自用 MySQL
``GET_LOCK`` 互斥，不会重复删除。
"""

from __future__ import annotations

import asyncio
import logging
import os

from app.db import SessionLocal
from app.services import log_writer, upstream_snapshots
from app.services.ai_image_cleanup import cleanup_once as cleanup_ai_images
from app.services.log_retention import DEFAULT_BATCH_SIZE, cleanup_once
from app.services.system_settings import get_bool_setting, get_int_setting

logger = logging.getLogger(__name__)

_tasks: list[asyncio.Task] = []
# 兼容既有测试/调用方对单个日志清理 task 的读取；start 后与 _tasks[0] 同对象。
_task: asyncio.Task | None = None
_upstream_task: asyncio.Task | None = None

#: 启动后先等一会儿再跑，避免和启动期 DB 连接/体检抢资源。
_FIRST_DELAY_S = 60.0
#: 上游快照清理周期（秒，默认 60s，可通过环境变量调整，下限 10s）。
_DEFAULT_UPSTREAM_CLEANUP_INTERVAL_S = 60.0


def _upstream_cleanup_interval_s() -> float:
    raw = os.getenv("SIMMOCK_UPSTREAM_CLEANUP_INTERVAL_S", "").strip()
    if not raw:
        return _DEFAULT_UPSTREAM_CLEANUP_INTERVAL_S
    try:
        val = float(raw)
        return max(10.0, min(86400.0, val))
    except ValueError:
        return _DEFAULT_UPSTREAM_CLEANUP_INTERVAL_S


def is_running() -> bool:
    """后台调度器是否有存活任务。"""
    return bool(_tasks) and any(not t.done() for t in _tasks)


def is_upstream_cleanup_running() -> bool:
    """精准判断上游快照后台清理任务是否存活，避免其他任务存活时热路径误跳过兜底。"""
    return _upstream_task is not None and not _upstream_task.done()


async def _read_settings() -> tuple[bool, int, int]:
    async with SessionLocal() as session:
        enabled = await get_bool_setting(session, "log_cleanup_enabled", True)
        interval_h = await get_int_setting(session, "log_cleanup_interval_h", 24)
        batch = await get_int_setting(session, "log_cleanup_batch", DEFAULT_BATCH_SIZE)
    return enabled, max(1, min(168, interval_h)), max(100, min(50000, batch))


async def _read_ai_image_settings() -> tuple[int, int]:
    async with SessionLocal() as session:
        interval_h = await get_int_setting(session, "ai_image_cleanup_interval_h", 24)
        batch = await get_int_setting(session, "ai_image_cleanup_batch", 200)
    # 与 SETTING_DEFS 的两项 max 保持一致；日志清理仍用 _read_settings 的口径。
    return max(1, min(720, interval_h)), max(1, min(5000, batch))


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


async def _ai_image_loop() -> None:
    await asyncio.sleep(_FIRST_DELAY_S)
    while True:
        interval_h = 24
        try:
            interval_h, batch = await _read_ai_image_settings()
            await cleanup_ai_images(batch)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— 定时任务失败不能拖垮进程
            logger.exception("AI 图片过期清理失败，下个周期重试")
        await asyncio.sleep(interval_h * 3600)


async def _upstream_snapshot_loop() -> None:
    await asyncio.sleep(_FIRST_DELAY_S)
    while True:
        try:
            await upstream_snapshots.cleanup_all_projects()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— 定时任务失败不能拖垮进程
            logger.exception("上游快照后台清理失败，下个周期重试")
        await asyncio.sleep(_upstream_cleanup_interval_s())


async def start() -> None:
    global _task, _tasks, _upstream_task
    if _tasks:
        return
    _upstream_task = asyncio.create_task(
        _upstream_snapshot_loop(), name="upstream-snapshot-cleanup"
    )
    _tasks = [
        asyncio.create_task(_loop(), name="log-retention-cleanup"),
        asyncio.create_task(_ai_image_loop(), name="ai-image-cleanup"),
        _upstream_task,
    ]
    _task = _tasks[0]
    await log_writer.start()
    logger.info("日志保留与资源清理定时任务已启动（首次延迟 %.0fs）", _FIRST_DELAY_S)


async def stop() -> None:
    global _task, _tasks, _upstream_task
    tasks, _tasks, _task, _upstream_task = _tasks, [], None, None
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
    # 先停定时清理，再 flush 日志队列；顺序反了会在 flush 期间继续触发清理。
    await log_writer.stop()
    logger.info("日志保留与 AI 图片清理定时任务已停止")
