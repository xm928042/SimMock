"""目录管理路由。

接口设计：
- 列表：GET    /api/v1/projects/{project_id}/directories
- 创建：POST   /api/v1/projects/{project_id}/directories
- 修改：PUT    /api/v1/directories/{directory_id}
- 删除：DELETE /api/v1/directories/{directory_id}

权限：读接口 owner / member / 公开访客（require_member）；写接口走
require_member_strict（公开项目访客不可写）。

删除策略：
- 递归删除整棵子目录树
- 子目录下挂的 API / Example 也一起删（M2-B/C 中实现后会被自动覆盖）
- 这一切由本路由在事务里完成，避免外键 ON DELETE 触发不一致
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    assert_member_strict,
    get_current_user,
    load_project_or_404,
    require_member,
    require_member_strict,
)
from app.errors import AppError, ErrorCode
from app.models.directory import Directory
from app.models.project import Project
from app.models.user import User
from app.schemas.directory import DirectoryCreate, DirectoryRead, DirectoryUpdate
from app.services.audit_writer import write_audit
from app.services import directory_service
from app.services.recycle import dump_directory_tree
from app.services.resource_delete import delete_directory_tree

router = APIRouter()


def _directory_not_found(directory_id: int) -> AppError:
    return AppError(
        ErrorCode.NOT_FOUND,
        f"目录 {directory_id} 不存在",
        key="errors.directory.notFound",
        params={"p1": str(directory_id)},
    )


async def _get_directory_or_404(
    session: AsyncSession, directory_id: int
) -> Directory:
    directory = (
        await session.execute(
            select(Directory).where(Directory.id == directory_id)
        )
    ).scalar_one_or_none()
    if directory is None:
        raise _directory_not_found(directory_id)
    return directory


@router.get(
    "/projects/{project_id}/directories",
    response_model=list[DirectoryRead],
)
async def list_directories(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[Directory]:
    """列出项目下全部目录（扁平结构，按 parent_id + created_at 排序）。"""
    result = await session.execute(
        select(Directory)
        .where(Directory.project_id == project.id)
        .order_by(Directory.parent_id, Directory.created_at)
    )
    return list(result.scalars().all())


@router.post(
    "/projects/{project_id}/directories",
    response_model=DirectoryRead,
    status_code=201,
)
async def create_directory(
    body: DirectoryCreate,
    project: Annotated[Project, Depends(require_member_strict)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Directory:
    """在指定项目下创建目录。"""
    directory, snapshot = await directory_service.apply_create(
        session, project_id=project.id,
        parent_id=body.parent_id, name=body.name,
    )
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="create",
        resource_type="directory",
        resource_id=directory.id,
        resource_name=directory.name,
        snapshot_before=None,
        snapshot_after=snapshot,
    )
    await session.commit()
    await session.refresh(directory)
    return directory


@router.put("/directories/{directory_id}", response_model=DirectoryRead)
async def update_directory(
    directory_id: int,
    body: DirectoryUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Directory:
    """重命名 / 移动目录。"""
    directory = await _get_directory_or_404(session, directory_id)
    project = await load_project_or_404(session, directory.project_id)
    await assert_member_strict(session, project, current_user)

    try:
        directory, snapshot_before, snapshot_after = (
            await directory_service.apply_update(
                session, directory=directory, project_id=project.id,
                name=body.name, parent_id=body.parent_id,
            )
        )
    except directory_service.DirectoryNotFound:
        raise _directory_not_found(directory_id)
    # 无实际变更不写，避免列表里出现"无变更"记录
    if snapshot_after != snapshot_before:
        await write_audit(
            session,
            project_id=project.id,
            user=current_user,
            action="update",
            resource_type="directory",
            resource_id=directory.id,
            resource_name=directory.name,
            snapshot_before=snapshot_before,
            snapshot_after=snapshot_after,
        )
    await session.commit()
    await session.refresh(directory)
    return directory


@router.delete("/directories/{directory_id}", status_code=204)
async def delete_directory(
    directory_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    """递归删除目录（含全部子目录）。M2-B/C 增加 API/Example 后会一并扩展。"""
    directory = await _get_directory_or_404(session, directory_id)
    project = await load_project_or_404(session, directory.project_id)
    await assert_member_strict(session, project, current_user)

    snapshot_before = await dump_directory_tree(session, directory)
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="delete",
        resource_type="directory",
        resource_id=None,
        resource_name=directory.name,
        snapshot_before=snapshot_before,
        snapshot_after=None,
    )

    # 级联编排统一在 service 里（人工入口与 AI 删除共用同一份零外键清理谓词）。
    await delete_directory_tree(
        session, directory_id=directory.id, project_id=project.id)
    await session.commit()
