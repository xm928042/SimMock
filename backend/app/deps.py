"""FastAPI 依赖注入工具集。

提供：
- get_session：每请求一个 DB session（来自 app.db.get_session）
- get_current_user：解析 Authorization Header，返回当前登录的 User
- get_project / require_member / require_owner：项目级权限依赖
"""

from typing import Annotated, Awaitable, Callable, Literal

from fastapi import Depends, Header, Path, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError, ErrorCode
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import decode_token_claims
from app.services.audit_writer import write_audit
from app.services.project_locks import (
    lock_project_exclusive,
    lock_project_shared,
    project_gone_error,
)

#: 只读 HTTP 方法：管理类守卫挂在这些方法上时不取项目排他锁。
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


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


async def _write_denied(
    session: AsyncSession, project: Project, user_id: int,
    *, current: bool = False,
) -> AppError:
    """写权限不足时的拒绝错误（require_member_strict / assert_member_strict 共用）。

    viewer（role='viewer'，界面角色名“访客”）是项目成员但没有写权限：
    不能再报“你不是该项目成员”（事实错误），也不能把用户引向“申请加入”
    （站内没有申请入口）。正确动作是请负责人/项目管理员把角色设为成员。
    """
    if await _is_member(session, project, user_id, current=current):
        return AppError(
            ErrorCode.FORBIDDEN,
            "你当前是只读访客，无权执行该操作；请联系项目负责人或项目管理员调整你的权限",
            key="errors.project.viewerReadOnly",
        )
    if project.is_public:
        return AppError(
            ErrorCode.FORBIDDEN,
            "公开项目仅项目成员可编辑",
            key="errors.project.publicReadOnly",
        )
    return AppError(
        ErrorCode.FORBIDDEN,
        "你不是该项目成员",
        key="errors.project.notMember",
    )


async def _is_member(
    session: AsyncSession, project: Project, user_id: int,
    *, current: bool = False,
) -> bool:
    """内部工具：判断 user_id 是否是 project 的成员（owner 或 member）。

        ``current=True`` 用 ``FOR SHARE`` 当前读，供已持 Project 锁的守卫在锁后
        复核成员身份。
    """
    if project.owner_id == user_id:
        return True
    stmt = select(ProjectMember.id).where(
        ProjectMember.project_id == project.id,
        ProjectMember.user_id == user_id,
    )
    if current:
        stmt = stmt.with_for_update(read=True)
    row = await session.execute(stmt)
    return row.scalar_one_or_none() is not None


