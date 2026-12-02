"""用户正则的**进程隔离**求值（第 24 轮审计的架构结论）。

静态 ReDoS 判据六版全被打穿；运行时安全改由"子进程 + 硬超时 kill"保证。
这组守卫钉：正常求值、危险模式被 kill、批量逐条语义、worker 恢复。
"""

from __future__ import annotations

import asyncio
import time

import pytest

from app.services import regex_isolated as ri


@pytest.fixture(autouse=True)
def _clean_poison():
    """黑名单是模块级状态：每个用例前后都清空，避免互相污染。"""
    ri._clear_poison()
    yield
    ri._clear_poison()


def test_fullmatch_search_finditer_work() -> None:
    out = ri.regex_eval([
        {"pattern": r"/u/(?P<id>\d+)", "text": "/u/42", "kind": "fullmatch"},
        {"pattern": r"Bearer\s+(\S+)", "text": "x Bearer abc y", "kind": "search"},
        {"pattern": r"\d+", "text": "a1b22c333", "kind": "finditer"},
    ])
    assert out[0]["matched"] and out[0]["groups"] == {"id": "42"}
    assert out[1]["matched"] and out[1]["group1"] == "abc"
    assert out[2]["matches"] == ["1", "22", "333"]


def test_per_item_errors_do_not_break_the_batch() -> None:
    out = ri.regex_eval([
        {"pattern": "([unclosed", "text": "x", "kind": "search"},
        {"pattern": r"\d+", "text": "a1", "kind": "search"},
    ])
    assert "error" in out[0]
    assert out[1]["matched"] is True


def test_bomb_is_killed_and_pool_recovers(monkeypatch) -> None:
    """`(a+)+$` 在子进程里超时被 kill；父进程不冻、后续求值正常。"""
    monkeypatch.setattr(ri, "REGEX_HARD_TIMEOUT_S", 0.2)
    t0 = time.perf_counter()
    out = ri.regex_eval([
        {"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"}
    ])
    elapsed = time.perf_counter() - t0
    assert out[0].get("error") == "regex_timeout"
    assert elapsed < 3.0, f"没有被硬超时中止（{elapsed:.1f}s）"
    # worker 已重建 → 正常求值照旧
    ok = ri.regex_eval([{"pattern": r"\d+", "text": "x1", "kind": "search"}])
    assert ok[0]["matched"] is True


def test_shutdown_is_idempotent() -> None:
    ri.shutdown()
    ri.shutdown()


def test_empty_batch_is_a_noop() -> None:
    assert ri.regex_eval([]) == []


def test_partial_batch_keeps_completed_items(monkeypatch) -> None:
    """一批里一条病态：**已完成**的条目要保住（第 24 轮跨会话建议）。

    逐条回传的意义：`[好, 炸弹, 好]` 里炸弹烧满超时，第一个好条目必须返回结果，
    而不是整批 fail-closed。
    """
    monkeypatch.setattr(ri, "REGEX_HARD_TIMEOUT_S", 0.2)
    out = ri.regex_eval([
        {"pattern": r"\d+", "text": "x1", "kind": "search"},
        {"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"},
        {"pattern": r"\d+", "text": "x2", "kind": "search"},
    ])
    assert out[0]["matched"] is True and out[0]["group0"] == "1"
    # 炸弹本身：首次超时，重试时已进黑名单（两者都是"这一条失败"）
    assert out[1].get("error") in ("regex_timeout", "regex_poisoned")
    # 第 31 轮 P1：炸弹**之后**的正常项必须被逐条重试救回来（原来会一起超时）
    assert out[2]["matched"] is True and out[2]["group0"] == "2"


def test_timed_out_pattern_is_blacklisted_and_cheap_on_retry(monkeypatch) -> None:
    """超时的 pattern 进运行时黑名单：第二次**零 worker 占用**直接拒（第 24 轮跨会话）。

    否则攻击者并发打同一个病态 path，会把 2 个 worker 拖进重建循环。
    """
    monkeypatch.setattr(ri, "REGEX_HARD_TIMEOUT_S", 0.2)
    ri._clear_poison()
    bomb = {"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"}
    first = ri.regex_eval([bomb])
    assert first[0].get("error") == "regex_timeout"
    t0 = time.perf_counter()
    second = ri.regex_eval([bomb])
    elapsed = time.perf_counter() - t0
    assert second[0].get("error") == "regex_poisoned"
    assert elapsed < 0.05, f"黑名单命中仍走了子进程（{elapsed:.3f}s）"
    # 其它 pattern 不受影响
    ok = ri.regex_eval([{"pattern": r"\d+", "text": "x1", "kind": "search"}])
    assert ok[0]["matched"] is True
    ri._clear_poison()


