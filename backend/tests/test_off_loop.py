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


def test_off_loop_propagates_contextvars():
    """第 35 轮 P0：`run_in_executor` **不复制 context**，ContextVar 会静默失效。

    实测（复现脚本 /tmp/verify_ctx.py）：修复前 off_loop 路径读到 None、
    请求级预算 0 次短路；同线程 26 次短路。这个守卫钉住传播本身。
    """
    from contextvars import ContextVar

    var: ContextVar[str] = ContextVar("probe_ctx", default="<unset>")

    async def main():
        var.set("from-loop")
        return await off_loop.run(var.get)

    assert asyncio.run(main()) == "from-loop", (
        "off_loop.run 没有传播 context —— 依赖 ContextVar 的逻辑（请求级预算）"
        "在 worker 线程里读到的会是默认值"
    )


def test_off_loop_long_pool_also_propagates_contextvars():
    """第 35 轮 P0：长任务池同样要传播（热池守卫覆盖不到这条路径）。

    变异验证：只把 `run_long` 的 `ctx.run` 删掉，热池那条仍绿 —— 本用例红。
    """
    from contextvars import ContextVar

    var: ContextVar[str] = ContextVar("probe_ctx_long", default="<unset>")

    async def main():
        var.set("from-loop-long")
        return await off_loop.run_long(var.get)

    assert asyncio.run(main()) == "from-loop-long", (
        "off_loop.run_long 没有传播 context"
    )
