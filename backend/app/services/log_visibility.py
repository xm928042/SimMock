"""调用日志的项目可见性（与日志页 / 全局搜索同一口径）。

为什么单独成模块：日志可见性此前只在 ``routers/search.py`` 里有一份私有
实现；AI 助手要做跨项目诊断，若再手写一份，两处判据必然漂移——搜索能搜到
的日志，助手却查不到（或反过来把没权限的项目算进统计）。这里保留**唯一**
实现，搜索与诊断都从这里取。

口径（与 ``routers/logs.py`` 的 ``require_member_only`` 对齐）：
admin：``None`` 表示全量（含 ``project_id`` 为空的孤儿日志）；
  不算——日志页对他们是 403，助手也不能替他们读日志。
"""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Project, ProjectMember
from app.models.user import User


async def member_project_ids(
    session: AsyncSession, user: User,
) -> list[int] | None:
    """返回用户可见日志的项目 id；admin 返回 None（全量）。

    普通用户没有任何项目时返回 ``[]``（调用方必须据此返回空统计，不能把
    空集合当成「不过滤」——那会把全站日志泄露出去）。
    """
    if getattr(user, "is_admin", False):
        return None
    joined = select(ProjectMember.project_id).where(
        ProjectMember.user_id == user.id
    )
    rows = (
        await session.execute(
            select(Project.id).where(
                or_(Project.owner_id == user.id, Project.id.in_(joined))
            )
        )
    ).scalars().all()
    return sorted(int(pid) for pid in rows)
