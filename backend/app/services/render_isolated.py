"""**进程隔离**的模板渲染 —— 求值层的硬界。

## 为什么必须是进程

`/mock/...` 是**免认证公开**端点，模板来自用户可控的 `response_body`。而渲染的成本可以
全部落在**一次 C 调用**里：

    ${10**100000000} 实测 302 s（CPython `long_pow`）
    ${"a"*1000000000} 7.4 s / 1 GB
    ${[0]*100000000} 3.2 s / 800 MB
    ${faker.pylist(1e7)} 47 s / 801 MB

`budget.check_budget()` 是**协作式**的，只在渲染循环里检查 —— 单条表达式内部没有检查点，
所以预算一次都不触发；而且这些调用**持有 GIL** → 事件循环、所有线程、所有用户一起冻住。

我为此加了静态闸（AST 估算结果规模），**连续三轮每轮都被抓出 2–5 条 P0**，全是闸的洞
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

每次渲染多一次 IPC 往返（约 0.2–1 ms）——对 mock 端点可接受。
渲染**串行**在 2 个 worker 上：CPU 密集 + GIL，并行没有收益（实测 4 个 worker 时
  并发请求集体撞预算）。
超时值 = 渲染预算 + 余量；超时的那次计算**真的被 kill 了**（这是与线程池的本质区别）。
**`set` / `frozenset` 跨进程迭代顺序可能不同**（子进程有自己的 `PYTHONHASHSEED`）。
  实测：同一个 set 在父/子进程里渲染出的数组顺序不同。实际不可达
  `vars` 全部来自 JSON（没有 set），`request.*` 是 str/dict/list。但这是"父/子 ctx
  逐字段等价"这条守卫的一个**理论上**不成立的角落，写在这里以免以后有人把它当保证。
"""

from __future__ import annotations

import concurrent.futures
import logging
import multiprocessing as mp
import os
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from app.template.budget import _RENDER_BUDGET_MS
from app.template.errors import TemplateRenderError

logger = logging.getLogger(__name__)


