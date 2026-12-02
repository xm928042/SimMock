"""健康检查端点。

用途：
Docker/K8s 的 liveness/readiness probe
运维监控 Mock 平台是否存活
暴露内部队列/渲染池状态，供 dashboard 与排障使用

设计：
``GET /health`` 是 **liveness**：只要进程还能处理请求就 200，不碰 DB。
  仅供人工排障与外部监控；Dockerfile 的 HEALTHCHECK 打的是 readiness
  （``/health/ready``）——后者才真连 DB，"容器 healthy 但每个请求 500"的假绿灯
  更危险。DB 短暂抖动由 HEALTHCHECK 的 ``--retries`` / ``--start-period`` 吸收。
``GET /health/ready`` 是 **readiness**：真正探测 DB（唯一硬依赖），并附带
  渲染池/日志队列的只读状态。DB 不可用返回 503，供 K8s 摘流量。
两个端点都不需要认证，也不返回 DSN、账号、密钥等敏感信息。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.db import SessionLocal

logger = logging.getLogger(__name__)

router = APIRouter()

APP_VERSION = "1.0.0"
_STARTED_AT = time.monotonic()


def _pool_stats() -> dict[str, Any]:
    """渲染池状态。两套池都要报：线程池 + 常驻子进程池。

    任何一套池的探测失败都不能让健康检查本身 500——运维端点必须比被观测对象
    更稳，所以这里全部降级为 ``ok: false`` + 简短错误。
    """
    stats: dict[str, Any] = {}
    try:
        from app.services import render_pool

        stats["thread_pool"] = render_pool.pool_stats()
    except Exception as exc:  # noqa: BLE001 —— 健康检查不能因观测失败而崩
        stats["thread_pool"] = {"ok": False, "detail": type(exc).__name__}
    try:
        from app.services import render_isolated

        stats["process_pool"] = render_isolated.pool_stats()
    except Exception as exc:  # noqa: BLE001
        stats["process_pool"] = {"ok": False, "detail": type(exc).__name__}
    return stats


def _queue_stats() -> dict[str, Any]:
    """日志队列状态；之前是占位实现（enabled=False）。"""
    try:
        from app.services import log_writer

        return log_writer.queue_stats()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": type(exc).__name__, "size": 0}


async def _check_db(timeout_s: float = 2.0) -> dict[str, Any]:
    """执行 ``SELECT 1``；超时/异常都转成结构化结果，不向上抛。"""
    started = time.monotonic()
    try:
        async with SessionLocal() as session:
            await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=timeout_s)
        return {
            "ok": True,
            "detail": "ok",
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
        }
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "detail": f"timeout after {timeout_s}s",
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
        }
    except Exception as exc:  # noqa: BLE001 —— 连接失败/鉴权失败/库不存在都算未就绪
        # 对外只回稳定错误码：MySQL 异常原文可能带账号/主机（Access denied
        # for user 'mockuser'@'172.x'），未认证的 /health/ready 不应回显。
        logger.warning("readiness DB check failed: %s", exc, exc_info=True)
        return {
            "ok": False,
            "detail": "db_unavailable",
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
        }


@router.get("/health")
async def health() -> dict[str, Any]:
    """Liveness：进程活着就 200。

    保留 ``queue_size`` 字段兼容既有运维脚本/测试；不查 DB，因此 DB 挂掉时
    这里仍然 200（这是 liveness 的语义，不是漏检）。
    """
    queue = _queue_stats()
    return {
        "status": "ok",
        "version": APP_VERSION,
        "uptime_s": round(time.monotonic() - _STARTED_AT, 1),
        "queue_size": int(queue.get("size", 0) or 0),
    }


@router.get("/health/ready")
async def health_ready() -> JSONResponse:
    """Readiness：DB 可用才 200；渲染池/日志队列只报状态，不单独判失败。

    渲染池是懒建的（首个渲染请求才 spawn 子进程），启动后短暂 ``workers=0``
    是正常状态；把它当硬失败会让刚启动的实例永远摘流量。
    """
    db, pools, queue = await asyncio.gather(
        _check_db(),
        asyncio.to_thread(_pool_stats),
        asyncio.to_thread(_queue_stats),
    )
    ready = bool(db.get("ok"))
    body = {
        "status": "ok" if ready else "degraded",
        "version": APP_VERSION,
        "uptime_s": round(time.monotonic() - _STARTED_AT, 1),
        "checks": {
            "db": db,
            "render": pools,
            "log_queue": queue,
        },
    }
    return JSONResponse(status_code=200 if ready else 503, content=body)
