"""项目级 CORS（WP3，0055）。

为什么不用 Starlette 的 CORSMiddleware 做项目级：它的 allow_origins 在**启动时**
固定，非白名单 Origin 的预检会直接被中间件 400 掉，请求根本到不了路由层；而且
一旦全局开启，它会强制 `Access-Control-Allow-Credentials: true`，与 mock 端点
"公开、无凭据" 的定位冲突。

本中间件只处理 `/mock/{project_code}/...`，且只在请求带 `Origin` 时查一次项目
配置（5 秒进程内缓存，写操作显式失效）：

- 命中项目白名单的预检：直接 204，不写调用日志、不参与路由匹配；
- 命中白名单的简单请求：在响应上补 ACAO / Expose-Headers / Vary；
- 未命中：原样放行（由全局 CORS 或路由自己决定，绝不放宽）。

刻意不支持 `*`：mock 端点是免认证公开的，通配来源等于把响应暴露给任意站点。
"""

from __future__ import annotations

import logging
import time
from typing import Iterable
from urllib.parse import unquote

from sqlalchemy import select
from starlette.datastructures import Headers, MutableHeaders

from app.db import SessionLocal
from app.models.project import Project

logger = logging.getLogger(__name__)

_MOCK_PREFIX = "/mock/"
_ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
_EXPOSE_HEADERS = (
    "X-Mock-Api-Id, X-Mock-Example-Id, X-Mock-Matched-Rule, "
    "X-Mock-Session, X-Mock-Upstream, X-Shadow-Truncated, "
    "X-Mock-Fallback, X-Mock-Truncated, Retry-After"
)
_TTL_S = 5.0
# 上限防内存线性增长：key 是攻击者可控的 /mock/<随机 code>/，匿名请求
# 每个唯一 code 插一条，5s TTL 后也不会自动清理（只有同 code 再访问才覆盖）。
_CACHE_MAX = 2048

# code -> (monotonic_ts, origins)
_cache: dict[str, tuple[float, tuple[str, ...]]] = {}


def invalidate(code: str | None = None) -> None:
    """写操作后失效缓存；code=None 清空全部。"""
    if code is None:
        _cache.clear()
    else:
        _cache.pop(code, None)


def _split_code(path: str) -> str | None:
    if not path.startswith(_MOCK_PREFIX):
        return None
    rest = path[len(_MOCK_PREFIX):]
    code = rest.split("/", 1)[0]
    return unquote(code) if code else None


async def _origins_for(code: str) -> tuple[str, ...]:
    now = time.monotonic()
    hit = _cache.get(code)
    if hit is not None and now - hit[0] < _TTL_S:
        return hit[1]
    try:
        async with SessionLocal() as session:
            raw = (
                await session.execute(
                    select(Project.cors_origins).where(Project.code == code)
                )
            ).scalar_one_or_none()
        origins = tuple(x for x in (raw or []) if isinstance(x, str) and x)
    except Exception:  # noqa: BLE001 —— CORS 查库失败按"未配置"处理，不挡 mock
        logger.warning("读取项目 CORS 配置失败（按未配置处理）", exc_info=True)
        origins = ()
    if len(_cache) >= _CACHE_MAX:
        # 先清过期项；仍超限就按插入顺序淘汰最旧的一批（近似 LRU）。
        expired = [k for k, (ts, _) in _cache.items() if now - ts >= _TTL_S]
        for k in expired:
            _cache.pop(k, None)
        while len(_cache) >= _CACHE_MAX:
            _cache.pop(next(iter(_cache)), None)
    _cache[code] = (now, origins)
    return origins


def _vary_origin(headers: MutableHeaders) -> None:
    current = headers.get("vary", "")
    if "origin" not in {part.strip().lower() for part in current.split(",")}:
        headers.append("vary", "Origin")


def _preflight_headers(origin: str, request_headers: Headers) -> list[tuple[bytes, bytes]]:
    requested_method = (request_headers.get("access-control-request-method") or "GET").upper()
    methods = requested_method if requested_method in _ALLOWED_METHODS else ",".join(_ALLOWED_METHODS)
    requested = request_headers.get("access-control-request-headers") or ""
    # 只回显浏览器声明的头；去掉控制字符并限长，避免把任意输入反射进响应头。
    clean = "".join(ch for ch in requested if ch.isprintable() and ch not in "\r\n")[:1024]
    allow_headers = clean or "Authorization, Content-Type, Accept, X-Mock-Session"
    return [
        (b"access-control-allow-origin", origin.encode("latin-1")),
        (b"access-control-allow-methods", methods.encode("latin-1")),
        (b"access-control-allow-headers", allow_headers.encode("latin-1")),
        (b"access-control-max-age", b"600"),
        (b"vary", b"Origin"),
        (b"x-mock-cors", b"preflight"),
        (b"content-length", b"0"),
    ]


class ProjectCorsMiddleware:
    """纯 ASGI 中间件：必须挂在全局 CORSMiddleware **外层**。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        code = _split_code(path)
        if not code:
            return await self.app(scope, receive, send)
        request_headers = Headers(scope=scope)
        origin = request_headers.get("origin")
        if not origin:
            return await self.app(scope, receive, send)
        allowed: Iterable[str] = await _origins_for(code)
        if origin not in allowed:
            # 非白名单 origin 的预检不能透传到上游：否则一个 OPTIONS 就能
            # 放大 SSRF/资源消耗，还会把上游指纹头（x-powered-by 等）带回来。
            # 直接 204 且不带 ACAO，浏览器会按 CORS 失败处理。
            if scope.get("method") == "OPTIONS" and request_headers.get(
                "access-control-request-method"
            ):
                await send({
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [(b"content-length", b"0"), (b"vary", b"Origin")],
                })
                await send({"type": "http.response.body", "body": b""})
                return
            return await self.app(scope, receive, send)

        if scope.get("method") == "OPTIONS" and request_headers.get(
            "access-control-request-method"
        ):
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": _preflight_headers(origin, request_headers),
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                # 全局 CORS 已给出 ACAO 时不重复追加，避免两个值。
                if "access-control-allow-origin" not in headers:
                    headers["access-control-allow-origin"] = origin
                    headers["access-control-expose-headers"] = _EXPOSE_HEADERS
                    _vary_origin(headers)
            await send(message)

        await self.app(scope, receive, send_with_cors)
