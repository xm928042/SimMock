"""认证路由 - 登录、登出（前端行为）。"""

import asyncio
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.errors import AppError, ErrorCode
from app.models.audit_log import AuditLog
from app.models.user import User
from app.crypto import public_key_info
from app.schemas.auth import LoginRequest, LoginResponse, PubKeyResponse
from app.ratelimit import login_rate_limit
from app.security import verify_password, create_access_token

router = APIRouter()

settings = get_settings()


@router.post("/auth/login", response_model=LoginResponse)
async def login(
    req: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[None, Depends(login_rate_limit)],
):
    """用户登录。验证用户名密码，签发 JWT Token。

    用户不存在或密码错误时统一返回"用户名或密码错误"，避免泄露用户存在性。
    """
    result = await session.execute(select(User).where(User.username == req.username))
    user = result.scalar_one_or_none()

    # 用户不存在或密码不对，给出完全一样的错误消息（避免用户枚举攻击）
    if user is None or not await asyncio.to_thread(
        verify_password, req.password, user.password_hash
    ):
        # 登录失败（暴力破解可感知）；写库失败不挡登录主流程
        try:
            session.add(
                AuditLog(
                    project_id=None,
                    user_id=user.id if user else None,
                    username=req.username[:50],
                    action="login_failed",
                    resource_type="user",
                    resource_id=user.id if user else None,
                    resource_name=req.username[:200],
                    snapshot_before=None,
                    snapshot_after=None,
                )
            )
            await session.commit()
        except Exception:
            await session.rollback()
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "用户名或密码错误",
            key="errors.auth.badCredentials",
        )

    # 被禁用的账号明确拒绝（用户名密码对了才走到这里，不存在枚举问题）
    if getattr(user, "is_disabled", False):
        raise AppError(
            ErrorCode.FORBIDDEN,
            "账号已被禁用，请联系管理员",
            key="errors.auth.accountDisabled",
        )

    # 登录有效期：管理员在「系统设置」页保存后优先于环境变量（下次登录起生效）
    from app.services.system_settings import get_bool_setting, get_int_setting

    expires_min = await get_int_setting(session, "jwt_expires_min", settings.jwt_expires_min)
    expires_delta = timedelta(minutes=expires_min)

    # 单点登录：开启时每次登录 +1 会话版本，之前签发的 token 在鉴权时版本
    # 不符即失效（挤下线）。关闭则不动，多处登录互不影响。
    # 用原子 UPDATE 而不是 Python 侧读-改-写：两次并发登录都读到旧值再各自 +1
    # 会写成同一个版本号，谁都没被踢——特性恰在竞态下静默失效。
    single_session = await get_bool_setting(session, "single_session", False)
    if single_session:
        # F-2：在 FOR UPDATE 行锁内计算并持久化新版本，直接用 new_sv 签发 JWT，
        # 避免 commit() 释放行锁后 refresh(user) 读到后续并发登录推进后的版本号。
        locked_user = (
            await session.execute(
                select(User)
                .where(User.id == user.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        new_sv = (locked_user.session_version or 0) + 1
        locked_user.session_version = new_sv
        await session.commit()
    else:
        new_sv = user.session_version or 0

    access_token = create_access_token(
        subject=user.username,
        expires_delta=expires_delta,
        session_version=new_sv,
    )

    return LoginResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=expires_min * 60,  # 单位：秒
        must_change_password=bool(getattr(user, "must_change_password", False)),
        locale=getattr(user, "locale", None),
    )


@router.get("/auth/pubkey", response_model=PubKeyResponse)
async def pubkey():
    """返回 RSA 公钥，供前端加密登录 / 改密等敏感字段。

    无需鉴权。公钥进程内生成，重启即换。
    """
    return public_key_info()
