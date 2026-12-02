"""登录限流（防暴力破解）。

仅适用于单容器单进程部署（uvicorn 默认单 worker）。多实例场景应改用 Redis 等
共享存储。这里为内网单容器场景提供轻量滑动窗口限流。
"""
from __future__ import annotations

import ipaddress
import logging
import os
import time
from collections import defaultdict
from threading import Lock

from typing import Any

from fastapi import Depends, Request

from app.deps import get_current_user
from app.errors import AppError, ErrorCode


def _is_loopback(addr: str) -> bool:
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def _client_ip(request: Request) -> str:
    """取客户端 IP 用于限流。

    安全策略：直连 uvicorn（无反代）时 peer 即真实客户端 IP，直接使用，忽略可被
    任意伪造的 X-Forwarded-For。仅当 peer 为回环地址（本地反代）时，才信任反代
    覆写的 X-Real-IP 或 X-Forwarded-For 的最右一跳（$proxy_add_x_forwarded_for 追加端）。
    """
    peer = request.client.host if request.client else None
    if peer and not _is_loopback(peer):
        return peer
    real = request.headers.get("x-real-ip")
    if real and real.strip():
        return real.strip()
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        hops = [part.strip() for part in fwd.split(",") if part.strip()]
        if hops:
            return hops[-1]
    return peer or "unknown"


class _WindowLimiter:
    """进程内滑动窗口计数器。

        ⚠️ **惰性清理**：`allow()` 以前只清理
        **被本次访问的** key，不活跃的 key 永不删 —— `_buckets` 单调增长。
        实测灌 20000 个 key 后 `len(_buckets)` 恒为 20000（415KB），即使窗口早已
        过去；10 万 key ≈ 24MB。

        可达路径真实：`_client_ip` 在 peer 为回环时信任 `X-Forwarded-For`
        （见该函数），从 127.0.0.1 打带伪造 XFF 的登录即可灌 key，而这个
        `_LIMITER` 实例与 `login_rate_limit` 共用。

        做法：每 `_SWEEP_EVERY` 次**调用**扫一遍全表，删掉所有条目都已过期的 key。

        ⚠️ 计数器数的是**调用**（含被限流拦截的），不是"成功放行"次数
        洪水灌入产生的请求**全部**被拦截，
        若只在成功分支自增，攻击者用一个已打满的 key 刷拦截请求就能让清理
        永久停滞（实测同 key 打 5000 次全被拦，计数增加 0）。低流量部署同理
        受害（一天 30 个请求要 34 天才触发一次）。
        取"惰性"而不是后台线程：这里没有常駐线程可用（uvicorn 的 lifespan 里加一个
        daemon 清理线程是可行的，但那会让测试与信号处理复杂化；惰性扫描的成本是
        每 N 次访问一次 O(条目数)，N=1024 时均摊可忽略）。
    """

    #: 每这么多次 `allow()` 做一次全表惰性清理。
    #:
    #: ⚠️ 原注释写"1024 次请求内过期 key 一定被扫掉"，**实测错 60 倍**
    #: 那时的 `_sweep` 用全局上界
    #: `_MAX_WINDOW_SEC`(3600) 判过期，所以回收时效实际是"最后活动后
    #: 3600 秒 + hits 跨触发点"，与请求次数无关。现在 `_sweep` 按每个 key
    #: **自己的窗口**判（窗口长度记在 bucket 里），这句话才重新成立：
    #: 一个 key 过了自己的窗口后，最多再等 `_SWEEP_EVERY` 次全局限流访问即被回收。
    #:
    #: 1024 同时让 O(条目数) 的均摊成本可忽略（实测 1 万条 sweep 0.63ms，
    #: 折到每次 allow 约 0.6µs）。
    _SWEEP_EVERY = 1024

    def __init__(self, *, max_buckets: int = 0) -> None:
        #: key -> `(命中时间戳列表, 该 key 的窗口长度)`。
        #: ⚠️ 第二个分量是承重的：没有它，
        #: `_sweep` 就只能用一个全局上界判过期，于是"过了自己的窗口"
        #: 与"还在窗口内"无法区分 —— 洪水灌入的短窗口 key 会被留一小时，
        #: 而长窗口 key 又可能被误删。
        self._buckets: dict[str, tuple[list[float], float]] = defaultdict(
            lambda: ([], 0.0)
        )
        self._calls = 0
        self._lock = Lock()
        self._max_buckets = max(0, max_buckets)

    def allow(self, key: str, limit: int, window_sec: float) -> bool:
        now = time.monotonic()
        cutoff = now - window_sec
        with self._lock:
            if (
                self._max_buckets > 0
                and key not in self._buckets
                and len(self._buckets) >= self._max_buckets
            ):
                self._sweep(now)
                while len(self._buckets) >= self._max_buckets:
                    oldest_key = next(iter(self._buckets))
                    del self._buckets[oldest_key]
            hits, _old_window = self._buckets.pop(key, ([], 0.0))
            bucket = [t for t in hits if t > cutoff]
            if len(bucket) >= limit:
                self._buckets[key] = (bucket, window_sec)
                self._calls += 1
                if self._calls % self._SWEEP_EVERY == 0:
                    self._sweep(now)
                return False
            bucket.append(now)
            self._buckets[key] = (bucket, window_sec)
            self._calls += 1
            if self._calls % self._SWEEP_EVERY == 0:
                self._sweep(now)
            return True

    def sweep(self) -> int:
        """**显式**惰性清理：删掉所有条目都已过期的 key，返回删了几条。

                公开这个方法是为了让测试不必灌满 `_SWEEP_EVERY` 次就能验清理逻辑
        """
        with self._lock:
            return self._sweep(time.monotonic())

    def _sweep(self, now: float) -> int:
        """惰性清理：删掉所有条目都已过期的 key。

                过期的定义：**该 key 自己的窗口长度**已过完，且桶里没有任何一条命中
                还在窗口内。窗口长度在 `allow()` 写入时一并记进 bucket，所以这里能
                逐 key 精确判 —— 既不漏（过了自己的窗口就回收，洪水灌入的短窗口 key
                不会被留一小时），也不误删（判据就是它的真实窗口）。

                `_MAX_WINDOW_SEC` 判过期，导致"宣称 1024 次请求内扫掉、实测要 3600 秒"
                （差 60 倍），对洪水灌入这一原始动机几乎无效。
        """
        dead = [
            k
            for k, (hits, window) in self._buckets.items()
            if not hits or hits[-1] <= now - (window or _MAX_WINDOW_SEC)
        ]
        for k in dead:
            del self._buckets[k]
        if dead:
            logger.debug("限流器惰性清理 %d 个过期 key", len(dead))
        return len(dead)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._calls = 0


