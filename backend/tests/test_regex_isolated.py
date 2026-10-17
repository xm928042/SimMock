"""用户正则的**进程隔离**求值（第 24 轮审计的架构结论）。

静态 ReDoS 判据六版全被打穿；运行时安全改由"子进程 + 硬超时 kill"保证。
这组守卫钉：正常求值、危险模式被 kill、批量逐条语义、worker 恢复。
"""

from __future__ import annotations

import time

import pytest

from app.services import regex_isolated as ri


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
    assert out[1].get("error") == "regex_timeout"
    assert out[2].get("error") == "regex_timeout"   # 炸弹之后的条目没轮到
