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
            lim._buckets[f"k{i}"] = ([stale], 60.0)
        lim._buckets["empty"] = ([], 0.0)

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
            lim._buckets[k] = ([stale], 3600.0)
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


def test_sweep_runs_periodically_not_every_request():
    """sweep 必须**周期性**触发，不是每请求一次全表扫。

    2026-10-18 第 5 轮审计 P2-3：删掉 `self._hits += 1` 后 `_hits` 恒为 0，
    `0 % _SWEEP_EVERY == 0` 恒成立 → **每次 `allow` 都做一次 O(条目数) 的
    全表扫**，而原有两条测试双双假绿（它们只看"过期 key 是否被删"，
    不看 sweep 的频率）。

    实测代价（5 万活跃 key）：正常路径单次 allow **0.65µs**，
    该变异下 **86.2µs**（×132）。N 由活跃 key 数决定且无上界，
    所以这是个随规模放大的性能回归。

    判据因此换成**直接的频率测量**：造 N 个 key，再打固定次数的请求，
    数 sweep 实际跑了几次。这把"每 1024 次一次"钉成可观测行为。

    变异验证：删掉 `self._hits += 1` → 本条红（sweep 次数 = 请求次数）。
    """
    import time

    import app.ratelimit as _rl
    from app.ratelimit import _WindowLimiter

    lim = _WindowLimiter()
    real_sweep = _WindowLimiter._sweep
    try:
        calls = {"n": 0}

        def counting_sweep(self, now):
            calls["n"] += 1
            return real_sweep(self, now)

        _WindowLimiter._sweep = counting_sweep

        # 灌满一个触发周期，确保起点对齐
        for i in range(lim._SWEEP_EVERY):
            lim.allow(f"warm{i}", 10, 60.0)
        calls["n"] = 0                       # 从干净状态开始数

        requests = lim._SWEEP_EVERY * 3      # 打 3 个周期
        for i in range(requests):
            lim.allow(f"probe{i}", 10, 60.0)

        # 期望：3 次（每周期一次）。容许 ±1 的边界抖动，但绝不允许接近请求数。
        assert calls["n"] <= 4, (
            f"sweep 触发了 {calls['n']} 次 / {requests} 次请求 —— "
            "退化成每请求全表扫了（_hits 没在自增？）"
        )
        assert calls["n"] >= 2, f"sweep 触发太少（{calls['n']} 次），清理不及时"
    finally:
        _WindowLimiter._sweep = real_sweep
        lim.reset()


def test_max_window_sec_covers_every_parseable_window():
    """sweep 的上界必须 >= 所有限流表达式里可能出现的最长窗口。

    2026-10-18 第 5 轮审计 P2-2：sweep 用 `_MAX_WINDOW_SEC` 判"这个 key 过期了"，
    而字典里没记每个 key 自己的窗口长度 —— 所以只能取一个**全局上界**。
    这个上界一旦小于某个真实窗口，活跃 key 会被误删 → **限流静默失效**
    （第 4 轮 docstring 自称"比漏删危险得多"的那件事），而它自己没有任何守卫。

    复现实测：把 `_MAX_WINDOW_SEC` 从 3600 改成 600 后，一个 700 秒前活动、
    hour(3600) 窗口内的 key 被 sweep 删掉（存活 False）；而**测试 7 passed 全绿**。

    这条把不变量本身钉住：改小上界 → 红；将来给 `_parse` 加 `day` 单位但忘了
    抬上界 → 同样红（因为会从新单位反推出需要的上界）。

    变异验证：`_MAX_WINDOW_SEC = 600` → 本条红。
    """
    import app.ratelimit as _rl
    from app.ratelimit import _parse, _parse_template_limit

    # 从两个解析器能吐出的窗口里取最大值，与上界比较
    windows = []
    for unit, sec in (("second", 1.0), ("minute", 60.0), ("hour", 3600.0)):
        for n in (1, 10, 9999):
            _, w = _parse_template_limit(f"{n}/{unit}")
            windows.append(w)
        _, w = _parse(f"{n}/{unit}")
        windows.append(w)
    longest = max(windows)

    assert _rl._MAX_WINDOW_SEC >= longest, (
        f"sweep 上界 {_rl._MAX_WINDOW_SEC}s 小于最长可配窗口 {longest}s —— "
        "长窗口下的活跃 key 会被误删，限流静默失效"
    )

    # 行为层面再钉一次：一个"刚过旧上界、仍在最长窗口内"的 key 不许被删
    import time

    from app.ratelimit import _WindowLimiter

    lim = _WindowLimiter()
    try:
        # 取一个比上界小、又比最长窗口小的位置：只要 < longest，就不能删
        age = longest - 1.0
        lim.allow("login:hourkey", 10, 3600.0)
        _age_bucket(lim, "login:hourkey", age)
        dropped = lim.sweep()
        assert dropped == 0, (
            f"删了 {dropped} 个仍在最长窗口 {longest}s 内的活跃 key（age={age}s）"
        )
        assert "login:hourkey" in lim._buckets, "活跃 key 被误删：限流会静默失效"
    finally:
        lim.reset()