def _read_int_env(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(low, min(high, val))


#: 同时可用的默认（mock）渲染子进程数。默认 2：一个卡住时另一个还能干活，
#: 可通过 SIMMOCK_RENDER_WORKERS（1..16）按部署环境调整。
RENDER_WORKERS = _read_int_env("SIMMOCK_RENDER_WORKERS", 2, 1, 16)

#: 预览/校验/试算/AI lint 专用渲染子进程数，与公开 /mock 池物理隔离。
TOOL_RENDER_WORKERS = _read_int_env("SIMMOCK_TOOL_RENDER_WORKERS", 2, 1, 16)

#: 大模板专用渲染子进程数（0 表示不另起大模板子进程池，回退到默认 mock 池）。
LARGE_RENDER_WORKERS = _read_int_env("SIMMOCK_RENDER_LARGE_WORKERS", 1, 0, 8)

#: 单次渲染的**硬超时**：平台自己的渲染预算 + 余量。到点直接 kill 子进程。
RENDER_HARD_TIMEOUT_S = (_RENDER_BUDGET_MS / 1000.0) + 5.0

#: 子进程的内存软上界（尽力而为：macOS 上 RLIMIT_AS 不支持，失败就跳过）。
_WORKER_MEMORY_BYTES = 1_536 * 1024 * 1024


def _build_ctx(payload: dict[str, Any]) -> dict[str, Any]:
    """按 payload 构造上下文；``strict_http_effects`` 穿过 spawn 边界。

        旧 caller 的 payload 没有这个字段（``.get(..., False)`` 兼容）。标志在
        **上下文构造处**消费，而不是渲染函数里的临时 kwarg。
    """
    from app.template.context import build_default_context

    params = dict(payload.get("ctx") or {})
    params["strict_http_effects"] = bool(payload.get("strict_http_effects", False))
    return build_default_context(**params)


def _worker_main(conn) -> None:
    """子进程主循环：收 payload → 重建 ctx → 渲染 → 回结果。

    ⚠️ 这里**只做渲染**，不碰数据库、不碰网络（ctx 的原料由父进程备好传进来）。
    """
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (_WORKER_MEMORY_BYTES, _WORKER_MEMORY_BYTES))
    except Exception as e:  # noqa: BLE001 —— 不支持就算了（macOS 上 RLIMIT_AS 会 EINVAL）
        # ⚠️ **必须留一条 warning**：macOS 上 setrlimit 直接
        # `ValueError: current limit exceeds maximum limit`，静默吞掉意味着开发/演示
        # 环境**没有任何内存硬界**，而运维会以为有。硬界仍然存在（超时 kill），
        # 但"内存"这一维在 darwin 上是空的。
        logger.warning(
            "渲染子进程无法设置内存上限（%s: %s）—— 本环境只有超时硬界，没有内存硬界",
            type(e).__name__, e,
        )

    try:
        # 预热 import：只为触发模板上下文模块与 app.db 的启动期初始化，
        # 名字本函数不用；删掉会失去「ready 之前暴露配置错误」的保护。
        from app.template.context import build_default_context  # noqa: F401
        # ⚠️ **预热 import 会触发 `Settings()` 的模块**（`app.db` 在 import 时就
        # `get_settings()` + 建 engine）。配置缺失（只写 `.env` 没 export、不是从
        # backend/ 启动）必须在 **ready 之前**暴露：否则握手能过，第一次真渲染
        # `import app.routers.mock` 才炸，落进通用错误帧 → 文案变成"内存不足"
        import app.routers.mock  # noqa: F401
        import app.routers.template_tools  # noqa: F401
        from app.template.sandbox import eval_expression
        from app.template.functions.faker_fns import DEFAULT_LOCALE, _faker_for

        eval_expression("1", {})
        _faker_for(DEFAULT_LOCALE)
    except BaseException as e:  # noqa: BLE001
        # ⚠️ **启动失败要和"渲染崩溃"分开报**：子进程用 spawn
        # 启动会**重新 import 应用**，如果父进程只从 `backend/` 读 `.env` 而没 export
        # 到环境变量（或者根本没从 backend/ 目录启动），这里会 `Settings()` 失败。
        # 原来这条会被父进程当成"渲染进程异常退出（可能是内存不足）"—— 文案把人引向
        # 完全错误的方向（调模板、加内存），而真正要做的是修启动方式。
        try:
            conn.send(("startup", f"{type(e).__name__}: {e}"))
        except Exception:  # noqa: BLE001 —— 连报错都送不回去就只能静默退出
            pass
        return

    # ⚠️ **ready 握手**：import 应用约 0.6s，原来这段时间算在
    # 第一个请求的硬超时预算里 —— 超时压到 1s 时，重启后的第一个正常请求会假超时。
    # 现在父进程在 `_start()` 里等这一帧，把"启动"和"渲染"的预算分开。
    try:
        conn.send(("ready",))
    except Exception:  # noqa: BLE001
        return

    while True:
        try:
            payload = conn.recv()
        except (EOFError, OSError):
            return
        if payload is None:            # 父进程要关掉我们
            return
        try:
            if payload.get("op") == "validate":
                # 静态校验：编译表达式（Jinja 常量折叠会执行）—— 必须在子进程里。
                from app.routers.template_tools import _validate_sync

                conn.send((
                    "ok",
                    _validate_sync(
                        payload["template"],
                        payload["mode"],
                        payload.get("format"),
                        payload.get("is_json"),
                    ),
                ))
                continue
            if payload.get("op") == "try":
                # 单表达式试用：与预览同一条取数链路，只是求值对象是裸表达式。
                from app.template.errors import _VARS_CENSUS_KEY
                from app.routers.template_tools import _try_expression_sync

                ctx = _build_ctx(payload)
                census = payload.get("census")
                if census:
                    ctx[_VARS_CENSUS_KEY] = census
                conn.send(("ok", _try_expression_sync(payload["expression"], ctx)))
                continue
            if payload.get("op") == "preview":
                # 预览：`_render_preview_sync` 原样复用（模式分流 + auto 回退的语义
                # 只有一处实现，不在子进程里重写一遍）。
                from app.template.errors import _VARS_CENSUS_KEY
                from app.routers.template_tools import _render_preview_sync

                ctx = _build_ctx(payload)
                census = payload.get("census")
                if census:
                    ctx[_VARS_CENSUS_KEY] = census
                conn.send((
                    "ok",
                    _render_preview_sync(
                        payload["template"], ctx,
                        payload["mode"], payload["declared_mode"],
                        payload.get("is_json"),
                        payload.get("format"),
                        payload.get("response_headers"),
                        payload.get("project_headers"),
                    ),
                ))
                continue
            if payload.get("op") == "lint":
                # AI 链的 lint 也必须在子进程里跑：`find_syntax_error` 会
                # `compile_expression`，而 **Jinja 编译期常量折叠真的会执行表达式**
                # （`${'a' * (10**8 if true else 1)}` 实测峰值 457 MB）。
                # 这里不需要 ctx（lint 只看模板文本）。
                from app.services.ai_assist import lint_template

                conn.send((
                    "ok",
                    lint_template(
                        payload["template"], mode=payload.get("mode", "json")
                    ),
                ))
                continue
            ctx = _build_ctx(payload)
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
            if payload.get("op") == "mock_render":
                # 合并响应头（strict）与正文（非 strict）在同一次跨进程调用内完成：
                # 先以 headers_ok 渐进回传头结果，区分「炸弹头超时」与「正文超时」。
                from app.routers.mock import render_body_with_fallback_meta
                from app.template import render_text
                from app.template.functions.http_fns import wrap_strict_http_effects

                headers_list = payload.get("headers") or []
                body_tpl = payload.get("body")
                header_results: list[tuple[Any, ...]] = []
                header_effect_err: tuple[str, Any] | None = None
                if headers_list:
                    hdr_ctx = wrap_strict_http_effects(ctx)
                    for tpl in headers_list:
                        try:
                            header_results.append(("ok", render_text(tpl, hdr_ctx)))
                        except TemplateRenderError as e:
                            if e.code == "template_effect_failed":
                                header_effect_err = (
                                    str(e),
                                    getattr(e, "path", None),
                                    getattr(e, "message_en", ""),
                                )
                                break
                            header_results.append(
                                ("err", e.code, str(e), getattr(e, "path", None))
                            )
                        except BaseException as e:  # noqa: BLE001 —— 同 text_batch，逐条兜底
                            header_results.append(
                                ("err", "render_worker_error", f"{type(e).__name__}: {e}", None)
                            )
                if header_effect_err is not None:
                    conn.send(("ok", {"header_effect_err": header_effect_err}))
                    continue
                if body_tpl is None:
                    conn.send(("ok", {"headers": header_results, "body": None}))
                    continue
                if headers_list:
                    conn.send(("headers_ok", header_results))
                try:
                    out, is_static = render_body_with_fallback_meta(
                        body_tpl, ctx, is_json_mode=bool(payload.get("is_json_mode", True))
                    )
                    body_res: tuple[Any, ...] = ("ok", out, is_static)
                except TemplateRenderError as e:
                    body_res = (
                        "err", e.code, str(e), getattr(e, "path", None),
                        getattr(e, "message_en", ""),
                    )
                except BaseException as e:  # noqa: BLE001
                    body_res = (
                        "err", "render_worker_error", f"{type(e).__name__}: {e}",
                        None, "",
                    )
                if headers_list:
                    conn.send(("ok", {"body": body_res}))
                else:
                    conn.send(("ok", {"headers": [], "body": body_res}))
                continue
            from app.routers.mock import render_body_with_fallback

            out = render_body_with_fallback(
                payload["template"], ctx, is_json_mode=payload["is_json_mode"]
            )
            conn.send(("ok", out))
        except TemplateRenderError as e:
            conn.send((
                "err", e.code, str(e), getattr(e, "path", None),
                getattr(e, "message_en", ""),
            ))
        except BaseException as e:     # noqa: BLE001 —— 子进程里任何异常都要回传，别静默
            conn.send((
                "err", "render_worker_error", f"{type(e).__name__}: {e}", None, "",
            ))


class _WorkerStartupError(RuntimeError):
    """子进程**启动**失败（import 应用失败 / ready 超时 / 握手异常）。

        单独一个类型是为了让 `render_isolated` 给出**部署/启动环境**的文案
        它和"渲染时崩溃（内存不足）"是两回事。

        `en` 是英文半：起点是 `str(e)` 被原样插进英文 message，
        于是英文界面会看到「failed to start (渲染子进程 30s 内没有 ready…)」
        中文夹在英文里。子进程自己抛的启动异常文本（`startup` 帧）语言不可控，
        按原样透传即可（是 Python 异常文本，不是我们的文案）。
    """

    def __init__(self, zh: str, en: str | None = None) -> None:
        super().__init__(zh)
        self.en = en or zh


