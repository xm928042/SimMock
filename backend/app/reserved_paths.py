"""系统保留路径清单（方案 B）。

Mock 引擎主前缀为 `/mock/{project_code}/{sub_path}`。所有需要判断「这段路径
不能走 mock」的地方都用这份清单，新增前端页面路径只需在此维护一份。
"""

from __future__ import annotations

# 后端顶层保留段：FastAPI 自身路由或反向代理常见路径
API_RESERVED_SEGMENTS: frozenset[str] = frozenset(
    {
        "api",
        "docs",
        "openapi.json",
        "redoc",
    }
)

# 前端 SPA 常见路由段（生产单容器 + 静态文件挂载时会命中）
FRONTEND_RESERVED_SEGMENTS: frozenset[str] = frozenset(
    {
        "login",
        "projects",
        "users",
        "audit",
        "settings",
        "preferences",
        "help",
        "assets",
        "favicon.ico",
        "favicon.svg",
        "index.html",
    }
)

# `mock` 前缀本身也算保留段（避免 project_code == "mock" 冲突）
MOCK_PREFIX_SEGMENT: str = "mock"

# 所有保留段的并集：mock 入口、静态资源、SPA fallback 共用同一份来源
ALL_RESERVED_SEGMENTS: frozenset[str] = (
    API_RESERVED_SEGMENTS | FRONTEND_RESERVED_SEGMENTS | {MOCK_PREFIX_SEGMENT}
)


def first_segment(path: str) -> str:
    """取 path 的第一段（不含前导 `/`）。空路径返回 ""。"""
    if not path:
        return ""
    return path.lstrip("/").split("/", 1)[0]


def is_reserved_first_segment(path: str) -> bool:
    """判断 path 的第一段是否为系统保留段。

    - `/`、`""` 返回 True（视为前端根，不走 mock）
    - `/api/xxx`、`/projects/1`、`/mock/xxx` 均返回 True
    - `/demo/users` 返回 False（普通项目 code）
    """
    if not path or path == "/":
        return True
    return first_segment(path) in ALL_RESERVED_SEGMENTS