def test_release_drops_dead_worker_instead_of_pooling_it() -> None:
    """第 27 轮 P2-2：shutdown 杀掉旧一代 worker 后，调用方归还时**不能塞回新池**。

    否则下一个调用者拿到死进程（一次完整 spawn 抖动），`_all_workers` 少计，
    `shutdown()` 漏杀池外进程。
    """
    pool = ri._ensure_pool()
    before = pool.qsize()
    w = ri._Worker()
    ri._all_workers.append(w)
    w.close()
    assert not w.alive()
    ri._release(w)
    assert pool.qsize() == before, "死 worker 被塞回了池"
    assert w not in ri._all_workers
    # 池仍然可用
    out = ri.regex_eval([{"pattern": r"\d+", "text": "x1", "kind": "search"}])
    assert out[0]["matched"] is True


def test_pool_rebuild_after_shutdown_reenables_self_heal() -> None:
    """第 27 轮 P3-8：`shutdown()` 后重建池必须复位 `_shutting_down`。

    否则 broken-worker 的自愈（`need = ... and not _shutting_down`）被永久
    禁用：池能重建，但坏一个少一个，之后每次调用等满 `_POOL_GET_TIMEOUT_S`。
    """
    ri.shutdown()
    assert ri._shutting_down is True
    out = ri.regex_eval([{"pattern": r"\d+", "text": "x1", "kind": "search"}])
    assert out[0]["matched"] is True
    assert ri._shutting_down is False


def test_externally_killed_worker_is_replaced_not_dropped() -> None:
    """第 28 轮 D1：外部 SIGKILL/OOM 杀掉在途 worker 后必须**补建**。

    旧实现把"已死且非 broken"直接丢弃 → 池永久缩到 0，之后每次求值等满
    `_POOL_GET_TIMEOUT_S` 返回 `regex_busy`（matches 全部按不匹配处理、
    capture 全部取不到值，且用户看不到错误）。
    """
    pool = ri._ensure_pool()
    w = pool.get(timeout=2.0)
    w.proc.kill()
    w.proc.join(timeout=2.0)
    assert not w.alive()
    ri._release(w)
    assert pool.qsize() == ri.REGEX_WORKERS, "池没有补回容量"
    out = ri.regex_eval([{"pattern": r"\d+", "text": "x1", "kind": "search"}])
    assert out[0]["matched"] is True


def test_old_generation_worker_is_not_pooled_into_new_pool() -> None:
    """第 28 轮 D3：shutdown 前借出、重建后归还的旧代 worker 必须销毁。"""
    pool = ri._ensure_pool()
    w = pool.get(timeout=2.0)
    w.gen = ri._generation - 1  # 模拟"上一代"
    ri._release(w)
    # 旧 worker 被销毁，**补建的是新进程**（不是把旧进程塞回池）
    assert w.proc is None, "旧代 worker 没有被关闭"
    assert w not in ri._all_workers
    assert pool.qsize() == ri.REGEX_WORKERS, "池没有补回容量"


def test_try_pool_locked_checks_generation(monkeypatch) -> None:
    """第 30 轮 D-4：**锁内**的代号准入（外层那次判断在锁外，覆盖不到）。

    变异：去掉 `getattr(worker,"gen",-1) == _generation` → 本用例红。
    """
    import queue

    w = ri._Worker()
    q: queue.Queue = queue.Queue()
    monkeypatch.setattr(ri, "_free", None)
    assert ri._try_pool_locked(w) is False, "池不在时不得归还"
    monkeypatch.setattr(ri, "_free", q)
    w.gen = ri._generation - 1
    assert ri._try_pool_locked(w) is False, "旧代 worker 不得进新池"
    w.gen = ri._generation
    assert ri._try_pool_locked(w) is True
    assert q.qsize() == 1
    w.close()