class _Worker:
    """一个常驻渲染子进程 + 与它的双向管道。"""

    def __init__(self) -> None:
        self._ctx = mp.get_context("spawn")
        self.proc = None
        self.conn = None
        #: 原来 `finally` 无条件 `pool.put()`，死 worker 回池后一半请求裸 500）。
        self.broken = False
        self._start()

    def _start(self) -> None:
        parent_conn, child_conn = self._ctx.Pipe()
        proc = self._ctx.Process(target=_worker_main, args=(child_conn,), daemon=True)
        try:
            proc.start()
        except BaseException:
            # `proc.start()` 抛错时两个 fd 都要关。
            try:
                parent_conn.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                child_conn.close()
            except Exception:  # noqa: BLE001
                pass
            self.proc, self.conn = None, None
            raise
        child_conn.close()             # 父进程不持有子端
        self.proc, self.conn = proc, parent_conn
        # 等子进程 import 完成（见 `_worker_main` 的 ready 握手）。启动失败/超时
        # **在这里抛**，由 `_ensure_pool` 收口成结构化错误 —— 比让第一个请求
        # 把 import 时间算进渲染预算更准确。
        if not parent_conn.poll(_READY_TIMEOUT_S):
            self.close()
            raise _WorkerStartupError(
                f"渲染子进程 {_READY_TIMEOUT_S:.0f}s 内没有 ready（import 过慢或资源不足）",
                f"The render subprocess was not ready within {_READY_TIMEOUT_S:.0f}s "
                "(slow imports or insufficient resources)",
            )
        msg = parent_conn.recv()
        if isinstance(msg, tuple) and msg and msg[0] == "startup":
            self.close()
            raise _WorkerStartupError(str(msg[1]))
        if not (isinstance(msg, tuple) and msg and msg[0] == "ready"):
            self.close()
            raise _WorkerStartupError(
                f"启动握手异常：{msg!r}", f"Startup handshake failed: {msg!r}"
            )

    def alive(self) -> bool:
        return self.proc is not None and self.proc.is_alive() and self.conn is not None

    def restart(self) -> None:
        self.close()
        self._start()

    def close(self) -> None:
        """先 kill 再关管道。

                ⚠️ 反过来的话：另一个线程正阻塞在 `conn.poll(10)`，而**关闭父端 fd 不会
                唤醒 `poll`**（macOS 实测；Linux 也不保证）→ 线程要等满硬超时才返回；
                随后超时分支还会 `restart()`，在 `shutdown()` 之后又 spawn 一个孤儿进程。
                kill 会让子进程退出 → 管道 EOF → `poll` 立刻返回 → 走结构化错误分支。
        """
        proc, conn = self.proc, self.conn
        self.proc, self.conn = None, None
        if proc is not None and proc.is_alive():
            proc.kill()
            proc.join(timeout=2.0)
        try:
            if conn is not None:
                conn.close()
        except Exception:  # noqa: BLE001
            pass


_lock = threading.Lock()
#: 只串行化"建池"；不与 `_lock` 的锁序反转（先 `_lock` 后 `_build_lock` 的路径不存在）。
_build_lock = threading.Lock()
_free: queue.Queue | None = None
_all_workers: list[_Worker] = []
#: 关闭中：`render_isolated` 不许再 `restart()`（否则会在 shutdown 之后留下孤儿进程）。
_shutting_down = False
#: 关闭**代数**：每次 `shutdown()` +1。建池期间若代数变了，说明构建出来的进程属于
#: 一次已经结束的关闭，必须立刻丢弃（布尔标志会被"建池即复活"的语义覆盖掉）。
_shutdown_gen = 0

#: 子进程从 spawn 到 ready（import 完应用）的上限。实测 ~0.6s，留足冷启动余量。
_READY_TIMEOUT_S = 15.0

#: 等一个空闲 worker 的上限。正常情况队列里总有 worker（池 = executor 线程数），
#: 这个超时只是"worker 泄漏"时的安全网 —— 不能无限等。
#: ⚠️ **必须明显小于 `render_pool.RENDER_CALL_TIMEOUT_S`（15s）**：
#: 原来等于 15s，内层等 worker 就能吃光外层全部预算，内层 10s 硬 kill 反而轮不到，
#: 客户端先返回而线程还在跑。4s 留出"内层 10s kill + 余量"的空间。
_POOL_GET_TIMEOUT_S = 4.0


def pool_stats() -> dict[str, Any]:
    """只读状态：常驻渲染子进程数/空闲数及分池统计。不建池，未初始化时 workers=0。"""
    from app.services import static_render_cache

    with _lock:
        mock_workers = len(_all_workers)
        mock_idle = _free.qsize() if _free is not None else 0
        mock_stats = {
            "workers": mock_workers,
            "idle": mock_idle,
            "busy": max(0, mock_workers - mock_idle),
            "shutting_down": _shutting_down,
        }
    tool_stats = _TOOL_POOL.stats()
    large_stats = (
        _LARGE_POOL.stats()
        if _LARGE_POOL is not None
        else {"workers": 0, "idle": 0, "busy": 0, "shutting_down": False}
    )
    pools = {
        "mock": mock_stats,
        "tool": tool_stats,
        "large": large_stats,
    }
    total_workers = sum(p["workers"] for p in pools.values())
    total_idle = sum(p["idle"] for p in pools.values())
    return {
        "ok": True,
        "workers": total_workers,
        "idle": total_idle,
        "busy": max(0, total_workers - total_idle),
        "shutting_down": _shutting_down,
        "pools": pools,
        "static_cache": static_render_cache.stats(),
    }


def _spawn_workers_parallel(
    count: int,
    check_abort: Callable[[], None],
) -> list[_Worker]:
    """并发启动多个渲染子进程；任一失败或中途被取消/关闭时全部清理，不留孤儿。"""
    check_abort()
    if count <= 0:
        return []
    if count == 1:
        return [_Worker()]
    built: list[_Worker] = []
    futs: list[concurrent.futures.Future[_Worker]] = []
    first_err: BaseException | None = None
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=count, thread_name_prefix="render-spawn"
    ) as ex:
        try:
            for _ in range(count):
                futs.append(ex.submit(_Worker))
        except BaseException as exc:  # noqa: BLE001 —— 线程创建受限时仍需回收已提交 future 的 worker
            first_err = exc
        for fut in futs:
            try:
                built.append(fut.result())
            except BaseException as exc:  # noqa: BLE001 —— 收集全部已起进程后再统一清理并重抛首个异常
                if first_err is None:
                    first_err = exc
    if first_err is not None:
        for w in built:
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass
        raise first_err
    try:
        check_abort()
    except BaseException:
        for w in built:
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass
        raise
    return built


