"""ASGI 请求体大小上限（2026-10-18 并发实测）。

## 为什么需要

FastAPI 0.115 的 `get_request_handler` 在 `solve_dependencies`（鉴权）**之前**
就 `await request.body()` 把整个请求体读进内存；Pydantic 的 `max_length` 只在
读完、解析完之后才校验。所以 `/api/v1/template/preview` 的 1MB 模板上限
**挡不住**一个 500MB 的 body 先被读进进程内存。

这里在 ASGI 层、鉴权之前拒绝：
1. 有 `Content-Length` 时直接按声明值拒绝（不读 body）；
2. 没有 `Content-Length`（chunked）时在 `receive` 上累计实际字节，超限即中止。

## 为什么不设全局默认上限

资源库批量上传是合法的数百 MB 请求（`assets.py`：最多 50 文件 × 11MB = 550MB
原始字节）。默认只给模板工具接口设 8MB（1MB 模板最坏 JSON 转义约 6 倍，再加
请求上下文），其它路径不设限；需要全局上限时用 `MOCKAPI_MAX_REQUEST_BODY_MB`
显式打开（0 = 关闭）。
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Iterable

Message = dict[str, Any]
Scope = dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


class _BodyTooLarge(Exception):
    """内部信号：receive 累计超过上限。由中间件自己捕获并回 413。"""


class BodyLimitMiddleware:
    """按路径前缀限制请求体大小的纯 ASGI 中间件。

    `path_limits`：`[(前缀, 字节上限), ...]`，按顺序匹配第一个命中的前缀。
    `default_limit`：未命中任何前缀时的上限；`None` = 不限制。

    ⚠️ 纯 ASGI 而不是 `BaseHTTPMiddleware`：后者会把 body 读完再交给下游，
    正好抵消这里的目的。
    """

    def __init__(
        self,
        app: Any,
        *,
        path_limits: Iterable[tuple[str, int]] | None = None,
        default_limit: int | None = None,
    ) -> None:
        self.app = app
        self.path_limits = tuple(path_limits or ())
        self.default_limit = default_limit

    def _limit_for(self, path: str) -> int | None:
        """按路径前缀取上限。`path` 是 ASGI 的 `scope["path"]`。

        ⚠️ **URL 编码绕过不存在**（2026-10-18 第 2 轮自查）：直接调本函数时
        `/api/v1/%74emplate/preview`（`%74`=`t`）确实不匹配前缀，看着像洞。
        但 ASGI 管线交给中间件的 `scope["path"]` **已解码** —— 实测同一个请求
        在中间件眼里就是 `/api/v1/template/preview`，编码写法同样吃 413。
        所以不要为了"防编码绕过"在这里加 unquote，那会重复解码造成新的分叉。

        同理大小写敏感、无尾斜杠不匹配：HTTP 路径本身大小写敏感，
        而 `/api/v1/template`（无斜杠）不是这个前缀下的合法端点路径。
        """
        for prefix, limit in self.path_limits:
            if path.startswith(prefix):
                return limit
        return self.default_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        limit = self._limit_for(scope.get("path", ""))
        if limit is None:
            await self.app(scope, receive, send)
            return

        # ---- ① Content-Length：声明值超限就直接拒，不读 body ----
        declared: int | None = None
        for key, value in scope.get("headers", []):
            if key.lower() == b"content-length":
                try:
                    declared = int(value)
                except (TypeError, ValueError):
                    declared = None
                break
        if declared is not None and declared > limit:
            await self._reject(send, limit)
            return

        if declared is None:
            # ---- ② 无 Content-Length（chunked）：先预读到上限，再重放 ----
            #
            # ⚠️ 不能靠"在 receive 里抛异常"来中止：FastAPI 的
            # `get_request_handler` 有一个宽泛的 `except Exception`，会把任何
            # 读 body 时的异常转成 400 "There was an error parsing the body"
            # （实测）。预读 + 重放则完全在 ASGI 层完成，不依赖异常穿透。
            #
            # 代价：chunked 请求的 body 会先缓冲（上限以内）再交给 app。
            #
            # ⚠️ **这不是净增内存**（2026-10-18 对抗审计 P0-2 复核）：
            # FastAPI 原生的 `await request.body()`（`get_request_handler`，
            # 在 `solve_dependencies` **之前**）本来就会把整个 chunked body 读完。
            # 实测：把本中间件整行删掉后发 4MB chunked，仍返回 422
            # （Pydantic 报 json_invalid）—— 说明那 4MB 已被读进内存。
            # 也就是说**鉴权前缓冲完整 body 是 FastAPI 的既有行为**，
            # 本中间件给它加的是上限，不是放大。
            #
            # 真正能省掉这段的做法是"边读边校验 / 流式解析"，那是框架级改动；
            # 且模板接口的 body 本来就是 JSON（非流式），缓存无额外损失。
            buffered: list[Message] = []
            total = 0
            while True:
                message = await receive()
                if message.get("type") == "http.disconnect":
                    buffered.append(message)
                    break
                total += len(message.get("body", b""))
                if total > limit:
                    await self._reject(send, limit)
                    return
                buffered.append(message)
                if not message.get("more_body", False):
                    break

            pending = list(buffered)

            async def _replay() -> Message:
                if pending:
                    return pending.pop(0)
                return await receive()

            await self.app(scope, _replay, send)
            return

        # ---- ③ 有 Content-Length 且未超限：兜底计数，防客户端谎报 ----
        # 谎报时这里抛 `_BodyTooLarge`；FastAPI 可能把它转成 400，但内存仍被
        # 这个计数截断（读到上限即停），防护目的已达到。
        received = 0

        async def _receive() -> Message:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        response_started = False

        async def _send(message: Message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _receive, _send)
        except _BodyTooLarge:
            if not response_started:
                await self._reject(send, limit)

    @staticmethod
    def _limit_text(limit: int) -> str:
        """上限的人类可读形态：>=1MB 用 MB，否则用 KB。

        ⚠️ `:.0f` 的 MB 格式化在 limit < 1MB 时会显示"上限 0MB" ——
        `template_max_body_mb` 是**可配置**的，运维设成 0.5MB 时 413 文案
        会念出"超过上限 0MB"，比不报错更难查（2026-10-18 第 2 轮自查实测）。
        """
        if limit >= 1024 * 1024:
            return f"{limit / 1024 / 1024:.0f}MB"
        return f"{limit / 1024:.0f}KB"

    @staticmethod
    async def _reject(send: Send, limit: int) -> None:
        body = json.dumps(
            {
                "error": "payload_too_large",
                "message": (
                    f"请求体超过上限 {BodyLimitMiddleware._limit_text(limit)}，"
                    "已拒绝（请在服务端配置 MOCKAPI_TEMPLATE_MAX_BODY_MB 调整）"
                ),
                # 英文同义体（2026-10-30 i18n 第六批）：413 是免认证入口，
                # 英文界面读 `message_en`（utils/errorText.fallbackMessage）。
                "message_en": (
                    f"The request body exceeds the limit of "
                    f"{BodyLimitMiddleware._limit_text(limit)}; rejected "
                    "(adjust MOCKAPI_TEMPLATE_MAX_BODY_MB on the server)"
                ),
            },
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
