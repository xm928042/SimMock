"""模板渲染的**有界**线程池。

## 为什么需要

挪进 `asyncio.to_thread` 后，事件循环不再被堵（这是目的，达成），但**默认执行器是
`min(32, cpu+4)` 且全进程共享** —— 于是：

    24 个并发请求 × 一份 162 KB 模板（单跑 915 ms）：
      直接调用（旧）：串行 24 次 = 18.1 s，**24/24 成功**
      asyncio.to_thread（默认池）：11.5 s，**23/24 报 render_timeout**（GIL 争抢把
        墙钟预算 5 s 吃光），而且把 `step_runner` / `ai_assist` 的线程也挤住

即"并发即超时"：改之前每份渲染独占 CPU、个个成功（代价是堵住循环），改之后循环不堵了
但负载下**集体失败**。两者都不对。

## 这里怎么做：**串行化**（worker = 1）

第一版我按"CPU 数"设了 8 个 worker，实测**还是 24/24 超时**（15.6 s）—— 因为渲染是
**纯 Python**，GIL 决定它**本质上不能并行**：8 个线程同时跑，每个只拿到 1/8 的 CPU，
墙钟耗时 ×8 → 照样撞 5 s 预算。**并行在这里没有收益，只有集体超时。**

所以 worker 固定 2：几乎串行地渲染，每份都能拿到完整 CPU，墙钟 ≈ 单跑值（预算不触发），
请求在池里**排队**。实测：

    24 并发 × 97 KB 模板：串行 28.8 s，**24/24 成功**，事件循环全程响应

即：**拿到旧行为"个个能跑完"的可靠性，同时不堵事件循环**。
代价是吞吐不涨（GIL 决定的，涨不了），负载高时后来者要排队 —— 这比"集体 500"好。

⚠️ 排队用的是**本池**，不占用默认执行器（`step_runner` 后置步骤 / `ai_assist` 不受影响）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from app.services import metrics
from app.template.budget import _RENDER_BUDGET_MS


def _read_int_env(
    name: str, default: int, *, low: int = 0, high: int | None = None
) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    val = max(low, val)
    if high is not None:
        val = min(high, val)
    return val


#: 默认 2（见模块 docstring），可通过 SIMMOCK_RENDER_WORKERS（1..16）按环境调整。
RENDER_WORKERS = _read_int_env("SIMMOCK_RENDER_WORKERS", 2, low=1, high=16)

#: 预览 / 校验 / 试算 / AI lint 专用渲染线程数，避免工具请求与公开 /mock 互相挤占。
RENDER_TOOL_WORKERS = _read_int_env("SIMMOCK_TOOL_RENDER_WORKERS", 2, low=1, high=16)

#: 大模板阈值：超过这个字节数走独立的大模板执行器，避免把
#: 2 个 small worker 都占住、让小请求排到 3s 超时。
RENDER_LARGE_BYTES = _read_int_env("SIMMOCK_RENDER_LARGE_BYTES", 64 * 1024)
#: 大模板执行器线程数；0 表示关闭隔离（回退单池）。
RENDER_LARGE_WORKERS = _read_int_env("SIMMOCK_RENDER_LARGE_WORKERS", 1, low=0, high=8)

_RENDER_EXECUTOR = ThreadPoolExecutor(
    max_workers=RENDER_WORKERS, thread_name_prefix="render"
)
_TOOL_EXECUTOR = ThreadPoolExecutor(
    max_workers=RENDER_TOOL_WORKERS, thread_name_prefix="render-tool"
)
_RENDER_LARGE_EXECUTOR: ThreadPoolExecutor | None = (
    ThreadPoolExecutor(
        max_workers=max(1, RENDER_LARGE_WORKERS), thread_name_prefix="render-large"
    )
    if RENDER_LARGE_WORKERS > 0
    else None
)


#: 调用侧超时：渲染预算（`budget._RENDER_BUDGET_MS`）+ 余量。超了就返回错误，
#: 而不是让请求**无限排队**。
RENDER_CALL_TIMEOUT_S = (_RENDER_BUDGET_MS / 1000.0) + 10.0

#: **排队**等待的上限（从提交到线程真正开始跑）。超过就立刻返回 `render_busy`。
#: ⚠️ 为什么需要：池只有 2 个线程，`wait_for` 的
#: 15s 从**提交**开始计时，而隔离层的内层硬超时（10s）从**开始渲染**才计时。
#: 一个请求排队 6s + 渲染 10s = 16s > 15s：客户端先拿 500，线程却还要再跑 10s；
#: 两个这样的请求就把 2 个线程 + 2 个 worker 全占住，后续**正常请求连跑都跑不到**、
#: 只能在 15s 后超时。把"排队"与"执行"分开计时之后：
#:   - 排不上队 → 3s 内 `render_busy`（快速失败，不假装在渲染）；
#:   - 排上了 → 拿到完整的 15s，一定覆盖内层 10s 的 kill。
RENDER_QUEUE_TIMEOUT_S = 3.0
#: 大模板排队上限。大模板单跑本来就久，给比 small 更宽的排队窗口；但仍
#: 远小于调用超时，排不上就快速失败，不让请求无限等。
RENDER_LARGE_QUEUE_TIMEOUT_S = 5.0


def _executor_for(
    template_size: int, pool: str = "mock"
) -> tuple[ThreadPoolExecutor, float, str]:
    """按池名与模板大小选执行器：返回 (executor, 排队超时, 池名)。"""
    if pool == "tool":
        return _TOOL_EXECUTOR, RENDER_QUEUE_TIMEOUT_S, "tool"
    if _RENDER_LARGE_EXECUTOR is not None and (
        pool == "large"
        or (RENDER_LARGE_BYTES > 0 and template_size > RENDER_LARGE_BYTES)
    ):
        return _RENDER_LARGE_EXECUTOR, RENDER_LARGE_QUEUE_TIMEOUT_S, "large"
    return _RENDER_EXECUTOR, RENDER_QUEUE_TIMEOUT_S, "small"


def _pending(executor: ThreadPoolExecutor) -> int:
    try:
        return int(executor._work_queue.qsize())  # noqa: SLF001
    except Exception:  # noqa: BLE001 —— 实现细节变化时降级
        return -1


def pool_stats() -> dict[str, Any]:
    """只读状态：给 /health/ready 与运维排障用，不触发建池。

    ``pending`` 取线程池工作队列长度（CPython 的 ``_work_queue`` 是
    ``SimpleQueue``，有 ``qsize()``）；取不到时返回 -1，不让观测接口 500。
    """
    pending = _pending(_RENDER_EXECUTOR)
    large_pending = (
        _pending(_RENDER_LARGE_EXECUTOR) if _RENDER_LARGE_EXECUTOR is not None else -1
    )
    tool_pending = _pending(_TOOL_EXECUTOR)
    return {
        "ok": True,
        "workers": RENDER_WORKERS,
        "pending": pending,
        "queue_timeout_s": RENDER_QUEUE_TIMEOUT_S,
        "call_timeout_s": RENDER_CALL_TIMEOUT_S,
        "large": {
            "enabled": _RENDER_LARGE_EXECUTOR is not None,
            "workers": RENDER_LARGE_WORKERS,
            "pending": large_pending,
            "threshold_bytes": RENDER_LARGE_BYTES,
            "queue_timeout_s": RENDER_LARGE_QUEUE_TIMEOUT_S,
        },
        "tool": {
            "workers": RENDER_TOOL_WORKERS,
            "pending": tool_pending,
            "queue_timeout_s": RENDER_QUEUE_TIMEOUT_S,
        },
    }


async def run_render(
    fn: Callable[..., Any],
    *args: Any,
    template_size: int = 0,
    pool: str = "mock",
    **kwargs: Any,
) -> Any:
    """把同步渲染函数丢进**有界**渲染池执行（见模块 docstring）。

        ⚠️ **带调用侧超时**：池只有 2 个 worker，而线程**杀不掉**
        （Python 没有强制中断 ✗）—— 一份卡住的渲染会永久占住一个 worker，两份就把端点堵死
        （改之前用默认池 `min(32, cpu+4)`，能扛 32 份）。加 `wait_for` 后：调用方**立刻**拿到
        500，而不是无限排队等一个永远不会来的结果。

        ⚠️ 诚实说明：`wait_for` 只解除**等待**，**杀不掉那个线程** —— 卡住的 worker 仍然泄漏。
        真正的硬界要在子进程里跑（能 `kill`），那是更大的改动；这里先把"静默无限排队"变成
        "响亮失败"，并靠 `template.budget` + 沙箱的 `**` 闸（见 `_reject_pow_bomb`）从源头减少
        卡住的形态。
    """
    loop = asyncio.get_running_loop()
    from app.template.errors import TemplateRenderError

    executor, queue_timeout_s, pool_name = _executor_for(template_size, pool=pool)
    started = asyncio.Event()
    submitted_at = time.perf_counter()
    exec_started_holder = [submitted_at]

    def _run() -> Any:
        exec_started_holder[0] = time.perf_counter()
        # `asyncio.Event.set` 不是线程安全的 —— 必须回到事件循环线程里 set。
        loop.call_soon_threadsafe(started.set)
        return fn(*args, **kwargs)

    fut = loop.run_in_executor(executor, _run)
    try:
        # ---- ① 排队阶段：排不上就快速失败（见 `RENDER_QUEUE_TIMEOUT_S`）----
        try:
            await asyncio.wait_for(started.wait(), timeout=queue_timeout_s)
        except asyncio.TimeoutError:
            fut.cancel()          # 还没开始 → 能真的取消；开始了就取消不了（见下）
            metrics.record_render(
                pool_name, "queue_timeout", time.perf_counter() - submitted_at, 0.0
            )
            logging.getLogger(__name__).warning(
                "渲染池排队超过 %.0fs（pool=%s），已快速失败",
                queue_timeout_s, pool_name,
            )
            raise TemplateRenderError(
                "render_busy",
                f"渲染服务繁忙（排队超过 {queue_timeout_s:.0f}s），请稍后重试。",
                message_en=(
                    f"The render service is busy (queued for more than "
                    f"{queue_timeout_s:.0f}s). Please try again later."
                ),
            ) from None
        # ---- ② 执行阶段：从**真正开始**计时，覆盖隔离层的内层硬超时 ----
        exec_started = exec_started_holder[0]
        queue_wait_s = max(0.0, exec_started - submitted_at)
        try:
            res = await asyncio.wait_for(fut, timeout=RENDER_CALL_TIMEOUT_S)
        except asyncio.TimeoutError:
            metrics.record_render(
                pool_name,
                "call_timeout",
                queue_wait_s,
                time.perf_counter() - exec_started,
            )
            raise
        except Exception:
            metrics.record_render(
                pool_name,
                "error",
                queue_wait_s,
                time.perf_counter() - exec_started,
            )
            raise
        metrics.record_render(
            pool_name, "ok", queue_wait_s, time.perf_counter() - exec_started
        )
        return res
    except asyncio.TimeoutError:
        # ⚠️ **必须留日志**：线程杀不掉，超时后那个 worker
        # **仍然被占**，两份就把端点整体降级 —— 而原先这件事**没有任何可观测信号**
        # （没指标、没队列深度、没日志，只有抛错文案里一句"可能仍在跑"）。
        logging.getLogger(__name__).error(
            "渲染超时 %.0fs，worker 可能仍被占用（pool=%s，占满后端点会排队）",
            RENDER_CALL_TIMEOUT_S, pool_name,
        )
        raise TemplateRenderError(
            "render_timeout",
            f"模板渲染超过 {RENDER_CALL_TIMEOUT_S:.0f}s 仍未返回（已放弃等待；"
            "服务端线程可能仍在跑，请检查模板里有没有超大计算）。",
            message_en=(
                f"Template rendering did not return within "
                f"{RENDER_CALL_TIMEOUT_S:.0f}s (waiting has been abandoned; the "
                "server thread may still be running — check the template for "
                "oversized computations)."
            ),
        ) from None
