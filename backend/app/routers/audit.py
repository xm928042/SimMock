"""审计日志查询路由。

接口：
- 列表：GET /api/v1/projects/{project_id}/audit-logs

权限：需要是项目成员。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_member
from app.models.audit_log import AuditLog
from app.models.project import Project
from app.schemas.audit import AuditLogRead
from app.schemas.common import PaginatedResponse

router = APIRouter()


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

    if resource_type:
        base = base.where(AuditLog.resource_type == resource_type)
        count_base = count_base.where(AuditLog.resource_type == resource_type)
    if action:
        base = base.where(AuditLog.action == action)
        count_base = count_base.where(AuditLog.action == action)
    if user_id is not None:
        base = base.where(AuditLog.user_id == user_id)
        count_base = count_base.where(AuditLog.user_id == user_id)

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