def test_sweep_uses_each_key_own_window_not_global_bound():
    """sweep 必须按**每个 key 自己的窗口**判过期，不是全局上界。

    2026-10-18 第 5 轮审计 P2-1：第 4 轮的 sweep 用 `_MAX_WINDOW_SEC`(3600) 判
    所有 key 的过期，理由是"字典里没记每个 key 的窗口长度"。后果：
    - 注释宣称"1024 次请求内过期 key 一定被扫掉"，**实测错 60 倍** ——
      400 个洪水 key（各自 60s 窗口）在 61s 后 sweep **删 0 条**；
    - 也就是说这次修复对"洪水灌入"（第 4 轮 P2-1 的原始动机）几乎无效，
      只是把回收从"永不"延后到"1 小时后"。

    正确解法：把窗口长度**记进 bucket**，`_sweep` 用每个 key 自己的窗口判。
    这样既及时（过了自己的窗口就回收）又绝不误删（判据就是真实窗口）。

    变异验证：把 `_sweep` 改回用全局 `_MAX_WINDOW_SEC` → 本条红。
    """
    import time

    from app.ratelimit import _WindowLimiter

    lim = _WindowLimiter()
    try:
        # 灌 400 个短窗口（60s）的 key，已过各自窗口
        stale = time.monotonic() - 61
        for i in range(400):
            lim.allow(f"login:1.2.3.{i}", 10, 60.0)
            _age_bucket(lim, f"login:1.2.3.{i}", 61.0)
        assert len(lim._buckets) == 400

        dropped = lim.sweep()
        assert dropped == 400, (
            f"短窗口 key 过了自己的窗口却没被回收：删 {dropped} 条，应为 400"
            f"（ sweep 还在用全局上界？）"
        )
        assert len(lim._buckets) == 0, f"剩 {len(lim._buckets)} 条未回收"

        # 反方向：长窗口（hour）key 刚过半程，绝不许被短窗口判据误删
        lim.allow("login:long", 10, 3600.0)
        half = time.monotonic() - 1800        # 30 分钟 < 3600s 窗口
        _age_bucket(lim, "login:long", 1800.0)
        lim.sweep()
        assert "login:long" in lim._buckets, (
            "hour 窗口的活跃 key 被误删了（限流静默失效，比漏删危险得多）"
        )

        # 混合：短窗口过期 + 长窗口活跃同表，只删该删的
        lim.allow("login:s", 10, 60.0)
        _age_bucket(lim, "login:s", 100.0)
        lim.sweep()
        assert "login:s" not in lim._buckets, "过期的短窗口 key 没被删"
        assert "login:long" in lim._buckets, "活跃的长窗口 key 被误删"
    finally:
        lim.reset()


def _age_bucket(lim, key: str, age: float) -> None:
    """测试辅助：把某个 key 的命中时间戳推到 `age` 秒前（不改窗口长度）。

    通过 `allow()` 先把结构建对（bucket 是 `(时间戳列表, 窗口)` 二元组），
    只改时间戳 —— 这样测试不必手写内部形态，结构演进时不会一片红。
    """
    import time

    hits, window = lim._buckets[key]
    lim._buckets[key] = ([time.monotonic() - age], window)


