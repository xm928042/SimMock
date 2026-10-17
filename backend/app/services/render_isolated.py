"""**进程隔离**的模板渲染 —— 求值层的硬界。

## 为什么必须是进程（2026-10-17 第 12–14 轮审计的架构结论）

`/mock/...` 是**免认证公开**端点，模板来自用户可控的 `response_body`。而渲染的成本可以
全部落在**一次 C 调用**里：

    ${10**100000000}        实测 302 s（CPython `long_pow`）
    ${"a"*1000000000}       7.4 s / 1 GB
    ${[0]*100000000}        3.2 s / 800 MB
    ${faker.pylist(1e7)}    47 s / 801 MB

`budget.check_budget()` 是**协作式**的，只在渲染循环里检查 —— 单条表达式内部没有检查点，
所以预算一次都不触发；而且这些调用**持有 GIL** → 事件循环、所有线程、所有用户一起冻住。

我为此加了静态闸（AST 估算结果规模），**连续三轮每轮都被审计抓出 2–5 条 P0**，全是闸的洞
（fail-open、非字符串入参、成本模型、只钳位置参数、只认字面量、只装在渲染路径…），
而且有一个**关不掉的残留**：`"x" * request.json.n`（变量乘数，静态拿不到 n）。

**结论：静态判据不可 sound。** 唯一能中断"GIL 内的 C 调用"的手段是 `kill` 一个**进程**。
所以这里把渲染放进子进程：超时 → `kill()` → 换一个新的；子进程被 OOM 掉 → 父进程照常活着
并返回结构化错误。

## 为什么是 `spawn` 而不是 `fork`

本进程是多线程的（uvicorn + 渲染线程池），`fork` 在带线程的进程里可能死锁；
`spawn` 没有这个风险。代价是 worker 启动要重新 import（约几百毫秒），所以 worker 是
**常驻**的、只起一次（死了才重建）。

## 代价（诚实记录）

- 每次渲染多一次 IPC 往返（约 0.2–1 ms）——对 mock 端点可接受。
- 渲染**串行**在 2 个 worker 上：CPU 密集 + GIL，并行没有收益（实测 4 个 worker 时
  并发请求集体撞预算）。
- 超时值 = 渲染预算 + 余量；超时的那次计算**真的被 kill 了**（这是与线程池的本质区别）。
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import queue
import threading
import time
from typing import Any

from app.template.budget import _RENDER_BUDGET_MS
from app.template.errors import TemplateRenderError

logger = logging.getLogger(__name__)

#: 同时可用的渲染子进程数。2 个：一个卡住（还没到超时）时另一个还能干活；
#: 再多没有收益（GIL，见模块 docstring）。
RENDER_WORKERS = 2

#: 单次渲染的**硬超时**：平台自己的渲染预算 + 余量。到点直接 kill 子进程。
RENDER_HARD_TIMEOUT_S = (_RENDER_BUDGET_MS / 1000.0) + 5.0

#: 子进程的内存软上界（尽力而为：macOS 上 RLIMIT_AS 不支持，失败就跳过）。
_WORKER_MEMORY_BYTES = 1_536 * 1024 * 1024


def _worker_main(conn) -> None:
    """子进程主循环：收 payload → 重建 ctx → 渲染 → 回结果。

    ⚠️ 这里**只做渲染**，不碰数据库、不碰网络（ctx 的原料由父进程备好传进来）。
    """
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (_WORKER_MEMORY_BYTES, _WORKER_MEMORY_BYTES))
    except Exception:  # noqa: BLE001 —— 不支持就算了（macOS 上 RLIMIT_AS 会 EINVAL）
        pass

    from app.template.context import build_default_context

    while True:
        try:
            payload = conn.recv()
        except (EOFError, OSError):
            return
        if payload is None:            # 父进程要关掉我们
            return
        try:
            ctx = build_default_context(**payload["ctx"])
            if payload.get("op") == "text_batch":
                # 一批**文本模板**（响应头 value）。逐条兜住异常：一条炸弹头不能把
                # 整批拖垮 —— 语义与父进程逐条渲染时"失败那条用原文保底"一致。
                from app.template import render_text

                results = []
                for tpl in payload["templates"]:
                    try:
                        results.append(("ok", render_text(tpl, ctx)))
                    except TemplateRenderError as e:
                        results.append(
                            ("err", e.code, str(e), getattr(e, "path", None))
                        )
                    except BaseException as e:  # noqa: BLE001 —— 同上，别静默
                        results.append(
                            ("err", "render_worker_error", f"{type(e).__name__}: {e}", None)
                        )
                conn.send(("ok", results))
                continue
            from app.routers.mock import render_body_with_fallback

            out = render_body_with_fallback(
                payload["template"], ctx, is_json_mode=payload["is_json_mode"]
            )
            conn.send(("ok", out))
        except TemplateRenderError as e:
            conn.send(("err", e.code, str(e), getattr(e, "path", None)))
        except BaseException as e:     # noqa: BLE001 —— 子进程里任何异常都要回传，别静默
            conn.send(("err", "render_worker_error", f"{type(e).__name__}: {e}", None))


class _Worker:
    """一个常驻渲染子进程 + 与它的双向管道。"""

    def __init__(self) -> None:
        self._ctx = mp.get_context("spawn")
        self.proc = None
        self.conn = None
        self._start()

    def _start(self) -> None:
        parent_conn, child_conn = self._ctx.Pipe()
        proc = self._ctx.Process(target=_worker_main, args=(child_conn,), daemon=True)
        proc.start()
        child_conn.close()             # 父进程不持有子端
        self.proc, self.conn = proc, parent_conn

    def alive(self) -> bool:
        return self.proc is not None and self.proc.is_alive() and self.conn is not None

    def restart(self) -> None:
        self.close()
        self._start()

    def close(self) -> None:
        try:
            if self.conn is not None:
                self.conn.close()
        except Exception:  # noqa: BLE001
            pass
        if self.proc is not None and self.proc.is_alive():
            self.proc.kill()
            self.proc.join(timeout=2.0)
        self.proc, self.conn = None, None


_lock = threading.Lock()
_free: queue.Queue | None = None
_all_workers: list[_Worker] = []


def _ensure_pool() -> queue.Queue:
    global _free
    with _lock:
        if _free is None:
            _free = queue.Queue()
            for _ in range(RENDER_WORKERS):
                w = _Worker()
                _all_workers.append(w)
                _free.put(w)
        return _free


def render_isolated(payload: dict[str, Any]) -> str:
    """在**子进程**里渲染；超时/崩溃都返回结构化错误，父进程永远活着。

    `payload` 形如 `{"template": str, "is_json_mode": bool, "ctx": {...build_default_context 的入参}}`
    —— 全部是可跨进程传的普通数据（不传对象：faker 命名空间、request 对象都不可序列化）。

    `payload["op"] == "text_batch"` 时改渲染 `{"templates": [str, ...]}`（响应头 value），
    返回**逐条**结果列表 —— 一条失败不影响其它条。
    """
    pool = _ensure_pool()
    worker: _Worker = pool.get()
    try:
        if not worker.alive():
            worker.restart()
        try:
            try:
                worker.conn.send(payload)
            except Exception as e:  # noqa: BLE001 —— 含 PicklingError / TypeError
                # ⚠️ **payload 不可序列化也要结构化**（2026-10-17 自查）：`conn.send` 用的是
                # pickle，`vars` 里若混进不可 pickle 的值（Lock / lambda / 连接对象…）会抛
                # 裸 `PicklingError`/`TypeError` → 逃出 `mock_entry` 的
                # `except TemplateRenderError` → 裸 500 且不写调用日志。
                # 实际难触发（`vars` 来自数据库、都是普通值），但这是同一类洞，一并收口。
                raise TemplateRenderError(
                    "render_worker_error",
                    f"渲染参数无法传给渲染进程（{type(e).__name__}）："
                    "数据银行变量里可能有不可序列化的值。",
                ) from None
            if not worker.conn.poll(RENDER_HARD_TIMEOUT_S):
                # ⚠️ **到点就 kill** —— 这是与线程池的本质区别：线程杀不掉，进程可以。
                logger.error(
                    "渲染超过 %.0fs 未返回，已 kill 渲染子进程并重建（模板长度 %d）",
                    RENDER_HARD_TIMEOUT_S, len(payload.get("template") or ""),
                )
                worker.restart()
                raise TemplateRenderError(
                    "render_timeout",
                    f"模板渲染超过 {RENDER_HARD_TIMEOUT_S:.0f}s，已中止（进程已强制终止）。"
                    "请检查模板里有没有超大计算（大指数、超长重复、批量数据生成）。",
                )
            msg = worker.conn.recv()
        except TemplateRenderError:
            raise
        except (EOFError, OSError, BrokenPipeError) as e:
            # 子进程死了（OOM / 段错误 / 被 kill）—— 父进程照常活着
            logger.error("渲染子进程异常退出（%s），已重建", type(e).__name__)
            worker.restart()
            raise TemplateRenderError(
                "render_worker_error",
                "渲染进程异常退出（可能是内存不足），已重建；请简化模板后重试。",
            ) from None
        if msg[0] == "ok":
            return msg[1]
        raise TemplateRenderError(msg[1], msg[2], path=msg[3])
    finally:
        pool.put(worker)


def shutdown() -> None:
    """关掉所有渲染子进程（测试与优雅退出用）。"""
    global _free
    with _lock:
        for w in _all_workers:
            w.close()
        _all_workers.clear()
        _free = None