#: 清理的**兜底**窗口：只在 bucket 里没记窗口长度（`window == 0`，例如测试
#: 直接构造的内部数据）时使用。正常路径下每个 key 都在 `allow()` 里记下了
#: 自己的窗口，`_sweep` 按那个判过期（见 `_WindowLimiter.__init__` 的说明）。
#:
#: ⚠️ 它的值必须 >= 所有限流表达式里可能出现的最长窗口
#: （second/minute/hour 三种单位，hour 最长 = 3600s）。取小了会让长窗口下的
#: 活跃 key 被误删 → **限流静默失效**。这条不变量由
#: `tests/test_security.py::test_max_window_sec_covers_every_parseable_window`
#: 守着：改小它、或将来给 `_parse` 加 `day` 单位却忘了抬它，测试会红。
_MAX_WINDOW_SEC = 3600.0

logger = logging.getLogger(__name__)


_LIMITER = _WindowLimiter(max_buckets=16_384)


def _parse(spec: str) -> tuple[int, float]:
    """解析 'N/minute' / 'N/second' / 'N/hour' -> (limit, window_sec)。"""
    spec = (spec or "").strip().lower()
    try:
        num, unit = spec.split("/")
        limit = int(num)
    except Exception:
        return 10, 60.0
    if unit.startswith("sec"):
        window = 1.0
    elif unit.startswith("hour"):
        window = 3600.0
    else:
        window = 60.0
    return max(1, limit), window


