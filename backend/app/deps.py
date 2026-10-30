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
from app.security import decode_token_claims
from app.services.audit_writer import write_audit


async def _log_admin_takeover(
    session: AsyncSession, project: Project, user: User
) -> None:
    """R16：admin 旁路写守卫时留痕（谁、何时、哪个项目）。

    注意：audit_writer 不 commit，依赖调用端点提交事务；纯读端点若挂了
    写守卫（如导出），这条接管记录会随请求结束丢失——可接受（读操作低风险）。
    """
    # 自己项目内的操作不算接管
    if project.owner_id == user.id:
        return
    is_member = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == user.id,
            )
        )
    ).scalar_one_or_none() is not None
    if is_member:
        return
    await write_audit(
        session,
        project_id=project.id,
        user=user,
        action="takeover",
        resource_type="project",
        resource_id=project.id,
        resource_name=f"{project.name}（admin 接管写操作）",
        snapshot_before=None,
        snapshot_after=None,
    )


async def get_current_user(
    authorization: str | None = Header(default=None, description="Bearer <token>"),
    session: AsyncSession = Depends(get_session),
) -> User:
    """从 Authorization Header 解析当前登录用户。

    Header 格式：`Authorization: Bearer <jwt_token>`

    Raises:
        AppError(UNAUTHORIZED): Header 缺失/格式错误/token 无效/用户已被删除或禁用/
            会话版本不符（单点登录下被新登录挤下线）
    """
    if not authorization:
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "缺少 Authorization 请求头",
            key="errors.auth.missingHeader",
        )

    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "Authorization 格式应为 'Bearer <token>'",
            key="errors.auth.badScheme",
        )
    token = parts[1].strip()

    claims = decode_token_claims(token)
    if not claims:
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "token 无效或已过期",
            key="errors.auth.invalidToken",
        )
    username = claims.get("sub")
    if not username:
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "token 无效或已过期",
            key="errors.auth.invalidToken",
        )

    result = await session.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if user is None:
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "用户已不存在",
            key="errors.auth.userGone",
        )

    # 禁用即时生效：禁用后已签发的 token 在下次鉴权时失效
    if getattr(user, "is_disabled", False):
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "账号已被禁用",
            key="errors.auth.accountDisabledShort",
        )

    # 单点登录：token 的 sv（缺失按 0）与用户当前 session_version 不符即失效。
    # 开关关闭时登录不自增版本，多头登录天然都相等；打开后每次新登录 +1，
    # 旧 token 在此处被拒。文案刻意中性——不透露"别处登录"，只让前端跳登录页。
    token_sv = claims.get("sv") or 0
    if token_sv != (getattr(user, "session_version", 0) or 0):
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "登录态已失效，请重新登录",
            key="errors.auth.sessionExpired",
        )

    return user