def _ensure_pool(
    *,
    resurrect: bool = True,
    cancel_event: threading.Event | None = None,
) -> queue.Queue:
    """建池；**全部 worker 建成功之后**才把 `_free` 换上新队列。

        ⚠️ 原来先 `_free = queue.Queue()` 再逐个 `_Worker()`：第一个 spawn 抛错
        （cgroup pids / RLIMIT_NPROC / fd 耗尽）后，`_free` 是个**空队列**且不再为 None
        → 后续 `pool.get()` 无超时 → 永久阻塞；阻塞发生在非 daemon 的 executor 线程里
        → 解释器退出时 join 它 → **进程退不出**。

        ⚠️ **建池在 `_lock` 之外**：ready 握手最多等 15s × 2 个 worker，
        持锁建池会让 `shutdown()` 与所有渲染线程一起串行阻塞 30s。
        `_build_lock` 只串行化"建池"这件事本身；登记/交接仍在 `_lock` 内。
    """
    global _free, _shutting_down
    if cancel_event is not None and cancel_event.is_set():
        raise _WorkerStartupError(
            "渲染池预热已取消", "Render pool warmup was cancelled"
        )
    with _lock:
        if _free is not None:
            return _free
        if not resurrect and _shutting_down:
            raise _WorkerStartupError(
                "渲染池已关闭，跳过预热", "The render pool has shut down; skipping warmup"
            )
    with _build_lock:
        with _lock:
            if _free is not None:          # 双重检查：别的线程已经建好
                return _free
            if not resurrect and _shutting_down:
                raise _WorkerStartupError(
                    "渲染池已关闭，跳过预热",
                    "The render pool has shut down; skipping warmup",
                )
            # 正常请求建池允许"复活"（测试需要 shutdown 后复用）；warmup 传 resurrect=False 不得复活。
            if resurrect:
                _shutting_down = False
            gen = _shutdown_gen
        def _check_abort() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise _WorkerStartupError(
                    "渲染池预热已取消", "Render pool warmup was cancelled"
                )
            with _lock:
                if _shutdown_gen != gen or (not resurrect and _shutting_down):
                    raise _WorkerStartupError(
                        "渲染池在构建期间被关闭",
                        "The render pool was closed while it was being built",
                    )

        built = _spawn_workers_parallel(RENDER_WORKERS, _check_abort)
        with _lock:
            shutting = (
                _shutdown_gen != gen
                or (cancel_event is not None and cancel_event.is_set())
                or (not resurrect and _shutting_down)
            )
            if not shutting:
                for w in built:
                    _all_workers.append(w)
                q: queue.Queue = queue.Queue()
                for w in built:
                    q.put(w)
                _free = q
                return _free
        # 构建期间被 shutdown：不登记、立刻关掉（避免无跟踪的孤儿进程）。
        for w in built:
            w.close()
        raise _WorkerStartupError(
            "渲染池在构建期间被关闭", "The render pool was closed while it was being built"
        )


def _restart_or_drop(worker: "_Worker") -> bool:
    """重建 worker；失败就标记 broken（不再放回池）。返回是否重建成功。"""
    if _shutting_down:
        # 关闭中重建 = 造一个不在任何列表里的**孤儿进程**。
        worker.broken = True
        logger.warning("渲染子进程在关闭过程中不可用，不再重建")
        return False
    try:
        worker.restart()
    except Exception as e:  # noqa: BLE001 —— 资源耗尽时 spawn 会抛 OSError
        worker.broken = True
        logger.error(
            "渲染子进程重建失败（%s: %s），该 worker 已丢弃", type(e).__name__, e
        )
        return False
    # ⚠️ **spawn 之后再查一次**：`_shutting_down` 可能在
    # `restart()` 期间被置上，那时新进程不在 `_all_workers` 里 → 无跟踪的孤儿。
    with _lock:
        shutting = _shutting_down
        if not shutting and worker not in _all_workers:
            _all_workers.append(worker)
    if shutting:
        worker.close()
        worker.broken = True
        logger.warning("渲染子进程在关闭过程中完成重建，已立即关闭（避免孤儿）")
        return False
    return True


def _drop_worker(worker: "_Worker", pool: queue.Queue) -> None:
    """丢弃坏 worker，并**尽力**补一个新 worker 回池（补不上就少一个）。"""
    worker.close()
    with _lock:
        if worker in _all_workers:
            _all_workers.remove(worker)
        shutting = _shutting_down
    if shutting:
        return
    try:
        fresh = _Worker()
    except Exception as e:  # noqa: BLE001 —— 资源耗尽：池容量降级，别把请求打死
        logger.error("补充渲染子进程失败（%s: %s），池容量降级", type(e).__name__, e)
        return
    with _lock:
        shutting = _shutting_down
        target = _free
        # H：`_drop_worker` 的补建同样会"先算后建" —— 补建跨过
        # 一次重建时会把池撑到 RENDER_WORKERS+1（与 regex_isolated 同一类竞态）。
        # 追加前在同一临界区重算容量。
        over_capacity = len(_all_workers) >= RENDER_WORKERS
        if not shutting and target is not None and not over_capacity:
            _all_workers.append(fresh)
    if shutting or target is None or over_capacity:
        # spawn 期间 shutdown 了 / 池已被清空 / 已经满员：这个进程不在任何
        # 列表里，必须立刻关掉（P2-2）。
        fresh.close()
        logger.warning("渲染子进程补位与关闭/满员并发，已立即关闭（避免孤儿/超建）")
        return
    # 交给**当前**队列（`pool` 可能已被替换，P3-4）。
    target.put(fresh)


def _acquire_worker() -> tuple[queue.Queue, "_Worker"]:
    """取一个空闲 worker；池被降到 0 时重建一次，别的线程重建好就改用它。

        ⚠️ **并发自愈**：N 个线程同时 `get` 超时时，只有第一个能
        看到"`_all_workers` 为空"并重建；其余线程随后拿锁时池已健康，但它们手里的
        `pool` 是**旧队列** → 直接报 `render_busy`，明明池已经恢复（实测 4 线程 3 个假繁忙）。
        现在：锁内同时读出当前 `_free`；若已被别人换掉，就对**新池**再 `get` 一次。
    """
    global _free
    for attempt in (0, 1):
        pool = _ensure_pool()
        try:
            return pool, pool.get(timeout=_POOL_GET_TIMEOUT_S)
        except queue.Empty:
            with _lock:
                current = _free
                rebuild = (
                    current is pool and not _all_workers and not _shutting_down
                )
                if rebuild:
                    _free = None
            # attempt 0：还有机会等一次 —— 三种情况都值得重试：
            #   rebuild（自己拆了池，下一步重建）、`current is None`（**别人正在建**，
            #   等 `_build_lock` 就好）、`current is not pool`（别人已经换好新池）。
            if attempt == 0 and (rebuild or current is None or current is not pool):
                continue
            break
    logger.error(
        "等待空闲渲染子进程超时（%.0fs），池已耗尽（%d 个 worker）",
        _POOL_GET_TIMEOUT_S, len(_all_workers),
    )
    raise TemplateRenderError(
        "render_busy",
        "渲染服务繁忙（没有空闲的渲染进程），请稍后重试。",
        message_en=(
            "The render service is busy (no idle render process available). "
            "Please try again later."
        ),
        origin="busy",
    )


