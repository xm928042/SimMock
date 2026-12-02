"""性能优化专项测试：渲染池物理隔离（mock/tool/large）、预热停机、指标与 /mock 准入控制。"""
from __future__ import annotations

import asyncio
import time

import pytest
from httpx import ASGITransport, AsyncClient

from app import ratelimit
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services import metrics, render_isolated as ri, render_pool
from app.template.errors import TemplateRenderError


async def _seed_admission(session, code: str, body: str = '{"ok": true}') -> Project:
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path="/ping", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(
        ApiExample(
            api_id=api.id,
            is_default=True,
            status_code=200,
            response_body=body,
        )
    )
    await session.commit()
    return p


@pytest.fixture(autouse=True)
def _reset_admission_and_metrics():
    ratelimit.reset_mock_admission()
    metrics.reset()
    yield
    ratelimit.reset_mock_admission()
    metrics.reset()


def test_pool_split_resolution_and_stats_shape():
    assert ri._resolve_pool_name({"op": "mock_render"}, None) == "mock"
    assert ri._resolve_pool_name({"op": "preview"}, None) == "tool"
    assert ri._resolve_pool_name({"op": "validate"}, None) == "tool"
    assert ri._resolve_pool_name({"op": "try"}, None) == "tool"
    assert ri._resolve_pool_name({"op": "lint"}, None) == "tool"
    assert ri._resolve_pool_name({"op": "mock_render", "_pool": "large"}, None) == (
        "large" if ri._LARGE_POOL is not None else "mock"
    )

    assert render_pool._executor_for(100, pool="tool")[2] == "tool"
    assert render_pool._executor_for(100, pool="mock")[2] == "small"
    assert render_pool._executor_for(100_000, pool="mock")[2] == (
        "large" if render_pool._RENDER_LARGE_EXECUTOR is not None else "small"
    )

    rp = render_pool.pool_stats()
    assert rp["tool"]["workers"] == render_pool.RENDER_TOOL_WORKERS
    assert "pending" in rp["tool"]

    ps = ri.pool_stats()
    assert {"mock", "tool", "large"}.issubset(ps["pools"].keys())
    assert "static_cache" in ps


@pytest.mark.asyncio
async def test_tool_pool_congestion_does_not_block_mock_pool():
    # 占满 tool 线程池，验证 mock 线程池仍毫秒级响应
    hold = asyncio.Event()
    loop = asyncio.get_running_loop()

    def block_tool() -> str:
        # 阻塞短时间但足够确认隔离：用 threading/time sleep
        time.sleep(0.25)
        return "tool-done"

    tool_tasks = [
        asyncio.create_task(render_pool.run_render(block_tool, pool="tool"))
        for _ in range(render_pool.RENDER_TOOL_WORKERS)
    ]
    await asyncio.sleep(0.03)

    t0 = time.perf_counter()
    res = await render_pool.run_render(lambda: "mock-fast", pool="mock")
    elapsed = time.perf_counter() - t0
    assert res == "mock-fast"
    assert elapsed < 0.15, f"tool 池占满居然拖慢了 mock 池: {elapsed:.3f}s"

    await asyncio.gather(*tool_tasks)


@pytest.mark.asyncio
async def test_mock_router_routes_large_payload_to_large_pool(session, monkeypatch):
    from app.main import app
    from app.routers import mock as mock_router

    big_tpl = '{"items": "${now_ms()}", "pad": "' + ("a" * (render_pool.RENDER_LARGE_BYTES + 128)) + '"}'
    await _seed_admission(session, "perflarge1", body=big_tpl)

    seen: list[tuple[dict, int]] = []
    orig_run_render = mock_router.run_render

    async def spy_run_render(fn, payload, **kwargs):
        seen.append((dict(payload), int(kwargs.get("template_size", 0))))
        return await orig_run_render(fn, payload, **kwargs)

    monkeypatch.setattr(mock_router, "run_render", spy_run_render)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/perflarge1/ping")
        assert r.status_code == 200
    assert len(seen) == 1
    if render_pool.RENDER_LARGE_WORKERS > 0 and render_pool.RENDER_LARGE_BYTES > 0:
        assert seen[0][0].get("_pool") == "large"