def test_self_heal_rechecks_capacity_across_rebuild(monkeypatch) -> None:
    """第 30 轮 E-3：补建跨过一次 shutdown+重建时不得超建。

    变异：删掉追加前的 `len(_all_workers) >= REGEX_WORKERS` 重算 → 本用例红。
    """
    class Fake:
        built = 0
        trigger = False

        def __init__(self):
            Fake.built += 1
            self.gen = ri._generation
            self.broken = False
            self.proc = None
            self.conn = None
            if Fake.trigger:
                Fake.trigger = False
                ri.shutdown()          # 清空池、gen+1
                ri._ensure_pool()      # 新池：2 个 Fake

        def alive(self):
            return True

        def close(self):
            pass

    ri.shutdown()
    monkeypatch.setattr(ri, "_Worker", Fake)
    pool = ri._ensure_pool()
    victim = pool.get()
    victim.broken = True
    Fake.trigger = True           # 补建过程中发生 shutdown+重建
    ri._release(victim)
    assert len(ri._all_workers) <= ri.REGEX_WORKERS, "补建把池撑超了"
    # 清掉 Fake 池：monkeypatch 要到 teardown 才还原 `_Worker`，留着会让
    # 后续用例拿到 Fake（真实的顺序污染，本轮实测栽过）。
    ri.shutdown()


def test_bomb_before_normal_does_not_kill_the_normal(monkeypatch) -> None:
    """第 31 轮 P1：整批 deadline 会截断炸弹之后的条目 —— 逐条重试必须救回来。

    实测（修复前）：炸弹在 idx 0 时 200 条**全部** `regex_timeout`；
    匿名 `/mock` 上表现为"炸弹之后的候选永远不参与匹配"。
    """
    monkeypatch.setattr(ri, "REGEX_HARD_TIMEOUT_S", 0.2)
    items = [
        {"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"},
    ] + [
        {"pattern": rf"x{i}\d+", "text": f"x{i}42", "kind": "search"}
        for i in range(20)
    ]
    out = ri.regex_eval(items)
    assert out[0].get("error") in ("regex_timeout", "regex_poisoned")
    assert all(o["matched"] is True for o in out[1:]), out


def test_retry_budget_is_a_wall_clock_bound(monkeypatch) -> None:
    """第 32 轮 A2：重试期的 `pool.get` 必须用**剩余预算**，不能退回默认 4s。

    判别力实测：真实现 3 次等待分别 ≤0.3s；把 `min(get_timeout, pool_timeout)`
    改坏后退回 `[4.0, 4.0, 4.0]`。只看总墙钟抓不到（池空闲时两者都快）。
    """
    import queue as _queue

    monkeypatch.setattr(ri, "REGEX_HARD_TIMEOUT_S", 0.1)
    monkeypatch.setattr(ri, "_RETRY_BUDGET_S", 0.3)
    seen: list[float | None] = []
    real_get = _queue.Queue.get

    def spy_get(self, block=True, timeout=None):
        seen.append(timeout)
        return real_get(self, block=block, timeout=timeout)

    monkeypatch.setattr(_queue.Queue, "get", spy_get)
    ri._clear_poison()
    items = [
        {"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"},
    ] + [{"pattern": rf"q{i}[0-9]", "text": f"q{i}7", "kind": "search"}
         for i in range(3)]
    ri.regex_eval(items)

    # 第一次是首轮（默认 4s 合理），后续都是**重试** → 必须 ≤ 预算
    assert len(seen) >= 2, seen
    retry_gets = seen[1:]
    assert retry_gets, seen
    assert all(t is not None and t <= 0.3 for t in retry_gets), (
        f"重试用了默认超时而不是剩余预算：{seen}"
    )


def test_retry_is_reversed_to_save_trailing_items(monkeypatch) -> None:
    """第 32 轮 A3：反向重试 —— 预算紧时先救尾部（正向会烧在炸弹上）。

    判别力实测（20 条不同炸弹 + 尾部 10 条正常项，预算 0.15s）：
    反向 → 尾部 **10/10** 救回；改回正向 → **0/10**。
    """
    monkeypatch.setattr(ri, "REGEX_HARD_TIMEOUT_S", 0.1)
    monkeypatch.setattr(ri, "_RETRY_BUDGET_S", 0.15)
    ri._clear_poison()
    items = [
        {"pattern": rf"(?:{c}+)+$", "text": c * 40 + "!", "kind": "search"}
        for c in "abcdefghijklmnopqrst"
    ] + [
        {"pattern": rf"z{i}[0-9]", "text": f"z{i}9", "kind": "search"}
        for i in range(10)
    ]
    out = ri.regex_eval(items)
    tail = [o.get("matched") for o in out[20:]]
    assert sum(1 for x in tail if x) == 10, f"只救回尾部 {sum(1 for x in tail if x)}/10 条"


