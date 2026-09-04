"""审计日志查询路由。

接口：
- 列表：GET /api/v1/projects/{project_id}/audit-logs           （单项目）
- 聚合：GET /api/v1/audit-logs                                   （跨项目，按权限过滤）
- 还原：POST /api/v1/audit-logs/{audit_id}/restore               （单条记录还原）

权限：
- 单项目接口：需要是项目成员
- 聚合接口：返回当前用户能访问的所有项目的审计日志（owner / member / public）
- 还原接口：需要对该项目有写权限（成员），且原日志的资源类型在白名单内
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import assert_member, assert_member_strict, get_current_user, load_project_or_404, require_member
from app.errors import AppError, ErrorCode
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.api import ApiRead
from app.schemas.audit import AuditLogRead
from app.schemas.common import PaginatedResponse
from app.schemas.directory import DirectoryRead
from app.schemas.example import ExampleRead
from app.services.audit_writer import write_audit

router = APIRouter()


def _apply_filters(stmt, resource_type, action, user_id, project_id):
    if resource_type:
        stmt = stmt.where(AuditLog.resource_type == resource_type)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if project_id is not None:
        stmt = stmt.where(AuditLog.project_id == project_id)
    return stmt


@router.get(
    "/projects/{project_id}/audit-logs",
    response_model=PaginatedResponse[AuditLogRead],
)
async def list_audit_logs(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    resource_type: str | None = Query(None, description="project/api/example/directory/member"),
    action: str | None = Query(None, description="create/update/delete"),
    user_id: int | None = Query(None, description="操作人 ID"),
) -> PaginatedResponse[AuditLogRead]:
    """列出项目下的审计日志，按时间倒序，支持按资源类型/操作/操作人筛选。"""
    base = select(AuditLog).where(AuditLog.project_id == project.id)
    count_base = select(func.count(AuditLog.id)).where(
        AuditLog.project_id == project.id
    )
    base = _apply_filters(base, resource_type, action, user_id, None)
    count_base = _apply_filters(count_base, resource_type, action, user_id, None)

    total = (await session.execute(count_base)).scalar_one()
    offset = (page - 1) * page_size
    rows = (
        await session.execute(
            base.order_by(AuditLog.created_at.desc())
            .offset(offset)
            .limit(page_size)
        )
    ).scalars().all()

    return PaginatedResponse[AuditLogRead](
        items=[AuditLogRead.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/audit-logs",
    response_model=PaginatedResponse[AuditLogRead],
)
async def list_all_audit_logs(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    resource_type: str | None = Query(None),
    action: str | None = Query(None),
    user_id: int | None = Query(None),
    project_id: int | None = Query(None, description="只看某个项目"),
) -> PaginatedResponse[AuditLogRead]:
    """聚合查询：当前用户能访问的所有项目的审计日志。

    可见范围 = owner 项目 ∪ member 项目 ∪ public 项目（与 listProjects view='all' 一致）。
    管理员同样按此规则过滤，没有「看一切」的特权 —— 审计可见性遵循项目权限。
    """
    joined_subq = select(ProjectMember.project_id).where(
        ProjectMember.user_id == current_user.id
    )
    accessible_projects = select(Project.id).where(
        or_(
            Project.owner_id == current_user.id,
            Project.id.in_(joined_subq),
            Project.is_public.is_(True),
        )
    )

    base = select(AuditLog).where(AuditLog.project_id.in_(accessible_projects))
    count_base = select(func.count(AuditLog.id)).where(
        AuditLog.project_id.in_(accessible_projects)
    )
    base = _apply_filters(base, resource_type, action, user_id, project_id)
    count_base = _apply_filters(count_base, resource_type, action, user_id, project_id)

    total = (await session.execute(count_base)).scalar_one()
    offset = (page - 1) * page_size
    rows = (
        await session.execute(
            base.order_by(AuditLog.created_at.desc())
            .offset(offset)
            .limit(page_size)
        )
    ).scalars().all()

    return PaginatedResponse[AuditLogRead](
        items=[AuditLogRead.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )



# ---------------------------------------------------------------------------
# 还原接口
# ---------------------------------------------------------------------------

# 允许还原的资源类型；member/project 不在白名单
_RESTORABLE_TYPES = {"api", "example", "directory"}

# 这些字段不应被快照覆盖（自动生成或不可变）
_PROTECTED_FIELDS = {"id", "created_at", "updated_at", "project_id", "api_id"}


def _parse_dt(value: Any) -> datetime | None:
    """快照里的 datetime 是 ISO 字符串，写回 ORM 前转回 datetime 对象。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


