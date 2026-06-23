"""FastAPI 依赖注入工具集。

提供：
- get_session：每请求一个 DB session（来自 app.db.get_session）
- get_current_user：解析 Authorization Header，返回当前登录的 User
- get_project / require_member / require_owner：项目级权限依赖
"""

from typing import Annotated

from fastapi import Depends, Header, Path
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError, ErrorCode
from app.models.project import Project, ProjectMember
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
    if not authorization:
        raise AppError(ErrorCode.UNAUTHORIZED, "缺少 Authorization 请求头")

    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AppError(ErrorCode.UNAUTHORIZED, "Authorization 格式应为 'Bearer <token>'")
    token = parts[1].strip()

    username = decode_access_token(token)
    if not username:
        raise AppError(ErrorCode.UNAUTHORIZED, "token 无效或已过期")

    result = await session.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if user is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "用户已不存在")

    return user


async def _is_member(session: AsyncSession, project: Project, user_id: int) -> bool:
    """内部工具：判断 user_id 是否是 project 的成员（owner 或 member）。"""
    if project.owner_id == user_id:
        return True
    row = await session.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == user_id,
        )
    )
    return row.scalar_one_or_none() is not None


async def get_project(
    project_id: Annotated[int, Path(description="项目 ID")],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """根据 URL 中的 project_id 加载项目对象。

    Raises:
        AppError(NOT_FOUND): 项目不存在
    """
    project = (
        await session.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if project is None:
        raise AppError(ErrorCode.NOT_FOUND, f"项目 {project_id} 不存在")
    return project


async def require_member(
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """要求当前用户是该项目的 owner 或 member。

    用法：
        @router.get("/projects/{project_id}/something")
        async def x(project: Annotated[Project, Depends(require_member)]):
            ...

    公开项目（is_public=True）对所有登录用户视为有读权限，所以也通过。
    注意：写操作必须用 require_member 之外再校验"非只读"，目前 V1 简化为
    member 即可写；如果项目是 public 但请求是写操作，应改用 require_member_strict
    （V2 添加）。这里先保证 member/owner/public 都能进。
    """
    if project.is_public:
        return project
    if await _is_member(session, project, current_user.id):
        return project
    raise AppError(ErrorCode.FORBIDDEN, "你不是该项目成员")


async def require_owner(
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Project:
    """要求当前用户必须是项目 owner。"""
    if project.owner_id != current_user.id:
        raise AppError(ErrorCode.FORBIDDEN, "仅项目 owner 可执行该操作")
    return project