def test_poisoned_branch_has_a_budget(monkeypatch) -> None:
    """第 32 轮 A6：黑名单分支逐条求值也要有墙钟预算。

    判别力实测：20 条炸弹放在"一条已毒"之后 —— 有预算 **0.267s**，
    去掉预算 **3.375s**（12.6 倍）。阈值取 1.0s（远低于无预算的实测值）。
    """
    import time as _time

    monkeypatch.setattr(ri, "REGEX_HARD_TIMEOUT_S", 0.1)
    monkeypatch.setattr(ri, "_POISONED_BRANCH_BUDGET_S", 0.3)
    ri._clear_poison()
    ri._poison([r"victim\d"])
    items = [
        {"pattern": r"victim\d", "text": "victim7", "kind": "search"},
    ] + [
        {"pattern": rf"(?:{c}+)+$", "text": c * 30 + "!", "kind": "search"}
        for c in "abcdefghijklmnopqrst"
    ]
    t0 = _time.perf_counter()
    out = ri.regex_eval(items)
    total = _time.perf_counter() - t0
    assert out[0].get("error") == "regex_poisoned"
    assert total < 1.0, f"黑名单分支没有墙钟预算：{total:.2f}s（无预算实测 3.4s）"


def test_batch_deadline_is_capped(monkeypatch) -> None:
    """第 33 轮 P2-E：`0.002*N` 必须封顶（否则 capture 的 N 无上限时被放大）。

    判别力实测（炸弹在批首 + 尾部 10 条正常项，默认常量）：
    N=2000 → 封顶 **1.41s** / 不封顶 **4.40s**（3.1 倍）。
    N=600 时两者只差 0.3s（1.47 vs 1.74），测不出来，必须用 2000。
    """
    import time as _time

    ri._clear_poison()
    n = 2000
    items = [
        {"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"},
    ] + [
        {"pattern": rf"q{i}[0-9]", "text": f"q{i}7", "kind": "search"}
        for i in range(n - 1)
    ]
    t0 = _time.perf_counter()
    out = ri.regex_eval(items)
    total = _time.perf_counter() - t0
    assert total < 2.0, f"deadline 没有封顶：{total:.2f}s（不封顶实测 4.4s）"
    # 尾部正常项仍应被逐条重试救回
    assert sum(1 for o in out[-10:] if o.get("matched")) == 10


def test_default_budgets_are_pinned_without_monkeypatch() -> None:
    """第 34 轮 D-1：**模块默认值**本身要有守卫（三个相关测试都 monkeypatch 自设值，
    与默认常量解耦 —— 审计实测把常量改回 2.0/3.0，375 个测试全绿）。

    判别力实测（审计探针， poisoned 分支、1 条已毒 + 20 条炸弹）：
    默认 1.0 → 876ms；改成 3.0 → **2024ms**。阈值 1.5s 有约 2 倍分离度。
    """
    import time as _time

    from app.services.regex_isolated import (
        _POISONED_BRANCH_BUDGET_S,
        _RETRY_BUDGET_S,
    )

    # 数值本身就是契约：两个预算各 1s，保证单次 regex_eval ≤ ~2.25s
    assert _POISONED_BRANCH_BUDGET_S == 1.0, (
        "黑名单分支的预算被改了 —— 它与重试预算会跨调用叠加，"
        "改大前先确认单次 regex_eval 的墙钟上界仍然可接受"
    )
    assert _RETRY_BUDGET_S == 1.0, "重试预算被改了，同上"

    ri._clear_poison()
    ri._poison([r"victim\d"])
    items = [
        {"pattern": r"victim\d", "text": "victim7", "kind": "search"},
    ] + [
        {"pattern": rf"(?:{c}+)+$", "text": c * 40 + "!", "kind": "search"}
        for c in "abcdefghijklmnopqrst"
    ]
    t0 = _time.perf_counter()
    out = ri.regex_eval(items)
    total = _time.perf_counter() - t0
    assert out[0].get("error") == "regex_poisoned"
    assert total < 1.5, (
        f"黑名单分支用了 {total:.2f}s（预算 1.0s 时实测 0.87s，"
        "改成 3.0s 时实测 2.02s）—— 预算常量被调大了？"
    )