async def _restore_api(
    session: AsyncSession, log: AuditLog, current_user: User
) -> tuple[Api, dict, dict | None]:
    snapshot = log.snapshot_before
    if not snapshot:
        raise AppError(ErrorCode.BAD_REQUEST, "该日志无变更前快照，无法还原")

    # update 还原：对象应仍存在
    if log.action == "update":
        api = (
            await session.execute(select(Api).where(Api.id == log.resource_id))
        ).scalar_one_or_none()
        if api is None:
            raise AppError(ErrorCode.NOT_FOUND, f"API {log.resource_id} 已不存在，无法还原 update")
        before_dict = ApiRead.model_validate(api).model_dump(mode="json")
        for k, v in snapshot.items():
            if k in _PROTECTED_FIELDS:
                continue
            setattr(api, k, v)
        await session.flush()
        await session.refresh(api)
        after_dict = ApiRead.model_validate(api).model_dump(mode="json")
        return api, before_dict, after_dict

    # delete 还原：重建对象（不复用旧 ID）
    if log.action == "delete":
        api = Api(
            project_id=log.project_id,
            directory_id=snapshot.get("directory_id", 0) or 0,
            method=snapshot["method"],
            path=snapshot["path"],
            match_type=snapshot.get("match_type", "exact"),
            priority=snapshot.get("priority", 0),
            name=snapshot.get("name"),
            description=snapshot.get("description"),
        )
        session.add(api)
        await session.flush()
        await session.refresh(api)
        after_dict = ApiRead.model_validate(api).model_dump(mode="json")
        return api, None, after_dict

    raise AppError(ErrorCode.BAD_REQUEST, f"action={log.action} 不支持还原")


async def _restore_example(
    session: AsyncSession, log: AuditLog, current_user: User
) -> tuple[ApiExample, dict, dict | None]:
    snapshot = log.snapshot_before
    if not snapshot:
        raise AppError(ErrorCode.BAD_REQUEST, "该日志无变更前快照，无法还原")

    if log.action == "update":
        example = (
            await session.execute(
                select(ApiExample).where(ApiExample.id == log.resource_id)
            )
        ).scalar_one_or_none()
        if example is None:
            raise AppError(ErrorCode.NOT_FOUND, f"响应模板 {log.resource_id} 已不存在")
        before_dict = ExampleRead.model_validate(example).model_dump(mode="json")
        for k, v in snapshot.items():
            if k in _PROTECTED_FIELDS:
                continue
            setattr(example, k, v)
        await session.flush()
        await session.refresh(example)
        after_dict = ExampleRead.model_validate(example).model_dump(mode="json")
        return example, before_dict, after_dict

    if log.action == "delete":
        # delete 还原需要 api_id 仍存在
        api_id = snapshot.get("api_id")
        if api_id:
            api = (
                await session.execute(select(Api).where(Api.id == api_id))
            ).scalar_one_or_none()
            if api is None:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"原 API {api_id} 已不存在，请先还原对应 API",
                )
        example = ApiExample(
            api_id=api_id,
            name=snapshot.get("name") or "默认响应",
            match_headers=snapshot.get("match_headers"),
            match_query=snapshot.get("match_query"),
            status_code=snapshot.get("status_code", 200),
            response_headers=snapshot.get("response_headers"),
            response_body=snapshot.get("response_body"),
            response_delay=snapshot.get("response_delay", 0),
            # 强制 False 避免和当前 default 冲突
            is_default=False,
        )
        session.add(example)
        await session.flush()
        await session.refresh(example)
        after_dict = ExampleRead.model_validate(example).model_dump(mode="json")
        return example, None, after_dict

    raise AppError(ErrorCode.BAD_REQUEST, f"action={log.action} 不支持还原")


