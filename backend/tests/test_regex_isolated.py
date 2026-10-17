"""用户正则的**进程隔离**求值（第 24 轮审计的架构结论）。

静态 ReDoS 判据六版全被打穿；运行时安全改由"子进程 + 硬超时 kill"保证。
这组守卫钉：正常求值、危险模式被 kill、批量逐条语义、worker 恢复。
"""

from __future__ import annotations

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
