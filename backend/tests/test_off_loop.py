"""专用有界执行器（第 31 轮）。

`asyncio.to_thread` 用默认执行器（min(32, cpu+4)，本机 12 个线程）；
"等子进程"的调用点一多就会把它占满，拖慢其它 `to_thread`。这组守卫钉：
专用池真的在用、容量可观测、异常原样传播。
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from app.services import off_loop


def test_off_loop_uses_dedicated_pool():
    async def main():
        return await off_loop.run(lambda: threading.current_thread().name)

    name = asyncio.run(main())
    assert name.startswith("offload"), f"没走专用池：{name}"
    assert off_loop.worker_count() >= 2


def test_off_loop_propagates_exceptions():
    async def main():
        def boom():
            raise ValueError("boom")
        await off_loop.run(boom)

    with pytest.raises(ValueError, match="boom"):
        asyncio.run(main())


def test_off_loop_passes_args():
    async def main():
        return await off_loop.run(lambda a, b=0: a + b, 1, b=2)

    assert asyncio.run(main()) == 3


def test_long_tasks_use_a_separate_pool():
    """第 31 轮 A2：长任务（shadow/match-test）不能占满热路径池。"""
    async def main():
        return await off_loop.run_long(lambda: threading.current_thread().name)

    name = asyncio.run(main())
    assert name.startswith("offload-long"), name
    assert off_loop.long_worker_count() >= 2
