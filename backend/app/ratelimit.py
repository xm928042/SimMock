"""登录限流（防暴力破解）。

仅适用于单容器单进程部署（uvicorn 默认单 worker）。多实例场景应改用 Redis 等
共享存储。这里为内网单容器场景提供轻量滑动窗口限流。
"""
from __future__ import annotations

import ipaddress
import time
from collections import defaultdict
from threading import Lock

from fastapi import Request

from app.errors import AppError, ErrorCode


def _is_loopback(addr: str) -> bool:
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def _client_ip(request: Request) -> str:
    """取客户端 IP 用于限流。

    安全策略：直连 uvicorn（无反代）时 peer 即真实客户端 IP，直接使用，忽略可被
    任意伪造的 X-Forwarded-For（否则攻击者轮换 XFF 即可绕过限流）。仅当 peer 为
    回环地址（说明前面有同机反代）时才信任 X-Forwarded-For / X-Real-IP。
    """
    peer = request.client.host if request.client else None
    if peer and not _is_loopback(peer):
        return peer
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    real = request.headers.get("x-real-ip")
    if real:
        return real.strip()
    return peer or "unknown"


class _WindowLimiter:
    """进程内滑动窗口计数器。"""

    def __init__(self) -> None:
        self._buckets: dict[str, list[float]] = defaultdict(list)
        self._lock = Lock()

    def allow(self, key: str, limit: int, window_sec: float) -> bool:
        now = time.monotonic()
        cutoff = now - window_sec
        with self._lock:
            bucket = [t for t in self._buckets[key] if t > cutoff]
            if len(bucket) >= limit:
                self._buckets[key] = bucket
                return False
            bucket.append(now)
            self._buckets[key] = bucket
            return True

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


_LIMITER = _WindowLimiter()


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
        raise AppError(ErrorCode.RATE_LIMITED, "登录尝试过于频繁，请稍后再试")