def test_request_budget_caps_total_eval_time():
    """第 34 轮 A2：请求级预算 —— M 次调用的 2.25s 上界会线性叠加。

    判别力实测（200 个不同炸弹，逐个 regex_eval）：
    不开请求预算 **7.60s**；开启（4s）**4.06s**，其中 88 次直接
    `regex_request_budget` 短路，不再进子进程。
    """
    import time as _time

    from app.services.regex_isolated import (
        _REQUEST_BUDGET_S,
        begin_request_budget,
        end_request_budget,
    )

    bombs = [
        {"pattern": rf"(?:{chr(97 + i % 26)}+)+$",
         "text": chr(97 + i % 26) * 40 + "!", "kind": "search"}
        for i in range(200)
    ]
    ri._clear_poison()
    begin_request_budget()
    t0 = _time.perf_counter()
    errors: dict[str, int] = {}
    try:
        for b in bombs:
            out = ri.regex_eval([b])
            key = out[0].get("error") or "ok"
            errors[key] = errors.get(key, 0) + 1
    finally:
        total = _time.perf_counter() - t0
        end_request_budget()
    # 未开启时实测 7.60s；开启后不得超过 预算 + 一次的余量
    assert total < _REQUEST_BUDGET_S + 1.5, (
        f"请求预算没有生效：{total:.2f}s（未开启实测 7.60s）"
    )
    # 至少有一部分被短路（说明是预算在起作用，不是恰好跑完）
    assert errors.get("regex_request_budget", 0) > 0, errors


def test_request_budget_reaches_off_loop_workers():
    """第 35 轮 P0：请求预算必须**在生产路径**（off_loop worker 线程）生效。

    前一条守卫在自己的线程里同步调 `regex_eval`，ContextVar 有值 → 通过；
    它无法区分"预算在工作"和"预算只在调用方线程工作"。审计实测：
    删掉 `begin_request_budget()` 生产调用，20 条测试全绿。
    """
    from app.services import off_loop

    from app.services.regex_isolated import (
        begin_request_budget,
        end_request_budget,
        request_budget_left,
    )

    bombs = [
        {"pattern": rf"(?:{chr(97 + i % 26)}+)+$",
         "text": chr(97 + i % 26) * 40 + "!", "kind": "search"}
        for i in range(40)
    ]

    def work():
        left = request_budget_left()
        shorted = 0
        for b in bombs:
            out = ri.regex_eval([b])
            if out[0].get("error") == "regex_request_budget":
                shorted += 1
        return left, shorted

    async def scenario():
        ri._clear_poison()
        begin_request_budget()
        try:
            return await off_loop.run(work)
        finally:
            end_request_budget()

    left, shorted = asyncio.run(scenario())
    # 1) worker 里必须看得见预算（不是 None）
    assert left is not None, "off_loop 没传播 context，请求预算在 worker 里读不到"
    # 2) 预算必须真的在工作者里生效（至少短路一次）
    assert shorted > 0, f"请求预算在生产路径没有生效（短路 {shorted} 次）"


def test_request_budget_context_manager_is_paired_and_scoped():
    """第 35 轮 P2(e)：`request_budget()` 这个新 helper 本身要成对、可定制、异常安全。

    审计实测的缺口（M4/M5/M7）：`begin_request_budget` / `end_request_budget` /
    `_env_float` 都零守卫 —— 删掉 begin 调用 20 条测试全绿。这个守卫直接钉住
    with 语义（含异常路径），比钉 begin/end 更稳。
    """
    import pytest

    from app.services.regex_isolated import request_budget

    ri.end_request_budget()
    assert ri.request_budget_left() is None, "初始状态应为'未开启'"
    with request_budget(2.0):
        left = ri.request_budget_left()
        assert left is not None and 0 < left <= 2.0
    assert ri.request_budget_left() is None, "with 退出后必须归还（否则泄漏到下一请求）"
    # 异常路径也要归还
    with pytest.raises(RuntimeError):
        with request_budget(2.0):
            raise RuntimeError("boom")
    assert ri.request_budget_left() is None, "异常路径没有归还预算"
    # 默认值用模块常量
    with request_budget():
        left = ri.request_budget_left()
        assert left is not None and left <= ri._REQUEST_BUDGET_S


