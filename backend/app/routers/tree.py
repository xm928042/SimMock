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
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_member
from app.models.api import Api
from app.models.directory import Directory
from app.models.project import Project

router = APIRouter()


def _api_to_brief(api: Api) -> dict[str, Any]:
    """API 在 tree 中只返回必要的字段，避免响应体过大。"""
    return {
        "id": api.id,
        "method": api.method,
        "path": api.path,
        "match_type": api.match_type,
        "priority": api.priority,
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
                .where(Directory.project_id == project.id)
                .order_by(Directory.parent_id, Directory.created_at)
            )
        ).scalars().all()
    )
    apis = list(
        (
            await session.execute(
                select(Api)
                .where(Api.project_id == project.id)
                .order_by(Api.directory_id, Api.priority.desc(), Api.created_at)
            )
        ).scalars().all()
    )
    return _build_tree(directories, apis)
