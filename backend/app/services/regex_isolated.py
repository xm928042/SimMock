"""**进程隔离**的用户正则求值 —— 求值层的硬界（第 24 轮审计的架构结论）。

## 为什么必须换架构（七版静态判据的历史）

ReDoS 静态判据连续六版被审计用构造输入打穿：

    分隔符启发式 → (?:a+a)+
    定长 body     → (?:(?=(?:a+)+$)a)+
    乘积预算      → (?:a?){30}
    变体数上界    → (?:(?:a?){16}){2}
    结构 S        → a*a*a*b（顺序重复）
    序列 S2       → a*aa*b（必耗字符重置不查字母表）

**结论：估算模型不可 sound。** 第 24 轮实测：把正则求值放进可 kill 的子进程，
IPC 成本 27µs/次（8KB payload）、N=20 个候选时 P50 +0.54ms —— 远低于一次 DB 往返；
而"超时即 kill"是**真正的硬界**，不依赖任何静态判据。

## 设计

- 独立于 `render_isolated` 的池（共享会让正则调用把 body 渲染饿死，实测有）。
- 2 个常驻 spawn worker；payload 只放普通数据。
- 一次 IPC 求值**一批** `(pattern, text, kind)`，结果逐条返回。
- 硬超时 `REGEX_HARD_TIMEOUT_S`（默认 250ms）：到点 kill + 重建。
- 超时/崩溃 → 该批全部返回 `{"error": ...}`；调用方按"不匹配"处理（fail-closed）。

## 静态判据的位置

保存期仍跑 `ensure_safe_regex`（给用户快速反馈，**可以误杀**——只是提示/拒绝保存，
不影响运行时安全）。运行时的安全**只**来自这里。
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
import queue
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger(__name__)

#: 2 个 worker：一个卡住（未到超时）时另一个还能干活；再多没有收益（GIL）。
REGEX_WORKERS = 2
#: 单次求值的**硬超时**。正常匹配是 µs 级；64KB 上的病态输入会被 kill。
REGEX_HARD_TIMEOUT_S = 0.25
#: 子进程 ready 握手的上限（spawn + import 应用）。
_READY_TIMEOUT_S = 15.0
#: 等一个空闲 worker 的上限。
_POOL_GET_TIMEOUT_S = 4.0


def _worker_main(conn) -> None:
    """子进程主循环：编译缓存 + 逐条求值。只做求值，不碰 DB/网络。"""
    import os
    import re

    cache: dict[tuple[str, int], Any] = {}

    def _compile(pattern: str, flags: int = 0):
        # 键含 flags（现在恒 0；将来支持 flags 时不会命中错误缓存）
        key = (pattern, flags)
        rx = cache.get(key)
        if rx is None:
            rx = re.compile(pattern, flags)
            if len(cache) > 1024:
                cache.clear()
            cache[key] = rx
        return rx

    try:
        conn.send(("ready",))
    except Exception:  # noqa: BLE001
        return

    while True:
        try:
            # ⚠️ 第 26 轮 P3-8：父进程正常退出时管道给 EOF，但**被 SIGKILL**
            # 或管道 fd 被继承给别人时，`recv` 会永久阻塞 —— 子进程变孤儿，
            # 占着内存与一个 CPU 核空转（下次启动再多一个）。所以用带超时的
            # `poll`，超时后自查 ppid（1 = 被 launchd/init 收养 = 父已死）。
            if not conn.poll(5.0):
                if os.getppid() == 1:
                    return
                continue
            payload = conn.recv()
        except (EOFError, OSError):
            return
        if payload is None:
            return
        # ⚠️ **逐条回传**（第 24 轮跨会话建议）：一条病态项把整批拖死时，
        # 父进程至少能保住**它之前已完成**的那些；整批发回则一条坏全丢。
        for idx, item in enumerate(payload.get("items", [])):
            try:
                rx = _compile(item["pattern"], item.get("flags", 0))
                text = item.get("text") or ""
                kind = item.get("kind")
                has_groups = rx.groups >= 1
                if kind == "finditer":
                    result = {"matches": [
                        (m.group(1) if has_groups else m.group(0))
                        for m in rx.finditer(text)
                    ]}
                else:
                    m = rx.fullmatch(text) if kind == "fullmatch" else rx.search(text)
                    if m is None:
                        result = {"matched": False}
                    else:
                        result = {
                            "matched": True,
                            "has_groups": has_groups,
                            "group1": m.group(1) if has_groups else None,
                            "groups": m.groupdict(),
                            "group0": m.group(0),
                        }
            except BaseException as e:  # noqa: BLE001 —— 逐条兜住，一条坏不影响其它
                result = {"error": f"{type(e).__name__}: {e}"}
            try:
                conn.send(("item", idx, result))
            except Exception:  # noqa: BLE001
                return
        # ⚠️ **不要加 "done" 哨兵**（第 24 轮实测的 bug 源）：父进程按**条数**收
        # （`len(items)`），收满就返回；多出来的哨兵会**残留管道**，被下一次调用
        # 读成第一帧 → 整批 `regex_worker_error`。整批模式曾把这个问题藏住
        # （没人检查帧数），逐条模式要求"帧数精确匹配条数"，于是它立刻暴露。
        # **协议的严格性会暴露实现的不严格** —— 后来人别为了"更清楚"加哨兵。


class _Worker:
    def __init__(self) -> None:
        self._ctx = mp.get_context("spawn")
        self.proc = None
        self.conn = None
        self.broken = False
        self._start()

    def _start(self) -> None:
        parent_conn, child_conn = self._ctx.Pipe()
        proc = self._ctx.Process(target=_worker_main, args=(child_conn,), daemon=True)
        try:
            proc.start()
        except BaseException:
            for c in (parent_conn, child_conn):
                try:
                    c.close()
                except Exception:  # noqa: BLE001
                    pass
            raise
        child_conn.close()
        self.proc, self.conn = proc, parent_conn
        if not parent_conn.poll(_READY_TIMEOUT_S):
            self.close()
            raise RuntimeError("正则子进程启动超时")
        msg = parent_conn.recv()
        if not (isinstance(msg, tuple) and msg and msg[0] == "ready"):
            self.close()
            raise RuntimeError(f"正则子进程启动握手异常：{msg!r}")

    def alive(self) -> bool:
        return self.proc is not None and self.proc.is_alive() and self.conn is not None

    def restart(self) -> None:
        self.close()
        self._start()

    def close(self) -> None:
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
#: **运行时黑名单**（第 24 轮跨会话）：触发过超时的 pattern 记下来，TTL 内直接拒，
#: 不再占 worker —— 否则攻击者并发打同一个病态 path 会把 2 个 worker 拖进重建循环。
#: 漏网不是"自然概率"，是"是否存在可利用的 pattern"；黑名单让代价从"每次"变成"一次"。
#: 键是 `(pattern, flags)` 而不是裸 pattern（第 24 轮跨会话）：现在 flags 恒 0，
#: 但将来若支持 flags，裸键会让 `(?i)abc` 命中 `abc` 的黑名单 → 正常规则 5 分钟内
#: 直接 404（**不可观测**，比编译缓存命错更坏）。用 tuple 换掉这个"将来必须记得"的角落。
_poisoned: dict[tuple[str, int], float] = {}
_POISON_TTL_S = 300.0
_POISON_MAX = 256

#: **请求级**总预算（第 34 轮 A2）：单次 `regex_eval` 的上界能算出来（2.25s），
#: 但一次 HTTP 请求会调 N 次（path 批 1 次 + 每个 example 的每个 matches 条件 1
#: 次，M 无显式上限）—— 各次 2.25s 线性疊加后仍无界。
#: 这里给每个**逻辑请求**一个总额度：同一线程内累计超支就直接 fail-closed，
#: 不再逐次付 2.25s。用 ContextVar 传播，跨协程/跨 to_thread 都带着走。
def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        logger.warning("环境变量 %s=%r 不是数字，回退默认 %s", name, raw, default)
        return default
    return v if v > 0 else default


_REQUEST_BUDGET_S = _env_float("MOCKAPI_REGEX_REQUEST_BUDGET_S", 4.0)


class _BudgetState:
    """请求级预算：**累计正则求值耗时**，不是墙钟。

    演进（三轮的教训，最终收敛到这个语义）：
    - 第 38 轮：墙钟 deadline → 慢 DB/人工延迟把预算吃光，合法捕获 500；
    - 第 39 轮：惰性启动 → 只修了"第一次求值之前"的慢工作；
    - 第 40 轮：共享可变对象 → 跨窗口/跨 off_loop 能累计，但仍是墙钟；
    - 第 41 轮：**只计正则求值本身的时间**。慢 DB、慢 HTTP、渲染、人工延迟
      都不消耗预算；攻击者也无法用慢工作重置或拖长它。

    可变对象放进 ContextVar：`copy_context()` 复制的是同一引用，worker 线程里
    的 `add()` 对父上下文可见（第 40 轮 P1）。

    ⚠️ **覆盖面（第 48 轮纠偏）**：第 42 轮写的是"这个预算只计 `regex_eval` 的
    耗时，**不覆盖** `capture_values` 每条规则的固定开销"——**已过时**：第 45/46/47
    轮把 `canonical_text`、`expr.find`、JSONPath 解析、`re.compile` 都接上了
    `account_request_work`（见 `step_runner.capture_values` —— 注意这四项**不是**
    与 `account_request_work` 的调用点一一对应：解析与 `re.compile` 共用一个 span
    一起记账，廉价校验另记一笔）。现在**主成本面**都在请求窗口内：规则解析、正则求值、
    结果遍历都计入预算，耗尽后 fail-closed。仍有**两项**在窗口外（有界但不受
    预算约束）：
    `_result_size_exceeds` 与 var 名 `re.fullmatch` 两项（第 44/47 轮实测有界）。
    其余是 O(规则/变量数) 的**每项常数成本**，但**不等于"常数级"**：分桶复制与
    装配循环是内存操作，而落库（`_write_project_vars`）是**每变量一次 SELECT +
    末尾一次 commit**（精确说是 N+1 次往返，重试再来一遍），既不计入
    `account_request_work` 也不受预算约束。它有界靠的是条数上限，但**不是单一
    常量封顶**：`MAX_CAPTURE_RULES=200` 是**每操作**上界，而 mock 的 `pre_steps` 与
    `post_steps` **各自**最多 10 步（`schemas/api.py`），两阶段各自写回、互不合并
    → 最坏 **20 步 × 200 = 4000 个变量名、4000 次 SELECT**（每阶段 N+1，合计 2N+2
    往返量级；第 52 轮审计 I 用仓库自己的「20 步」注释核对补正）。
    """

    __slots__ = ("span", "consumed", "capture_skipped", "_lock")

    def __init__(self, span: float) -> None:
        self.span = span
        self.consumed = 0.0
        # 第 53 轮：预算耗尽被短路（按未命中 None 处理）的规则条数，供响应体回报。
        self.capture_skipped = 0
        self._lock = threading.Lock()

    def remaining(self) -> float:
        with self._lock:
            return self.span - self.consumed

    def add(self, dt: float) -> None:
        with self._lock:
            self.consumed += max(0.0, dt)

    def add_capture_skipped(self, n: int = 1) -> None:
        with self._lock:
            self.capture_skipped += max(0, n)

    def tighten(self, span: float) -> None:
        with self._lock:
            self.span = min(self.span, span)

    def restore_span(self, span: float) -> None:
        """恢复外层 span（第 42 轮 P3：与 tighten 一样持锁）。"""
        with self._lock:
            self.span = span


_request_state: ContextVar[_BudgetState | None] = ContextVar(
    "regex_request_state", default=None
)


def begin_request_budget(
    now: float | None = None, budget_s: float | None = None
) -> None:
    """开启/收窄请求级预算（`now` 保留兼容，累计语义下不使用）。"""
    span = _REQUEST_BUDGET_S if budget_s is None else budget_s
    if not span or span <= 0:
        span = _REQUEST_BUDGET_S
    state = _request_state.get()
    if state is None:
        _request_state.set(_BudgetState(span))
    else:
        state.tighten(span)


def end_request_budget() -> None:
    _request_state.set(None)


def account_request_work(dt: float) -> None:
    """把**非正则**的 capture 工作（canonical_text / expr.find）计入请求预算。

    第 45 轮 P1：预算原来只计 `regex_eval`，而 capture 的两项主要成本都不在
    其中 —— path-only 规则甚至一次 `regex_eval` 都不调，永远不触发短路。
    """
    _account_eval(dt)


def _account_eval(dt: float) -> None:
    """把一次正则求值的耗时记进请求预算。"""
    state = _request_state.get()
    if state is not None:
        state.add(dt)


def account_capture_skipped(n: int = 1) -> None:
    """记一条（或 n 条）**因预算耗尽被短路**的捕获规则。

    第 53 轮：短路此前只有 60s 限流的服务端 warning，客户端拿到的值同为 None，
    与"真的没捕获到"不可区分（审计 D 的 P3-1）。这里把条数挂在请求状态上，
    由响应体 `capture_skipped` 回报，前端可提示"本次 N 条规则因预算耗尽未处理"。
    """
    state = _request_state.get()
    if state is not None:
        state.add_capture_skipped(n)


def capture_skipped_count() -> int:
    """当前请求被短路跳过的规则条数；未开启预算返回 0。"""
    state = _request_state.get()
    return 0 if state is None else state.capture_skipped


def request_budget_left() -> float | None:
    """剩余请求预算秒数；未开启返回 None（不限）。"""
    state = _request_state.get()
    if state is None:
        return None
    return state.remaining()


@contextmanager
def request_budget(budget_s: float | None = None):
    """给一段代码开启/收窄请求级预算（with 语法，保证成对）。

    外层不存在 → 新建，退出清掉；外层已存在 → 原地收紧 `span`，退出恢复。
    `consumed` 不因内层退出而回退（累计口径）。
    """
    prev = _request_state.get()
    span = _REQUEST_BUDGET_S if not budget_s or budget_s <= 0 else budget_s
    if prev is None:
        _request_state.set(_BudgetState(span))
        try:
            yield
        finally:
            _request_state.set(None)
        return

    old_span = prev.span
    prev.tighten(span)
    try:
        yield
    finally:
        prev.restore_span(old_span)


_free: queue.Queue | None = None
_all_workers: list[_Worker] = []
_shutting_down = False
#: 池的**代号**（第 28 轮 D3）：`shutdown()` 与每次建池都会 +1。worker 记录
#: 自己出生时的代号；归还时代号不符就直接销毁 —— 否则"shutdown 前借出、
#: 重建后才归还"的旧 worker 会被塞进新池，随后被下一次 shutdown 杀掉，
#: 新池里留下死进程、重启后的进程也不在 `_all_workers` 里（漏杀）。
_generation = 0


def _ensure_pool() -> queue.Queue:
    global _free, _shutting_down, _generation
    with _lock:
        if _free is None:
            # 第 27 轮 P3-8：重建池意味着"又被需要了"，必须把 `_shutting_down`
            # 复位，否则 broken-worker 的自愈（`need = ... and not _shutting_down`）
            # 被永久禁用 —— `shutdown()` 后池能重建，但坏一个少一个。
            _shutting_down = False
            built: list[_Worker] = []
            try:
                for _ in range(REGEX_WORKERS):
                    built.append(_Worker())
            except BaseException:
                for w in built:
                    w.close()
                raise
            _generation += 1
            for w in built:
                w.gen = _generation
                _all_workers.append(w)
            q: queue.Queue = queue.Queue()
            for w in built:
                q.put(w)
            _free = q
        return _free


def _try_pool_locked(worker: _Worker) -> bool:
    """锁内调用：代号与池都匹配才归还（第 29 轮 #5）。

    抽成函数是为了可测：外层那次代号判断在锁外，期间可能完成
    shutdown+建池；真正的准入必须在锁内重读。
    """
    if _free is not None and getattr(worker, "gen", -1) == _generation:
        _free.put(worker)
        return True
    return False


def _release(worker: _Worker) -> None:
    # 第 27 轮 P2-2：归还前先确认这个 worker **还活着**。`shutdown()` 会把
    # 旧一代 worker kill 掉；调用方随后经 `_ensure_pool` 建了新池，此时把
    # 死 worker 塞回去 → 下一个调用者拿到死进程（一次完整 spawn 抖动），
    # 而且 `_all_workers` 少计、队列里出现池外的进程（`shutdown()` 漏杀）。
    # 第 28 轮 D1/D3：两种情况都**必须走自愈分支**（而不是直接丢弃）：
    #   ① 外部 SIGKILL / OOM 杀掉在途 worker —— `broken` 仍为 False，但池会
    #      永久缩到 0（之后每次求值等满 4s 返回 regex_busy，静默降级）。
    #   ② 代号不符（shutdown 前借出、重建后归还）—— 塞进新池会留下死进程。
    # 标记 broken 后复用下面的"移除 + 补建"逻辑；`_shutting_down` 为真时
    # 不会补建，所以正常关闭不会被这里反向拉起。
    if not worker.alive() or getattr(worker, "gen", -1) != _generation:
        worker.broken = True
    if worker.broken:
        worker.close()
        with _lock:
            if worker in _all_workers:
                _all_workers.remove(worker)
            need = len(_all_workers) < REGEX_WORKERS and not _shutting_down
        if need:
            # ⚠️ **池要自愈**（第 25 轮 P2-4）：重建失败会让池永久缩小，
            # 之后每次调用都等满 `_POOL_GET_TIMEOUT_S` 才 render_busy。
            try:
                fresh = _Worker()
            except Exception as e:  # noqa: BLE001
                logger.error("补充正则子进程失败（%s），池容量降级", type(e).__name__)
                return
            drop = False
            with _lock:
                # ⚠️ 第 29 轮 #5：`need` 是在**建进程之前**算的；补建跨过一次
                # shutdown+重建时，追加进去就会超建到 3。追加前在同一临界区
                # 重算一次；池已拆（`_free is None`）时也不留孤儿进程。
                if _shutting_down or len(_all_workers) >= REGEX_WORKERS:
                    drop = True
                elif _free is None:
                    drop = True
                else:
                    fresh.gen = _generation
                    _all_workers.append(fresh)
                    # ⚠️ 第 26 轮 P3-9：`put` 必须在**同一临界区**里。
                    _free.put(fresh)
            if drop:
                # `close()` 会 kill+join（最多 2s），不能持锁做（第 30 轮 D-3）。
                fresh.close()
        return
    # ⚠️ 健康归还也必须**在锁内重读** `_free`（第 26 轮 P3-9 的同一类竞态）：
    # 原来函数开头缓存 `pool = _free`，期间若池被关闭（`_shutting_down` /
    # `_free = None`）或重建，worker 就被塞进一个没人再取的队列 —— 池静默
    # 少一个，之后每次调用都要等满 `_POOL_GET_TIMEOUT_S`。
    with _lock:
        # 只看 `_free` 是否还在：`shutdown()` 之后 `_free is None` → 这里销毁；
        # 而**再次调用** `regex_eval` 会经 `_ensure_pool` 建新池（测试与热重启
        # 都依赖这个语义），所以不能拿 `_shutting_down` 当"永远关闭"的判据。
        # ⚠️ 第 29 轮 #5：代号也必须在**锁内重读** —— 函数开头的判断在锁外，
        # 期间可能完成 shutdown+建池；只查 `_free` 会把旧代 worker 塞进新池。
        if _try_pool_locked(worker):
            return
        if worker in _all_workers:
            _all_workers.remove(worker)
    # 关闭竞态：池已拆，销毁这个 worker（close 会 kill+join，不能持锁做）。
    worker.close()


def _eval_one(
    item: dict[str, Any], *, pool_timeout: float | None = None
) -> dict[str, Any]:
    """求值单项（黑名单未命中时走批处理；命中时其余项走这里）。"""
    res = regex_eval([item], _pool_timeout=pool_timeout, _account=False)
    return res[0] if res else {"error": "no result"}


def _poison(patterns: list[str], flags: int = 0) -> None:
    """把 pattern 记入黑名单（TTL + 容量上限，按插入顺序淘汰最旧的）。"""
    with _lock:
        now = time.monotonic()
        _poisoned.update({(p, flags): now + _POISON_TTL_S for p in patterns if p})
        if len(_poisoned) > _POISON_MAX:
            for k in sorted(_poisoned, key=_poisoned.get)[: len(_poisoned) - _POISON_MAX]:
                _poisoned.pop(k, None)


def _clear_poison() -> None:
    """清空黑名单（测试与运维排障用）。"""
    with _lock:
        _poisoned.clear()


def _eval_batch(
    items: list[dict[str, Any]], *, pool_timeout: float | None = None
):
    """求值一批；返回 `(results, unfinished, err)`。

    `results` 与 `items` 等长，未完成的项是 `None`；`unfinished` 是这些项的下标。
    抽出来是为了让 `regex_eval` 在**整批超时后**逐条重试（见那里）。
    """
    if not items:
        return [], [], None
    # ---- 运行时黑名单：TTL 内直接拒，不占 worker ----
    now = time.monotonic()
    poisoned: set[str] = set()
    with _lock:
        if _poisoned:
            for k in [k for k, exp in _poisoned.items() if exp <= now]:
                _poisoned.pop(k, None)
            keys = {(i.get("pattern"), i.get("flags", 0)) for i in items}
            poisoned = keys & _poisoned.keys()
    if poisoned:
        # 第 32 轮 A6：这条分支对非黑名单项逐条求值，原来**没有任何预算** ——
        # 一条已毒 + k 条不同炸弹时线性增长（实测 k=10 → 3.0s，k=100 外推 30s）。
        out: list[dict[str, Any]] = []
        deadline = time.monotonic() + _POISONED_BRANCH_BUDGET_S
        # 第 38 轮 P3：这条分支原来只看自己的 1s 预算，不看请求剩余 ——
        # 是"请求预算没覆盖的一条求值面"。
        _req_left_p = request_budget_left()
        if _req_left_p is not None:
            deadline = min(deadline, time.monotonic() + max(0.0, _req_left_p))
        for item in items:
            if (item.get("pattern"), item.get("flags", 0)) in poisoned:
                out.append({"error": "regex_poisoned"})
                continue
            remaining = deadline - time.monotonic()
            if remaining < REGEX_HARD_TIMEOUT_S:
                out.append({"error": "regex_timeout"})
                continue
            out.append(_eval_one(item, pool_timeout=remaining))
        return out, [], None
    # 第 36 轮 f-1：预算检查必须在 `_ensure_pool()` **之前** —— 冷池时即使
    # 预算已耗尽也要先付 ~0.15s 起进程，那是纯浪费。
    _req_left0 = request_budget_left()
    if _req_left0 is not None and _req_left0 <= 0:
        return [{"error": "regex_request_budget"} for _ in items], [], None
    try:
        pool = _ensure_pool()
    except Exception as e:  # noqa: BLE001
        logger.error("正则子进程启动失败（%s: %s）", type(e).__name__, e)
        return [{"error": "regex_worker_error"} for _ in items], [], None
    get_timeout = _POOL_GET_TIMEOUT_S
    # 第 34 轮 A2：请求级预算优先于调用级预算（取更紧的那个）
    _req_left = request_budget_left()
    if _req_left is not None:
        get_timeout = min(get_timeout, max(0.01, _req_left))
    if pool_timeout is not None:
        # 第 32 轮 A2：重试预算必须是**墙钟上界** —— 否则一次 pool 等待
        # 就能吃满 4s，2s 预算名不副实。
        get_timeout = max(0.01, min(get_timeout, pool_timeout))
    try:
        worker: _Worker = pool.get(timeout=get_timeout)
    except queue.Empty:
        logger.error("正则求值池已耗尽")
        return [{"error": "regex_busy"} for _ in items], [], None
    try:
        if not worker.alive():
            try:
                worker.restart()
            except Exception:  # noqa: BLE001
                worker.broken = True
                return [{"error": "regex_worker_error"} for _ in items], [], None
        conn = worker.conn
        try:
            conn.send({"items": items})
        except Exception as e:  # noqa: BLE001
            logger.error("正则求值参数无法发送（%s）", type(e).__name__)
            worker.broken = True
            return [{"error": "regex_worker_error"} for _ in items], [], None
        # 整批的硬超时：基础值 + 每条 2ms（大批量不误伤；病态项仍会被 kill）
        started = time.monotonic()
        # 第 32 轮 G1：`0.002*N` 不封顶时，capture 的 N 无上限（实测 N=2000 →
        # 4.4s，更大可到分钟级）。封顶 1s，超出部分靠逐条重试兜住。
        deadline = started + REGEX_HARD_TIMEOUT_S + min(0.002 * len(items), 1.0)
        # 第 36 轮 f-1：批内 deadline 也要按请求剩余预算裁剪，否则单次可超支
        # ~1.35s（批）+ 1.0s（重试），"4s 上界"变成 ~6.4s。
        _req_left_b = request_budget_left()
        if _req_left_b is not None:
            deadline = min(deadline, time.monotonic() + max(0.05, _req_left_b))
        results: list[dict[str, Any] | None] = [None] * len(items)
        received = 0
        timed_out = False
        crashed = False
        while received < len(items):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not conn.poll(remaining):
                timed_out = True
                break
            try:
                msg = conn.recv()
            except Exception as e:  # noqa: BLE001 —— 含截断 pickle
                logger.error("正则子进程异常（%s），已重建", type(e).__name__)
                crashed = True
                break
            if not (isinstance(msg, tuple) and msg):
                crashed = True
                break
            if msg[0] == "item" and len(msg) == 3 and isinstance(msg[1], int) \
                    and 0 <= msg[1] < len(items):
                results[msg[1]] = msg[2]
                received += 1
        if timed_out or crashed:
            if timed_out:
                # 子进程按顺序执行 + 逐条回传：**第一条未完成**的就是拖垮整批的那条
                # → 只拉黑它。⚠️ 若将来改成并行执行，这个"第一条"语义失效，
                # 必须改成"子进程显式回传正在执行的 idx"。
                for idx, r in enumerate(results):
                    if r is None:
                        pat = items[idx].get("pattern")
                        if pat:
                            logger.warning(
                                "正则 pattern 触发硬超时，已加入运行时黑名单（%.0fs）：%.80s",
                                _POISON_TTL_S, pat,
                            )
                            _poison([pat])
                        break
                logger.warning(
                    "正则求值超过 %.2fs（已完成 %d/%d 条），已 kill 子进程并重建",
                    time.monotonic() - started, received, len(items),
                )
            try:
                worker.restart()
            except Exception:  # noqa: BLE001
                worker.broken = True
        # 未完成的条目按 fail-closed 返回；**已完成的保留**（逐条回传的意义）
        err = "regex_timeout" if timed_out else "regex_worker_error"
        unfinished = [i for i, r in enumerate(results) if r is None]
        return results, unfinished, err
    finally:
        _release(worker)


#: 黑名单分支的逐条求值预算（第 33 轮 C：与重试预算拆开并对半）。
#: 两者共用同一个常量时，一次 HTTP 请求里"path 批匹配 + capture 逐条"两条
#: 路径各跑一次就能各触 2s（实测 2260ms / 2253ms），叠加后失去上界意义。
_POISONED_BRANCH_BUDGET_S = 1.0
#: 整批超时后逐条重试的总预算。同理对半，保证单次 regex_eval 的墙钟上界可算。
_RETRY_BUDGET_S = 1.0


def regex_eval(
    items: list[dict[str, Any]],
    *,
    _pool_timeout: float | None = None,
    _account: bool = True,
) -> list[dict[str, Any]]:
    """在**子进程**里求值一批正则；返回与 `items` 等长的结果列表。

    结果项：`{"matched": bool, "group1": ..., "groups": {...}, "group0": ...}`，
    或 `{"error": "..."}`（超时/崩溃/编译失败）。调用方把 error 按"不匹配"处理。

    ⚠️ **整批超时会误伤后面的正常项**（第 31 轮 P1）：父进程只有一个整批
    deadline，kill 时炸弹之后的条目都还没回传。逐条回传只保住炸弹**之前**的。
    所以超时后对未完成项**逐条重试**（每条自己的 250ms），并给总重试预算
    `_RETRY_BUDGET_S`——超出预算的按 fail-closed 处理，避免被 N 条
    不同炸弹放大成 N × 重建成本。
    """
    if not items:
        return []
    # 第 41 轮 P1：预算按**累计正则求值耗时**计，不是墙钟。慢 DB/渲染/延迟
    # 都不消耗预算；`_eval_one`（重试）传 `_account=False`，避免重复计。
    _t0 = time.monotonic()
    try:
        return _regex_eval_inner(items, pool_timeout=_pool_timeout)
    finally:
        if _account:
            _account_eval(time.monotonic() - _t0)


def _regex_eval_inner(
    items: list[dict[str, Any]], *, pool_timeout: float | None = None,
) -> list[dict[str, Any]]:
    results, unfinished, err = _eval_batch(items, pool_timeout=pool_timeout)
    if err == "regex_timeout" and len(items) > 1 and unfinished:
        budget = time.monotonic() + _RETRY_BUDGET_S
        _req_left_r = request_budget_left()
        if _req_left_r is not None:
            budget = min(budget, time.monotonic() + max(0.0, _req_left_r))
        # 第 32 轮 A3：**反向**重试 —— 炸弹通常在前部（它导致了首次超时），
        # 尾部的正常项先被救回来；多炸弹时至少保住后半批。
        for idx in reversed(unfinished):
            remaining = budget - time.monotonic()
            if remaining < REGEX_HARD_TIMEOUT_S:
                break
            r = _eval_one(items[idx], pool_timeout=remaining)
            if r.get("error") not in ("regex_timeout", "regex_worker_error"):
                results[idx] = r
    return [
        r if r is not None else {"error": err or "regex_worker_error"}
        for r in results
    ]

def shutdown() -> None:
    """关掉所有正则子进程（测试与优雅退出用）。"""
    global _free, _shutting_down, _generation
    with _lock:
        _shutting_down = True
        # 旧一代作废（第 28 轮 D3）：在途 worker 归还时不会再进新池。
        _generation += 1
        workers = list(_all_workers)
        _all_workers.clear()
        _free = None
    for w in workers:
        w.close()
