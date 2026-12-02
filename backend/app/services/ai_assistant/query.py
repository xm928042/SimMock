"""项目 / 接口的只读查询（设计 C3）。

两条硬约束：
**RBAC 先于关键词**：只看 owner / 成员 / 公开项目，不可见的项目连名字都不返回；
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


def visible_project_clause(user: User):
    """项目可见性唯一谓词：owner / 成员 / 公开。

        v2 context_bundle、clarification_options 与只读工具都从这里取，
        避免「三份手写条件各自漂移」——历史里这已经是一类缺陷，
        新增调用方请直接 import，不要复制。
    """
    member_ids = select(ProjectMember.project_id).where(
        ProjectMember.user_id == user.id
    )
    return or_(
        Project.owner_id == user.id,
        Project.id.in_(member_ids),
        Project.is_public.is_(True),
    )


# 兼容旧私有名（内部调用与文档仍用它）。
_visible_clause = visible_project_clause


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


async def resolve_visible_project(
    session: AsyncSession, user: User, project_id: Any,
) -> int | None:
    """把外部给的 ``project_id`` 收敛成「用户真的看得见的项目 id」。

    可见性只有 ``_visible_clause`` 一处定义，凡是接受外部 project_id 的入口
    都必须过这道闸，否则新增调用方迟早漏掉 RBAC：
    - ``query_apis`` 用它挡「查别人项目的接口」；
    - ``runner`` 用它挡「用别人项目的 Key 跑模型、把用量记进别人的账」。

    不可见一律返回 ``None``（等同「没有项目目标」），不区分「不存在」与
    「无权看」，避免探测项目是否存在。
    """
    if project_id is None:
        return None
    try:
        pid = int(project_id)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    return (await session.execute(
        select(Project.id).where(Project.id == pid, _visible_clause(user))
    )).scalar_one_or_none()


async def match_visible_project(
    session: AsyncSession, user: User, keyword: str,
) -> int | None:
    """按关键词在**可见项目**里找唯一匹配，供没有 project_id 的场景使用。

    全局悬浮球最常打开的位置是项目列表 —— 那里没有 `route.params.id`，
    只认 `context.project_id` 的话「查一下订单中心的接口」永远查不到。

    命中**唯一**才返回；零个或多个都返回 ``None``。多个时猜错项目比不猜
    更糟：用户会拿到另一个项目的接口清单，还以为是问的那个。
    """
    kw = _keyword(keyword)
    if not kw:
        return None
    pattern = _like_pattern(kw)
    rows = (await session.execute(
        select(Project.id).where(
            _visible_clause(user),
            or_(
                Project.name.like(pattern, escape="\\"),
                Project.code.like(pattern, escape="\\"),
            ),
        ).limit(2)   # 取两条就够判断唯一性
    )).scalars().all()
    return rows[0] if len(rows) == 1 else None


async def query_apis(
    session: AsyncSession, user: User, project_id: int | None, keyword: str,
    limit: int = DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    pid = await resolve_visible_project(session, user, project_id)
    if pid is None:
        return []

    stmt = select(Api).where(Api.project_id == pid)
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
