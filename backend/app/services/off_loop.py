"""有界线程池：把"等待子进程"从默认执行器里隔离出来。

背景（第 31 轮）：`asyncio.to_thread` 用的是**默认执行器**，大小是
`min(32, cpu+4)`（本机 8 核 → 12 个线程）。而本服务里"等子进程"的调用点
很多（/mock 候选匹配、capture、shadow preview、match-test），一次病态输入
就要占住一个线程 250ms 以上。12 个并发保存/请求就能把默认执行器占满，
其它 `to_thread`（文件 IO、其它等待）全部排队 —— 不冻 loop，但延迟尖峰。

这里给"等子进程"单独一个**有界**池：
- 默认 8 个 worker（可用 `MOCKAPI_OFFLOAD_WORKERS` 覆盖）；
- 不占默认执行器，其它 `to_thread` 不受影响；
- 池满时排队（不是拒绝）—— 请求只是慢，不会把进程拖死。

⚠️ 不要在这里做嵌套等待：线程里再 `await` 本池会死锁。
本模块的调用方都是"纯同步函数 + 子进程 IPC"，满足这个前提。
"""

from __future__ import annotations

import asyncio
import functools
import os
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

def _env_workers(name: str, default: int) -> int:
    """解析 worker 数；非法值回退默认（第 31 轮 A4：原来 import 期直接崩）。"""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return max(2, int(raw))
    except ValueError:
        import logging

        logging.getLogger(__name__).warning(
            "环境变量 %s=%r 不是整数，回退默认 %d", name, raw, default
        )
        return default


_WORKERS = _env_workers("MOCKAPI_OFFLOAD_WORKERS", 8)
#: 长任务（shadow-preview / match-test）单独一个池：它们单次可达数秒，
#: 混进热路径池会让 `/mock` 排队（第 31 轮 A2 实测 8 个 2s 任务 → 排队 1.96s）。
_LONG_WORKERS = _env_workers("MOCKAPI_OFFLOAD_LONG_WORKERS", 2)
_pool = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="offload")
_long_pool = ThreadPoolExecutor(
    max_workers=_LONG_WORKERS, thread_name_prefix="offload-long"
)


async def run(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """在专用有界池里跑同步函数。

    ⚠️ **必须显式传播 context**（第 35 轮 P0）：`loop.run_in_executor` 直接
    `executor.submit(func)`，**不复制当前 context** —— 于是 ContextVar 在
    worker 线程里读到的是默认值。实测：`begin_request_budget()` 在协程里设的
    请求预算，worker 里 `request_budget_left()` 恒返回 None，请求级预算
    在生产路径**完全失效**（200 个炸弹 7.84s / 0 次短路；同线程 4.02s / 26 次）。
    对照 `asyncio.to_thread` 用 `contextvars.copy_context().run(...)`，所以穿透成功。
    """
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    ctx = copy_context()
    return await loop.run_in_executor(_pool, ctx.run, call)


async def run_long(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """长任务专用池（与热路径隔离；池满排队，不占用 `/mock` 的 worker）。"""
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    ctx = copy_context()
    return await loop.run_in_executor(_long_pool, ctx.run, call)


def worker_count() -> int:
    """当前池容量（测试与运维观测用）。"""
    return _WORKERS


def long_worker_count() -> int:
    return _LONG_WORKERS


def shutdown() -> None:
    """关闭池（测试用；进程退出时由解释器兜底）。"""
    _pool.shutdown(wait=False, cancel_futures=True)
    _long_pool.shutdown(wait=False, cancel_futures=True)
