"""FastAPI 应用工厂。

启动方式：
    uvicorn app.main:app --reload

或直接 import app 对象供测试用：
    from app.main import app
"""

from fastapi import FastAPI

from app.errors import register_handlers
from app.routers import (
    apis,
    auth,
    directories,
    examples,
    health,
    logs,
    members,
    mock,
    projects,
    template_tools,
    tree,
    users,
)


def create_app() -> FastAPI:
    """构造并返回 FastAPI 应用实例。

    工厂模式便于在测试或脚本里按需创建多个独立 app。
    所有路由通过 include_router 挂载到 /api/v1 前缀下。
    """
    app = FastAPI(title="MockPlant", version="0.1.0")

    # 注册业务错误统一响应
    register_handlers(app)

    # 挂载路由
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

    # Mock 引擎放最后注册：FastAPI 按注册顺序匹配，确保 /api/v1 优先
    app.include_router(mock.router)

    return app


# 模块级 app 对象，uvicorn 通过路径 app.main:app 找到它
app = create_app()
