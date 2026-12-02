"""项目成员管理路由 - 列出/添加/移除成员。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_member, require_owner, require_project_admin
from app.errors import AppError, ErrorCode
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.project import (
    MemberAdd,
    MemberBatchAdd,
    MemberBatchFailure,
    MemberBatchRemove,
    MemberBatchRemoveFailure,
    MemberBatchRemoveResult,
    MemberBatchResult,
    MemberRoleUpdate,
    OwnerTransfer,
    ProjectMemberRead,
)
from app.schemas.user import UserRead
from app.services.audit_writer import write_audit

router = APIRouter()


@router.get(
    "/projects/{project_id}/members",
    response_model=list[ProjectMemberRead],
)
async def list_members(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """获取项目成员列表。需要是成员才能看。

    返回值包含 owner（人为合成一条记录） + project_members 表里的所有 member。
    """
    # owner 拼一条
    owner = (
        await session.execute(select(User).where(User.id == project.owner_id))
    ).scalar_one()
    owner_entry = ProjectMemberRead(
        user_id=owner.id,
        username=owner.username,
        display_name=owner.display_name,
        role="owner",
        joined_at=project.created_at,  # owner 的加入时间视作项目创建时间
    )

    # 普通成员 JOIN users 拿用户名
    rows = (
        await session.execute(
            select(ProjectMember, User)
            .join(User, ProjectMember.user_id == User.id)
            .where(ProjectMember.project_id == project.id)
            .order_by(ProjectMember.joined_at.asc())
        )
    ).all()

    members = [
        ProjectMemberRead(
            user_id=u.id,
            username=u.username,
            display_name=u.display_name,
            role=m.role,
            joined_at=m.joined_at,
        )
        for m, u in rows
    ]
    return [owner_entry] + members


@router.get(
    "/projects/{project_id}/member-candidates",
    response_model=PaginatedResponse[UserRead],
)
async def list_member_candidates(
    project: Annotated[Project, Depends(require_project_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
    q: Annotated[str | None, Query(description="按用户名/昵称模糊搜索")] = None,
    limit: Annotated[int, Query(ge=1, le=50, description="返回上限")] = 50,
):
    """添加成员弹窗的候选名单：排除 owner 与已在项目里的成员。

    前端只展示这里返回的人，从根上避免把已加入成员再次列进候选。
    权限与添加成员同口径（require_project_admin）：能看候选的人才能加人。
    """
    member_ids = select(ProjectMember.user_id).where(
        ProjectMember.project_id == project.id
    )
    stmt = select(User).where(
        User.id != project.owner_id,
        User.id.not_in(member_ids),
    )
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.username.like(like), User.display_name.like(like)))
    total = (
        await session.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar_one()
    rows = (
        await session.execute(stmt.order_by(User.id.asc()).limit(limit))
    ).scalars().all()
    return PaginatedResponse[UserRead](
        items=list(rows), total=total, page=1, page_size=limit
    )


@router.post(
    "/projects/{project_id}/members",
    response_model=ProjectMemberRead,
    status_code=201,
)
async def add_member(
    body: MemberAdd,
    project: Annotated[Project, Depends(require_project_admin)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """添加成员。owner 或项目 admin 可调用。"""
    target_user = (
        await session.execute(select(User).where(User.username == body.username))
    ).scalar_one_or_none()
    if target_user is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"用户 {body.username} 不存在",
            key="errors.user.notFound",
            params={"p1": str(body.username)},
        )

    # 不允许把自己（owner）再加为 member
    if target_user.id == project.owner_id:
        raise AppError(
            ErrorCode.CONFLICT,
            "owner 不可重复添加为成员",
            key="errors.member.ownerAlreadyMember",
        )

    # 检查是否已经是成员
    exists = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == target_user.id,
            )
        )
    ).scalar_one_or_none()
    if exists:
        raise AppError(
            ErrorCode.CONFLICT,
            f"用户 {body.username} 已经是项目成员",
            key="errors.member.alreadyMember",
            params={"p1": str(body.username)},
        )

    member = ProjectMember(
        project_id=project.id,
        user_id=target_user.id,
        role=body.role if body.role in ("member", "viewer", "admin") else "member",
    )
    session.add(member)
    await session.flush()
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="create",
        resource_type="member",
        resource_id=target_user.id,
        resource_name=target_user.username,
        snapshot_before=None,
        snapshot_after={"username": target_user.username, "role": member.role},
    )
    await session.commit()
    await session.refresh(member)

    return ProjectMemberRead(
        user_id=target_user.id,
        username=target_user.username,
        display_name=target_user.display_name,
        role=member.role,
        joined_at=member.joined_at,
    )


@router.post(
    "/projects/{project_id}/members/batch",
    response_model=MemberBatchResult,
)
async def batch_add_members(
    body: MemberBatchAdd,
    project: Annotated[Project, Depends(require_project_admin)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """批量添加成员（换行/逗号分隔，一行一个用户名）。

        逐行返回成功/失败，单行失败不影响其他行；整体一次提交。
    """
    names: list[str] = []
    for raw in body.usernames or []:
        for part in str(raw).replace(",", "\n").split("\n"):
            name = part.strip()
            if name and name not in names:
                names.append(name)
    if len(names) > 50:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "单次最多操作 50 个成员",
            key="errors.member.batchTooLarge",
        )

    added: list[str] = []
    failed: list[MemberBatchFailure] = []
    for name in names:
        target = (
            await session.execute(select(User).where(User.username == name))
        ).scalar_one_or_none()
        if target is None:
            failed.append(
                MemberBatchFailure(
                    username=name, message="用户不存在", reason="not_found"
                )
            )
            continue
        if target.id == project.owner_id:
            failed.append(
                MemberBatchFailure(
                    username=name, message="owner 无需添加", reason="owner"
                )
            )
            continue
        exists = (
            await session.execute(
                select(ProjectMember).where(
                    ProjectMember.project_id == project.id,
                    ProjectMember.user_id == target.id,
                )
            )
        ).scalar_one_or_none()
        if exists:
            failed.append(
                MemberBatchFailure(
                    username=name, message="已是成员", reason="already_member"
                )
            )
            continue
        session.add(ProjectMember(project_id=project.id, user_id=target.id, role="member"))
        added.append(name)
    if added:
        await write_audit(
            session,
            project_id=project.id,
            user=current_user,
            action="create",
            resource_type="member",
            resource_id=None,
            resource_name=f"批量添加 {len(added)} 人",
            snapshot_before=None,
            snapshot_after={"usernames": added},
        )
    await session.commit()
    return MemberBatchResult(added=added, failed=failed)


@router.post(
    "/projects/{project_id}/members/batch-remove",
    response_model=MemberBatchRemoveResult,
)
async def batch_remove_members(
    body: MemberBatchRemove,
    project: Annotated[Project, Depends(require_project_admin)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """批量移除成员。owner 与非成员逐条失败，其余一次提交。

    前端已把 owner 行设为不可勾选；这里仍逐条防御（脏数据 / 直接调 API）。
    """
    ids: list[int] = []
    for uid in body.user_ids:
        if uid not in ids:
            ids.append(uid)
    if len(ids) > 50:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "单次最多操作 50 个成员",
            key="errors.member.batchTooLarge",
        )

    rows = (
        await session.execute(
            select(ProjectMember, User)
            .join(User, ProjectMember.user_id == User.id)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id.in_(ids),
            )
        )
    ).all()
    by_id = {m.user_id: (m, u) for m, u in rows}

    removed: list[int] = []
    removed_names: list[str] = []
    removed_roles: list[str] = []
    failed: list[MemberBatchRemoveFailure] = []
    for uid in ids:
        if uid == project.owner_id:
            failed.append(
                MemberBatchRemoveFailure(user_id=uid, message="owner 无需移除")
            )
            continue
        hit = by_id.get(uid)
        if hit is None:
            failed.append(
                MemberBatchRemoveFailure(user_id=uid, message="该用户不是项目成员")
            )
            continue
        member, user = hit
        # 用 DELETE 语句而不是 session.delete()：拿 rowcount 兜住并发双删
        # （另一个请求刚删掉时这里匹配 0 行，要报失败而不是假装成功）。
        result = await session.execute(
            delete(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == uid,
            )
        )
        if result.rowcount == 0:
            failed.append(
                MemberBatchRemoveFailure(user_id=uid, message="该用户不是项目成员")
            )
            continue
        removed.append(uid)
        removed_names.append(user.username)
        removed_roles.append(member.role)

    if removed:
        await write_audit(
            session,
            project_id=project.id,
            user=current_user,
            action="delete",
            resource_type="member",
            resource_id=None,
            resource_name=f"批量移除 {len(removed)} 人",
            snapshot_before={
                "user_ids": removed,
                "usernames": removed_names,
                "roles": removed_roles,
            },
            snapshot_after=None,
        )
    await session.commit()
    return MemberBatchRemoveResult(removed=removed, failed=failed)


@router.patch(
    "/projects/{project_id}/members/{user_id}",
    response_model=ProjectMemberRead,
)
async def set_member_role(
    body: MemberRoleUpdate,
    project: Annotated[Project, Depends(require_project_admin)],
    user_id: Annotated[int, Path(description="目标用户 ID")],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """切换成员角色（member/viewer/admin）。owner 或项目 admin 可调用，不能改 owner。"""
    if user_id == project.owner_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能修改 owner 的角色",
            key="errors.member.changeOwnerRole",
        )
    member = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if member is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "该用户不是项目成员",
            key="errors.member.notMember",
        )
    member.role = body.role
    await session.flush()
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="update",
        resource_type="member",
        resource_id=user_id,
        resource_name=f"角色变更为 {body.role}",
        snapshot_before=None,
        snapshot_after={"role": body.role},
    )
    await session.commit()
    await session.refresh(member)
    target = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    return ProjectMemberRead(
        user_id=user_id,
        username=target.username if target else str(user_id),
        display_name=target.display_name if target else None,
        role=member.role,
        joined_at=member.joined_at,
    )


@router.delete(
    "/projects/{project_id}/members/{user_id}",
    status_code=204,
)
async def remove_member(
    project: Annotated[Project, Depends(require_project_admin)],
    user_id: Annotated[int, Path(description="要移除的用户 ID")],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """移除项目成员。owner 或项目 admin 可调用。

    不能移除 owner 自己（要换负责人走转让接口）。
    """
    if user_id == project.owner_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能移除 owner",
            key="errors.member.removeOwner",
        )

    member = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if member is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "该用户不是项目成员",
            key="errors.member.notMember",
        )

    # Get username for the audit record before deletion
    target_user = (
        await session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    removed_username = target_user.username if target_user else str(user_id)

    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="delete",
        resource_type="member",
        resource_id=None,
        resource_name=removed_username,
        snapshot_before={"username": removed_username, "role": member.role},
        snapshot_after=None,
    )
    await session.delete(member)
    await session.commit()


@router.post(
    "/projects/{project_id}/transfer",
    response_model=ProjectMemberRead,
)
async def transfer_owner(
    body: OwnerTransfer,
    project: Annotated[Project, Depends(require_owner)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """转让负责人。仅 owner 可调用。

        接任人不是成员时自动先加为成员再转让，一步完成。
        转让后原负责人自动变为普通成员，项目始终有且仅有一个负责人。
    """
    target_user = (
        await session.execute(select(User).where(User.id == body.user_id))
    ).scalar_one_or_none()
    if target_user is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "目标用户不存在",
            key="errors.member.userMissing",
        )

    if target_user.id == project.owner_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该用户已经是负责人",
            key="errors.member.alreadyOwner",
        )

    target_member = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == target_user.id,
            )
        )
    ).scalar_one_or_none()
    if target_member is None:
        # 非成员接任自动先加为成员
        session.add(
            ProjectMember(
                project_id=project.id, user_id=target_user.id, role="member"
            )
        )
        await session.flush()
        auto_added = True
    else:
        auto_added = False

    old_owner = (
        await session.execute(select(User).where(User.id == project.owner_id))
    ).scalar_one_or_none()
    old_owner_id = project.owner_id
    old_owner_name = old_owner.username if old_owner else str(project.owner_id)

    # 新负责人出成员表（owner 不入表；刚自动加入的同样移除），
    # 原负责人入成员表（防御：脏数据下已存在则不重复插入）
    await session.execute(
        delete(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == target_user.id,
        )
    )
    old_owner_member = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == project.owner_id,
            )
        )
    ).scalar_one_or_none()
    if old_owner_member is None:
        session.add(
            ProjectMember(
                project_id=project.id, user_id=project.owner_id, role="member"
            )
        )
    project.owner_id = target_user.id
    await session.flush()

    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="update",
        resource_type="project",
        resource_id=project.id,
        resource_name=project.name,
        snapshot_before={"owner_id": old_owner_id, "owner": old_owner_name},
        snapshot_after={"owner_id": target_user.id, "owner": target_user.username,
                        "auto_added_member": auto_added},
    )
    await session.commit()

    return ProjectMemberRead(
        user_id=target_user.id,
        username=target_user.username,
        role="owner",
        joined_at=project.created_at,
    )