async def require_admin(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """要求当前用户是管理员（is_admin=True）。

    用于「用户管理」类全局操作：列表、创建、重置任意用户密码、删除用户。
    非管理员触发 403，前端拦截器会按 message 弹「需要管理员权限」之类提示。
    """
    if not getattr(current_user, "is_admin", False):
        raise AppError(
            ErrorCode.FORBIDDEN,
            "需要管理员权限",
            key="errors.auth.adminRequired",
        )
    return current_user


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


async def _can_write(session: AsyncSession, project: Project, user_id: int) -> bool:
    """写权限：owner，或 role != viewer 的成员行（REQ-033 viewer 只读）。"""
    if project.owner_id == user_id:
        return True
    row = (
        await session.execute(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    return row is not None and row != "viewer"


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
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"项目 {project_id} 不存在",
            key="errors.project.notFound",
            params={"p1": str(project_id)},
        )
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
    注意：写操作必须用 require_member_strict；公开项目的读权限不包含写权限。
    """
    if getattr(current_user, "is_admin", False):
        return project
    if project.is_public:
        return project
    if await _is_member(session, project, current_user.id):
        return project
    raise AppError(
        ErrorCode.FORBIDDEN,
        "你不是该项目成员",
        key="errors.project.notMember",
    )


async def require_member_strict(
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """写操作守卫：要求当前用户是该项目的 owner / member / 管理员。

    与 require_member 的唯一区别：公开项目不对访客放行。
    所有变更项目配置的接口（新建/修改/删除/排序/导入/还原/转让除外，
    转让与成员管理走 require_owner）都必须挂这个。
    纯诊断类（match-test / 试运行 / AI 辅助）不改配置，继续用 require_member。
    """
    if getattr(current_user, "is_admin", False):
        await _log_admin_takeover(session, project, current_user)
        return project
    if await _can_write(session, project, current_user.id):
        return project
    if project.is_public:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "公开项目仅项目成员可编辑",
            key="errors.project.publicReadOnly",
        )
    raise AppError(
        ErrorCode.FORBIDDEN,
        "你不是该项目成员",
        key="errors.project.notMember",
    )


async def require_project_admin(
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """要求 owner、项目 admin 或全局管理员。

    用于成员管理（加人/改角色/移除）与项目级敏感配置（如 Webhook）；删除项目、转让负责人仍走 require_owner。
    """
    if getattr(current_user, "is_admin", False):
        await _log_admin_takeover(session, project, current_user)
        return project
    if project.owner_id == current_user.id:
        return project
    row = (
        await session.execute(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if row == "admin":
        return project
    raise AppError(
        ErrorCode.FORBIDDEN,
        "仅项目 owner 或管理员可执行此操作",
        key="errors.project.ownerOrAdmin",
    )


async def require_owner(
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """要求当前用户必须是项目 owner。"""
    if getattr(current_user, "is_admin", False):
        await _log_admin_takeover(session, project, current_user)
        return project
    if project.owner_id != current_user.id:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "仅项目 owner 可执行该操作",
            key="errors.project.ownerOnly",
        )
    return project


# ---------------------------------------------------------------------------
# 通用工具：根据"任意 project_id 来源"做 member 校验
#
# require_member 依赖把 project_id 绑定在 URL path 上；
# 但有些资源（目录 / API / Example）有自己的主键，URL 里没有 project_id，
# 处理时需要先按资源 ID 查到关联 project_id 再走权限校验。
# 下面这两个函数就是为这种场景准备的可复用底座。
# ---------------------------------------------------------------------------


async def assert_member(
    session: AsyncSession, project: Project, user: User
) -> Project:
    """断言 user 是 project 的成员；不是则抛 FORBIDDEN。

    与 require_member 行为保持一致：
    - 公开项目对所有登录用户视为成员
    - owner 与 member 表均算成员
    """
    if getattr(user, "is_admin", False):
        return project
    if project.is_public:
        return project
    if await _is_member(session, project, user.id):
        return project
    raise AppError(
        ErrorCode.FORBIDDEN,
        "你不是该项目成员",
        key="errors.project.notMember",
    )


async def assert_member_only(
    session: AsyncSession, project: Project, user: User
) -> Project:
    """只认真实项目成员（含 viewer），公开项目访客不放行。

    调用日志、审计快照等含调用方数据的读接口用它：公开项目允许匿名 mock，
    但不等于把别人的请求头/请求体公开给所有登录用户。
    """
    if getattr(user, "is_admin", False):
        return project
    if await _is_member(session, project, user.id):
        return project
    raise AppError(
        ErrorCode.FORBIDDEN,
        "仅项目成员可查看调用日志",
        key="errors.project.membersOnlyForLogs",
    )


async def require_member_only(
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """依赖版 assert_member_only。"""
    return await assert_member_only(session, project, current_user)


async def assert_owner(
    project: Project, user: User, session: AsyncSession | None = None
) -> Project:
    """断言 user 是 project 的 owner，不是则抛 FORBIDDEN。

    session 可选：给了才记接管审计（纯读校验场景可不传）。
    """
    if getattr(user, "is_admin", False):
        if session is not None:
            await _log_admin_takeover(session, project, user)
        return project
    if project.owner_id != user.id:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "仅项目 owner 可执行该操作",
            key="errors.project.ownerOnly",
        )
    return project


async def can_write_project(
    session: AsyncSession, project: Project, user: User
) -> bool:
    """公共判据：当前用户对该项目是否有写成员身份（viewer 只读、admin 放行）。

    与 ``assert_member_strict`` 共用 ``_can_write``，不另写一份判据
    （审计 I-1：AI 助手在生成前复核角色，判据必须与写入口同源）。
    """
    if getattr(user, "is_admin", False):
        return True
    return await _can_write(session, project, user.id)


async def assert_member_strict(
    session: AsyncSession, project: Project, user: User
) -> Project:
    """assert_member 的写操作版本：公开项目不对访客放行。

    用于 URL 里没有 project_id、需先按资源查到项目再鉴权的写接口。
    """
    if getattr(user, "is_admin", False):
        await _log_admin_takeover(session, project, user)
        return project
    if await _can_write(session, project, user.id):
        return project
    if project.is_public:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "公开项目仅项目成员可编辑",
            key="errors.project.publicReadOnly",
        )
    raise AppError(
        ErrorCode.FORBIDDEN,
        "你不是该项目成员",
        key="errors.project.notMember",
    )


async def load_project_or_404(
    session: AsyncSession, project_id: int
) -> Project:
    """根据 ID 加载 project，找不到则 404。"""
    project = (
        await session.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if project is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"项目 {project_id} 不存在",
            key="errors.project.notFound",
            params={"p1": str(project_id)},
        )
    return project


TOKEN_PREFIX = "smp_"


def _parse_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1]


async def require_token_or_member(
    project: Annotated[Project, Depends(get_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
    authorization: Annotated[str | None, Header(description="Bearer <token>")] = None,
) -> tuple[Project, User | str, set[str]]:
    """JWT 成员（strict 语义）或项目 API Token，二选一通过。

    返回 (project, actor, scopes)：actor 为 User 或 "token:<name>"，
    scopes 为 {"read"} 或 {"read","write"}。调用方按需再验写权限。
    """
    import hashlib

    from app.models.project_token import ProjectApiToken

    raw = _parse_bearer(authorization)
    if raw and raw.startswith(TOKEN_PREFIX):
        digest = hashlib.sha256(raw.encode()).hexdigest()
        tok = (
            await session.execute(
                select(ProjectApiToken).where(
                    ProjectApiToken.project_id == project.id,
                    ProjectApiToken.token_hash == digest,
                )
            )
        ).scalar_one_or_none()
        if tok is None or not tok.is_alive():
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "API Token 无效、已吊销或已过期",
                key="errors.auth.invalidApiToken",
            )
        scopes = {s.strip() for s in (tok.scopes or "read").split(",") if s.strip()}
        return project, f"token:{tok.name}", scopes
    user = await get_current_user(authorization, session)
    await assert_member_strict(session, project, user)
    return project, user, {"read", "write"}


async def require_token_or_reader(
    project: Annotated[Project, Depends(get_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
    authorization: Annotated[str | None, Header(description="Bearer <token>")] = None,
) -> tuple[Project, User | str, set[str]]:
    """JWT 成员（读语义，viewer 可过）或项目 API Token，二选一通过。

    P1-1：导出 / 导入预演是读操作，不该走 strict 写语义。
    返回 (project, actor, scopes)，与 require_token_or_member 同形。
    """
    import hashlib

    from app.models.project_token import ProjectApiToken

    raw = _parse_bearer(authorization)
    if raw and raw.startswith(TOKEN_PREFIX):
        digest = hashlib.sha256(raw.encode()).hexdigest()
        tok = (
            await session.execute(
                select(ProjectApiToken).where(
                    ProjectApiToken.project_id == project.id,
                    ProjectApiToken.token_hash == digest,
                )
            )
        ).scalar_one_or_none()
        if tok is None or not tok.is_alive():
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "API Token 无效、已吊销或已过期",
                key="errors.auth.invalidApiToken",
            )
        scopes = {s.strip() for s in (tok.scopes or "read").split(",") if s.strip()}
        return project, f"token:{tok.name}", scopes
    user = await get_current_user(authorization, session)
    await assert_member(session, project, user)
    return project, user, {"read", "write"}
