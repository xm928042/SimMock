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

from app.config import get_settings
from app.errors import register_handlers
from app.reserved_paths import ALL_RESERVED_SEGMENTS, first_segment
from app.routers import (
    ai_assist,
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
    /mock/* 路径不加平台安全头，保证 Mock 引擎响应保真。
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
            await self.app(scope, receive, send)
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
        allow_headers=["Authorization", "Content-Type", "Accept"],
        expose_headers=["Content-Disposition", "X-Mock-Api-Id", "X-Mock-Example-Id", "X-Mock-Matched-Rule"],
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


async def audit_existing_regex_paths(session) -> list[tuple[int, str, str, str]]:
    """扫一遍存量 `match_type=regex` 的 path，返回被安全闸拒绝的清单。

    返回 `[(api_id, method, path, reason), ...]`。**只做静态体检**（AST 解析，
    不执行正则），单条成本 O(pattern 长度)；上限 5000 条防启动被拖住。
    解析/DB 异常一律由调用方兜住（体检失败不该拦住启动）。
    """
    from sqlalchemy import select

    from app.models.api import Api
    from app.services.regex_guard import RegexRejected, ensure_safe_regex

    rows = (
        await session.execute(
            select(Api.id, Api.method, Api.path)
            .where(Api.match_type == "regex")
            .order_by(Api.id)
            .limit(5000)
        )
    ).all()
    bad: list[tuple[int, str, str, str]] = []
    for api_id, method, path in rows:
        try:
            ensure_safe_regex(path or "")
        except RegexRejected as e:
            bad.append((api_id, method, path or "", str(e)))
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
            _bad = await audit_existing_regex_paths(_s)
        if _bad:
            logger.error(
                "[SECURITY] %d 条 regex path 被安全闸拒绝（存量数据，需人工处理；"
                "这些接口将**永不匹配**）：", len(_bad),
            )
            for _id, _m, _p, _why in _bad[:50]:
                logger.error("  api#%s %s %s —— %s", _id, _m, _p, _why)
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
    yield


def create_app() -> FastAPI:
    """构造并返回 FastAPI 应用实例。"""
    app = FastAPI(title="易摹 SimMock", version="0.1.0", lifespan=lifespan)

    _setup_security_headers(app)
    _setup_cors(app)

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
    app.include_router(ai_providers.router, prefix="/api/v1")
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

    return app


# 模块级 app 对象，uvicorn 通过路径 app.main:app 找到它
app = create_app()
