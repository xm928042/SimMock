"""认证路由 - 登录、登出（前端行为）。"""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Body
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.errors import AppError, ErrorCode
from app.models.user import User
from app.schemas.auth import LoginRequest, LoginResponse
from app.security import verify_password, create_access_token

router = APIRouter()

settings = get_settings()


@router.post("/auth/login", response_model=LoginResponse)
async def login(
    req: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """用户登录。验证用户名密码，签发 JWT Token。

    用户不存在或密码错误时统一返回"用户名或密码错误"，避免泄露用户存在性。
    """
    result = await session.execute(select(User).where(User.username == req.username))
    user = result.scalar_one_or_none()

    # 用户不存在或密码不对，给出完全一样的错误消息（避免用户枚举攻击）
    if user is None or not verify_password(req.password, user.password_hash):
        raise AppError(ErrorCode.UNAUTHORIZED, "用户名或密码错误")

    expires_delta = timedelta(minutes=settings.jwt_expires_min)
    access_token = create_access_token(subject=user.username, expires_delta=expires_delta)

    return LoginResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=settings.jwt_expires_min * 60,  # 单位：秒
    )
