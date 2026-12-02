"""统一错误响应。

设计原则：
- 业务代码用 raise AppError(ErrorCode.NOT_FOUND, "user not found") 抛错
- FastAPI 全局 handler 自动转成统一 JSON 格式响应
- 客户端拿到的 body 永远是 {"error": "<code>", "message": "<人类可读>"}
"""

from enum import Enum

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.log_safe import log_safe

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
    VISION_UNSUPPORTED = "vision_unsupported"  # 400: 当前模型不支持图片输入
    V2_ONLY = "v2_only"              # 409: 该域已关闭 V1 写入，只能走 AI V2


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
    ErrorCode.VISION_UNSUPPORTED: 400,
    # 请求本身合法且与用户身份无关，拒绝来自服务端迁移态；409 让客户端
    # 与「资源冲突」同档处理（提示改用 V2 工作流），而不是误判成没权限。
    ErrorCode.V2_ONLY: 409,
}


class I18nValueError(ValueError):
    """带 i18n 元数据的 ValueError —— 给「service 层校验、路由层转 AppError」用。

    背景：`validate_match_regexes` / `validate_capture_rules` 这类校验在
    service 层抛 ValueError，路由层 `except ValueError` 后转 AppError。
    原来转的时候只带 `str(e)`（中文），响应里没有 `message_key`，英文界面
    就掉中文。

    这个子类让 service 层在抛异常时**同时**给出键与插值，路由层转发：

        raise I18nValueError("errors.validate.matchRegexInvalid",
                             f"{prefix}匹配条件 {k} 正则非法：…", field=k)

    ⚠️ 中文 message 一个字都不能省 —— `knowledge_for_error()` 按它做关键词
       匹配，且 `message_key` 缺失的老客户端仍只看到 message。
    """

    def __init__(
        self,
        key: str,
        message: str,
        **params: object,
    ):
        super().__init__(message)
        self.i18n_key = key
        self.i18n_params = params


def _en_of_exc(e: BaseException) -> str | None:
    """取异常的英文半（`AssetError.en` / `FuncError.en` 这类双语体）。

        没有就返回 None —— 不要拿 `str(e)` 顶上：它的语言不可控，中文原文塞进
        `message_en` 只会让英文界面变成中英混杂。
    """
    en = getattr(e, "en", "")
    return en if isinstance(en, str) and en.strip() else None


def app_error_from_value_error(e: ValueError, code: ErrorCode) -> "AppError":
    """把 service 层抛的 ValueError 转成 AppError，**顺带带上 i18n 键**。

    原来各路由层都手写 `raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e`，
    键就这么丢了（31 处）。这个工厂让带 `I18nValueError` 的异常自动转发
    `key` / `params`，普通 ValueError 行为与以前逐字一致（无键）。

        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    """
    if isinstance(e, I18nValueError):
        # ⚠️ 不能写成 `AppError(code, str(e), key=e.i18n_key)`：scripts/i18n_errors.py
        #    的守卫扫所有 AppError(...) 调用点，要求 key= 是**字符串常量**，
        #    形状与守卫的期待一致，值仍然是运行期才有的。
        err = AppError(code, str(e))
        err.key = e.i18n_key
        err.params = e.i18n_params or None
        err.message_en = _en_of_exc(e)
        return err
    return AppError(code, str(e), message_en=_en_of_exc(e))


class AppError(Exception):
    """业务错误异常。所有 raise 给客户端的错误都用它。

    示例：
        if not user:
            raise AppError(ErrorCode.NOT_FOUND, "用户不存在")
    """
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        key: str | None = None,
        params: dict[str, object] | None = None,
        message_en: str | None = None,
    ):
        self.code_enum = code         # 枚举原值（程序内部使用）
        self.code = code.value        # 字符串值（响应给客户端）
        self.status = _STATUS[code]   # 对应的 HTTP 状态码
        self.message = message        # 人类可读消息（中文，**不变**）
        # 英文同义体。与 `TemplateRenderError.message_en`
        # 同一条约定：空/None = 没提供，前端回落中文。只在**没有** `key` 时被用上；
        # 有键时措辞走人工校对的目录，这里不越位。
        self.message_en = message_en
        # 叠加层：前端按 Accept-Language 翻译用的键与插值。
        # 中文 message 必须与迁移前逐字一致 —— ai_knowledge.knowledge_for_error()
        # 按文案关键词做强制注入，测试与日志也依赖它；键只做**追加**。
        self.key = key
        self.params = params
        super().__init__(message)


