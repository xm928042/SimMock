"""用户路由 - 当前用户信息、改密、创建用户、列表 / 管理员重置 / 删除。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_admin
from app.errors import AppError, ErrorCode
from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_usage import AIUsage
from app.models.audit_log import AuditLog
from app.models.comment import Comment
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.example_version import ExampleVersion
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.user import (
    UserRead,
    UserCreate,
    UserUpdate,
    PasswordChange,
    PasswordReset,
    UserBatchRequest,
    BatchFailure,
    UserBatchResult,
)
from app.schemas.common import PaginatedResponse
from app.security import hash_password, verify_password
from app.utils.pagination import MAX_PAGE, page_offset

router = APIRouter()


@router.get("/users/me", response_model=UserRead)
async def get_me(current_user: Annotated[User, Depends(get_current_user)]):
    """获取当前登录用户信息。"""
    return current_user


class PersonalAIConfigRead(BaseModel):
    id: int
    name: str
    model: str
    is_default: bool


class PersonalAIConfigSet(BaseModel):
    config_id: int | None = None


@router.get("/users/me/ai-configs", response_model=list[PersonalAIConfigRead])
async def list_my_ai_configs(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """个人动作可用的系统 AI 配置（管理员标记 allow_personal_use 的行）。"""
    rows = (await session.execute(
        select(AIConfig)
        .where(
            AIConfig.scope == "system",
            AIConfig.allow_personal_use.is_(True),
            AIConfig.is_enabled.is_(True),
        )
        .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()
    default_id = getattr(current_user, "default_ai_config_id", None)
    return [
        PersonalAIConfigRead(
            id=row.id, name=row.name, model=row.model,
            is_default=row.id == default_id,
        )
        for row in rows
    ]


@router.put("/users/me/ai-config", status_code=204)
async def set_my_ai_config(
    body: PersonalAIConfigSet,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """选择个人默认配置；传 null 表示交回「按 priority 取第一份」。"""
    if body.config_id is None:
        current_user.default_ai_config_id = None
        await session.commit()
        return
    row = await session.get(AIConfig, body.config_id)
    if (row is None or row.scope != "system"
            or not row.allow_personal_use or not row.is_enabled):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该 AI 配置未开放个人使用，请联系管理员",
            key="errors.ai.configNotPersonal",
        )
    current_user.default_ai_config_id = body.config_id
    await session.commit()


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
        raise AppError(
            ErrorCode.UNAUTHORIZED,
            "旧密码错误",
            key="errors.user.oldPasswordWrong",
        )

    current_user.password_hash = hash_password(body.new_password)
    current_user.must_change_password = False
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
        raise AppError(
            ErrorCode.CONFLICT,
            f"用户 {body.username} 已存在",
            key="errors.user.exists",
            params={"p1": str(body.username)},
        )

    new_user = User(
        username=body.username,
        display_name=body.display_name,
        is_admin=body.is_admin,
        password_hash=hash_password(body.password),
        must_change_password=True,
    )
    session.add(new_user)
    await session.commit()
    await session.refresh(new_user)
    return new_user


@router.get("/users", response_model=PaginatedResponse[UserRead])
async def list_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[User, Depends(require_admin)],
    q: Annotated[str | None, Query(description="按用户名/姓名模糊搜索")] = None,
    is_admin: Annotated[bool | None, Query(description="按角色筛选：true=管理员，false=普通用户")] = None,
    is_disabled: Annotated[bool | None, Query(description="按状态筛选：true=已禁用，false=正常")] = None,
    page: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
    # 上限 200 = 前端 page-sizes 的最大档（UserManagementView.vue）；同 projects.py
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
):
    """列出用户。仅 admin 可调，按 id 升序分页返回。
    支持 q（用户名/姓名模糊）+ is_admin（角色）+ is_disabled（状态）服务端筛选，替代前端内存过滤。"""
    stmt = select(User)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.username.like(like), User.display_name.like(like)))
    if is_admin is not None:
        stmt = stmt.where(User.is_admin.is_(is_admin))
    if is_disabled is not None:
        stmt = stmt.where(User.is_disabled.is_(is_disabled))

    total = (
        await session.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar_one()
    rows = (
        await session.execute(
            stmt.order_by(User.id.asc())
            .offset(page_offset(page, page_size)).limit(page_size)
        )
    ).scalars().all()
    return PaginatedResponse[UserRead](
        items=list(rows), total=total, page=page, page_size=page_size
    )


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
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"用户 {user_id} 不存在",
            key="errors.user.notFound",
            params={"p1": str(user_id)},
        )

    target.password_hash = hash_password(body.new_password)
    target.must_change_password = True
    await session.commit()


@router.patch("/users/{user_id}", response_model=UserRead)
async def admin_update_user(
    user_id: int,
    body: UserUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """管理员修改用户的基础信息（姓名 / 角色 / 禁用状态）。

    业务规则：
    - 仅 admin 可调
    - 不能把自己「降级」为普通用户（避免一不小心把所有 admin 都拿掉，造成系统失锁）
    - 不能禁用自己（否则当前 token 立刻失效把自己锁在外面）
    - 不能直接禁用管理员：先将其编辑为普通用户（分两步，避免误伤）
    - display_name 接受空字符串「清空」语义；None 表示「不修改」
    """
    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"用户 {user_id} 不存在",
            key="errors.user.notFound",
            params={"p1": str(user_id)},
        )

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
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能取消自己的管理员权限",
                key="errors.user.cannotRevokeOwnAdmin",
            )
        target.is_admin = new_role

    if "is_disabled" in payload and payload["is_disabled"] is not None:
        new_disabled = bool(payload["is_disabled"])
        if target.id == current_user.id and new_disabled:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能禁用当前登录用户",
                key="errors.user.cannotDisableSelf",
            )
        if target.is_admin and new_disabled:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能直接禁用管理员，请先将其设为普通用户",
                key="errors.user.disableAdminFirst",
            )
        target.is_disabled = new_disabled

    await session.commit()
    await session.refresh(target)
    return target


async def _purge_user_references(
    session: AsyncSession, user_id: int, *, transfer_owner_to: int
) -> None:
    """把待删用户名下的引用全部处理掉（单删与批删共用，避免两条路径漂移）。

    生产库（``mockapi_schema.sql``）零外键，DB 不会替我们做 CASCADE / SET NULL，
    所以这里按模型上的 ``ondelete=`` 逐条显式执行，语义与有外键时一致：

    - 项目**保留**并转给 ``transfer_owner_to``（删人不删项目）
    - ``project_members`` / ``ai_config_user_grants``（user_id 与 granted_by 两条）/
      ``datasource_user_grants``：CASCADE → 删行
    - ``ai_conversations``（user_id）：CASCADE → 连同消息删行（全局助手会话
      是私人对话，没有别人会读，留着就是无主数据）
    - ``audit_logs`` / ``comments`` / ``ai_usage`` / ``example_versions.created_by``：
      SET NULL → 置空（审计与版本历史必须比用户活得久）
    """
    owned_ids = [
        pid
        for (pid,) in (
            await session.execute(select(Project.id).where(Project.owner_id == user_id))
        ).all()
    ]
    if owned_ids:
        await session.execute(
            update(Project)
            .where(Project.id.in_(owned_ids))
            .values(owner_id=transfer_owner_to)
        )
    await session.execute(delete(ProjectMember).where(ProjectMember.user_id == user_id))
    await session.execute(
        delete(AIConfigUserGrant).where(
            or_(
                AIConfigUserGrant.user_id == user_id,
                AIConfigUserGrant.granted_by == user_id,
            )
        )
    )
    await session.execute(
        delete(DataSourceUserGrant).where(DataSourceUserGrant.user_id == user_id)
    )
    # 全局助手会话：生产库零外键，先删消息再删会话（与 ON DELETE CASCADE 同义）
    conv_ids = select(AIConversation.id).where(AIConversation.user_id == user_id)
    await session.execute(
        delete(AIMessage).where(AIMessage.conversation_id.in_(conv_ids))
    )
    await session.execute(
        delete(AIConversation).where(AIConversation.user_id == user_id)
    )
    await session.execute(
        update(AuditLog).where(AuditLog.user_id == user_id).values(user_id=None)
    )
    # 评论 / AI 用量：模型声明 user_id 上 ON DELETE SET NULL，生产库零外键
    # 没有兜底，必须显式置空 —— 否则删用户后这些行指向一个不存在的 user_id，
    # 列表里会渲染成"未知用户"。
    await session.execute(
        update(Comment).where(Comment.user_id == user_id).values(user_id=None)
    )
    await session.execute(
        update(AIUsage).where(AIUsage.user_id == user_id).values(user_id=None)
    )
    # 模板版本历史：created_by 是 SET NULL（版本要比创建者活得久）
    await session.execute(
        update(ExampleVersion)
        .where(ExampleVersion.created_by == user_id)
        .values(created_by=None)
    )


@router.delete("/users/{user_id}", status_code=204)
async def delete_user(
    user_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """删除用户。仅 admin 可调；不能删自己。

    不能直接删除管理员：先将其编辑为普通用户（分两步，避免误伤）。
    其名下项目予以保留并转给执行删除的管理员（成员/接口/日志原样不动）；
    其在其它项目里的成员关系删除；存活项目里审计日志的 user_id 置空。
    """
    if user_id == current_user.id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能删除当前登录用户",
            key="errors.user.cannotDeleteSelf",
        )

    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if target is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"用户 {user_id} 不存在",
            key="errors.user.notFound",
            params={"p1": str(user_id)},
        )

    if target.is_admin:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能直接删除管理员，请先将其设为普通用户",
            key="errors.user.deleteAdminFirst",
        )

    # 名下项目保留并转给执行删除的管理员，其余引用按 ondelete= 语义逐条清理
    await _purge_user_references(
        session, user_id, transfer_owner_to=current_user.id
    )
    await session.execute(delete(User).where(User.id == user_id))
    await session.commit()


@router.post("/users/batch", response_model=UserBatchResult)
async def batch_operate_users(
    body: UserBatchRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(require_admin)],
):
    """统一批量操作用户。仅 admin 可调，一次请求处理多个用户。

    逐条规则与单用户接口完全一致（自己/管理员的保护都在）：
    - reset_password：设新密码（强度已在 schema 层校验），自己也允许
    - disable：跳过自己和管理员
    - delete：跳过自己和管理员；名下项目保留并转给操作人
    不存在的 id 记为单条失败。返回成功计数 + 逐条失败原因。
    """
    # 去重保序，避免同一 id 被处理两次
    user_ids = list(dict.fromkeys(body.user_ids))
    failed: list[BatchFailure] = []
    success = 0

    targets = (
        (await session.execute(select(User).where(User.id.in_(user_ids))))
        .scalars()
        .all()
    )
    by_id = {u.id: u for u in targets}
    for uid in user_ids:
        if uid not in by_id:
            failed.append(BatchFailure(user_id=uid, message="用户不存在"))
    found = [by_id[uid] for uid in user_ids if uid in by_id]

    if body.action == "reset_password":
        for target in found:
            target.password_hash = hash_password(body.new_password)
            target.must_change_password = True
            success += 1
    elif body.action == "disable":
        for target in found:
            if target.id == current_user.id:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能禁用当前登录用户",
                    )
                )
            elif target.is_admin:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能直接禁用管理员，请先将其设为普通用户",
                    )
                )
            else:
                target.is_disabled = True
                success += 1
    else:  # delete
        for target in found:
            if target.id == current_user.id:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能删除当前登录用户",
                    )
                )
            elif target.is_admin:
                failed.append(
                    BatchFailure(
                        user_id=target.id,
                        username=target.username,
                        message="不能直接删除管理员，请先将其设为普通用户",
                    )
                )
            else:
                # 与单删路径共用同一套引用清理（见 _purge_user_references）
                await _purge_user_references(
                    session, target.id, transfer_owner_to=current_user.id
                )
                await session.execute(delete(User).where(User.id == target.id))
                success += 1

    await session.commit()
    return UserBatchResult(total=len(user_ids), success=success, failed=failed)
