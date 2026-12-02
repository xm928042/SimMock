"""路径控制字符守卫。

Starlette 的 path converter 是 `.*`，未开 DOTALL：路径解码出 LF/CR 后
`/mock/{code}/{path:path}` 不再匹配，请求会落到默认 404，mock 引擎的
`write_log` 根本不执行 —— 匿名探测可以不留行。

这里在路由前统一拒绝 CR/LF，并 best-effort 记一条 `matched_rule=route_reject`
的日志。日志写入失败绝不影响 400 响应。
"""

from __future__ import annotations

import logging

from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)


class PathGuardMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        path = scope.get("path", "") or ""
        if "\r" not in path and "\n" not in path:
            return await self.app(scope, receive, send)

        await self._audit(scope, path)
        # message_key 是叠加层：中文 message 逐字不动（API 消费者与日志依赖它），
        # 英文界面靠它出英文。这里不走 AppError 是因为要赶在路由之前、且不想让
        # 异常处理链决定这个 400 的形状（见模块 docstring：守卫优先）。
        response = JSONResponse(
            {
                "error": "invalid_path",
                "message": "请求路径包含非法控制字符",
                "message_key": "errors.path.controlChars",
            },
            status_code=400,
            headers={"X-Mock-Reject": "invalid_path"},
        )
        await response(scope, receive, send)

    @staticmethod
    async def _audit(scope, path: str) -> None:
        """记一条项目未知的拒绝日志；任何异常都吞掉（守卫优先）。"""
        try:
            from sqlalchemy import select

            from app.db import SessionLocal
            from app.models.project import Project
            from app.services.log_writer import write_log

            headers = {
                k.decode("latin-1"): v.decode("latin-1")
                for k, v in (scope.get("headers") or [])
            }
            code = ""
            parts = path.split("/")
            if len(parts) > 2 and parts[1] == "mock":
                code = parts[2]
            project_id = None
            async with SessionLocal() as session:
                if code:
                    project_id = (
                        await session.execute(
                            select(Project.id).where(Project.code == code)
                        )
                    ).scalar_one_or_none()
                await write_log(
                    session,
                    project_id=project_id,
                    api_id=None,
                    api_name=None,
                    example_id=None,
                    example_name=None,
                    request_method=scope.get("method", ""),
                    request_path=path,
                    request_headers=headers,
                    request_query=None,
                    request_body=None,
                    response_status=400,
                    response_headers={"X-Mock-Reject": "invalid_path"},
                    response_body=None,
                    latency_ms=0,
                    client_ip=(scope.get("client") or (None, None))[0],
                    matched_rule="route_reject",
                    need_id=False,
                )
        except Exception:  # noqa: BLE001
            logger.warning("route_reject 日志写入失败", exc_info=True)