async def lock_user_current(session: AsyncSession, user: User) -> User | None:
    """取 Project 锁之后刷新请求身份（``is_admin`` / ``is_disabled``）。

        ``get_current_user`` 在请求开始时普通读 User；等待 Project 锁期间管理员
        可能被降权/禁用。等待锁前的一致读快照看不到这些提交，必须当前读
        。返回 None 表示用户已被删除或已被禁用，调用方应拒绝。
        锁序约定：Project 锁 → User 行 ``FOR SHARE``。

        **唯一入口纪律**：`tests/test_auth_lock_guard.py` 只允许本模块引用
        `lock_user_current`；其它模块一律用 ``refresh_actor_current`` 或
        ``lock_project_and_refresh_actor``。
    """
    fresh = (await session.execute(
        select(User)
        .where(User.id == user.id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if fresh is None or getattr(fresh, "is_disabled", False):
        return None
    return fresh


async def refresh_actor_current(
    session: AsyncSession, user: User,
) -> User | None:
    """持锁后刷新请求身份（对外唯一入口）；None 表示用户已删除或已禁用。

    调用方负责保证：本函数在取到 Project 锁之后调用（无项目归属的
    全局操作除外——那时没有项目锁可持，刷新本身仍是当前读）。
    """
    return await lock_user_current(session, user)


async def lock_project_and_refresh_actor(
    session: AsyncSession, project_id: int, user: User, *,
    exclusive: bool = False,
) -> User | None:
    """单项目写入口的「取锁 + 刷新身份」组合；项目已删抛 404。

    ``exclusive=True`` 用于非只读方法（X），否则共享锁（S）。返回 None
    表示用户已被删除或已禁用，调用方应拒绝。重复取同模式锁幂等；已持 X 时再调用
    ``exclusive=True`` 不会升级（只有 S→X 才需要显式升级，本函数不用于该场景）。
    """
    lock = lock_project_exclusive if exclusive else lock_project_shared
    if not await lock(session, project_id):
        raise project_gone_error(project_id)
    return await refresh_actor_current(session, user)


async def _can_write(
    session: AsyncSession, project: Project, user_id: int,
    *, current: bool = False,
) -> bool:
    """写权限：owner，或 role != viewer 的成员行。

        ``current=True`` 用 ``FOR SHARE`` 当前读：写守卫在取到 Project 锁之后
        必须看到锁生效那一刻的成员状态。等待锁之前事务的一致读快照可能更旧，
        普通 SELECT 会把等待期间已提交的移除/降级读回来。
        只读调用方（AI 预判、数据银行脱敏）保持普通读，不引入锁。
    """
    if project.owner_id == user_id:
        return True
    stmt = select(ProjectMember.role).where(
        ProjectMember.project_id == project.id,
        ProjectMember.user_id == user_id,
    )
    if current:
        stmt = stmt.with_for_update(read=True)
    row = (await session.execute(stmt)).scalar_one_or_none()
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

        写守卫同时取项目行共享锁：项目删除方的排他锁与它互斥，保证删除采集
        子项后不会再有新子行提交。
        纯诊断类（match-test / 试运行 / AI 辅助）不改配置，继续用 require_member。
    """
    # 锁后刷新身份：等待期间管理员可能被降权，
    # 成员可能被移除。当前读是唯一能看到等待期间提交的方式。
    current_user = await lock_project_and_refresh_actor(
        session, project.id, current_user)
    if current_user is None:
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "用户已不存在",
            key="errors.auth.userGone",
        )
    if getattr(current_user, "is_admin", False):
        await _log_admin_takeover(session, project, current_user)
        return project
    if await _can_write(session, project, current_user.id, current=True):
        return project
    raise await _write_denied(
        session, project, current_user.id, current=True)


async def require_writable_member_readonly(
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """只读接口的可写成员守卫（不取 Project/User/Member 行锁，不放行 viewer/公开访客）。"""
    if getattr(current_user, "is_admin", False):
        return project
    if await _can_write(session, project, current_user.id, current=False):
        return project
    raise await _write_denied(
        session, project, current_user.id, current=False)


async def require_project_admin(
    request: Request,
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """要求 owner、项目 admin 或全局管理员。

    用于成员管理（加人/改角色/移除）与项目级敏感配置（如 Webhook）；删除项目、转让负责人仍走 require_owner。
    非只读方法先取项目行排他锁（与写守卫的共享锁互斥），再写子行/项目行。
    """
    is_safe = request.method in _SAFE_METHODS
    if not is_safe:
        # 锁后刷新全局管理员身份。
        current_user = await lock_project_and_refresh_actor(
            session, project.id, current_user, exclusive=True)
        if current_user is None:
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "用户已不存在",
                key="errors.auth.userGone",
            )
    if getattr(current_user, "is_admin", False):
        await _log_admin_takeover(session, project, current_user)
        return project
    if project.owner_id == current_user.id:
        return project
    # 非只读方法已持 Project X，角色必须当前读：等待锁前的一致读快照
    # 可能早于等待期间提交的降级/移除。
    stmt = select(ProjectMember.role).where(
        ProjectMember.project_id == project.id,
        ProjectMember.user_id == current_user.id,
    )
    if not is_safe:
        stmt = stmt.with_for_update(read=True)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row == "admin":
        return project
    raise AppError(
        ErrorCode.FORBIDDEN,
        "仅项目 owner 或管理员可执行此操作",
        key="errors.project.ownerOrAdmin",
    )


async def require_owner(
    request: Request,
    project: Annotated[Project, Depends(get_project)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """要求当前用户必须是项目 owner。非只读方法先取项目行排他锁。"""
    is_safe = request.method in _SAFE_METHODS
    # 先取 X 再判 owner/管理员：转让或降权可能在等待期间提交；先判后锁会让
    # 旧身份在变更提交后继续执行。
    if not is_safe:
        current_user = await lock_project_and_refresh_actor(
            session, project.id, current_user, exclusive=True)
        if current_user is None:
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "用户已不存在",
                key="errors.auth.userGone",
            )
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


async def assert_member(
    session: AsyncSession, project: Project, user: User,
    *, current: bool = False,
) -> Project:
    """断言 user 是 project 的成员；不是则抛 FORBIDDEN。

        与 require_member 行为保持一致：
        公开项目对所有登录用户视为成员
        owner 与 member 表均算成员

        ``current=True`` 供已持 Project 锁的读入口（导出/导入预演）使用：先当前读
        刷新 ``is_admin``，再当前读成员行。
    """
    if current:
        user = await refresh_actor_current(session, user)
        if user is None:
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "用户已不存在",
                key="errors.auth.userGone",
            )
    if getattr(user, "is_admin", False):
        return project
    if project.is_public:
        return project
    if await _is_member(session, project, user.id, current=current):
        return project
    raise AppError(
        ErrorCode.FORBIDDEN,
        "你不是该项目成员",
        key="errors.project.notMember",
    )


# member-only 允许的域。每个域的 (文案, 错误键) 必须是写在 raise 处的字面量：
# 守卫 test_error_keys 只认 `raise AppError(..., key="字符串常量")`，把 key 当参数
# 透传会打破全仓守卫。
MemberOnlyDomain = Literal["logs", "bank", "assets"]


async def assert_member_only(
    session: AsyncSession, project: Project, user: User,
    *, domain: MemberOnlyDomain = "logs",
) -> Project:
    """只认真实项目成员（含 viewer），公开项目访客不放行。

        调用日志、快照、数据银行等含调用方/凭证数据的读接口用它：
        公开项目允许匿名 mock，但不等于把别人的请求头/请求体/密钥配置
        公开给所有登录用户。

        文案按域选择：logs 域「调用日志」，bank 域「数据银行」，
        assets 域「资源库」。否则访客在详情页被拒的是银行请求、弹的却是日志文案
        。判据只有这一份，域只决定拒绝文案。
    """
    if getattr(user, "is_admin", False):
        return project
    if await _is_member(session, project, user.id):
        return project
    if domain == "assets":
        raise AppError(
            ErrorCode.FORBIDDEN,
            "仅项目成员可查看资源库",
            key="errors.project.membersOnlyForAssets",
        )
    if domain == "bank":
        raise AppError(
            ErrorCode.FORBIDDEN,
            "仅项目成员可查看数据银行",
            key="errors.project.membersOnlyForBank",
        )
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
    """依赖版 assert_member_only（logs 域文案）。"""
    return await assert_member_only(session, project, current_user)


def member_only_dep(
    *, domain: MemberOnlyDomain
) -> Callable[..., Awaitable[Project]]:
    """生成指定域的 require_member_only 依赖（FastAPI Depends 工厂）。

    bank 等非日志域用它选自己的文案；闭包转发给 assert_member_only。
    返回的是 FastAPI 依赖函数（参数由框架按 Annotated Depends 注入，
    故用 Callable[..., ...] 而不是逐参标注）。
    """
    async def _dep(
        project: Annotated[Project, Depends(get_project)],
        current_user: Annotated[User, Depends(get_current_user)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> Project:
        return await assert_member_only(
            session, project, current_user, domain=domain,
        )
    return _dep


async def can_write_project(
    session: AsyncSession, project: Project, user: User,
    *, current: bool = False,
) -> bool:
    """公共判据：当前用户对该项目是否有写成员身份（viewer 只读、admin 放行）。

        与 ``assert_member_strict`` 共用 ``_can_write``，不另写一份判据

        ``current=True`` 供「已取 Project 锁」的写路径使用：等待锁期间提交的
        成员移除/降级必须此刻可见。读路径保持普通读。
    """
    if getattr(user, "is_admin", False):
        return True
    return await _can_write(session, project, user.id, current=current)


async def assert_member_strict(
    session: AsyncSession, project: Project, user: User, *, fence: bool = True
) -> Project:
    """写成员断言（strict 语义，公开项目访客不放行）。

        进入写入口，与 ``require_member_strict`` 同判据。``fence=True`` 时：
        先取 Project S，锁后当前读刷新身份与成员——等待期间提交的移除/降级/
        降权不得凭旧快照继续执行。
        删除路径才传 ``fence=False``（同一事务先 S 后 X，两个删除方并发会成环）。
    """
    if fence:
        if not await lock_project_shared(session, project.id):
            raise project_gone_error(project.id)
        user = await refresh_actor_current(session, user)
        if user is None:
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "用户已不存在",
                key="errors.auth.userGone",
            )
    if getattr(user, "is_admin", False):
        await _log_admin_takeover(session, project, user)
        return project
    if await _can_write(session, project, user.id, current=fence):
        return project
    raise await _write_denied(session, project, user.id, current=fence)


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


async def _resolve_project_actor(
    session: AsyncSession, project: Project, authorization: str | None,
    *, write: bool,
) -> tuple[Project, User | str, set[str]]:
    """两个 token 守卫的唯一实现（write 只切换 JWT 分支的成员判据）。

        先取 Project S 再校验身份：Token 吊销（``require_project_admin`` 持 X）
        或成员移除若在等待锁期间提交，锁后必须当前读才能看到。
        不能只依赖 handler 里的栅栏——身份校验本身会读 Token/成员行。
    """
    import hashlib

    from app.models.project_token import ProjectApiToken

    if not await lock_project_shared(session, project.id):
        raise project_gone_error(project.id)
    raw = _parse_bearer(authorization)
    if raw and raw.startswith(TOKEN_PREFIX):
        digest = hashlib.sha256(raw.encode()).hexdigest()
        tok = (
            await session.execute(
                select(ProjectApiToken).where(
                    ProjectApiToken.project_id == project.id,
                    ProjectApiToken.token_hash == digest,
                ).with_for_update(read=True)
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
    if write:
        await assert_member_strict(session, project, user)
    else:
        await assert_member(session, project, user, current=True)
    return project, user, {"read", "write"}


async def require_token_or_member(
    project: Annotated[Project, Depends(get_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
    authorization: Annotated[str | None, Header(description="Bearer <token>")] = None,
) -> tuple[Project, User | str, set[str]]:
    """JWT 成员（strict 语义）或项目 API Token，二选一通过。

    返回 (project, actor, scopes)：actor 为 User 或 "token:<name>"，
    scopes 为 {"read"} 或 {"read","write"}。调用方按需再验写权限。
    """
    return await _resolve_project_actor(
        session, project, authorization, write=True,
    )


async def require_token_or_reader(
    project: Annotated[Project, Depends(get_project)],
    session: Annotated[AsyncSession, Depends(get_session)],
    authorization: Annotated[str | None, Header(description="Bearer <token>")] = None,
) -> tuple[Project, User | str, set[str]]:
    """JWT 成员（读语义，viewer 可过）或项目 API Token，二选一通过。

    P1-1：导出 / 导入预演是读操作，不该走 strict 写语义。
    返回 (project, actor, scopes)，与 require_token_or_member 同形。
    """
    return await _resolve_project_actor(
        session, project, authorization, write=False,
    )
