"""WP15：渲染池按模板大小隔离。"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services import render_pool as rp
from app.template.errors import TemplateRenderError


def test_executor_selector_boundary(monkeypatch):
    monkeypatch.setattr(rp, "RENDER_LARGE_BYTES", 100)
    monkeypatch.setattr(rp, "RENDER_LARGE_WORKERS", 1)
    small = ThreadPoolExecutor(max_workers=1)
    large = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(rp, "_RENDER_EXECUTOR", small)
    monkeypatch.setattr(rp, "_RENDER_LARGE_EXECUTOR", large)
    try:
        assert rp._executor_for(100)[0] is small
        assert rp._executor_for(101)[0] is large
        assert rp._executor_for(101)[2] == "large"
        assert rp._executor_for(0)[2] == "small"
    finally:
        small.shutdown()
        large.shutdown()


def test_executor_selector_falls_back_when_disabled(monkeypatch):
    monkeypatch.setattr(rp, "_RENDER_LARGE_EXECUTOR", None)
    ex, timeout, name = rp._executor_for(10**9)
    assert ex is rp._RENDER_EXECUTOR
    assert timeout == rp.RENDER_QUEUE_TIMEOUT_S
    assert name == "small"


def test_pool_stats_shape(monkeypatch):
    stats = rp.pool_stats()
    assert stats["ok"] is True
    assert stats["workers"] == rp.RENDER_WORKERS
    assert "large" in stats
    assert stats["large"]["threshold_bytes"] == rp.RENDER_LARGE_BYTES


async def test_large_task_does_not_block_small(monkeypatch):
    small = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-small")
    large = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-large")
    monkeypatch.setattr(rp, "_RENDER_EXECUTOR", small)
    monkeypatch.setattr(rp, "_RENDER_LARGE_EXECUTOR", large)
    monkeypatch.setattr(rp, "RENDER_LARGE_BYTES", 100)
    monkeypatch.setattr(rp, "RENDER_QUEUE_TIMEOUT_S", 3.0)
    monkeypatch.setattr(rp, "RENDER_LARGE_QUEUE_TIMEOUT_S", 3.0)

    def slow_large():
        time.sleep(0.5)
        return threading.current_thread().name

    def fast_small():
        time.sleep(0.05)
        return "ok"

    try:
        large_task = asyncio.create_task(
            rp.run_render(slow_large, template_size=1000)
        )
        await asyncio.sleep(0.05)
        started = time.monotonic()
        results = await asyncio.gather(
            *(rp.run_render(fast_small, template_size=10) for _ in range(10))
        )
        elapsed = time.monotonic() - started
        assert results == ["ok"] * 10
        assert elapsed < 1.0, elapsed
        assert "test-large" in await large_task
    finally:
        small.shutdown(wait=True)
        large.shutdown(wait=True)


async def test_large_queue_timeout_fails_fast(monkeypatch):
    large = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-large")
    monkeypatch.setattr(rp, "_RENDER_LARGE_EXECUTOR", large)
    monkeypatch.setattr(rp, "RENDER_LARGE_BYTES", 10)
    monkeypatch.setattr(rp, "RENDER_LARGE_QUEUE_TIMEOUT_S", 0.15)
    release = threading.Event()

    def blocked():
        release.wait(2.0)
        return "released"

    try:
        first = asyncio.create_task(rp.run_render(blocked, template_size=100))
        await asyncio.sleep(0.05)
        with pytest.raises(TemplateRenderError) as ei:
            await rp.run_render(lambda: "second", template_size=100)
        assert ei.value.code == "render_busy"
        release.set()
        assert await first == "released"
    finally:
        release.set()
        large.shutdown(wait=True)
