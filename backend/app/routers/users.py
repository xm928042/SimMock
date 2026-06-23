"""用户路由 - 当前用户信息、修改密码、创建用户。"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user
from app.errors import AppError, ErrorCode
from app.models.user import User
from app.schemas.user import UserRead, UserCreate, PasswordChange
from app.security import hash_password, verify_password

router = APIRouter()


@router.get("/users/me", response_model=UserRead)
async def get_me(current_user: Annotated[User, Depends(get_current_user)]):
    """获取当前登录用户信息。"""
    return current_user


@router.put("/users/me/password", status_code=204)
async def change_password(
    body: PasswordChange,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """修改当前用户密码。"""
    if not verify_password(body.old_password, current_user.password_hash):
        raise AppError(ErrorCode.UNAUTHORIZED, "旧密码错误")

    current_user.password_hash = hash_password(body.new_password)
    await session.commit()
    # 204 No Content，无响应体


@router.post("/users", response_model=UserRead, status_code=201)
async def create_user(
    body: UserCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(get_current_user)],  # 必须已登录才能创建用户
):
    """创建新用户。仅已登录用户可调用。

    V1 简化：没有超级管理员/角色概念，只要能登录就能加人（由你自己控制）。
    """
    # 先看用户名是否已存在
    exists = (
        await session.execute(select(User).where(User.username == body.username))
    ).scalar_one_or_none()
    if exists:
        raise AppError(ErrorCode.CONFLICT, f"用户 {body.username} 已存在")

    new_user = User(
        username=body.username,
        password_hash=hash_password(body.password),
    )
    session.add(new_user)
    await session.commit()
    await session.refresh(new_user)
    return new_user
