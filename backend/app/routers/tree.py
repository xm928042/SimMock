"""项目目录树接口。

GET /api/v1/projects/{project_id}/tree 返回一次性的"目录 + API"嵌套结构，
前端用一个接口就能渲染左侧导航树。

响应结构示例：
{
  "directories": [
    {
      "id": 1, "name": "用户", "parent_id": 0,
      "apis": [{"id": 10, "method": "GET", "path": "/users"}],
      "children": [
        {"id": 2, "name": "VIP", "parent_id": 1, "apis": [...], "children": []}
      ]
    }
  ],
  "root_apis": [{"id": 11, "method": "POST", "path": "/login"}]
}

根目录下的 API（directory_id=0）放到 root_apis 里，避免引入虚拟根节点。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel as PydBaseModel
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.db import get_session
from app.deps import get_current_user, require_member, require_member_strict
from app.errors import AppError, ErrorCode
from app.models.api import Api
from app.models.directory import Directory
from app.models.project import Project
from app.models.user import User
from app.services.audit_writer import write_audit
from app.services.directory_conflicts import is_duplicate_directory_name, name_taken_error
from app.services.directory_locks import lock_directories_for_write
from app.services.example_defaults import lock_apis_for_delete
from app.services.cascade import (
    purge_comments_for_apis,
    purge_example_versions_for_apis,
    purge_interface_variables_for_apis,
)
from app.services.recycle import dump_api_full, dump_directory_tree
from app.services.resource_delete import delete_directory_tree

router = APIRouter()


def _api_to_brief(api: Api) -> dict[str, Any]:
    """API 在 tree 中只返回必要的字段，避免响应体过大。"""
    return {
        "id": api.id,
        "method": api.method,
        "path": api.path,
        "match_type": api.match_type,
        "priority": api.priority,
        "sort_order": api.sort_order,
        "name": api.name,
    }


def _build_tree(
    directories: list[Directory], apis: list[Api]
) -> dict[str, Any]:
    """把扁平目录列表 + API 列表组装成树结构。"""
    # 按 parent_id 分桶
    children_of: dict[int, list[Directory]] = {}
    for d in directories:
        children_of.setdefault(d.parent_id, []).append(d)

    apis_of: dict[int, list[Api]] = {}
    for a in apis:
        apis_of.setdefault(a.directory_id, []).append(a)

    def render(dir_id: int) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        for d in children_of.get(dir_id, []):
            nodes.append(
                {
                    "id": d.id,
                    "name": d.name,
                    "parent_id": d.parent_id,
                    "apis": [_api_to_brief(a) for a in apis_of.get(d.id, [])],
                    "children": render(d.id),
                }
            )
        return nodes

    return {
        "directories": render(0),
        "root_apis": [_api_to_brief(a) for a in apis_of.get(0, [])],
    }


@router.get("/projects/{project_id}/tree")
async def get_project_tree(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """返回当前项目下完整的目录树 + API 简要列表。"""
    directories = list(
        (
            await session.execute(
                select(Directory)
                .options(load_only(Directory.id, Directory.name, Directory.parent_id))
                .where(Directory.project_id == project.id)
                .order_by(Directory.parent_id, Directory.sort_order, Directory.created_at)
            )
        ).scalars().all()
    )
    apis = list(
        (
            await session.execute(
                select(Api)
                .options(
                    load_only(
                        Api.id,
                        Api.directory_id,
                        Api.method,
                        Api.path,
                        Api.match_type,
                        Api.priority,
                        Api.sort_order,
                        Api.name,
                    )
                )
                .where(Api.project_id == project.id)
                .order_by(Api.directory_id, Api.sort_order, Api.priority.desc(), Api.created_at)
            )
        ).scalars().all()
    )
    return _build_tree(directories, apis)


# ---------------------------------------------------------------------------
# 批量删除 + 拖拽排序（M19）
# ---------------------------------------------------------------------------


class BatchDeleteRequest(PydBaseModel):
    api_ids: list[int] = []
    directory_ids: list[int] = []


class ReorderItem(PydBaseModel):
    type: str  # "api" | "dir"
    id: int
    sort_order: int
    parent_id: int  # api→directory_id, dir→parent_id


class ReorderRequest(PydBaseModel):
    items: list[ReorderItem] = []


@router.post("/projects/{project_id}/batch-delete", status_code=204, response_model=None)
async def batch_delete(
    body: BatchDeleteRequest,
    project: Annotated[Project, Depends(require_member_strict)],
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    """批量删除接口和目录（目录级联删除其下所有内容）。

        每个被删的顶层接口/目录都写一条 delete （含整子树快照），
        误删后可在日志中逐条还原，相当于回收站。
    """
    from app.models.api import Api
    from app.models.example import ApiExample

    # 删除接口：先逐个快照写（快照必须在任何删除动作之前读完）。
    # **删除动作延后到目录树之后**：P1-3 的全局锁序要求「目录锁在 Api 锁
    # 之前」，同请求里先锁 Api 再锁目录会与 delete_directory_tree 逆序。
    pending_api_ids: list[int] = []
    if body.api_ids:
        apis = (
            (
                await session.execute(
                    select(Api).where(
                        Api.project_id == project.id, Api.id.in_(body.api_ids)
                    )
                )
            )
            .scalars()
            .all()
        )
        for api in apis:
            await write_audit(
                session,
                project_id=project.id,
                user=current_user,
                action="delete",
                resource_type="api",
                resource_id=None,
                resource_name=f"{api.method} {api.path}（批量删除）",
                snapshot_before=await dump_api_full(session, api),
                snapshot_after=None,
            )
        pending_api_ids = [a.id for a in apis]

    # 删除目录：先逐个顶层目录快照写，再逐树走 resource_delete 的
    # 串行化删除（根锁 + 逐层目录锁 + Api 锁定读；零外键级联谓词单一实现）。
    if body.directory_ids:
        dir_ids = [r[0] for r in (
            await session.execute(
                select(Directory.id).where(
                    Directory.project_id == project.id,
                    Directory.id.in_(body.directory_ids),
                )
            )
        ).all()]
        for did in dir_ids:
            # 父子同选时只给顶层记（子树快照已含后代），避免还原出重份
            ancestor = (
                await session.execute(select(Directory.parent_id).where(Directory.id == did))
            ).scalar_one_or_none()
            skip, seen = False, set()
            while ancestor and ancestor not in seen:
                seen.add(ancestor)
                if ancestor in set(dir_ids):
                    skip = True
                    break
                ancestor = (
                    await session.execute(
                        select(Directory.parent_id).where(Directory.id == ancestor)
                    )
                ).scalar_one_or_none()
            if skip:
                continue
            d = (
                await session.execute(select(Directory).where(Directory.id == did))
            ).scalar_one_or_none()
            if d is None:
                continue
            await write_audit(
                session,
                project_id=project.id,
                user=current_user,
                action="delete",
                resource_type="directory",
                resource_id=None,
                resource_name=f"{d.name}（批量删除，含子树）",
                snapshot_before=await dump_directory_tree(session, d),
                snapshot_after=None,
            )
        for did in dir_ids:
            # 父子同选时：父树先删会让子树根消失，delete_directory_tree 对
            # 不存在的根返回全零 outcome（幂等），不报错。
            await delete_directory_tree(
                session, directory_id=did, project_id=project.id)

    if pending_api_ids:
        # 其中的接口若已被目录树删除，这里的锁/清理/删除都是零行幂等。
        await lock_apis_for_delete(session, pending_api_ids)
        # 评论与模板历史版本要在模板删掉之前清（见 apis.py 同名注释：生产库零外键）
        await purge_comments_for_apis(session, pending_api_ids)
        await purge_example_versions_for_apis(session, pending_api_ids)
        await session.execute(
            delete(ApiExample).where(ApiExample.api_id.in_(pending_api_ids))
        )
        # 见 apis.py 同名注释：api_id 无外键，删接口要显式带走 interface 变量
        await purge_interface_variables_for_apis(session, pending_api_ids)
        await session.execute(delete(Api).where(Api.id.in_(pending_api_ids)))

    await session.commit()



@router.post("/projects/{project_id}/reorder", status_code=204, response_model=None)
async def reorder(
    body: ReorderRequest,
    project: Annotated[Project, Depends(require_member_strict)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """批量更新接口/目录的 sort_order 和父级关系（拖拽排序）。

    P1-3：所有受影响目录行 + 新父按 **id 升序** 锁定读，写前复核父目录
    存在且属于本项目（与 ``apis.py::_validate_directory`` 同一判据、同一
    错误文案）。锁序保证「目录锁在 Api 锁之前」——下面的 ``update(Api)``
    在目录锁之后才拿 Api 行锁。
    """
    from app.models.api import Api
    from app.routers.apis import _validate_directory

    dir_moves = [item for item in body.items if item.type == "dir"]
    for item in dir_moves:
        if item.parent_id == item.id:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "目录不能以自身作为父目录",
                key="errors.directory.selfParent",
            )

    parent_ids = {item.parent_id for item in body.items if item.parent_id}
    if dir_moves:
        # 锁全项目所有 Directory 行（id 升序 FOR UPDATE），防并发改祖先绕过环校验（F-1）
        proj_dirs = (
            await session.execute(
                select(Directory)
                .where(Directory.project_id == project.id)
                .order_by(Directory.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
        locked_proj_ids = {d.id for d in proj_dirs}
        extra_parent_ids = parent_ids - locked_proj_ids
        if extra_parent_ids:
            await lock_directories_for_write(session, extra_parent_ids)
        for item in body.items:
            if item.parent_id:
                await _validate_directory(session, project.id, item.parent_id)
        parent_map = {int(d.id): int(d.parent_id or 0) for d in proj_dirs}
        for item in dir_moves:
            if item.id in parent_map:
                parent_map[item.id] = int(item.parent_id or 0)
        for item in dir_moves:
            cur = parent_map.get(item.id, 0)
            seen = {item.id}
            while cur:
                if cur in seen:
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        "不能把目录移动到自身的后代下",
                        key="errors.directory.moveIntoDescendant",
                    )
                seen.add(cur)
                cur = parent_map.get(cur, 0)
    else:
        await lock_directories_for_write(session, parent_ids)
        for item in body.items:
            if item.parent_id:
                await _validate_directory(session, project.id, item.parent_id)

    try:
        for item in body.items:
            if item.type == "api":
                await session.execute(
                    update(Api)
                    .where(Api.id == item.id, Api.project_id == project.id)
                    .values(sort_order=item.sort_order, directory_id=item.parent_id)
                )
            elif item.type == "dir":
                await session.execute(
                    update(Directory)
                    .where(
                        Directory.id == item.id,
                        Directory.project_id == project.id,
                    )
                    .values(sort_order=item.sort_order, parent_id=item.parent_id)
                )
        await session.flush()
    except IntegrityError as exc:
        if not is_duplicate_directory_name(exc):
            raise
        await session.rollback()
        raise name_taken_error("") from exc

    await session.commit()
