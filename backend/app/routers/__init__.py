"""路由模块聚合。

新加路由模块后在这里 import 一下，并在 main.py 里 include_router。
"""
from app.routers import auth, health, members, projects, users

__all__ = ["auth", "health", "members", "projects", "users"]
