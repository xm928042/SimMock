"""统一错误响应。

设计原则：
- 业务代码用 raise AppError(ErrorCode.NOT_FOUND, "user not found") 抛错
- FastAPI 全局 handler 自动转成统一 JSON 格式响应
- 客户端拿到的 body 永远是 {"error": "<code>", "message": "<人类可读>"}
"""

from enum import Enum

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("app.errors")


class ErrorCode(str, Enum):
    """所有业务错误码枚举。

    继承 str 是为了 JSON 序列化时直接输出 "not_found" 而不是 "ErrorCode.NOT_FOUND"。
    """
    BAD_REQUEST = "bad_request"      # 400: 请求参数不合法
    UNAUTHORIZED = "unauthorized"    # 401: 未登录或 token 无效
    FORBIDDEN = "forbidden"          # 403: 已登录但无权限
    NOT_FOUND = "not_found"          # 404: 资源不存在
    CONFLICT = "conflict"            # 409: 资源已存在或冲突（如重名项目）
    INTERNAL = "internal_error"      # 500: 服务端未捕获异常
    RATE_LIMITED = "rate_limited"    # 429: 请求过于频繁（限流）
    UPSTREAM = "upstream_error"      # 502: 上游第三方服务错误（如 AI 供应商返回非 200）


# 错误码 -> HTTP 状态码的映射，集中维护避免散落各处
_STATUS = {
    ErrorCode.BAD_REQUEST: 400,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.INTERNAL: 500,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.UPSTREAM: 502,
}


class AppError(Exception):
    """业务错误异常。所有 raise 给客户端的错误都用它。

    示例：
        if not user:
            raise AppError(ErrorCode.NOT_FOUND, "用户不存在")
    """
    def __init__(self, code: ErrorCode, message: str):
        self.code_enum = code         # 枚举原值（程序内部使用）
        self.code = code.value        # 字符串值（响应给客户端）
        self.status = _STATUS[code]   # 对应的 HTTP 状态码
        self.message = message        # 人类可读消息
        super().__init__(message)


def register_handlers(app: FastAPI) -> None:
    """把 AppError 全局 handler 注册到 FastAPI app。

    在 main.py 的 create_app() 里调用一次即可。
    """
    @app.exception_handler(AppError)
    async def _handler(request: Request, exc: AppError):
        return JSONResponse(
            status_code=exc.status,
            content={"error": exc.code, "message": exc.message},
        )

    @app.middleware("http")
    async def _catch_unhandled(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception:
            logger.exception(
                "Unhandled exception: %s %s",
                request.method,
                request.url.path,
            )
            return JSONResponse(
                status_code=500,
                content={
                    "error": ErrorCode.INTERNAL.value,
                    "message": "服务器内部错误，请稍后再试",
                },
            )
