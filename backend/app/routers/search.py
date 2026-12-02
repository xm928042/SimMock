"""全局搜索：项目 / 接口 path 或 ID / 模板名或 ID / 日志 request_id。

鉴权按可见项目过滤（owner∪member∪public，admin 全量），每类上限 10 条。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.db import get_session
from app.utils.redact import redact_path
from app.deps import get_current_user
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.request_log import RequestLog
from app.models.user import User
from app.services.log_visibility import member_project_ids

router = APIRouter()


class SearchResult(BaseModel):
    projects: list[dict[str, Any]] = Field(default_factory=list)
    apis: list[dict[str, Any]] = Field(default_factory=list)
    examples: list[dict[str, Any]] = Field(default_factory=list)
    logs: list[dict[str, Any]] = Field(default_factory=list)
    # project_id → 项目名。**必须由后端给**：projects 只含名字本身命中关键词的项目，
    # 靠接口/模板/日志命中的那些项目不在其中（搜 `/order` 命中 10 个接口时 projects
    # 是空数组），前端拿不到名字就只能显示裸 id —— 用户仍然不知道这条属于哪个项目。
    # 键是字符串：JSON object 的 key 只能是字符串。
    project_names: dict[str, str] = Field(default_factory=dict)


async def _visible_project_ids(
    session: AsyncSession, user: User
) -> list[int] | None:
    """返回可见项目 id 列表；admin 返回 None（不限）。"""
    if getattr(user, "is_admin", False):
        return None
    joined = select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)
    rows = (
        await session.execute(
            select(Project.id).where(
                or_(
                    Project.owner_id == user.id,
                    Project.id.in_(joined),
                    Project.is_public.is_(True),
                )
            )
        )
    ).all()
    return [r[0] for r in rows]


@router.get("/search", response_model=SearchResult)
async def global_search(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    q: str = Query(..., min_length=1, max_length=100),
) -> SearchResult:
    like = f"%{q.strip()}%"
    # 纯数字关键词同时按 **ID 精确匹配** 接口 / 模板 / 日志（日志本来就只认 ID）。
    # 接口树每行显示数字 ID、模板卡片也带编号，用户会把 ID 直接粘进搜索框；
    # 只走 LIKE 时数字永远 No matches。
    digits = int(q.strip()) if q.strip().isdigit() else None
    pids = await _visible_project_ids(session, current_user)
    # 日志摘要与「能看到日志页」同口径：public-only 的访客搜得到也点不开（日志页 403）。
    log_pids = await member_project_ids(session, current_user)

    def _scope(stmt, col):
        return stmt.where(col.in_(pids)) if pids is not None else stmt

    projects = (
        (
            await session.execute(
                _scope(
                    select(Project)
                    .options(load_only(Project.id, Project.code, Project.name))
                    .where(
                        or_(Project.name.like(like), Project.code.like(like))
                    ),
                    Project.id,
                )
                .order_by(Project.id.desc())
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    api_conds = [Api.path.like(like), Api.name.like(like)]
    if digits is not None:
        api_conds.append(Api.id == digits)
    apis = (
        (
            await session.execute(
                _scope(
                    select(Api)
                    .options(
                        load_only(
                            Api.id,
                            Api.project_id,
                            Api.method,
                            Api.path,
                            Api.name,
                        )
                    )
                    .where(or_(*api_conds)),
                    Api.project_id,
                )
                .order_by(Api.id.desc())
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    # 模板**独立检索**（不能再套 `api_id IN (命中的接口)`）：用户搜的是模板名/编号，
    # 不需要知道它挂在哪个接口下。旧实现要求接口先命中关键词，搜「默认响应」时
    # 接口不命中、api_ids 为空，模板分支整段跳过 —— 永远 No matches。
    ex_conds = [ApiExample.name.like(like)]
    if digits is not None:
        ex_conds.append(ApiExample.id == digits)
    ex_rows = (
        (
            await session.execute(
                # P1-3：examples 查询 join Api 复用项目可见性约束，不依赖内存映射——
                # 接口取 top10 截断时映射缺失会吐 project_id=None，前端跳转 404。
                _scope(
                    select(ApiExample, Api.project_id)
                    .options(
                        load_only(
                            ApiExample.id,
                            ApiExample.api_id,
                            ApiExample.name,
                        )
                    )
                    .join(Api, Api.id == ApiExample.api_id)
                    .where(or_(*ex_conds)),
                    Api.project_id,
                )
                .order_by(ApiExample.id.desc())
                .limit(10)
            )
        )
        .all()
    )
    # ⚠️ 这里必须单独存 [(example, project_id), ...] 配对，**不要**并进任何
    # 以 id 为键的 dict：examples 的键空间是 ApiExample.id，与 Api.id 是两张
    # 独立自增表，删旧接口再新建、或导入历史数据时两个空间必然交错。
    # 混用不会报错（键都是 int），只会静默串值 —— 实测 api id {1,2} ×
    # example id {1,2} 交叉时 2/2 行挂到错误项目上，用户点进一个看不到该接口
    # 的项目页。回归测试见 test_global_search_examples_do_not_share_api_keyspace。
    examples = [(row[0], row[1]) for row in ex_rows]
    logs: list = []
    if q.strip().isdigit():
        log = (
            await session.execute(
                select(RequestLog)
                .options(
                    load_only(
                        RequestLog.id,
                        RequestLog.project_id,
                        RequestLog.request_path,
                        RequestLog.response_status,
                    )
                )
                .where(RequestLog.id == int(q.strip()))
            )
        ).scalar_one_or_none()
        if log is not None and (
            log_pids is None or log.project_id in log_pids
        ):
            logs = [log]

    # 把四类命中涉及到的 project_id 一次性查回名字（单次 IN 查询，不是 N+1）。
    # 只查**命中的** id：全表拉一遍在项目多的部署上会白扫。
    needed = {a.project_id for a in apis}
    needed |= {pid for _e, pid in examples}
    needed |= {g.project_id for g in logs}
    needed.discard(None)
    names: dict[str, str] = {}
    if needed:
        rows = (
            await session.execute(
                _scope(select(Project.id, Project.name), Project.id).where(Project.id.in_(needed))
            )
        ).all()
        names = {str(pid): pname for pid, pname in rows}

    return SearchResult(
        projects=[{"id": p.id, "code": p.code, "name": p.name} for p in projects],
        apis=[{"id": a.id, "project_id": a.project_id, "method": a.method,
               "path": a.path, "name": a.name} for a in apis],
        examples=[{"id": e.id, "api_id": e.api_id,
                   "project_id": pid, "name": e.name} for e, pid in examples],
        logs=[{"id": g.id, "project_id": g.project_id, "path": redact_path(g.request_path),
               "status": g.response_status} for g in logs],
        project_names=names,
    )