def _release(pool: queue.Queue, worker: "_Worker") -> None:
    """把 worker 放回**当前**池；坏 worker 交给 `_drop_worker`。

        ⚠️ 统一入口：`_drop_worker` 与 `finally` 原来是两份
        "锁内读 `_free`、锁外 put"的逻辑，窄竞态下会把活 worker 放进废弃队列。
        现在只有这一处做归还决策。
    """
    if worker.broken:
        # 坏 worker **不许回池**：放回去后下一个请求
        # 拿到的是死进程 → 一半请求裸 500，而且日志已经说过"已重建"。
        _drop_worker(worker, pool)
        return
    with _lock:
        current = _free
        # 只有**登记在册**的真实 worker 才需要改投；测试注入的假 worker
        # 不在 `_all_workers` 里，必须留在它自己的假池里。
        tracked = worker in _all_workers
    if tracked and current is not None and current is not pool:
        # 本请求期间池被别的线程重建/替换过：旧队列已废弃。worker 必须交给
        # **当前**队列，否则它会躺在一个没人用的队列里常驻。
        current.put(worker)
    else:
        pool.put(worker)


class _SubprocessPool:
    """独立子进程渲染池（用于工具链与大模板隔离，保持与默认池一致的抗孤儿/自愈不变量）。"""

    def __init__(self, name: str, size: int) -> None:
        self.name = name
        self.size = max(1, size)
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._free: queue.Queue | None = None
        self._all_workers: list[_Worker] = []
        self._shutting_down = False
        self._shutdown_gen = 0

    def stats(self) -> dict[str, Any]:
        with self._lock:
            workers = len(self._all_workers)
            idle = self._free.qsize() if self._free is not None else 0
            return {
                "workers": workers,
                "idle": idle,
                "busy": max(0, workers - idle),
                "shutting_down": self._shutting_down,
            }

    def ensure_pool(
        self,
        *,
        resurrect: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> queue.Queue:
        if cancel_event is not None and cancel_event.is_set():
            raise _WorkerStartupError(
                "渲染池预热已取消", "Render pool warmup was cancelled"
            )
        with self._lock:
            if self._free is not None:
                return self._free
            if not resurrect and self._shutting_down:
                raise _WorkerStartupError(
                    "渲染池已关闭，跳过预热",
                    "The render pool has shut down; skipping warmup",
                )
        with self._build_lock:
            with self._lock:
                if self._free is not None:
                    return self._free
                if not resurrect and self._shutting_down:
                    raise _WorkerStartupError(
                        "渲染池已关闭，跳过预热",
                        "The render pool has shut down; skipping warmup",
                    )
                if resurrect:
                    self._shutting_down = False
                gen = self._shutdown_gen
            def _check_abort() -> None:
                if cancel_event is not None and cancel_event.is_set():
                    raise _WorkerStartupError(
                        "渲染池预热已取消", "Render pool warmup was cancelled"
                    )
                with self._lock:
                    if self._shutdown_gen != gen or (
                        not resurrect and self._shutting_down
                    ):
                        raise _WorkerStartupError(
                            "渲染池在构建期间被关闭",
                            "The render pool was closed while it was being built",
                        )

            built = _spawn_workers_parallel(self.size, _check_abort)
            with self._lock:
                shutting = (
                    self._shutdown_gen != gen
                    or (cancel_event is not None and cancel_event.is_set())
                    or (not resurrect and self._shutting_down)
                )
                if not shutting:
                    for w in built:
                        self._all_workers.append(w)
                    q: queue.Queue = queue.Queue()
                    for w in built:
                        q.put(w)
                    self._free = q
                    return self._free
            for w in built:
                w.close()
            raise _WorkerStartupError(
                "渲染池在构建期间被关闭",
                "The render pool was closed while it was being built",
            )

    def restart_or_drop(self, worker: "_Worker") -> bool:
        if self._shutting_down:
            worker.broken = True
            logger.warning("渲染子进程在关闭过程中不可用，不再重建（pool=%s）", self.name)
            return False
        try:
            worker.restart()
        except Exception as e:  # noqa: BLE001
            worker.broken = True
            logger.error(
                "渲染子进程重建失败（pool=%s, %s: %s），该 worker 已丢弃",
                self.name, type(e).__name__, e,
            )
            return False
        with self._lock:
            shutting = self._shutting_down
            if not shutting and worker not in self._all_workers:
                self._all_workers.append(worker)
        if shutting:
            worker.close()
            worker.broken = True
            logger.warning(
                "渲染子进程在关闭过程中完成重建，已立即关闭（避免孤儿，pool=%s）", self.name
            )
            return False
        return True

    def _drop_worker(self, worker: "_Worker", pool: queue.Queue) -> None:
        worker.close()
        with self._lock:
            if worker in self._all_workers:
                self._all_workers.remove(worker)
            shutting = self._shutting_down
        if shutting:
            return
        try:
            fresh = _Worker()
        except Exception as e:  # noqa: BLE001
            logger.error(
                "补充渲染子进程失败（pool=%s, %s: %s），池容量降级",
                self.name, type(e).__name__, e,
            )
            return
        with self._lock:
            shutting = self._shutting_down
            target = self._free
            over_capacity = len(self._all_workers) >= self.size
            if not shutting and target is not None and not over_capacity:
                self._all_workers.append(fresh)
        if shutting or target is None or over_capacity:
            fresh.close()
            logger.warning("渲染子进程补位与关闭/满员并发，已立即关闭（pool=%s）", self.name)
            return
        target.put(fresh)

    def acquire(self) -> tuple[queue.Queue, "_Worker"]:
        for attempt in (0, 1):
            pool = self.ensure_pool()
            try:
                return pool, pool.get(timeout=_POOL_GET_TIMEOUT_S)
            except queue.Empty:
                with self._lock:
                    current = self._free
                    rebuild = (
                        current is pool
                        and not self._all_workers
                        and not self._shutting_down
                    )
                    if rebuild:
                        self._free = None
                if attempt == 0 and (rebuild or current is None or current is not pool):
                    continue
                break
        logger.error(
            "等待空闲渲染子进程超时（%.0fs），池已耗尽（pool=%s, %d 个 worker）",
            _POOL_GET_TIMEOUT_S, self.name, len(self._all_workers),
        )
        raise TemplateRenderError(
            "render_busy",
            "渲染服务繁忙（没有空闲的渲染进程），请稍后重试。",
            message_en=(
                "The render service is busy (no idle render process available). "
                "Please try again later."
            ),
            origin="busy",
        )

    def release(self, pool: queue.Queue, worker: "_Worker") -> None:
        if worker.broken:
            self._drop_worker(worker, pool)
            return
        with self._lock:
            current = self._free
            tracked = worker in self._all_workers
        if tracked and current is not None and current is not pool:
            current.put(worker)
        else:
            pool.put(worker)

    def shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
            self._shutdown_gen += 1
            workers = list(self._all_workers)
            self._all_workers.clear()
            self._free = None
        for w in workers:
            w.close()


_TOOL_POOL = _SubprocessPool("tool", TOOL_RENDER_WORKERS)
_LARGE_POOL: _SubprocessPool | None = (
    _SubprocessPool("large", LARGE_RENDER_WORKERS) if LARGE_RENDER_WORKERS > 0 else None
)
_TOOL_OPS = frozenset({"preview", "validate", "try", "lint"})


def _resolve_pool_name(payload: dict[str, Any], pool: str | None) -> str:
    chosen = pool if pool in ("mock", "tool", "large") else None
    if chosen is None:
        raw_pool = payload.get("_pool")
        if raw_pool in ("mock", "tool", "large"):
            chosen = raw_pool
        elif payload.get("op") in _TOOL_OPS:
            chosen = "tool"
        else:
            chosen = "mock"
    if chosen == "large" and _LARGE_POOL is None:
        return "mock"
    return chosen


def _pool_ops(pool_name: str):
    if pool_name == "tool":
        return _TOOL_POOL.acquire, _TOOL_POOL.restart_or_drop, _TOOL_POOL.release
    if pool_name == "large" and _LARGE_POOL is not None:
        return _LARGE_POOL.acquire, _LARGE_POOL.restart_or_drop, _LARGE_POOL.release
    return _acquire_worker, _restart_or_drop, _release


def lint_isolated(template: str, mode: str) -> str | None:
    """在**子进程**里跑 `ai_assist.lint_template`，返回错误文案或 None。

        为什么需要单独的 op：lint 内部会
        `compile_expression`，而 Jinja 的**编译期常量折叠真的会执行表达式**

            ${'a' * (10**8 if true else 1)} lint 放行，峰值 457 MB

        这类模板在 AI 链（`/ai/*`，登录用户可调）上同样能冻住事件循环。`to_thread`
        只能保住事件循环，**杀不掉**卡住的线程；只有进程边界能 kill。

        `mode` 会改变结果（`json` 模式才判得出"值位置裸表达式"；`text` 模式只看原文），
        所以**故意不给默认值**：漏传会立刻 `TypeError`，而不是静默按 json 判
        （text 模板里的 `${1+1}` 会被误报 `lint_unquoted_expression`）。

        调用方：`await run_render(lint_isolated, template, mode)`。
    """
    return render_isolated({"op": "lint", "template": template, "mode": mode})


def _mock_render_has_too_large(headers_res: Any, body_res: Any) -> bool:
    if (
        isinstance(body_res, tuple)
        and len(body_res) >= 2
        and body_res[0] == "err"
        and body_res[1] == "output_too_large"
    ):
        return True
    if isinstance(headers_res, list):
        for item in headers_res:
            if (
                isinstance(item, tuple)
                and len(item) >= 2
                and item[0] == "err"
                and item[1] == "output_too_large"
            ):
                return True
    return False


def _timeout_error_fields() -> tuple[str, str]:
    zh = (
        f"模板渲染超过 {RENDER_HARD_TIMEOUT_S:.0f}s，已中止（进程已强制终止）。"
        "请检查模板里有没有超大计算（大指数、超长重复、批量数据生成）。"
    )
    en = (
        f"Template rendering exceeded {RENDER_HARD_TIMEOUT_S:.0f}s and "
        "was aborted (the process was force-killed). Check the template "
        "for oversized computations (huge exponents, extremely long "
        "repeats, bulk data generation)."
    )
    return zh, en


def _crash_error_fields(rebuilt: bool) -> tuple[str, str]:
    zh = (
        "渲染进程异常退出（可能是内存不足或子进程崩溃），"
        + ("已重建；" if rebuilt else "重建失败，该进程已丢弃；")
        + "请简化模板后重试。若**所有**请求都报这一条，先检查启动环境"
        "（从 backend/ 目录启动、配置已 export）。"
    )
    en = (
        "The render process exited unexpectedly (possibly out of memory "
        "or a subprocess crash). "
        + (
            "It has been restarted; "
            if rebuilt
            else "Restart failed and the process was dropped; "
        )
        + "please simplify the template and try again. If **every** request "
        "reports this, check the startup environment first (start from the "
        "backend/ directory and make sure the config is exported)."
    )
    return zh, en


def render_isolated(payload: dict[str, Any], *, pool: str | None = None) -> Any:
    """在**子进程**里渲染；超时/崩溃都返回结构化错误，父进程永远活着。

    `payload` 形如 `{"template": str, "is_json_mode": bool, "ctx": {...build_default_context 的入参}}`
    —— 全部是可跨进程传的普通数据（不传对象：faker 命名空间、request 对象都不可序列化）。

    `payload["op"]` 选语义：
      - 缺省：按 `is_json_mode` 渲染 body（`render_body_with_fallback`，**含回退**）；
      - `"mock_render"`：合并渲染响应头（strict）与 body（非 strict），并返回 `(output, is_static)`；
      - `"text_batch"`：渲染 `{"templates": [str, ...]}`（响应头 value），返回逐条结果；
      - `"lint"`：只跑 `ai_assist.lint_template`，返回 `str | None`（不需要 ctx）；
      - `"preview"`：编辑器实时预览（`_render_preview_sync`），返回 `(输出, 实际模式)`；
      - `"try"`：单表达式试用（`_try_expression_sync`），返回 TryResponse 的 dict；
      - `"validate"`：静态校验（`_validate_sync`），返回 ValidateResponse 的 dict。
    ⚠️ "严格 JSON"与"回退"是**两个语义**：`validate_template` 要的是前者，不能直接用
    缺省 op 的 fallback 行为（并行会话实测：`not json at all` 会被回退成 200 绿）。
    """
    pool_name = _resolve_pool_name(payload, pool)
    acquire_fn, restart_fn, release_fn = _pool_ops(pool_name)
    try:
        worker_pool, worker = acquire_fn()
    except TemplateRenderError:
        raise
    except _WorkerStartupError as e:
        # ⚠️ **启动失败 ≠ 内存不足**：ready 握手把子进程的
        # `startup` 帧消费掉了，原来这条会落进下面的"资源不足"分支，把人引向
        # 加内存/加进程数，而真正要修的是启动方式。
        logger.error("渲染子进程启动失败：%s", e)
        raise TemplateRenderError(
            "render_worker_error",
            f"渲染子进程启动失败（{e}）。这是**部署/启动环境**问题，不是模板问题："
            "spawn 子进程会重新 import 应用，要求从 backend/ 目录启动，或把配置"
            "export 成环境变量（只写在 .env 文件里、没 export 时子进程读不到）。",
            message_en=(
                f"The render subprocess failed to start ({e.en}). This is a "
                "**deployment/startup environment** issue, not a template issue: "
                "spawning a subprocess re-imports the application, so it must be "
                "started from the backend/ directory, or the configuration must be "
                "exported as environment variables (if it is only written in a .env "
                "file and not exported, the subprocess cannot read it)."
            ),
            origin="startup",
        ) from None
    except Exception as e:  # noqa: BLE001 —— spawn 同步失败（cgroup pids / 内存 / fd）
        logger.error("渲染子进程启动失败（%s: %s）", type(e).__name__, e)
        raise TemplateRenderError(
            "render_worker_error",
            f"无法启动渲染子进程（{type(e).__name__}）：服务端资源不足"
            "（进程数 / 内存 / fd）。请稍后重试或联系管理员。",
            message_en=(
                f"Unable to start the render subprocess ({type(e).__name__}): "
                "server resources are insufficient (process count / memory / file "
                "descriptors). Please try again later or contact your administrator."
            ),
            origin="startup",
        ) from None
    # ⚠️ 把 conn 取成**局部引用**：`close()` 会把 `worker.conn`
    # 置 None，而 `poll()` 与 `recv()` 两次读它 → 在飞线程拿到 `AttributeError`。
    conn = worker.conn
    expect_two_frames = (
        payload.get("op") == "mock_render"
        and bool(payload.get("headers"))
        and payload.get("body") is not None
    )
    try:
        if not worker.alive():
            if not restart_fn(worker):
                raise TemplateRenderError(
                    "render_worker_error",
                    "渲染进程不可用且重建失败（服务端资源不足），请稍后重试。",
                    message_en=(
                        "The render process is unavailable and restarting it failed "
                        "(server resources are insufficient). Please try again later."
                    ),
                )
            conn = worker.conn
        try:
            try:
                conn.send(payload)
            except RecursionError:
                # pickle 的递归上限 ≈ 4996 层（`sys.getrecursionlimit()` 是 1000，
                # C pickler 有自己的栈）。值本身**可序列化**，只是太深 ——
                # 别用"不可序列化"的文案误导。
                raise TemplateRenderError(
                    "render_worker_error",
                    "渲染参数嵌套过深，无法传给渲染进程（超过 pickle 递归上限）。",
                    message_en=(
                        "The render arguments are nested too deeply to be passed to "
                        "the render process (exceeding the pickle recursion limit)."
                    ),
                    origin="payload",
                ) from None
            except (OSError, EOFError, BrokenPipeError) as e:
                # 管道写不进去 = 子进程已死（OOM / 段错误 / 被 kill），**不是**参数问题。
                # 原来它落进下面的宽捕，报成"数据银行变量里可能有不可序列化的值"，
                # 而且死 worker 还原样回池。
                logger.error("渲染子进程不可写（%s）", type(e).__name__)
                rebuilt = restart_fn(worker)
                raise TemplateRenderError(
                    "render_worker_error",
                    "渲染进程异常退出（写管道失败），"
                    + ("已重建；请稍后重试。" if rebuilt else "重建失败，该进程已丢弃；请稍后重试。"),
                    message_en=(
                        "The render process exited unexpectedly (writing to the pipe failed). "
                        + (
                            "It has been restarted; please try again later."
                            if rebuilt
                            else "Restart failed and the process was dropped; please try again later."
                        )
                    ),
                    origin="crash",
                ) from None
            except Exception as e:  # noqa: BLE001 —— 含 PicklingError / TypeError
                # ⚠️ **payload 不可序列化也要结构化**：`conn.send` 用的是
                # pickle，`vars` 里若混进不可 pickle 的值（Lock / lambda / 连接对象…）会抛
                # 裸 `PicklingError`/`TypeError` → 逃出 `mock_entry` 的
                # `except TemplateRenderError` → 裸 500 且不写调用日志。
                # 实际难触发（`vars` 来自数据库、都是普通值），但这是同一类洞，一并收口。
                raise TemplateRenderError(
                    "render_worker_error",
                    f"渲染参数无法传给渲染进程（{type(e).__name__}）："
                    "数据银行变量里可能有不可序列化的值。",
                    message_en=(
                        f"The render arguments could not be passed to the render "
                        f"process ({type(e).__name__}): the data bank variables may "
                        "contain a value that cannot be serialized."
                    ),
                    origin="payload",
                ) from None
            deadline = time.monotonic() + RENDER_HARD_TIMEOUT_S
            tpl_len = len(payload.get("template") or payload.get("body") or "")
            if not conn.poll(RENDER_HARD_TIMEOUT_S):
                # ⚠️ **到点就 kill** —— 这是与线程池的本质区别：线程杀不掉，进程可以。
                logger.error(
                    "渲染超过 %.0fs 未返回，已 kill 渲染子进程并重建（模板长度 %d）",
                    RENDER_HARD_TIMEOUT_S, tpl_len,
                )
                restart_fn(worker)
                msg_zh, msg_en = _timeout_error_fields()
                raise TemplateRenderError(
                    "render_timeout", msg_zh, message_en=msg_en,
                    origin="header_timeout" if expect_two_frames else "timeout",
                )
            try:
                msg = conn.recv()
            except Exception as e:
                logger.error("渲染子进程异常（%s: %s）", type(e).__name__, e)
                rebuilt = restart_fn(worker)
                msg_zh, msg_en = _crash_error_fields(rebuilt)
                raise TemplateRenderError(
                    "render_worker_error", msg_zh, message_en=msg_en,
                    origin="header_crash" if expect_two_frames else "crash",
                ) from None
            if (
                expect_two_frames
                and isinstance(msg, tuple)
                and len(msg) >= 2
                and msg[0] == "headers_ok"
            ):
                header_results = msg[1]
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not conn.poll(remaining):
                    logger.error(
                        "渲染超过 %.0fs 未返回，已 kill 渲染子进程并重建（模板长度 %d）",
                        RENDER_HARD_TIMEOUT_S, tpl_len,
                    )
                    restart_fn(worker)
                    msg_zh, msg_en = _timeout_error_fields()
                    return {
                        "headers": header_results,
                        "body": ("err", "render_timeout", msg_zh, None, msg_en, "timeout"),
                    }
                try:
                    msg2 = conn.recv()
                except Exception as e:
                    logger.error("渲染子进程异常（%s: %s）", type(e).__name__, e)
                    rebuilt = restart_fn(worker)
                    msg_zh, msg_en = _crash_error_fields(rebuilt)
                    return {
                        "headers": header_results,
                        "body": ("err", "render_worker_error", msg_zh, None, msg_en, "crash"),
                    }
                if (
                    not isinstance(msg2, tuple)
                    or len(msg2) < 2
                    or msg2[0] != "ok"
                    or not isinstance(msg2[1], dict)
                    or "body" not in msg2[1]
                ):
                    logger.error("渲染子进程返回了无法识别的结果：%r", msg2)
                    restart_fn(worker)
                    return {
                        "headers": header_results,
                        "body": (
                            "err",
                            "render_worker_error",
                            "渲染进程返回了无法识别的结果，已重建。",
                            None,
                            "The render process returned an unrecognized result; it has been restarted.",
                            "crash",
                        ),
                    }
                body_res = msg2[1]["body"]
                if _mock_render_has_too_large(header_results, body_res):
                    logger.warning("渲染输出超限，回收该渲染子进程以释放内存")
                    restart_fn(worker)
                return {"headers": header_results, "body": body_res}
        except TemplateRenderError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.error("渲染子进程异常（%s: %s）", type(e).__name__, e)
            rebuilt = restart_fn(worker)
            msg_zh, msg_en = _crash_error_fields(rebuilt)
            raise TemplateRenderError(
                "render_worker_error", msg_zh, message_en=msg_en, origin="crash",
            ) from None
        if not isinstance(msg, tuple) or len(msg) < 2:
            # 未知帧（子进程半崩溃 / 版本不一致）：先判形状再取下标 ——
            # 否则长度 1 的帧会在 `msg[1]` 抛 IndexError 逃出 endpoint。
            logger.error("渲染子进程返回了无法识别的结果：%r", msg)
            restart_fn(worker)
            raise TemplateRenderError(
                "render_worker_error", "渲染进程返回了无法识别的结果，已重建。",
                message_en=(
                    "The render process returned an unrecognized result; "
                    "it has been restarted."
                ),
                origin="header_crash" if expect_two_frames else "crash",
            )
        if msg[0] == "ok":
            if payload.get("op") == "mock_render" and isinstance(msg[1], dict):
                if _mock_render_has_too_large(
                    msg[1].get("headers"), msg[1].get("body")
                ):
                    logger.warning("渲染输出超限，回收该渲染子进程以释放内存")
                    restart_fn(worker)
            return msg[1]
        if len(msg) < 4:
            logger.error("渲染子进程返回了无法识别的结果：%r", msg)
            restart_fn(worker)
            raise TemplateRenderError(
                "render_worker_error", "渲染进程返回了无法识别的结果，已重建。",
                message_en=(
                    "The render process returned an unrecognized result; "
                    "it has been restarted."
                ),
                origin="crash",
            )
        if msg[1] == "output_too_large":
            # ⚠️ 输出上限是**分配之后**才检查的（`engine` 侧），所以这次渲染可能刚分配过
            # 879 MB 常驻）—— 不换掉的话，后续请求继续用这个"胖"进程。
            logger.warning("渲染输出超限，回收该渲染子进程以释放内存")
            restart_fn(worker)
        # 第 5 位是英文文案。**按长度取**而不是按固定下标：
        # 老帧只有 4 位（子进程还在跑上一版代码时可能遇到），`msg[4]` 会 IndexError
        # 把一条正常错误变成裸 500。
        raise TemplateRenderError(
            msg[1], msg[2], path=msg[3],
            message_en=msg[4] if len(msg) > 4 else "",
            origin="too_large" if msg[1] == "output_too_large" else None,
        )
    finally:
        release_fn(worker_pool, worker)


def warmup(
    pools: tuple[str, ...] = ("mock",),
    cancel_event: threading.Event | None = None,
) -> None:
    """预热指定渲染子进程池，消除首个请求的冷启动尖刺（失败只记日志，不阻塞启动）。"""
    for name in pools:
        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            if name == "mock":
                with _lock:
                    if _shutting_down:
                        return
                _ensure_pool(resurrect=False, cancel_event=cancel_event)
            elif name == "tool":
                with _TOOL_POOL._lock:  # noqa: SLF001
                    if _TOOL_POOL._shutting_down:  # noqa: SLF001
                        return
                _TOOL_POOL.ensure_pool(resurrect=False, cancel_event=cancel_event)
            elif name == "large" and _LARGE_POOL is not None:
                with _LARGE_POOL._lock:  # noqa: SLF001
                    if _LARGE_POOL._shutting_down:  # noqa: SLF001
                        return
                _LARGE_POOL.ensure_pool(resurrect=False, cancel_event=cancel_event)
        except Exception as e:  # noqa: BLE001
            logger.warning("渲染子进程池预热失败（pool=%s, %s: %s）", name, type(e).__name__, e)


def shutdown() -> None:
    """关掉所有渲染子进程（测试与优雅退出用）。

        ⚠️ 先置 `_shutting_down`：在飞渲染的 `poll` 会因为子进程
        被 kill 而立刻返回，然后走"重建"分支 —— 没有这个标志，它会在 shutdown 之后
        **再 spawn 一个孤儿进程**。关闭放在锁外：`close()` 里 `join(2.0)` 不该阻塞建池。
    """
    global _free, _shutting_down, _shutdown_gen
    with _lock:
        _shutting_down = True
        _shutdown_gen += 1
        workers = list(_all_workers)
        _all_workers.clear()
        _free = None
    for w in workers:
        w.close()
    _TOOL_POOL.shutdown()
    if _LARGE_POOL is not None:
        _LARGE_POOL.shutdown()
