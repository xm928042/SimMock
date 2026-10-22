"""HTTP 指标采集中间件（WP5）。"""

from __future__ import annotations

import time


class MetricsMiddleware:
    """记录状态码分类与耗时；不读 body、不改变响应。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        started = time.perf_counter()
        status = 0

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message.get("status") or 0)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            from app.services.metrics import record

            record(
                scope.get("path", ""),
                status,
                time.perf_counter() - started,
            )