def _redact_password_fields(value):
    """把 dict/list 里键名含 password 的值替换为 ***（递归，保留结构）。"""
    if isinstance(value, dict):
        return {
            k: ("***" if "password" in str(k).lower()
                else _redact_password_fields(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_password_fields(v) for v in value]
    return value


class UnhandledExceptionMiddleware:
    """纯 ASGI 未处理异常兜底中间件，替换 BaseHTTPMiddleware 消除热路径流包装开销。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        response_started = False

        async def send_wrapper(message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if response_started:
                raise
            logger.exception(
                "Unhandled exception: %s %s",
                scope.get("method", ""),
                log_safe(scope.get("path", "")),
            )
            resp = JSONResponse(
                status_code=500,
                content={
                    "error": ErrorCode.INTERNAL.value,
                    "message": "服务器内部错误，请稍后再试",
                    # 500 兜底也要带键：否则英文界面最后一道错误仍是中文
                    "message_key": "errors.internal.unexpected",
                },
            )
            await resp(scope, receive, send)


def register_handlers(app: FastAPI) -> None:
    """把 AppError 全局 handler 注册到 FastAPI app。

    在 main.py 的 create_app() 里调用一次即可。
    """
    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError):
        """422 也做 vendor-neutral（第 52/53 轮）。

                只处理一处框架文案：pydantic 给**自定义** `ValueError` 加的前缀
                "Value error, " —— 前缀之后是我们自己的中文 reason。

                **不**翻译 pydantic 内置校验器的 msg（`Field required` 等）：
                那些 msg 里带边界值（`at most 100 characters` / `greater than 0`），
                翻译会丢诊断信息；而前端 `errorText.ts` 本来就按 `type` + `ctx` 自己
                映射成中文。服务端再翻一遍既重复又会损失 API 消费者可见的信息
                。保留 `detail` 结构与 `type`/`loc`/`ctx`。
        """
        detail = []
        for err in exc.errors():
            item = dict(err)
            msg = str(item.get("msg") or "")
            prefix = "Value error, "
            # 判据钉在 type 上：只有 pydantic 的 value_error 才会被加上该前缀；
            # 只看文本的话，一条恰好以 "Value error, " 开头的**内置**消息会被误剥
            # 。assertion_error 等其它类型保持原文。
            if item.get("type") == "value_error" and msg.startswith(prefix):
                # 自定义校验器：前缀之后是我们自己的中文 reason，原样保留。
                msg = msg[len(prefix):]
                # 英文同义体：pydantic 把原始异常对象放在
                # `ctx["error"]` 里，我们自己的 `BilingualValueError` 家族带 `.en`。
                # 只追加 `msg_en`，`msg`（中文）一个字都不动 —— 中文界面与旧
                # 消费者照旧，英文界面由前端 `detailToUserText` 选用。
                exc_obj = (item.get("ctx") or {}).get("error")
                en = getattr(exc_obj, "en", "") if exc_obj is not None else ""
                if isinstance(en, str) and en.strip():
                    item["msg_en"] = en
            item["msg"] = msg
            # 密码字段的校验失败（如 max_length）默认会把原值放进 input；
            # 凭据托管要求「密码永不出现在错误文案」。字段级错误按 loc 脱敏，
            # 模型级错误 loc 只有 ("body",)，input 是整个请求体 —— 需要按键
            # 递归脱敏，否则 before-validator 的解密失败会把明文/密文一起回显。
            if "input" in item:
                loc = item.get("loc") or ()
                if any("password" in str(part).lower() for part in loc):
                    item["input"] = "***"
                else:
                    item["input"] = _redact_password_fields(item["input"])
            detail.append(item)
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(detail)})

    @app.exception_handler(AppError)
    async def _handler(request: Request, exc: AppError):
        content: dict[str, object] = {"error": exc.code, "message": exc.message}
        # 只在有值时附加：无键的旧调用点响应形状与今天逐字节一致
        if exc.key:
            content["message_key"] = exc.key
        if exc.message_en:
            content["message_en"] = exc.message_en
        if exc.params:
            content["params"] = exc.params
        return JSONResponse(status_code=exc.status, content=content)

    app.add_middleware(UnhandledExceptionMiddleware)