# 库阈值短缓存：防暴力破解时每个请求打一次 DB 会被攻击者放大成 DB 压力。
# 5 秒延迟对管理员可接受（页面文案为"数秒内生效"），测试用 _SPEC_CACHE.clear() 隔离。
_SPEC_CACHE: dict = {"spec": "", "at": 0.0}
_SPEC_TTL = 5.0


async def _db_spec(default: str) -> str:
    """读库里限流阈值：命中 5s 缓存免查；异常回退默认值。"""
    now = time.monotonic()
    if _SPEC_CACHE["spec"] and now - _SPEC_CACHE["at"] < _SPEC_TTL:
        return _SPEC_CACHE["spec"]
    try:
        from app.db import SessionLocal
        from app.services.system_settings import get_str_setting

        async with SessionLocal() as session:
            spec = await get_str_setting(session, "login_rate_limit", default)
    except Exception:
        return default
    _SPEC_CACHE.update(spec=spec, at=now)
    return spec


async def login_rate_limit(request: Request) -> None:
    """登录限流依赖：超过阈值返回 429。

    阈值：管理员在「系统设置」页保存后优先于环境变量（数秒内生效，无需重启）；
    读库失败回退环境变量（不阻塞登录主流程）。
    """
    from app.config import get_settings

    spec = await _db_spec(get_settings().login_rate_limit)
    limit, window = _parse(spec)
    ip = _client_ip(request)
    if not _LIMITER.allow(f"login:{ip}", limit, window):
        raise AppError(
            ErrorCode.RATE_LIMITED,
            "登录尝试过于频繁，请稍后再试",
            key="errors.rateLimit.login",
        )


def _parse_template_limit(spec: str) -> tuple[int, float]:
    """解析模板限流表达式。**`0/单位` = 关闭限流**；非法显式抛 ValueError。

        为什么不复用 `_parse`：`_parse` 对非法值静默
        回落到 10/minute、对 `max(1, limit)` 把 `0/minute` 压成 **1/minute**。后者
        正是"想关限流"的运维会踩的坑：`SIMMOCK_TEMPLATE_RATE_LIMIT=0/minute`
        （沿用 `template_max_body_mb` 的 0=off 约定）→ 每分钟只放 1 个请求，
        编辑器完全不可用，而没有任何日志提示配错了。

        `int('1e3')` 这类也要拒：配置写 1000 会被静默当成 10，比报错更难查。
    """
    spec = (spec or "").strip().lower()
    parts = spec.split("/")
    if len(parts) != 2:
        raise ValueError(
            f"模板限流格式应为 次数/second|minute|hour 或 0/second|minute|hour"
            f"（0 = 关闭），当前值：{spec!r}"
        )
    head, unit = parts[0], parts[1]
    if unit.startswith("sec"):
        window = 1.0
    elif unit.startswith("hour"):
        window = 3600.0
    elif unit.startswith("min"):
        window = 60.0
    else:
        raise ValueError(
            f"模板限流单位应为 second|minute|hour（或 0 关闭），当前值：{spec!r}"
        )
    # ⚠️ 严格整数：拒绝 '1e3' / '1.5' / '' 这些 int() 会静默处理或抛错的形态
    if not head.isdigit():
        raise ValueError(
            f"模板限流次数应为非负整数（0 = 关闭），当前值：{spec!r}"
        )
    return int(head), window


def _check_template_limit(key: str, spec: str) -> bool:
    """限流判定：放行 True / 超限 False。`0/单位` 恒放行（关闭）。

    抽成纯函数是为了能直接单测"0 = 关闭"与"非法抛错"两条边界，
    不必为一个表达式起整条 HTTP 请求。
    """
    limit, window = _parse_template_limit(spec)
    if limit == 0:
        return True
    return _LIMITER.allow(key, limit, window)


