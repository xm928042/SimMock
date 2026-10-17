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
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

_WORKERS = max(2, int(os.environ.get("MOCKAPI_OFFLOAD_WORKERS", "8")))
_pool = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="offload")


async def run(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """在专用有界池里跑同步函数（语义与 `asyncio.to_thread` 一致）。"""
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    return await loop.run_in_executor(_pool, call)


def worker_count() -> int:
    """当前池容量（测试与运维观测用）。"""
    return _WORKERS


def shutdown() -> None:
    """关闭池（测试用；进程退出时由解释器兜底）。"""
    _pool.shutdown(wait=False, cancel_futures=True)
