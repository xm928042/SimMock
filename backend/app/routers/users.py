"""用户路由 - 当前用户信息、改密、创建用户、列表 / 管理员重置 / 删除。"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_admin
from app.errors import AppError, ErrorCode
from app.models.user import User
from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectMember
from app.schemas.user import (
    UserRead,
    UserCreate,
    UserUpdate,
    PasswordChange,
    PasswordReset,
)
from app.security import hash_password, verify_password
from app.services.cascade import cascade_delete_projects

router = APIRouter()


@router.get("/users/me", response_model=UserRead)
async def get_me(current_user: Annotated[User, Depends(get_current_user)]):
    """获取当前登录用户信息。"""
    return current_user


@router.get("/users/search", response_model=list[UserRead])
async def search_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(get_current_user)],
    q: str = "",
    limit: int = 10,
):
    """按用户名 / 姓名前缀模糊搜索用户。

    场景：项目设置里「添加成员」、未来的其它选人面板，普通用户也要能用，
    所以不挂 require_admin；只暴露 UserRead（id / username / display_name /
    is_admin / created_at），不返回 password_hash。

    参数：
        q     搜索关键词；空串视为"返回前 N 个用户"，便于刚获得焦点时也有建议
        limit 返回上限，默认 10，最大 50
    """
    limit = max(1, min(limit, 50))
    stmt = select(User)
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        # 用户名 / 姓名任一命中即返回；display_name 可为 NULL，OR 不会抛错
        stmt = stmt.where((User.username.like(like)) | (User.display_name.like(like)))
    rows = (
        await session.execute(stmt.order_by(User.id.asc()).limit(limit))
    ).scalars().all()
    return rows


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
    _: Annotated[User, Depends(require_admin)],
):
    """创建新用户。仅 admin 可调。

    可选字段：display_name（姓名 / 显示名）、is_admin（是否管理员）。
    密码强度校验在 schemas/user.py 里统一定义。
    """
    # 先看用户名是否已存在
    exists = (
        await session.execute(select(User).where(User.username == body.username))
    ).scalar_one_or_none()
    if exists:
        raise AppError(ErrorCode.CONFLICT, f"用户 {body.username} 已存在")

    new_user = User(
        username=body.username,
        display_name=body.display_name,
        is_admin=body.is_admin,
        password_hash=hash_password(body.password),
    )
    session.add(new_user)
    await session.commit()
    await session.refresh(new_user)
    return new_user


@router.get("/users", response_model=list[UserRead])
async def list_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(require_admin)],
):
    """列出全部用户。仅 admin 可调；V1 用户量不大，不分页，按 id 升序返回。"""
    rows = (await session.execute(select(User).order_by(User.id.asc()))).scalars().all()
    return rows


@router.put("/users/{user_id}/password", status_code=204)
async def admin_reset_password(
    user_id: int,
    body: PasswordReset,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(require_admin)],
):
    """管理员重置任意用户密码（不需要旧密码）。"""
    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, f"用户 {user_id} 不存在")

    target.password_hash = hash_password(body.new_password)
    await session.commit()


@router.patch("/users/{user_id}", response_model=UserRead)
async def admin_update_user(
    user_id: int,
    body: UserUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """管理员修改用户的基础信息（姓名 / 角色）。

    业务规则：
    - 仅 admin 可调
    - 不能把自己「降级」为普通用户（避免一不小心把所有 admin 都拿掉，造成系统失锁）
    - display_name 接受空字符串「清空」语义；None 表示「不修改」
    """
    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, f"用户 {user_id} 不存在")

    # 通过 model_dump(exclude_unset=True) 区分「未传字段」与「显式传 None」
    payload = body.model_dump(exclude_unset=True)

    if "display_name" in payload:
        # 显式传 null 视为不修改；空字符串/字符串均接受
        new_name = payload["display_name"]
        if new_name is not None:
            target.display_name = new_name or None

    if "is_admin" in payload and payload["is_admin"] is not None:
        new_role = bool(payload["is_admin"])
        if target.id == current_user.id and not new_role:
            raise AppError(ErrorCode.BAD_REQUEST, "不能取消自己的管理员权限")
        target.is_admin = new_role

    await session.commit()
    await session.refresh(target)
    return target


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(
    user_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """删除用户。仅 admin 可调；不能删自己。"""
    if user_id == current_user.id:
        raise AppError(ErrorCode.BAD_REQUEST, "不能删除当前登录用户")

    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, f"用户 {user_id} 不存在")

    # DDL 不建外键，手动级联：先删该用户拥有的项目（含子表），
    # 再删其在其它项目里的成员关系，存活项目里审计日志的 user_id 置空，最后删用户。
    owned_ids = [
        pid for (pid,) in (
            await session.execute(select(Project.id).where(Project.owner_id == user_id))
        ).all()
    ]
    await cascade_delete_projects(session, owned_ids)
    await session.execute(delete(ProjectMember).where(ProjectMember.user_id == user_id))
    await session.execute(
        update(AuditLog).where(AuditLog.user_id == user_id).values(user_id=None)
    )
    await session.execute(delete(User).where(User.id == user_id))
    await session.commit()