def test_rate_limited_key_records_its_window():
    """被限流**早退**的那个 key 也必须记下自己的窗口。

    2026-10-18 第 6 轮审计 P2-5：`allow()` 有两个写 bucket 的分支 ——
    被限流时早退（`return False`）与成功时。第 6 轮实测：只把早退分支的
    `(bucket, window_sec)` 改成 `(bucket, 0.0)`，**9 passed 全绿**。

    后果不是理论上的：`window=0.0` 会让 `_sweep` 走 `0.0 or _MAX_WINDOW_SEC`
    兜底，于是**限流正在生效的那个 key** 反而按 3600s 回收，而不是它真实的
    60s / 1s 窗口。实测：打满 → 早退 → 把时间戳老化到 120s 前（真实窗口 60s
    早已过）→ sweep 删 **0** 条，本该删 1。

    这正是第 5 轮 P2-1 修掉的现象（洪水灌入的短窗口 key 被留一小时）在早退
    分支上的残留。守卫抓不到它，因为所有既有测试都走 `allow()` 的**成功**
    路径建桶，没有一条构造"早退之后、成功之前"的状态。

    变异验证：只改早退分支为 `(bucket, 0.0)` → 本条红。
    """
    import time

    from app.ratelimit import _WindowLimiter

    lim = _WindowLimiter()
    try:
        # 打满，然后早退一次 —— 这一下才是被测路径
        for _ in range(5):
            assert lim.allow("login:9.9.9.9", 5, 60.0) is True
        assert lim.allow("login:9.9.9.9", 5, 60.0) is False, "第 6 次应被限流"

        _hits, window = lim._buckets["login:9.9.9.9"]
        assert window == 60.0, (
            f"早退分支把窗口记成了 {window}（应为 60.0）—— "
            "sweep 会走 3600s 兜底，该 key 被多留近一小时"
        )

        # 行为层面再过一遍：真实窗口 60s 已过，sweep 必须回收它
        lim._buckets["login:9.9.9.9"] = ([time.monotonic() - 120.0], 60.0)
        assert lim.sweep() == 1, "已过自己 60s 窗口的 key 没被 sweep 回收"
    finally:
        lim.reset()


def test_rejected_requests_drive_sweep_too():
    """被**拦截**的请求也必须推动清理 —— 否则洪水灌入时清理永久停滞。

    2026-10-18 第 6 轮审计 P2-3：`_hits` 只在 `allow()` 的**成功**分支自增
    （`return False` 的早退分支不碰它）。而洪水灌入产生的请求**全部**被拦截
    —— 实测同一个已打满的 key 打 5000 次，`_hits` 增加 **0**、sweep 触发
    **0** 次。攻击者因此能用"已被限流的 key 刷拦截请求"让清理永远不跑。

    低流量部署同样受害：一天 30 个请求要 **34 天**才触发一次 sweep，
    注释宣称的"最多再等 `_SWEEP_EVERY` 次访问"把下界当成了 ∞。

    修：触发条件从"成功次数"改成"**允许调用次数**"（含被拦截的）。

    变异验证：把 `_calls += 1` 挪回成功分支（或改回 `_hits`）→ 本条红。
    """
    from app.ratelimit import _WindowLimiter

    lim = _WindowLimiter()
    real_sweep = _WindowLimiter._sweep
    try:
        calls = {"n": 0}

        def counting_sweep(self, now):
            calls["n"] += 1
            return real_sweep(self, now)

        _WindowLimiter._sweep = counting_sweep

        # 先打满一个 key，之后的所有请求都会被拦截
        for _ in range(5):
            assert lim.allow("login:attacker", 5, 60.0) is True
        calls["n"] = 0

        # 5000 次**全部被拦截**的请求：也必须把 sweep 推过触发点
        for _ in range(lim._SWEEP_EVERY * 2):
            assert lim.allow("login:attacker", 5, 60.0) is False

        assert calls["n"] >= 1, (
            f"被拦截的请求没有推动 sweep（触发 {calls['n']} 次）—— "
            "洪水灌入时清理会永久停滞"
        )
    finally:
        _WindowLimiter._sweep = real_sweep
        lim.reset()
