"""用户路由 - 当前用户信息、改密、创建用户、列表 / 管理员重置 / 删除。"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user
from app.errors import AppError, ErrorCode
from app.models.user import User
from app.schemas.user import UserRead, UserCreate, PasswordChange, PasswordReset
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


@router.get("/users", response_model=list[UserRead])
async def list_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(get_current_user)],
):
    """列出全部用户。V1 用户量不大，不分页，直接按 id 升序返回。

    将来引入 admin 角色时，这里可以加 require_admin；当前阶段任何登录用户都能看。
    """
    rows = (await session.execute(select(User).order_by(User.id.asc()))).scalars().all()
    return rows


@router.put("/users/{user_id}/password", status_code=204)
async def admin_reset_password(
    user_id: int,
    body: PasswordReset,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(get_current_user)],
):
    """管理员重置任意用户密码（不需要旧密码）。

    V1 没有 admin 角色，任何登录用户都能调；当未来引入角色，这里加 require_admin 即可。
    """
    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, f"用户 {user_id} 不存在")

    target.password_hash = hash_password(body.new_password)
    await session.commit()


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(
    user_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """删除用户。

    限制：不能删自己（会把自己锁在外面，且容易误操作）。
    其它系统级保留账号目前没特殊处理 - V1 简化。
    """
    if user_id == current_user.id:
        raise AppError(ErrorCode.BAD_REQUEST, "不能删除当前登录用户")

    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, f"用户 {user_id} 不存在")

    await session.delete(target)
    await session.commit()