async def _restore_directory(
    session: AsyncSession, log: AuditLog, current_user: User
) -> tuple[Directory, dict, dict | None]:
    snapshot = log.snapshot_before
    if not snapshot:
        raise AppError(ErrorCode.BAD_REQUEST, "该日志无变更前快照，无法还原")

    if log.action == "update":
        directory = (
            await session.execute(
                select(Directory).where(Directory.id == log.resource_id)
            )
        ).scalar_one_or_none()
        if directory is None:
            raise AppError(ErrorCode.NOT_FOUND, f"目录 {log.resource_id} 已不存在")
        before_dict = DirectoryRead.model_validate(directory).model_dump(mode="json")
        directory.name = snapshot.get("name") or directory.name
        directory.parent_id = snapshot.get("parent_id", directory.parent_id)
        await session.flush()
        await session.refresh(directory)
        after_dict = DirectoryRead.model_validate(directory).model_dump(mode="json")
        return directory, before_dict, after_dict

    if log.action == "delete":
        directory = Directory(
            project_id=log.project_id,
            parent_id=snapshot.get("parent_id", 0),
            name=snapshot.get("name") or "已还原目录",
        )
        session.add(directory)
        await session.flush()
        await session.refresh(directory)
        after_dict = DirectoryRead.model_validate(directory).model_dump(mode="json")
        return directory, None, after_dict

    raise AppError(ErrorCode.BAD_REQUEST, f"action={log.action} 不支持还原")


@router.post(
    "/audit-logs/{audit_id}/restore",
    response_model=AuditLogRead,
)
async def restore_audit_log(
    audit_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AuditLog:
    """根据审计日志的 snapshot_before 还原资源。

    支持范围：
    - action=update：把目标资源覆盖回快照
    - action=delete：用快照重建资源（新 ID）

    不支持：
    - action=create（用户可直接删除）
    - resource_type=project / member（影响过大，不在 V1 范围）
    """
    log = (
        await session.execute(select(AuditLog).where(AuditLog.id == audit_id))
    ).scalar_one_or_none()
    if log is None:
        raise AppError(ErrorCode.NOT_FOUND, f"审计日志 {audit_id} 不存在")

    if log.resource_type not in _RESTORABLE_TYPES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"resource_type={log.resource_type} 不支持还原（仅支持 {sorted(_RESTORABLE_TYPES)}）",
        )
    if log.action == "create":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "create 操作不支持还原，请直接删除资源",
        )

    # 权限：必须是项目成员
    project = await load_project_or_404(session, log.project_id)
    await assert_member_strict(session, project, current_user)

    if log.resource_type == "api":
        resource, before_snapshot, after_snapshot = await _restore_api(
            session, log, current_user
        )
        resource_name = f"{resource.method} {resource.path}"
        resource_id = resource.id
    elif log.resource_type == "example":
        resource, before_snapshot, after_snapshot = await _restore_example(
            session, log, current_user
        )
        resource_name = resource.name
        resource_id = resource.id
    elif log.resource_type == "directory":
        resource, before_snapshot, after_snapshot = await _restore_directory(
            session, log, current_user
        )
        resource_name = resource.name
        resource_id = resource.id
    else:
        # 上面已经过白名单校验，理论不应到这
        raise AppError(ErrorCode.INTERNAL, "unreachable")

    # 还原本身写一条审计：action 沿用 update（即"把当前状态改为快照"）
    audit_entry = await write_audit(
        session,
        project_id=log.project_id,
        user=current_user,
        action="update",
        resource_type=log.resource_type,
        resource_id=resource_id,
        resource_name=f"[还原 #{log.id}] {resource_name}",
        snapshot_before=before_snapshot,
        snapshot_after=after_snapshot,
    )
    await session.commit()
    await session.refresh(audit_entry)
    return audit_entry
