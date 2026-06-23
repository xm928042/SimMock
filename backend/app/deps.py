"""FastAPI 依赖注入工具集。

- get_session：每请求一个 DB session（来自 app.db）
- get_current_user：解析 Authorization Header，返回当前登录的 User 对象，无效则 401
- 后续 M1 还会加 require_owner / require_member 这些权限依赖
"""

from fastapi import Depends, Header
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError, ErrorCode
from app.models.user import User
from app.security import decode_access_token


async def get_current_user(
    authorization: str | None = Header(default=None, description="Bearer <token>"),
    session: AsyncSession = Depends(get_session),
) -> User:
    """从 Authorization Header 解析当前登录用户。

    Header 格式：`Authorization: Bearer <jwt_token>`

    Raises:
        AppError(UNAUTHORIZED): Header 缺失/格式错误/token 无效/用户已被删除
    """
    # 1. Header 必须存在
    if not authorization:
        raise AppError(ErrorCode.UNAUTHORIZED, "缺少 Authorization 请求头")

    # 2. 必须以 Bearer 开头
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AppError(ErrorCode.UNAUTHORIZED, "Authorization 格式应为 'Bearer <token>'")
    token = parts[1].strip()

    # 3. 解码 JWT，拿到 username（subject）
    username = decode_access_token(token)
    if not username:
        raise AppError(ErrorCode.UNAUTHORIZED, "token 无效或已过期")

    # 4. 查数据库确认用户仍存在（token 没过期但用户被删的情况）
    result = await session.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if user is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "用户已不存在")

    return user