def test_request_budget_is_reentrant() -> None:
    """第 36 轮 P3：嵌套 `with request_budget()` 退出时恢复外层，而不是清零。"""
    from app.services.regex_isolated import request_budget

    ri.end_request_budget()
    with request_budget(10.0):
        outer = ri.request_budget_left()
        assert outer is not None and outer > 5.0
        with request_budget(2.0):
            inner = ri.request_budget_left()
            assert inner is not None and inner <= 2.0
        after = ri.request_budget_left()
        assert after is not None and after > 2.0, "内层退出把外层预算关掉了"
    assert ri.request_budget_left() is None


def test_batch_deadline_is_clipped_by_request_budget() -> None:
    """第 36 轮 f-1：批内 deadline 必须按请求剩余预算裁剪。

    否则单次可超支 ~1.35s（批）+ 1.0s（重试），"4s 上界"变成 ~6.4s。
    判别力实测：预算 0.5s 时，裁剪后 **0.542s**；不裁剪 **1.383s**。
    阈值取 0.9s（两端分离 2.5 倍）。
    """
    import time as _time

    from app.services.regex_isolated import request_budget

    ri._clear_poison()
    items = [{"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"}]
    items += [
        {"pattern": rf"q{i}[0-9]", "text": f"q{i}7", "kind": "search"}
        for i in range(500)
    ]
    with request_budget(0.5):
        t0 = _time.perf_counter()
        out = ri.regex_eval(items)
        total = _time.perf_counter() - t0
    assert total < 0.9, f"批内 deadline 没按请求预算裁剪：{total:.2f}s（不裁剪实测 1.38s）"
    assert out[0].get("error") in ("regex_timeout", "regex_poisoned")


def test_nested_request_budget_only_tightens() -> None:
    """第 37 轮 F4：内层预算只能收紧，不能放宽。

    实测缺陷：outer=1.0、0.2s 后进内层（默认 4s）→ left=4.0，外层窗口被延长。
    现在 `begin_request_budget` 取 `min(now+span, prev)`。
    """
    from app.services.regex_isolated import request_budget

    ri.end_request_budget()
    with request_budget(1.0):
        outer = ri.request_budget_left()
        assert outer is not None and outer <= 1.0
        with request_budget():  # 默认 4s，不得放宽
            inner = ri.request_budget_left()
            assert inner is not None and inner <= outer + 0.05, (
                f"内层把预算放宽了：outer={outer:.2f}s inner={inner:.2f}s"
            )
        after = ri.request_budget_left()
        assert after is not None and after <= outer + 0.05
    assert ri.request_budget_left() is None


def test_request_budget_middleware_wraps_each_request() -> None:
    """第 38 轮 P1：整个 HTTP 请求共享一个预算（原来按步开，20 步实测 86.4s）。

    两条都要钉：① 中间件确实注册到了 app；② 它在同一任务上下文里开窗，
    下游能读到非 None；③ 请求结束归还。
    """
    from app.main import RequestBudgetMiddleware, app as fastapi_app

    assert any(
        getattr(m, "cls", None) is RequestBudgetMiddleware
        for m in fastapi_app.user_middleware
    ), "RequestBudgetMiddleware 没有注册到 app"

    seen: dict[str, float | None] = {}

    async def downstream(scope, receive, send):
        seen["left"] = ri.request_budget_left()

    mw = RequestBudgetMiddleware(downstream)
    ri.end_request_budget()

    async def run_and_check():
        await mw({"type": "http"}, None, None)
        # ⚠️ 第 39 轮 P3-1：必须在**同一个 task/context** 里检查归还 ——
        # `asyncio.run` 用的是复制上下文，在外面断言 None 恒真（泄漏也能通过）。
        return ri.request_budget_left()

    assert asyncio.run(run_and_check()) is None, "请求结束后预算没有归还"
    assert seen["left"] is not None, "中间件没有开预算窗"
    # 非 http scope 不应开窗
    seen.clear()
    asyncio.run(mw({"type": "lifespan"}, None, None))
    assert seen["left"] is None