def test_warmup_respects_shutting_down_and_handles_errors(monkeypatch):
    import threading

    # F-02: 真实 _ensure_pool(resurrect=False) 在 _shutting_down=True 时不得复活 _shutting_down，也不得 spawn
    monkeypatch.setattr(ri, "_shutting_down", True)
    monkeypatch.setattr(ri, "_free", None)
    with pytest.raises(ri._WorkerStartupError):
        ri._ensure_pool(resurrect=False)
    assert ri._shutting_down is True

    # F-02: cancel_event 已置位时提前中止
    ev = threading.Event()
    ev.set()
    monkeypatch.setattr(ri, "_shutting_down", False)
    with pytest.raises(ri._WorkerStartupError):
        ri._ensure_pool(resurrect=False, cancel_event=ev)

    monkeypatch.setattr(ri, "_shutting_down", True)
    called = []
    monkeypatch.setattr(ri, "_ensure_pool", lambda *_a, **_kw: called.append(1))
    ri.warmup(("mock",))
    assert called == []

    monkeypatch.setattr(ri, "_shutting_down", False)
    monkeypatch.setattr(
        ri, "_ensure_pool", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    # 失败只打 warning，不得抛异常阻塞启动
    ri.warmup(("mock",))


def test_mock_rate_limiter_is_isolated_bounded_and_caps_project_key():
    from types import SimpleNamespace

    limiter = ratelimit._WindowLimiter(max_buckets=3)
    for i in range(10):
        assert limiter.allow(f"mock:rand-{i}:1.2.3.4", 5, 60.0) is True
    assert len(limiter._buckets) <= 3

    # /mock 使用独立有界 _MOCK_LIMITER，不污染登录/模板 _LIMITER
    req = SimpleNamespace(client=SimpleNamespace(host="10.9.8.7", port=1234), headers={})
    orig_spec = ratelimit.os.environ.get("SIMMOCK_MOCK_RATE_LIMIT")
    ratelimit.os.environ["SIMMOCK_MOCK_RATE_LIMIT"] = "2/minute"
    try:
        long_code = "proj_" + ("x" * 150)
        assert ratelimit.check_mock_rate_limit(long_code, req) is True
        assert ratelimit.check_mock_rate_limit(long_code, req) is True
        assert ratelimit.check_mock_rate_limit(long_code, req) is False
        assert len(ratelimit._LIMITER._buckets) == 0
        expected_key = f"mock:{long_code[:64]}:10.9.8.7"
        assert expected_key in ratelimit._MOCK_LIMITER._buckets
    finally:
        if orig_spec is None:
            ratelimit.os.environ.pop("SIMMOCK_MOCK_RATE_LIMIT", None)
        else:
            ratelimit.os.environ["SIMMOCK_MOCK_RATE_LIMIT"] = orig_spec
        ratelimit.reset_mock_admission()


@pytest.mark.asyncio
async def test_large_header_batch_sets_large_subprocess_pool(monkeypatch):
    from app.routers import mock as mock_router

    if render_pool.RENDER_LARGE_WORKERS <= 0 or render_pool.RENDER_LARGE_BYTES <= 0:
        return
    captured: list[dict] = []

    async def fake_run_render(fn, payload, **kwargs):
        captured.append(dict(payload))
        return [("ok", "val")]

    monkeypatch.setattr(mock_router, "run_render", fake_run_render)
    huge = "${'x' * 1}" + ("a" * (render_pool.RENDER_LARGE_BYTES + 64))
    res = await mock_router._render_header_values_isolated([huge], {}, example_id=1)
    assert res == ["val"]
    assert captured and captured[0].get("_pool") == "large"


def test_metrics_exposes_pool_cache_and_admission_series():
    metrics.record_render("small", "ok", 0.002, 0.015)
    metrics.record_render("tool", "queue_timeout", 3.0, 0.0)
    metrics.record_mock_rate_limited("rate")
    metrics.record_mock_rate_limited("inflight")

    out = metrics.render(db_up=True)
    for expected in (
        'simmock_render_pending{pool="small"}',
        'simmock_render_pending{pool="tool"}',
        'simmock_render_workers{pool="tool"}',
        'simmock_render_processes_by_pool{pool="mock"}',
        'simmock_render_processes_by_pool{pool="tool"}',
        'simmock_render_processes_idle_by_pool{pool="large"}',
        'simmock_render_queue_wait_seconds_sum{pool="small"}',
        'simmock_render_exec_seconds_sum{pool="small"}',
        'simmock_render_calls_total{pool="small",outcome="ok"} 1',
        'simmock_render_calls_total{pool="tool",outcome="queue_timeout"} 1',
        "simmock_static_render_cache_hits_total",
        'simmock_mock_rate_limited_total{reason="rate"} 1',
        'simmock_mock_rate_limited_total{reason="inflight"} 1',
    ):
        assert expected in out, expected


@pytest.mark.asyncio
async def test_mock_rate_limit_enforces_429_and_degrades_on_bad_spec(
    session, monkeypatch
):
    from app.main import app

    await _seed_admission(session, "perflim1")
    await _seed_admission(session, "perflim2")

    # 非法配置降级为不阻断，避免配置失误打死在线流量
    monkeypatch.setenv("SIMMOCK_MOCK_RATE_LIMIT", "not-a-valid-spec")
    ratelimit._MOCK_LIMIT_CACHE = None
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r_bad = await c.get("/mock/perflim1/ping")
        assert r_bad.status_code == 200

        monkeypatch.setenv("SIMMOCK_MOCK_RATE_LIMIT", "2/minute")
        assert (await c.get("/mock/perflim1/ping")).status_code == 200
        assert (await c.get("/mock/perflim1/ping")).status_code == 200
        r3 = await c.get("/mock/perflim1/ping")
        assert r3.status_code == 429
        assert r3.headers.get("Retry-After") == "1"
        body = r3.json()
        assert body["error"] == "rate_limited"
        assert body["message_key"] == "errors.rateLimit.mock"

        # 另一个 project_code 独立计数
        assert (await c.get("/mock/perflim2/ping")).status_code == 200

    assert 'simmock_mock_rate_limited_total{reason="rate"} 1' in metrics.render(True)


@pytest.mark.asyncio
async def test_mock_inflight_cap_returns_503_and_releases_on_completion_and_error(
    session, monkeypatch
):
    from app.main import app
    from app.routers import mock as mock_router

    await _seed_admission(session, "perfinfl1")
    monkeypatch.setenv("SIMMOCK_MOCK_MAX_INFLIGHT_PER_PROJECT", "1")

    entered = asyncio.Event()
    release_gate = asyncio.Event()
    orig_get_project = mock_router.mock_cache.get_project

    async def blocking_get_project(sess, code):
        if code == "perfinfl1" and not entered.is_set():
            entered.set()
            await release_gate.wait()
        return await orig_get_project(sess, code)

    monkeypatch.setattr(mock_router.mock_cache, "get_project", blocking_get_project)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        t1 = asyncio.create_task(c.get("/mock/perfinfl1/ping"))
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        r2 = await c.get("/mock/perfinfl1/ping")
        assert r2.status_code == 503
        assert r2.headers.get("Retry-After") == "1"
        assert r2.json()["error"] == "service_busy"
        assert r2.json()["message_key"] == "errors.rateLimit.mockInflight"

        release_gate.set()
        r1 = await t1
        assert r1.status_code == 200
        assert ratelimit._MOCK_INFLIGHT.get("perfinfl1", 0) == 0

        # 异常路径同样必须释放 inflight
        async def exploding_get_project(sess, code):
            raise RuntimeError("boom")

        monkeypatch.setattr(mock_router.mock_cache, "get_project", exploding_get_project)
        r_err = await c.get("/mock/perfinfl1/ping")
        assert r_err.status_code == 500
        assert ratelimit._MOCK_INFLIGHT.get("perfinfl1", 0) == 0


def test_warmup_prewarms_mock_and_tool_pools(monkeypatch):
    import threading

    seen: list[str] = []
    monkeypatch.setattr(ri, "_shutting_down", False)
    monkeypatch.setattr(ri, "_ensure_pool", lambda **_kw: seen.append("mock"))
    monkeypatch.setattr(ri._TOOL_POOL, "_shutting_down", False)
    monkeypatch.setattr(ri._TOOL_POOL, "ensure_pool", lambda **_kw: seen.append("tool"))
    ev = threading.Event()
    ri.warmup(("mock", "tool"), cancel_event=ev)
    assert seen == ["mock", "tool"]


def test_parallel_worker_spawn_speedup_and_partial_failure_cleanup(monkeypatch):
    closed: list[int] = []
    created = 0

    class SlowWorker:
        def __init__(self):
            nonlocal created
            created += 1
            self.idx = created
            self.broken = False
            time.sleep(0.15)

        def alive(self):
            return True

        def close(self):
            closed.append(self.idx)

    ri.shutdown()
    try:
        monkeypatch.setattr(ri, "_Worker", SlowWorker)
        monkeypatch.setattr(ri, "RENDER_WORKERS", 2)
        t0 = time.perf_counter()
        pool = ri._ensure_pool()
        elapsed = time.perf_counter() - t0
        assert pool.qsize() == 2
        assert elapsed < 0.28, f"parallel spawn expected <0.28s, got {elapsed:.3f}s"
    finally:
        ri.shutdown()

    # SubprocessPool 并行建池 + 部分失败时必须关闭已成功的 worker 且不污染 _free
    fail_closed: list[str] = []
    seq = 0
    lock = ri.threading.Lock()

    class PartialFailWorker:
        def __init__(self):
            nonlocal seq
            with lock:
                seq += 1
                my = seq
            if my == 2:
                time.sleep(0.03)
                raise ri._WorkerStartupError("second failed")
            self.tag = f"w-{my}"
            self.broken = False

        def alive(self):
            return True

        def close(self):
            fail_closed.append(self.tag)

    sub_pool = ri._SubprocessPool("test-par", 2)
    monkeypatch.setattr(ri, "_Worker", PartialFailWorker)
    with pytest.raises(ri._WorkerStartupError, match="second failed"):
        sub_pool.ensure_pool()
    assert fail_closed == ["w-1"]
    assert sub_pool._free is None
    assert sub_pool._all_workers == []

    # 线程池 submit 中途抛错时，已经 submit 的 worker 也必须被关闭（P2-1）
    submit_closed: list[str] = []
    submit_calls = 0

    class OkWorker:
        def __init__(self):
            self.tag = "submitted-1"
            self.broken = False

        def close(self):
            submit_closed.append(self.tag)

    orig_submit = ri.concurrent.futures.ThreadPoolExecutor.submit

    def flaky_submit(self, fn, *args, **kwargs):
        nonlocal submit_calls
        submit_calls += 1
        if submit_calls == 2:
            raise RuntimeError("can't start new thread")
        return orig_submit(self, fn, *args, **kwargs)

    monkeypatch.setattr(ri, "_Worker", OkWorker)
    monkeypatch.setattr(ri.concurrent.futures.ThreadPoolExecutor, "submit", flaky_submit)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        ri._spawn_workers_parallel(2, lambda: None)
    assert submit_closed == ["submitted-1"]


@pytest.mark.asyncio
async def test_preview_deduplicates_project_membership_check(session, monkeypatch):
    from app.main import app
    from app.routers import template_tools as tt
    from app.security import create_access_token

    u = User(username="prev-auth-once", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code="prevauth1", name="prevauth1", owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)

    calls = 0
    orig_may_read = tt._may_read_project_vars

    async def spy_may_read(sess, user_obj, pid):
        nonlocal calls
        calls += 1
        return await orig_may_read(sess, user_obj, pid)

    async def fake_run_render(fn, payload, **_kw):
        return '{"ok": true}', "json"

    monkeypatch.setattr(tt, "_may_read_project_vars", spy_may_read)
    monkeypatch.setattr(tt, "run_render", fake_run_render)

    tok = create_access_token(u.username, session_version=u.session_version)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers={"Authorization": f"Bearer {tok}"},
            json={
                "template": '{"a": 1}',
                "mode": "json",
                "project_id": proj.id,
            },
        )
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert calls == 1
