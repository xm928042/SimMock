"""FastAPI 应用工厂。

启动方式：
    uvicorn app.main:app --reload

或直接 import app 对象供测试用：
    from app.main import app

方案 B 关键点：
- Mock 引擎主前缀 `/mock/{project_code}/{sub_path}`，同时保留兼容路由
- 生产单容器模式：SIMMOCK_SERVE_STATIC=true 时挂载前端静态资源 + SPA fallback
- CORS：默认关闭；同源部署零跨域，跨域调试通过 SIMMOCK_CORS_ORIGINS 显式打开
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path


from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from app.utils.fast_json import FastJSONResponse
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipResponder

from app.body_limit import BodyLimitMiddleware
from app.config import get_settings
from app.errors import register_handlers
from app.reserved_paths import ALL_RESERVED_SEGMENTS, first_segment
from app.routers import (
    comments,
    ai_assist,
    ai_assistant,
    ai_images,
    ai_providers,
    assets,
    datasource_presets,
    apis,
    audit,
    auth,
    bank,
    directories,
    examples,
    health,
    logs,
    members,
    mock,
    port,
    project_tokens,
    projects,
    search,
    system_settings,
    template_tools,
    tree,
    users,
)

logger = logging.getLogger(__name__)


class _SelectiveGZipResponder(GZipResponder):
    """在 Starlette GZipResponder 基础上额外跳过 SSE 流响应（text/event-stream）。"""

    async def send_with_gzip(self, message) -> None:
        if message["type"] == "http.response.start":
            headers = Headers(raw=message.get("headers", []))
            ct = headers.get("content-type", "").lower()
            if ct.startswith("text/event-stream"):
                # 立即下发响应头并透传后续分片，防止压缩或缓冲阻塞 SSE 首包
                self.initial_message = message
                self.content_encoding_set = True
                self.started = True
                await self.send(message)
                return
        await super().send_with_gzip(message)


class SelectiveGZipMiddleware:
    """对平台 API 与前端静态资源开启 GZip（>=1KB），跳过 /mock/* 与 SSE 流。"""

    def __init__(self, app, minimum_size: int = 1024, compresslevel: int = 6):
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path.startswith("/mock/") or path.endswith("/stream") or "/stream/" in path:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if "gzip" in headers.get("accept-encoding", "").lower():
            responder = _SelectiveGZipResponder(
                self.app, self.minimum_size, compresslevel=self.compresslevel
            )
            await responder(scope, receive, send)
            return
        await self.app(scope, receive, send)


class ImmutableStaticFiles(StaticFiles):
    """带内容哈希的前端构建产物目录：返回长效 immutable 缓存头。"""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


class SecurityHeadersMiddleware:
    """纯 ASGI 安全响应头中间件（不缓冲响应体，兼容流式 / 大响应）。

    HSTS 仅在 HTTPS（uvicorn 直连 TLS 或反代透传 https scheme）时下发。
    /mock/* 路径不加平台业务头（保持 Mock 响应保真），但必须加防执行头：
    Stub 可返回 text/html，而前端 token 在 localStorage、/mock 同源，
    不禁止脚本执行就是可窃取登录态的存储型 XSS（R4 P1-3）。
    """

    _BASE_HEADERS = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"strict-origin-when-cross-origin"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), interest-cohort=()"),
        (b"x-xss-protection", b"0"),
        (b"content-security-policy", b"frame-ancestors 'none'"),
    ]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path", "").startswith("/mock/"):
            # 只加防执行头，不覆盖 Content-Type / 用户自定义响应头。
            mock_headers = [
                (b"x-content-type-options", b"nosniff"),
                (b"x-frame-options", b"DENY"),
                (b"referrer-policy", b"no-referrer"),
                (b"content-security-policy",
                 b"default-src 'none'; img-src * data: blob:; style-src 'unsafe-inline' *; "
                 b"font-src * data:; script-src 'none'; frame-ancestors 'none'; "
                 b"base-uri 'none'; form-action 'none'"),
            ]

            async def mock_send(message):
                if message["type"] == "http.response.start":
                    existing = list(message.get("headers", []))
                    names = {k.lower() for k, _ in existing}
                    for name, val in mock_headers:
                        if name in names:
                            existing = [(k, v) for (k, v) in existing if k.lower() != name]
                        existing.append((name, val))
                    message = {**message, "headers": existing}
                await send(message)

            await self.app(scope, receive, mock_send)
            return
        scheme = scope.get("scheme", "http")
        headers = list(self._BASE_HEADERS)
        if scheme == "https":
            headers.append((b"strict-transport-security", b"max-age=63072000; includeSubDomains"))

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                existing = list(message.get("headers", []))
                names = {k for k, _ in existing}
                for name, val in headers:
                    if name in names:
                        existing = [(k, v) for (k, v) in existing if k != name]
                    existing.append((name, val))
                    names.add(name)
                message = {**message, "headers": existing}
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _setup_body_limit(app: FastAPI) -> None:
    """注册请求体大小上限（在鉴权之前生效，见 `app/body_limit.py`）。

        ⚠️ 注册顺序：
        **必须在 `_setup_security_headers` 之前 add**。Starlette 的 `add_middleware`
        是"后加的更外层"，所以先 add 的 body_limit 反而落在**更内层**。
        实测 `build_middleware_stack()` 的运行时链：

            ServerErrorMiddleware -> UnhandledExceptionMiddleware -> SecurityHeadersMiddleware
              > BodyLimitMiddleware -> ExceptionMiddleware -> APIRouter

        即 body_limit 是最内层，它的 413 响应**向外穿过** security_headers 才到
        客户端 —— 这才是 413 带着安全头的原因（原注释写成"后加的更外层"
        把因果说反了：下一个人若照它去"修正"顺序，安全头就会丢）。
        同理它也在 CORS 内侧：跨域部署下 413 不带 CORS 头（当前
        `SIMMOCK_CORS_ORIGINS` 默认空、同源部署，未构成现实问题）。

        配置读取失败时用内置默认值（模板 8MB / 全局关闭）——防护项 fail-closed。
    """
    try:
        settings = get_settings()
        template_mb = int(settings.template_max_body_mb)
        global_mb = int(settings.max_request_body_mb)
    except Exception:  # noqa: BLE001 —— 配置未就绪时仍要装上防护
        template_mb, global_mb = 8, 0
    path_limits: list[tuple[str, int]] = []
    if template_mb > 0:
        path_limits.append(("/api/v1/template/", template_mb * 1024 * 1024))
    app.add_middleware(
        BodyLimitMiddleware,
        path_limits=path_limits,
        default_limit=(global_mb * 1024 * 1024 if global_mb > 0 else None),
    )


def _setup_security_headers(app: FastAPI) -> None:
    """注册安全响应头中间件。"""
    app.add_middleware(SecurityHeadersMiddleware)


def _setup_cors(app: FastAPI) -> None:
    """按配置注册 CORS。空 origin 列表 → 不注册中间件（同源零跨域）。

    安全策略：绝不使用 ["*"] + allow_credentials 的组合（会反射任意来源并带上
    凭证，等于对所有站点放开跨域）。配置未就绪时直接关闭 CORS（fail-closed）。
    """
    try:
        settings = get_settings()
        origins = settings.cors_origins_list
    except Exception:
        return
    if not origins:
        return
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        # X-Mock-Session（0053）：上游快照的会话关联头。跨域部署时浏览器会
        # 先发预检；不在 allow_headers 里 → 预检 400 "Disallowed CORS headers"，
        # 请求根本发不出去，会话隔离在跨域下直接不可用。
        allow_headers=[
            "Authorization", "Content-Type", "Accept", "X-Mock-Session",
        ],
        expose_headers=[
        "Content-Disposition", "X-Mock-Api-Id", "X-Mock-Example-Id",
        "X-Mock-Matched-Rule",
        # E2：跨域部署时前端读不到未暴露的头 → truncated 恒 false，
        # 把"已扫描部分"当完整清单（正好回到 P2-1 要修的问题）。
        "X-Shadow-Truncated",
        # 0053：试一试抽屉靠它展示"引用了哪条上游快照"；不暴露则跨域部署
        # 静默不显示（同 X-Shadow-Truncated 的教训）。
        "X-Mock-Upstream",
        # 0059：透传/截断诊断头
        "X-Mock-Fallback", "X-Mock-Truncated",
        # render_busy 的 503 重试提示，跨域部署前端要能读到。
        "Retry-After",
    ],
    )


def _setup_static_assets(app: FastAPI) -> Path | None:
    """生产单容器模式：挂载 /assets 静态资源 + favicon。

    必须在 mock 引擎根捕获路由 `/{project_code}/{sub_path:path}` 之前调用，
    否则 /assets/* 会被它抢先匹配而 404。返回 static_dir 供 SPA fallback 使用；
    未启用静态托管时返回 None。
    """
    try:
        settings = get_settings()
    except Exception:
        return None
    if not settings.serve_static:
        return None
    static_dir = Path(settings.static_dir)
    if not static_dir.exists():
        return None

    # /assets 打包资源
    assets_dir = static_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", ImmutableStaticFiles(directory=assets_dir), name="assets")

    # favicon 单独暴露：前端 index.html 引用的是 /favicon.svg（构建产物在 dist 顶层），
    # .ico 保留兼容旧书签/浏览器默认探测。SPA fallback 只回 index.html，不覆盖静态文件，
    # 所以这两个路径必须显式注册，否则浏览器图标 404。
    @app.get("/favicon.ico", include_in_schema=False, response_model=None)
    async def _favicon() -> FileResponse | JSONResponse:  # type: ignore[return-value]
        fp = static_dir / "favicon.ico"
        if fp.exists():
            return FileResponse(fp)
        return JSONResponse({"error": "not_found"}, status_code=404)

    @app.get("/favicon.svg", include_in_schema=False, response_model=None)
    async def _favicon_svg() -> FileResponse | JSONResponse:  # type: ignore[return-value]
        fp = static_dir / "favicon.svg"
        if fp.exists():
            return FileResponse(fp)
        return JSONResponse({"error": "not_found"}, status_code=404)

    return static_dir


def _setup_spa_fallback(app: FastAPI, static_dir: Path) -> None:
    """SPA fallback：把前端保留段（`/login`、`/projects`、...）都回退到 index.html。

    只处理 GET 请求；保留段之外的路径交给其他路由（`/api`、`/mock`、`/docs`...）
    自然匹配。
    """
    index_file = static_dir / "index.html"

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _spa_fallback(full_path: str, request: Request):
        # 只处理 GET；其他方法直接 404 让 Starlette 走默认逻辑
        if request.method != "GET":
            return JSONResponse({"error": "not_found"}, status_code=404)

        # `/` 直接返回 index.html
        if not full_path:
            return FileResponse(index_file, headers={"Cache-Control": "no-cache"}) if index_file.exists() else JSONResponse(
                {"error": "frontend_not_built"}, status_code=404
            )

        seg = first_segment("/" + full_path)
        # 保留段（api/docs/openapi.json/mock）不由 fallback 处理
        # → 前面的路由（/api、/mock）会先命中；这里只兜前端保留段
        if seg in {"api", "docs", "openapi.json", "redoc", "mock"}:
            return JSONResponse({"error": "not_found"}, status_code=404)

        # 前端页面路径 → 回退到 index.html
        if seg in ALL_RESERVED_SEGMENTS or seg == "":
            if index_file.exists():
                return FileResponse(index_file, headers={"Cache-Control": "no-cache"})
        return JSONResponse({"error": "not_found"}, status_code=404)


def _audit_regex_rows_sync(
    api_rows: list[Any],
    api_step_cnt: int,
    op_rows: list[Any],
    example_rows: list[Any],
    ex_step_cnt: int,
) -> list[tuple[str, int, str, str]]:
    """纯 CPU 静态 regex AST 体检，放到工作线程执行避免阻塞事件循环。"""
    from app.schemas.api import validate_template_path
    from app.services.regex_guard import (
        RegexRejected,
        ensure_compilable_regex,
        ensure_safe_regex,
    )

    bad: list[tuple[str, int, str, str]] = []

    def _check(source: str, row_id: int, pattern) -> None:
        if not isinstance(pattern, str) or not pattern:
            return
        try:
            ensure_compilable_regex(pattern)
            ensure_safe_regex(pattern)
        except RegexRejected as e:
            bad.append((source, row_id, pattern, str(e)))

    def _walk(obj, source: str, row_id: int) -> None:
        if isinstance(obj, dict):
            if isinstance(obj.get("regex"), str):
                _check(source, row_id, obj["regex"])
            for v in obj.values():
                _walk(v, source, row_id)
        elif isinstance(obj, list):
            for v in obj:
                _walk(v, source, row_id)

    def _check_matches(row_id: int, match_values: Any, source: str) -> None:
        for value in match_values:
            if not isinstance(value, dict):
                continue
            for cond in value.values():
                if isinstance(cond, dict) and cond.get("operator") == "matches":
                    _check(source, row_id, cond.get("value"))

    for row in api_rows:
        api_id, match_type, path = row[0], row[1], row[2]
        if match_type == "regex":
            _check("api.path", api_id, path)
        elif match_type == "template":
            try:
                validate_template_path(path)
            except ValueError as e:
                bad.append(("api.path(template)", api_id, path, str(e)))
        step_end = 3 + api_step_cnt
        for value in row[3:step_end]:
            _walk(value, "api.steps", api_id)
        _check_matches(api_id, row[step_end:], "api.matches")

    for op_id, rules in op_rows:
        _walk(rules, "bank_operation.capture_rules", op_id)

    for row in example_rows:
        ex_id = row[0]
        step_end = 1 + ex_step_cnt
        for value in row[1:step_end]:
            _walk(value, "example.steps", ex_id)
        _check_matches(ex_id, row[step_end:], "example.matches")

    return bad


async def audit_existing_regexes(session) -> list[tuple[str, int, str, str]]:
    """扫一遍存量里所有**用户写的正则**，返回被安全闸拒绝的清单。

        返回 `[(来源, 行 id, pattern, reason), ...]`；来源是 `api.path` /
        `bank_operation.capture_rules` / `api.steps` / `example.steps` / `matches`。
        **只做静态体检**（AST 解析，不执行正则），每类上限 5000 行（每表仅查 1 次）。
    """
    from sqlalchemy import select

    from app.models.api import Api
    from app.models.bank_operation import BankOperation
    from app.models.example import ApiExample

    match_fields = ("match_headers", "match_query", "match_body", "match_path_params")
    api_step_cols = [getattr(Api, c) for c in ("pre_steps", "post_steps") if hasattr(Api, c)]
    api_match_cols = [getattr(Api, c) for c in match_fields if hasattr(Api, c)]
    ex_step_cols = [
        getattr(ApiExample, c) for c in ("pre_steps", "post_steps") if hasattr(ApiExample, c)
    ]
    ex_match_cols = [getattr(ApiExample, c) for c in match_fields if hasattr(ApiExample, c)]

    api_rows = (
        await session.execute(
            select(Api.id, Api.match_type, Api.path, *api_step_cols, *api_match_cols).limit(5000)
        )
    ).all()
    op_rows = (
        await session.execute(
            select(BankOperation.id, BankOperation.capture_rules).limit(5000)
        )
    ).all()
    example_rows = (
        await session.execute(
            select(ApiExample.id, *ex_step_cols, *ex_match_cols).limit(5000)
        )
    ).all()

    return await asyncio.to_thread(
        _audit_regex_rows_sync,
        api_rows,
        len(api_step_cols),
        op_rows,
        example_rows,
        len(ex_step_cols),
    )


async def _run_startup_regex_audit() -> None:
    try:
        from app.db import SessionLocal

        async with SessionLocal() as _s:
            _bad = await audit_existing_regexes(_s)
        if _bad:
            logger.error(
                "[SECURITY] %d 条存量正则被安全闸标记（静态/编译不通过；运行时会被子进程"
                "硬超时按**不匹配**处理，该接口/条件可能永不命中。需人工改写，"
                "文案里给了改写方向）：",
                len(_bad),
            )
            for _src, _row_id, _pat, _why in _bad[:50]:
                logger.error("  %s #%s %s —— %s", _src, _row_id, _pat, _why)
    except asyncio.CancelledError:
        return
    except Exception as _e:  # noqa: BLE001 —— 体检失败不该拦住启动
        logger.warning(
            "启动期 regex path 安全体检跳过（%s: %s）", type(_e).__name__, _e
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 数据库表结构统一由根目录 simmock_schema.sql 初始化与纯 SQL 脚本演进
    # （Docker 镜像入口与本地 dev-start.sh 均不执行启动期自动建表/迁移）。

    # 写操作确认票据的密钥：多 worker 下必须来自部署配置，否则每个进程
    # 各自 os.urandom(32)，A 签的票在 B 上一张都验不过 —— 确认功能
    # 100% 不可用，而且是**静默**的（用户只看到"确认票据无效或已失效"）。
    # 宁可启动失败也不要静默半坏。Docker 部署由 docker-entrypoint.sh 落
    # /app/data/confirm_secret 解决（与 jwt_secret 同一套逻辑）。

    from app.services import confirm_token as _ct

    workers = _ct.detected_worker_count()
    if workers > 1 and not _ct.secret_is_shared():
        raise RuntimeError(
            f"检测到 {workers} 个 worker，但未设置 SIMMOCK_CONFIRM_SECRET："
            "写操作确认票据的签名密钥会变成每个进程一份随机值，"
            "别的 worker 签发的票一张都验不过（确认功能将完全不可用）。"
            "请设置 SIMMOCK_CONFIRM_SECRET，或让所有副本共享同一个 /app/data "
            "（docker-entrypoint.sh 会自动生成 /app/data/confirm_secret）。"
        )

    # b：收敛上一个进程遗留的中途态任务（running / cancelling / replanning）。
    # 多 worker 部署时每个进程启动都会执行；recover_startup 的每条收敛都是
    # 条件 UPDATE，天然幂等，因此这里不加进程内锁，也不假设单 worker。
    # 数据库暂不可达时只记日志、不阻断启动：下一次启动会再收敛。
    try:
        from app.db import SessionLocal
        from app.services.ai_assistant import observability as _obs
        from app.services.ai_assistant.v2.workflow import (
            recover_startup as _recover_startup,
        )

        async with SessionLocal() as _recovery_session:
            _recovered = await _recover_startup(_recovery_session)
        if any(_recovered.values()):
            logger.info("AI 任务启动收敛完成：%s", _recovered)
            # 计数已在源处（_reclaim_expired_step_leases / effect 扫描）累加，
            # 这里只补一条带全量 stats 的结构化日志，不重复计数。
            _obs.log_event("startup_recovery", **_recovered)
    except Exception as _e:  # noqa: BLE001 —— 收敛失败不得阻断应用启动
        logger.warning(
            "AI 任务启动收敛跳过（%s: %s）", type(_e).__name__, _e,
        )

    # 日志保留自动清理。启动 task 本身不阻塞；多 worker 由 GET_LOCK 互斥。
    from app.services import render_isolated as _render_isolated
    from app.services import scheduler as _scheduler

    await _scheduler.start()
    warmup_cancel = threading.Event()
    warmup_fut: asyncio.Future[None] | None = None
    if os.environ.get("SIMMOCK_RENDER_WARMUP", "1").strip().lower() not in {
        "0", "false", "no", "off",
    }:
        loop = asyncio.get_running_loop()
        warmup_fut = loop.run_in_executor(
            None, _render_isolated.warmup, ("mock", "tool"), warmup_cancel
        )
    regex_audit_task = asyncio.create_task(
        _run_startup_regex_audit(), name="startup_regex_audit"
    )
    try:
        yield
    finally:
        warmup_cancel.set()
        if not regex_audit_task.done():
            regex_audit_task.cancel()
        try:
            await asyncio.wait_for(regex_audit_task, timeout=5.0)
        except BaseException:  # noqa: BLE001
            pass
        await _scheduler.stop()
        from app.services import http_pool as _http_pool

        await _http_pool.close_shared_clients()
        await asyncio.to_thread(_render_isolated.shutdown)
        if warmup_fut is not None and not warmup_fut.cancel():
            try:
                await asyncio.wait_for(warmup_fut, timeout=20.0)
            except BaseException:  # noqa: BLE001
                pass


class RequestBudgetMiddleware:
    """给每个 HTTP 请求开一个正则求值总预算。

        为什么是中间件而不是 FastAPI 依赖：本版本对 async generator 依赖报
        `async_generator object is not iterable`，而 sync 依赖跑在线程池里，
        ContextVar 传不回请求任务。ASGI 中间件与 handler 在同一个任务上下文里。

        原来预算开在 `execute_steps_detailed` 的**每一步**：schema 允许 10 前置 +
        10 后置，20 个互异 op × 4s 实测单次未认证 `/mock` 请求 **86.4s**。
        内层窗口只收紧不放宽（`begin_request_budget` 取 `min`）。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        from app.services.regex_isolated import request_budget

        with request_budget():
            return await self.app(scope, receive, send)


def create_app() -> FastAPI:
    """构造并返回 FastAPI 应用实例。"""
    app = FastAPI(
        title="SimMock",
        version="1.0.0",
        lifespan=lifespan,
        default_response_class=FastJSONResponse,
    )

    # 整个请求共享一个正则求值预算。
    # Starlette 0.38 的 `add_middleware` 是 `insert(0)`，
    # 所以**后 add 的在更外层**；这里第一条 add 反而落在 user middleware 的
    # **最内层**（实测链：UnhandledExceptionMiddleware → SecurityHeaders → BodyLimit →
    # RequestBudget → Exception → Router）。要调整包裹顺序就按"后加在外"改。
    app.add_middleware(RequestBudgetMiddleware)
    _setup_body_limit(app)
    _setup_security_headers(app)
    _setup_cors(app)
    # 项目级 CORS 必须在全局 CORSMiddleware 之外，否则项目 Origin 的
    # 预检会先被全局静态白名单 400 掉，永远到不了这里。
    from app.middleware.project_cors import ProjectCorsMiddleware

    app.add_middleware(ProjectCorsMiddleware)
    app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024, compresslevel=6)

    # Prometheus 指标（/metrics，无 /api 前缀）
    from app.routers import metrics as metrics_router

    app.include_router(metrics_router.router)

    # 管理后台 API：/api/v1/*
    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(users.router, prefix="/api/v1")
    app.include_router(projects.router, prefix="/api/v1")
    app.include_router(members.router, prefix="/api/v1")
    app.include_router(directories.router, prefix="/api/v1")
    app.include_router(apis.router, prefix="/api/v1")
    app.include_router(examples.router, prefix="/api/v1")
    app.include_router(tree.router, prefix="/api/v1")
    app.include_router(logs.router, prefix="/api/v1")
    app.include_router(template_tools.router, prefix="/api/v1")
    app.include_router(port.router, prefix="/api/v1")
    app.include_router(project_tokens.router, prefix="/api/v1")
    app.include_router(search.router, prefix="/api/v1")
    app.include_router(system_settings.router, prefix="/api/v1")
    app.include_router(bank.router, prefix="/api/v1")
    app.include_router(ai_assist.router, prefix="/api/v1")
    app.include_router(ai_assistant.router, prefix="/api/v1")
    app.include_router(ai_images.router, prefix="/api/v1")
    app.include_router(ai_providers.router, prefix="/api/v1")
    app.include_router(comments.router, prefix="/api/v1")
    app.include_router(datasource_presets.router, prefix="/api/v1")
    app.include_router(audit.router, prefix="/api/v1")
    app.include_router(assets.router, prefix="/api/v1")

    # 静态资源（/assets、favicon）必须在 mock 引擎根捕获路由之前注册，
    # 否则 /assets/* 会被 /{project_code}/{sub_path:path} 抢先匹配而 404
    static_dir = _setup_static_assets(app)

    # Mock 引擎：`/mock/{project_code}/{sub_path}` 主前缀（统一 /mock 前缀）
    app.include_router(mock.router)

    # SPA fallback 必须最后注册，兜底前端页面路由（/login、/projects 等）
    if static_dir is not None:
        _setup_spa_fallback(app, static_dir)

    # register_handlers 必须在所有 router / 静态资源 / SPA fallback 注册之后调用：
    # 其内部注册的兜底 HTTP 中间件需处于中间件栈最外层，才能捕获所有未处理异常。
    register_handlers(app)

    # R37 P2：CR/LF 路径会让 Starlette 路由不匹配、绕过 mock 的 write_log；
    # 在路由前拒绝并记 route_reject。放在 metrics 内层，400 仍计入指标。
    from app.middleware.path_guard import PathGuardMiddleware

    app.add_middleware(PathGuardMiddleware)

    # 指标中间件放最外层，确保异常处理器返回的 500 也被计入
    from app.middleware.metrics import MetricsMiddleware

    app.add_middleware(MetricsMiddleware)

    return app


# 模块级 app 对象，uvicorn 通过路径 app.main:app 找到它
app = create_app()

# 全局日志单行化（LogRecord 工厂层转义换行）。幂等，且不依赖 handler
# 何时被添加；放模块级即可覆盖所有请求与后台任务的日志。
from app.log_safe import install_log_hygiene as _install_log_hygiene  # noqa: E402

_install_log_hygiene()
