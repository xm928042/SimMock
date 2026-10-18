"""安全相关测试：响应头 + 登录限流。"""
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.ratelimit import _WindowLimiter, _parse


@pytest.mark.asyncio
async def test_security_headers_present():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "strict-transport-security" not in r.headers


def test_rate_limiter_allows_then_blocks():
    lim = _WindowLimiter()
    assert lim.allow("k", 2, 60.0) is True
    assert lim.allow("k", 2, 60.0) is True
    assert lim.allow("k", 2, 60.0) is False


def test_rate_limiter_window_expires():
    lim = _WindowLimiter()
    assert lim.allow("k", 1, 0.0) is True
    assert lim.allow("k", 1, 0.0) is True


def test_parse_rate_spec():
    assert _parse("5/minute") == (5, 60.0)
    assert _parse("3/second") == (3, 1.0)
    assert _parse("100/hour") == (100, 3600.0)
    assert _parse("garbage") == (10, 60.0)


def test_limiter_drops_inactive_keys():
    """限流器的窗口表不许把不活跃的 key 永久留下（内存单调增长）。

    2026-10-18 第 4 轮审计 P2-1：`allow()` 以前只清理**被本次访问的** key，
    不活跃的 key 永不删。实测灌 20000 个 key 后 `len(_buckets)` 恒为 20000
    （415KB），即使窗口早已过去；10 万 key ≈ 11.6MB。

    可达路径真实：`_client_ip` 在 peer 为回环时信任 `X-Forwarded-For`
    （`app/ratelimit.py`），从 127.0.0.1 打带伪造 XFF 的登录即可灌 key ——
    这个 `_LIMITER` 实例与 `login_rate_limit` 共用。

    ⚠️ 清理的判据用**窗口上界**（`_MAX_WINDOW_SEC`）而不是每个 key 自己的窗口：
    字典里没记各 key 的窗口长度。取保守上界才能保证"绝不会误删还在用窗口内的
    key"—— 误删会让限流静默失效，比漏删危险得多。代价是过期 key 最多多留
    到上界那么久，测试因此把时间戳推到上界之外。

    变异验证：去掉 `sweep()` 的删除逻辑 → 本条红。
    """
    import time

    import app.ratelimit as _rl
    from app.ratelimit import _WindowLimiter

    lim = _WindowLimiter()
    try:
        # 灌 100 个 key，每个都成功放行一次
        for i in range(100):
            assert lim.allow(f"k{i}", 10, 60.0)
        assert len(lim._buckets) == 100

        # 99 个 + 1 个空桶标记为过期（时间戳推到窗口上界之外），k0 保持活跃
        stale = time.monotonic() - (_rl._MAX_WINDOW_SEC + 5)
        for i in range(1, 100):
            lim._buckets[f"k{i}"] = [stale]
        lim._buckets["empty"] = []

        dropped = lim.sweep()
        assert dropped == 100, f"sweep 应删 100 条（99 过期 + 1 空桶），实报 {dropped}"
        assert len(lim._buckets) == 1, (
            f"过期 key 没被清理（剩 {len(lim._buckets)} 条，应为 1）"
        )
        # 反向：活跃的 k0 必须还在 —— 误删 = 限流静默失效，比漏删危险
        assert "k0" in lim._buckets, "活跃 key 被误删了"

        # 再 sweep 一次不应误删刚写入的 k0
        assert lim.allow("k0", 10, 60.0)
        lim.sweep()
        assert "k0" in lim._buckets, "刚活跃过的 key 被二次 sweep 误删"
    finally:
        lim.reset()


def test_limiter_sweeps_automatically_without_explicit_call():
    """自动清理必须在 `allow()` 里**真的触发**，不能只靠人调 `sweep()`。

    上一条用的是显式 `lim.sweep()`。只测显式路径的话，把 `_SWEEP_EVERY`
    调到 10^12（自动清理永不触发）它照样全绿 —— 而生产代码里没有任何人调用
    `sweep()`，那种改法等于把修复完全废掉。这条盯的是自动触发本身。

    变异验证：`_SWEEP_EVERY` 改成极大值 → 本条红。
    """
    import time

    import app.ratelimit as _rl
    from app.ratelimit import _WindowLimiter

    lim = _WindowLimiter()
    try:
        # 灌 N 个 key（N = _SWEEP_EVERY）—— 这一步结束时 `_hits` 刚好被
        # 1024 整除、sweep 已跑过一次（那些 key 当时还没过期，扫不掉）。
        for i in range(lim._SWEEP_EVERY):
            lim.allow(f"k{i}", 10, 60.0)
        # 现在把它们全部标记为过期
        stale = time.monotonic() - (_rl._MAX_WINDOW_SEC + 5)
        for k in list(lim._buckets):
            lim._buckets[k] = [stale]
        # 再灌 N 次，让 `_hits` 再次到达触发点：**这一次** sweep 必须把它们扫掉
        for i in range(lim._SWEEP_EVERY):
            lim.allow(f"trigger{i}", 10, 60.0)
        assert len(lim._buckets) >= 1, "桶被清空了（连触发用的 key 也没了）"
        assert "trigger0" in lim._buckets, "触发用的 key 不该被删"
        assert "k0" not in lim._buckets, (
            f"自动清理没触发：过期的 k0 还在（剩 {len(lim._buckets)} 条，"
            f"_SWEEP_EVERY={lim._SWEEP_EVERY}）"
        )
    finally:
        lim.reset()
