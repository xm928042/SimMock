"""项目 / 接口的只读查询（设计 C3）。

两条硬约束：
- **RBAC 先于关键词**：只看 owner / 成员 / 公开项目，不可见的项目连名字都不返回；
- **关键词先剔泛化词**：用户说的是「我有哪些项目」，整句拿去 LIKE 一条也匹配
  不到；剔除「我/哪些/项目/接口」等词后若什么都不剩，就不加过滤（=列全部可见）。
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.project import Project, ProjectMember
from app.models.user import User

DEFAULT_LIMIT = 20

# 查询意图里的泛化词：不承载对象名，参与 LIKE 只会把结果清零
_STOPWORDS = (
    "哪些", "列表", "所有", "这个", "那个", "一下", "什么", "多少",
    "看看", "项目", "接口", "api", "我", "的", "有", "查", "请", "帮", "找",
)
_SPLIT_RE = re.compile(r"[\s,，。;；:：、!！?？/\\()（）\[\]【】`\"'“”‘’]+")


def _keyword(text: str) -> str:
    lowered = (text or "").lower()
    for word in sorted(_STOPWORDS, key=len, reverse=True):
        lowered = lowered.replace(word, " ")
    tokens = [t for t in _SPLIT_RE.split(lowered) if t]
    return max(tokens, key=len) if tokens else ""


def _like_pattern(keyword: str) -> str | None:
    if not keyword:
        return None
    escaped = (
        keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return f"%{escaped}%"


def _visible_clause(user: User):
    member_ids = select(ProjectMember.project_id).where(
        ProjectMember.user_id == user.id
    )
    return or_(
        Project.owner_id == user.id,
        Project.id.in_(member_ids),
        Project.is_public.is_(True),
    )


async def query_projects(
    session: AsyncSession, user: User, keyword: str, limit: int = DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    stmt = select(Project).where(_visible_clause(user))
    pattern = _like_pattern(_keyword(keyword))
    if pattern is not None:
        stmt = stmt.where(or_(
            Project.name.like(pattern, escape="\\"),
            Project.code.like(pattern, escape="\\"),
        ))
    rows = (await session.execute(
        stmt.order_by(Project.id).limit(limit)
    )).scalars().all()
    return [{"id": row.id, "code": row.code, "name": row.name} for row in rows]


async def query_apis(
    session: AsyncSession, user: User, project_id: int | None, keyword: str,
    limit: int = DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    if project_id is None:
        return []
    visible = (await session.execute(
        select(Project.id).where(
            Project.id == project_id, _visible_clause(user),
        )
    )).scalar_one_or_none()
    if visible is None:
        return []

    stmt = select(Api).where(Api.project_id == project_id)
    pattern = _like_pattern(_keyword(keyword))
    if pattern is not None:
        stmt = stmt.where(or_(
            Api.name.like(pattern, escape="\\"),
            Api.path.like(pattern, escape="\\"),
        ))
    rows = (await session.execute(
        stmt.order_by(Api.id).limit(limit)
    )).scalars().all()
    return [
        {
            "id": row.id, "project_id": row.project_id,
            "method": row.method, "path": row.path, "name": row.name,
        }
        for row in rows
    ]
