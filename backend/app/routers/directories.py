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
from sqlalchemy import delete, select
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
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.schemas.directory import DirectoryCreate, DirectoryRead, DirectoryUpdate
from app.services.audit_writer import write_audit
from app.services.example_defaults import lock_apis_for_delete
from app.services.cascade import (
    purge_comments_for_apis,
    purge_interface_variables_for_apis,
)
from app.services.recycle import dump_directory_tree

router = APIRouter()


async def _get_directory_or_404(
    session: AsyncSession, directory_id: int
) -> Directory:
    directory = (
        await session.execute(
            select(Directory).where(Directory.id == directory_id)
        )
    ).scalar_one_or_none()
    if directory is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"目录 {directory_id} 不存在",
            key="errors.directory.notFound",
            params={"p1": str(directory_id)},
        )
    return directory


async def _ensure_same_project_parent(
    session: AsyncSession,
    project_id: int,
    parent_id: int,
    *,
    self_id: int | None = None,
) -> None:
    """校验 parent_id 合法：

    - parent_id == 0 直接通过（根目录直属）
    - 必须存在且属于同一项目
    - 不能把自己作为自己的 parent（self_id 防自环；环检测见 _ensure_no_cycle）
    """
    if parent_id == 0:
        return
    if self_id is not None and parent_id == self_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "不能把目录设置为自身的父目录",
            key="errors.directory.selfParent",
        )
    parent = (
        await session.execute(select(Directory).where(Directory.id == parent_id))
    ).scalar_one_or_none()
    if parent is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"父目录 {parent_id} 不存在",
            key="errors.directory.parentMissing",
            params={"p1": str(parent_id)},
        )
    if parent.project_id != project_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "父目录与当前目录不属于同一项目",
            key="errors.directory.parentForeignProject",
        )


async def _ensure_no_cycle(
    session: AsyncSession, directory_id: int, new_parent_id: int
) -> None:
    """禁止把目录移动到自己的后代下，避免成环。

    沿 parent_id 链向上回溯，如果走到 directory_id 即为环。
    """
    if new_parent_id == 0:
        return
    current = new_parent_id
    visited: set[int] = set()
    while current and current != 0:
        if current == directory_id:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "不能把目录移动到自身的后代下",
                key="errors.directory.moveIntoDescendant",
            )
        if current in visited:
            # 数据已经存在环（理论上不该发生），中止防止死循环
            break
        visited.add(current)
        row = (
            await session.execute(
                select(Directory.parent_id).where(Directory.id == current)
            )
        ).scalar_one_or_none()
        if row is None:
            break
        current = row


async def _ensure_no_duplicate_name(
    session: AsyncSession,
    project_id: int,
    parent_id: int,
    name: str,
    *,
    exclude_id: int | None = None,
) -> None:
    stmt = select(Directory).where(
        Directory.project_id == project_id,
        Directory.parent_id == parent_id,
        Directory.name == name,
    )
    if exclude_id is not None:
        stmt = stmt.where(Directory.id != exclude_id)
    if (await session.execute(stmt)).scalar_one_or_none() is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            f"同级目录已存在同名 '{name}'",
            key="errors.directory.nameTaken",
            params={"p1": str(name)},
        )


async def _collect_descendant_ids(
    session: AsyncSession, root_id: int
) -> list[int]:
    """收集 root_id 及其全部后代目录 ID（含自身）。

    使用广度优先遍历；directories 表数量级不会很大，单次查询足够。
    """
    all_ids: list[int] = [root_id]
    frontier = [root_id]
    while frontier:
        rows = await session.execute(
            select(Directory.id).where(Directory.parent_id.in_(frontier))
        )
        children = [r for (r,) in rows.all()]
        if not children:
            break
        all_ids.extend(children)
        frontier = children
    return all_ids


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
    await _ensure_same_project_parent(session, project.id, body.parent_id)
    await _ensure_no_duplicate_name(session, project.id, body.parent_id, body.name)

    directory = Directory(
        project_id=project.id,
        parent_id=body.parent_id,
        name=body.name,
    )
    session.add(directory)
    await session.flush()
    snapshot = DirectoryRead.model_validate(directory).model_dump(mode="json")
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

    new_parent = (
        body.parent_id if body.parent_id is not None else directory.parent_id
    )
    new_name = body.name if body.name is not None else directory.name

    # 如果实际上发生 parent 变化，做合法性检查
    if new_parent != directory.parent_id:
        await _ensure_same_project_parent(
            session, project.id, new_parent, self_id=directory.id
        )
        await _ensure_no_cycle(session, directory.id, new_parent)

    # name 或 parent 任一变化都要做同级重名检查
    if new_name != directory.name or new_parent != directory.parent_id:
        await _ensure_no_duplicate_name(
            session, project.id, new_parent, new_name, exclude_id=directory.id
        )

    snapshot_before = DirectoryRead.model_validate(directory).model_dump(mode="json")
    directory.name = new_name
    directory.parent_id = new_parent
    await session.flush()
    await session.refresh(directory)
    snapshot_after = DirectoryRead.model_validate(directory).model_dump(mode="json")
    # 无实际变更不写审计，避免列表里出现"无变更"记录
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

    ids = await _collect_descendant_ids(session, directory.id)
    # 先删 Example（依赖 API），再删 API（依赖 directory），最后删目录。
    # 注：统一在业务层删，不押 ON DELETE CASCADE —— 部署到无 REFERENCES 权限的
    #     共享 MySQL 时 DDL 不建外键（见 services/cascade.py 模块说明）。
    api_ids = (
        await session.execute(
            select(Api.id).where(Api.directory_id.in_(ids))
        )
    ).all()
    api_ids = [r[0] for r in api_ids]
    if api_ids:
        await lock_apis_for_delete(session, api_ids)
        # 评论要在模板删掉之前清（见 apis.py 同名注释：生产库零外键）
        await purge_comments_for_apis(session, api_ids)
        await session.execute(
            delete(ApiExample).where(ApiExample.api_id.in_(api_ids))
        )
        # 见 apis.py 同名注释：api_id 无外键，删接口要显式带走 interface 变量
        await purge_interface_variables_for_apis(session, api_ids)
        await session.execute(delete(Api).where(Api.id.in_(api_ids)))
    await session.execute(delete(Directory).where(Directory.id.in_(ids)))
    await session.commit()