def test_slow_non_regex_work_does_not_consume_budget() -> None:
    """第 39 轮 P1-1：预算必须**惰性启动**，慢 DB/人工延迟不能吃掉它。

    修复前：中间件在请求一开始就开 4s 墙钟窗口，`SELECT SLEEP(4.5)` 或
    `delay_strategy=fixed 4500ms` 会把预算耗尽 → 后面的**合法捕获**全部
    fail-closed（实测 `/mock` 500，修复前 200）。
    修复后：第一次真正求值正则时才启动墙钟。
    """
    import time as _time

    from app.services.regex_isolated import request_budget

    ri.end_request_budget()
    with request_budget(1.0):
        _time.sleep(0.6)  # 模拟慢的非正则工作
        left = ri.request_budget_left()
        assert left is not None and left > 0.9, (
            f"慢工作消耗了预算：剩余 {left:.2f}s（应仍是全额 ~1.0s）"
        )
        # 第一次正则求值才启动墙钟
        ri.regex_eval([{"pattern": r"a+", "text": "aaa", "kind": "fullmatch"}])
        after = ri.request_budget_left()
        assert after is not None and after <= 1.0
        assert after < left, "求值后墙钟没有启动"


def test_budget_accumulates_across_windows_and_off_loop() -> None:
    """第 40 轮 P1：预算必须**跨窗口、跨 off_loop** 累计。

    上一版把 deadline 存在 ContextVar 里，`copy_context()` 复制的是值 ——
    worker 里启动的墙钟不回传父上下文，每个窗口都拿到全新满额：
    20 步 × 100 炸弹实测 9.2s → **81.2s**（未认证 /mock）。
    修法：ContextVar 里放**可变对象**，复制的是同一引用。

    判别力实测（6 窗口 × 20 条不同炸弹）：共享对象 **1.03s**；
    每个 context 独立对象 **6.30s**。
    """
    import time as _time

    from app.services import off_loop
    from app.services.regex_isolated import request_budget

    ri._clear_poison()
    windows = [
        [{"pattern": rf"(?:{chr(97 + w)}+)+{i}$",
          "text": chr(97 + w) * 40 + "!", "kind": "search"}
         for i in range(20)]
        for w in range(6)
    ]

    async def main():
        t0 = _time.perf_counter()
        with request_budget(1.0):
            for batch in windows:
                with request_budget():
                    await off_loop.run(
                        lambda b=batch: [ri.regex_eval([x]) for x in b]
                    )
        return _time.perf_counter() - t0

    total = asyncio.run(main())
    assert total < 3.0, (
        f"预算没有跨窗口累计：{total:.2f}s（独立状态实测 6.30s，共享对象 1.03s）"
    )


def test_slow_work_between_evals_does_not_consume_budget() -> None:
    """第 41 轮 P1：**已经求值过一次之后**的慢工作也不能吃掉预算。

    上一版是墙钟 deadline：`regex → SELECT SLEEP(4.5) → regex` 时第二段
    合法捕获被跳过（实测 `/mock` 500 或返回旧值）；期望只有正则本身计时。
    判别力：墙钟语义下 sleep 0.8s 后 left≈0.2；累计语义下 left≈1.0。
    """
    import time as _time

    from app.services.regex_isolated import request_budget

    ri._clear_poison()
    ri.end_request_budget()
    with request_budget(1.0):
        # 第一次求值（毫秒级）
        first = ri.regex_eval(
            [{"pattern": r"a+", "text": "aaa", "kind": "fullmatch"}]
        )
        assert first[0]["matched"] is True
        # 慢的非正则工作（模拟慢 DB / 人工延迟）
        _time.sleep(0.8)
        left = ri.request_budget_left()
        assert left is not None and left > 0.9, (
            f"慢工作消耗了预算：剩余 {left:.2f}s（累计语义应仍≈1.0s）"
        )
        # 第二次求值仍有预算：炸弹应报 timeout（不是 request_budget）
        out = ri.regex_eval(
            [{"pattern": r"(a+)+$", "text": "a" * 40 + "!", "kind": "search"}]
        )
    assert out[0].get("error") in ("regex_timeout", "regex_poisoned"), out
