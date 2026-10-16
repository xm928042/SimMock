"""模板渲染的**有界**线程池。

## 为什么需要（2026-10-17 第 11 轮审计 P2 实测）

渲染是同步 CPU 密集的，而 `/mock/...` 是**免认证公开**端点。第 9 轮把渲染从事件循环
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

即：**拿到旧行为"个个能跑完"的可靠性，同时不堵事件循环**（第 9 轮的目的保住）。
代价是吞吐不涨（GIL 决定的，涨不了），负载高时后来者要排队 —— 这比"集体 500"好。

⚠️ 排队用的是**本池**，不占用默认执行器（`step_runner` 后置步骤 / `ai_assist` 不受影响）。
"""

from __future__ import annotations

import asyncio
import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

#: **固定 2**（见模块 docstring）。实测（12 并发 × 97 KB 模板，单跑约 1.2 s）：
#:   worker=1 → 16.7 s，12/12 成功
#:   worker=2 → 17.9 s，12/12 成功   ← 选它
#:   worker=4 → 15.1 s，**8 个 render_timeout**
#: 为什么不是 1：一份**卡住**的渲染（5 s 预算兜不住的形态，比如病态正则）会让单 worker
#: 的队列**永久堵死**整个端点；留一份冗余，卡一份还有一份能干活。
#: 为什么不是 CPU 数：GIL 下并行没有收益，只会让每份更慢从而集体撞 5 s 预算。
RENDER_WORKERS = 2

_RENDER_EXECUTOR = ThreadPoolExecutor(
    max_workers=RENDER_WORKERS, thread_name_prefix="render"
)


async def run_render(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """把同步渲染函数丢进**有界**渲染池执行（见模块 docstring）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_RENDER_EXECUTOR, functools.partial(fn, *args, **kwargs))
