"""FastAPI 应用工厂。

启动方式：
    uvicorn app.main:app --reload

或直接 import app 对象供测试用：
    from app.main import app

方案 B 关键点：
- Mock 引擎主前缀 `/mock/{project_code}/{sub_path}`，同时保留兼容路由
- 生产单容器模式：MOCKAPI_SERVE_STATIC=true 时挂载前端静态资源 + SPA fallback
- CORS：默认关闭；同源部署零跨域，跨域调试通过 MOCKAPI_CORS_ORIGINS 显式打开
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path


from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.body_limit import BodyLimitMiddleware
from app.config import get_settings
from app.errors import register_handlers
from app.reserved_paths import ALL_RESERVED_SEGMENTS, first_segment
from app.routers import (
    comments,
    ai_assist,
    ai_assistant,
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

    ⚠️ 注册顺序（2026-10-18 对抗审计 P1-6 修正原注释）：
    **必须在 `_setup_security_headers` 之前 add**。Starlette 的 `add_middleware`
    是"后加的更外层"，所以先 add 的 body_limit 反而落在**更内层**。
    实测 `build_middleware_stack()` 的运行时链：

        ServerErrorMiddleware -> _catch_unhandled -> SecurityHeadersMiddleware
          -> BodyLimitMiddleware -> ExceptionMiddleware -> APIRouter

    即 body_limit 是最内层，它的 413 响应**向外穿过** security_headers 才到
    客户端 —— 这才是 413 带着安全头的原因（原注释写成"后加的更外层"
    把因果说反了：下一个人若照它去"修正"顺序，安全头就会丢）。
    同理它也在 CORS 内侧：跨域部署下 413 不带 CORS 头（当前
    `MOCKAPI_CORS_ORIGINS` 默认空、同源部署，未构成现实问题）。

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
        # 请求根本发不出去，会话隔离在跨域下直接不可用（审计实测）。
        allow_headers=[
            "Authorization", "Content-Type", "Accept", "X-Mock-Session",
        ],
        expose_headers=[
        "Content-Disposition", "X-Mock-Api-Id", "X-Mock-Example-Id",
        "X-Mock-Matched-Rule",
        # 第 28 轮 E2：跨域部署时前端读不到未暴露的头 → truncated 恒 false，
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
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    # favicon 单独暴露
    @app.get("/favicon.ico", include_in_schema=False, response_model=None)
    async def _favicon() -> FileResponse | JSONResponse:  # type: ignore[return-value]
        fp = static_dir / "favicon.ico"
        if fp.exists():
            return FileResponse(fp)
        return JSONResponse({"error": "not_found"}, status_code=404)

    # login-bg.svg 单独暴露（登录页背景图）
    @app.get("/login-bg.svg", include_in_schema=False, response_model=None)
    async def _login_bg() -> FileResponse | JSONResponse:  # type: ignore[return-value]
        fp = static_dir / "login-bg.svg"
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
            return FileResponse(index_file) if index_file.exists() else JSONResponse(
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
                return FileResponse(index_file)
        return JSONResponse({"error": "not_found"}, status_code=404)


async def audit_existing_regexes(session) -> list[tuple[str, int, str, str]]:
    """扫一遍存量里所有**用户写的正则**，返回被安全闸拒绝的清单。

    返回 `[(来源, 行 id, pattern, reason), ...]`；来源是 `api.path` /
    `bank_operation.capture_rules` / `api.steps` / `example.steps` / `matches`。
    **只做静态体检**（AST 解析，不执行正则），每类上限 5000 行。
    解析/DB 异常由调用方兜住（体检失败不该拦住启动）。

    ⚠️ 为什么要覆盖 capture_rules 与 matches（第 23 轮）：第 22 轮把 ReDoS 判据换成
    保守的结构规则后，**存量的嵌套写法会在运行时被拒**（capture 报错、matches 永不命中）。
    "误杀要响亮"不能只靠首次命中 —— 升级瞬间就该看到清单。
    """
    from sqlalchemy import select

    from app.models.api import Api
    from app.models.bank_operation import BankOperation
    from app.models.example import ApiExample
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

    # 1) API 的 regex path
    rows = (await session.execute(
        select(Api.id, Api.match_type, Api.path).limit(5000)
    )).all()
    from app.schemas.api import validate_template_path

    for api_id, match_type, path in rows:
        if match_type == "regex":
            _check("api.path", api_id, path)
        elif match_type == "template":
            # ⚠️ template 的相邻参数（`{a}{b}`）同样会让生成的正则指数回溯
            # （第 25 轮 P0-1），但 `_check` 只查 `ensure_safe_regex`，看不见
            # 参数布局。第 26 轮 P3-4：启动体检与保存期判据同口径。
            try:
                validate_template_path(path)
            except ValueError as e:
                bad.append(("api.path(template)", api_id, path, str(e)))

    # 2) 操作 / 步骤里的 capture_rules
    rows = (await session.execute(
        select(BankOperation.id, BankOperation.capture_rules).limit(5000)
    )).all()
    for op_id, rules in rows:
        _walk(rules, "bank_operation.capture_rules", op_id)
    for model, name in ((Api, "api.steps"), (ApiExample, "example.steps")):
        cols = [model.id, model.pre_steps]
        if hasattr(model, "post_steps"):
            cols.append(model.post_steps)
        rows = (await session.execute(select(*cols).limit(5000))).all()
        for row in rows:
            for value in row[1:]:
                _walk(value, name, row[0])

    # 3) matches 条件（match_headers / match_query）
    #    ⚠️ 只有 `ApiExample` 有这两列（`Api` 没有）—— 用 hasattr 防实现漂移。
    for model, name in ((Api, "api.matches"), (ApiExample, "example.matches")):
        fields = [
            f for f in ("match_headers", "match_query", "match_body",
                        "match_path_params")
            if hasattr(model, f)
        ]
        if not fields:
            continue
        rows = (await session.execute(
            select(model.id, *(getattr(model, f) for f in fields)).limit(5000)
        )).all()
        for row in rows:
            row_id = row[0]
            for value in row[1:]:
                if not isinstance(value, dict):
                    continue
                for cond in value.values():
                    if isinstance(cond, dict) and cond.get("operator") == "matches":
                        _check(name, row_id, cond.get("value"))

    return bad


@asynccontextmanager
async def lifespan(app: FastAPI):
    # schema 演进统一走 alembic（**手动**执行：`backend/README.md` 的部署第 4 步
    # `alembic upgrade head`；Docker 镜像的 entrypoint 与本地 dev-start.sh 都不跑它，
    # 见 docker-entrypoint.sh「启动时不再自动迁移」）。
    # 2026-08-29 起移除启动影子迁移：它与 alembic 双轨并存且异常被静默吞掉，
    # 历史上它补过的列全部收敛进 0010 迁移。

    # 写操作确认票据的密钥：多 worker 下必须来自部署配置，否则每个进程
    # 各自 os.urandom(32)，A 签的票在 B 上一张都验不过 —— 确认功能
    # 100% 不可用，而且是**静默**的（用户只看到"确认票据无效或已失效"）。
    # 宁可启动失败也不要静默半坏。Docker 部署由 docker-entrypoint.sh 落
    # /app/data/confirm_secret 解决（与 jwt_secret 同一套逻辑）。
    # ---- 存量 regex path 的安全体检（第 20/21 轮审计）----
    # 运行时闸会拒绝不安全的 regex path（该接口永不匹配），但"首次命中才报"意味着
    # 低频接口可能几周无人发现。启动时扫一遍、打一份**可审计的清单** ——
    # "误杀是响亮的"要真的响亮，而不是等用户发现接口莫名 404。
    try:
        from app.db import SessionLocal

        async with SessionLocal() as _s:
            _bad = await audit_existing_regexes(_s)
        if _bad:
            logger.error(
                "[SECURITY] %d 条存量正则被安全闸标记（静态/编译不通过；运行时会被子进程"
                "硬超时按**不匹配**处理，该接口/条件可能永不命中。需人工改写，"
                "文案里给了改写方向）：", len(_bad),
            )
            for _src, _row_id, _pat, _why in _bad[:50]:
                logger.error("  %s #%s %s —— %s", _src, _row_id, _pat, _why)
    except Exception as _e:  # noqa: BLE001 —— 体检失败不该拦住启动
        logger.warning(
            "启动期 regex path 安全体检跳过（%s: %s）", type(_e).__name__, _e
        )

    from app.services import confirm_token as _ct

    workers = _ct.detected_worker_count()
    if workers > 1 and not _ct.secret_is_shared():
        raise RuntimeError(
            f"检测到 {workers} 个 worker，但未设置 MOCKAPI_CONFIRM_SECRET："
            "写操作确认票据的签名密钥会变成每个进程一份随机值，"
            "别的 worker 签发的票一张都验不过（确认功能将完全不可用）。"
            "请设置 MOCKAPI_CONFIRM_SECRET，或让所有副本共享同一个 /app/data "
            "（docker-entrypoint.sh 会自动生成 /app/data/confirm_secret）。"
        )

    # WP2：日志保留自动清理。启动 task 本身不阻塞；多 worker 由 GET_LOCK 互斥。
    from app.services import scheduler as _scheduler

    await _scheduler.start()
    try:
        yield
    finally:
        await _scheduler.stop()


class RequestBudgetMiddleware:
    """给每个 HTTP 请求开一个正则求值总预算（第 38 轮 P1）。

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
    app = FastAPI(title="易摹 SimMock", version="0.1.0", lifespan=lifespan)

    # 整个请求共享一个正则求值预算（第 38 轮 P1）。
    # ⚠️ 第 39 轮 P3-5：Starlette 0.38 的 `add_middleware` 是 `insert(0)`，
    # 所以**后 add 的在更外层**；这里第一条 add 反而落在 user middleware 的
    # **最内层**（实测链：BaseHTTPMiddleware → SecurityHeaders → BodyLimit →
    # RequestBudget → Exception → Router）。要调整包裹顺序就按"后加在外"改。
    app.add_middleware(RequestBudgetMiddleware)
    _setup_body_limit(app)
    _setup_security_headers(app)
    _setup_cors(app)
    # WP3：项目级 CORS 必须在全局 CORSMiddleware 之外，否则项目 Origin 的
    # 预检会先被全局静态白名单 400 掉，永远到不了这里。
    from app.middleware.project_cors import ProjectCorsMiddleware

    app.add_middleware(ProjectCorsMiddleware)

    # WP5：Prometheus 指标（/metrics，无 /api 前缀）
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

    # WP5：指标中间件放最外层，确保异常处理器返回的 500 也被计入
    from app.middleware.metrics import MetricsMiddleware

    app.add_middleware(MetricsMiddleware)

    return app


# 模块级 app 对象，uvicorn 通过路径 app.main:app 找到它
app = create_app()

# 第 53 轮：全局日志单行化（LogRecord 工厂层转义换行）。幂等，且不依赖 handler
# 何时被添加；放模块级即可覆盖所有请求与后台任务的日志。
from app.log_safe import install_log_hygiene as _install_log_hygiene  # noqa: E402

_install_log_hygiene()