async def template_rate_limit(
    request: Request,
    user: Any = Depends(get_current_user),
) -> None:
    """模板工具（preview / validate / try）的**按用户**限流：超限 429。

        为什么需要：这三个接口与 `/mock` 共用只有 2 个
        worker 的渲染池，而编辑器每次 debounce 会发 2 个请求。没有频率闸门时，
        单个登录用户（或脚本）就能把池占满，让所有人的预览都 `render_busy`。

        阈值默认 600/minute（见 `Settings.template_rate_limit`）：正常编辑理论上限
        约 300/min，留一倍余量。三个端点**共用**一个桶，换端点不能绕过。
        单进程内存计数（与登录限流同口径；多 worker 部署需换共享存储）。
    """
    from app.config import get_settings

    spec = get_settings().template_rate_limit
    uid = getattr(user, "id", None)
    key = f"template:{uid if uid is not None else _client_ip(request)}"
    try:
        allowed = _check_template_limit(key, spec)
    except ValueError as e:
        # 配置错误：**响亮失败**而不是静默按某个默认值跑（P1-5）。
        # 这是运维能看到"我配错了"的唯一信号。
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"模板限流配置无效：{e}",
            key="errors.rateLimit.badConfig",
            params={"p1": str(e)},
        ) from e
    if not allowed:
        raise AppError(
            ErrorCode.RATE_LIMITED,
            "模板操作过于频繁，请稍后再试",
            key="errors.rateLimit.template",
        )


_MOCK_INFLIGHT_LOCK = Lock()
_MOCK_INFLIGHT: dict[str, int] = {}
_MOCK_CFG_LOCK = Lock()
_MOCK_LIMIT_CACHE: tuple[str, tuple[int, float]] | None = None
# 与登录/模板限流桶物理隔离且设桶数量上限，防止匿名扫任意 project_code 膨胀内存
_MOCK_LIMITER = _WindowLimiter(max_buckets=16_384)


def _parse_mock_limit(spec: str) -> tuple[int, float]:
    """解析 /mock 限流表达式；0/单位 = 关闭，非法显式抛 ValueError。"""
    return _parse_template_limit(spec)


def check_mock_rate_limit(project_code: str, request: Request) -> bool:
    """按 (project_code, client_ip) 检查 /mock 滑动窗口限流；默认关闭（0/minute）。"""
    global _MOCK_LIMIT_CACHE
    spec = os.environ.get("SIMMOCK_MOCK_RATE_LIMIT", "0/minute")
    with _MOCK_CFG_LOCK:
        cached = _MOCK_LIMIT_CACHE
        if cached is not None and cached[0] == spec:
            limit, window = cached[1]
        else:
            try:
                limit, window = _parse_mock_limit(spec)
            except ValueError as e:
                logger.warning("SIMMOCK_MOCK_RATE_LIMIT 配置无效（%r: %s），按关闭处理", spec, e)
                limit, window = 0, 60.0
            _MOCK_LIMIT_CACHE = (spec, (limit, window))
    if limit <= 0:
        return True
    ip = _client_ip(request)
    code_key = project_code if len(project_code) <= 64 else project_code[:64]
    return _MOCK_LIMITER.allow(f"mock:{code_key}:{ip}", limit, window)


def try_acquire_mock_inflight(project_code: str) -> tuple[bool, bool]:
    """尝试占用当前项目的在飞并发名额。返回 (allowed, acquired)。"""
    raw = os.environ.get("SIMMOCK_MOCK_MAX_INFLIGHT_PER_PROJECT", "0").strip()
    try:
        cap = int(raw) if raw else 0
    except ValueError:
        cap = 0
    if cap <= 0:
        return True, False
    with _MOCK_INFLIGHT_LOCK:
        cur = _MOCK_INFLIGHT.get(project_code, 0)
        if cur >= cap:
            return False, False
        _MOCK_INFLIGHT[project_code] = cur + 1
        return True, True


def release_mock_inflight(project_code: str) -> None:
    """释放项目在飞并发计数。"""
    with _MOCK_INFLIGHT_LOCK:
        cur = _MOCK_INFLIGHT.get(project_code, 0)
        if cur <= 1:
            _MOCK_INFLIGHT.pop(project_code, None)
        else:
            _MOCK_INFLIGHT[project_code] = cur - 1


def reset_mock_admission() -> None:
    """测试/排障用：重置 /mock 限流与在飞并发状态。"""
    global _MOCK_LIMIT_CACHE
    _LIMITER.reset()
    _MOCK_LIMITER.reset()
    with _MOCK_INFLIGHT_LOCK:
        _MOCK_INFLIGHT.clear()
    with _MOCK_CFG_LOCK:
        _MOCK_LIMIT_CACHE = None
