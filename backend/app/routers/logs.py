"""调用日志查询与清理路由。

接口设计：
- 列表：GET    /api/v1/projects/{project_id}/logs        （多条件筛选 + 分页）
- 详情：GET    /api/v1/logs/{log_id}
- 统计：GET    /api/v1/projects/{project_id}/logs/stats
- 清理：DELETE /api/v1/projects/{project_id}/logs        （手动，不自动 TTL）

权限：
- 列表 / 详情 / 统计：项目成员（含公开项目）
- 清理：仅 owner（避免误删历史排查数据）

详情接口拿到 log 后还会校验关联项目权限，避免猜测 ID 越权。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    assert_member,
    get_current_user,
    load_project_or_404,
    require_member,
    require_owner,
)
from app.errors import AppError, ErrorCode
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.log import LogBrief, LogDeleteResult, LogDetail, LogStats

router = APIRouter()


def _build_filters(
    project_id: int,
    method: str | None,
    status: int | None,
    path_like: str | None,
    since: datetime | None,
    until: datetime | None,
    matched_rule: str | None,
    api_id: int | None = None,
    example_id: int | None = None,
    unmatched_only: bool = False,
    api_name_like: str | None = None,
):
    """组装 where 条件列表，方便 list/stats/delete 共享。"""
    conds = [or_(RequestLog.project_id == project_id, RequestLog.project_id.is_(None))]
    if method:
        conds.append(RequestLog.request_method == method.strip().upper())
    if status is not None:
        conds.append(RequestLog.response_status == status)
    if path_like:
        conds.append(RequestLog.request_path.like(f"%{path_like}%"))
    if since is not None:
        conds.append(RequestLog.created_at >= since)
    if until is not None:
        conds.append(RequestLog.created_at <= until)
    if matched_rule:
        conds.append(RequestLog.matched_rule == matched_rule)
    if api_id is not None:
        conds.append(RequestLog.api_id == api_id)
    if example_id is not None:
        conds.append(RequestLog.example_id == example_id)
    if unmatched_only:
        conds.append(RequestLog.api_id.is_(None))
    if api_name_like:
        conds.append(RequestLog.api_name.like(f"%{api_name_like}%"))
    return conds


@router.get(
    "/projects/{project_id}/logs",
    response_model=PaginatedResponse[LogBrief],
)
async def list_logs(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    method: str | None = Query(None, description="按 method 过滤"),
    status: int | None = Query(None, ge=100, le=599, description="按响应状态码过滤"),
    path: str | None = Query(None, description="按请求路径模糊匹配"),
    matched_rule: str | None = Query(
        None, description="exact/template/regex/not_matched"
    ),
    api_id: int | None = Query(None, description="按接口 ID 过滤"),
    example_id: int | None = Query(None, description="按 Stub ID 过滤"),
    api_name: str | None = Query(None, description="按接口名称模糊匹配"),
    since: datetime | None = Query(None, description="起始时间（含）"),
    until: datetime | None = Query(None, description="截止时间（含）"),
    unmatched_only: bool = Query(False, description="仅显示未命中日志"),
) -> PaginatedResponse[LogBrief]:
    """日志列表（按 created_at 倒序）。"""
    conds = _build_filters(
        project.id, method, status, path, since, until, matched_rule,
        api_id, example_id, unmatched_only, api_name,
    )

    total = (
        await session.execute(
            select(func.count(RequestLog.id)).where(and_(*conds))
        )
    ).scalar_one()

    rows = (
        await session.execute(
            select(RequestLog)
            .where(and_(*conds))
            .order_by(RequestLog.created_at.desc(), RequestLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()

    return PaginatedResponse[LogBrief](
        items=[LogBrief.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/projects/{project_id}/logs/export")
async def export_logs(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
    method: str | None = Query(None),
    status: int | None = Query(None, ge=100, le=599),
    path: str | None = Query(None),
    matched_rule: str | None = Query(None),
    api_id: int | None = Query(None),
    example_id: int | None = Query(None),
    api_name: str | None = Query(None),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    unmatched_only: bool = Query(False),
    format: str = Query("csv", pattern="^(csv|json)$"),
) -> StreamingResponse:
    """REQ-023：按当前筛选导出日志（CSV/JSON），上限 20000 条防爆内存。"""
    import csv
    import io
    import json as _json

    conds = _build_filters(
        project.id, method, status, path, since, until, matched_rule,
        api_id, example_id, unmatched_only, api_name,
    )
    rows = (
        await session.execute(
            select(RequestLog)
            .where(and_(*conds))
            .order_by(RequestLog.created_at.desc(), RequestLog.id.desc())
            .limit(20000)
        )
    ).scalars().all()

    cols = ["id", "created_at", "request_method", "request_path", "api_name",
            "example_name", "response_status", "latency_ms", "matched_rule", "client_ip"]

    def _row(r: RequestLog) -> list:
        return [r.id, r.created_at.isoformat() if r.created_at else "",
                r.request_method, r.request_path, r.api_name or "",
                r.example_name or "", r.response_status, r.latency_ms,
                r.matched_rule or "", r.client_ip or ""]

    if format == "json":
        buf = io.StringIO()
        _json.dump([dict(zip(cols, _row(r))) for r in rows], buf, ensure_ascii=False)
        data = buf.getvalue().encode("utf-8")
        media, fname = "application/json", f"logs-{project.code}.json"
    else:
        buf = io.StringIO(newline="")
        w = csv.writer(buf)
        w.writerow(cols)
        w.writerows(_row(r) for r in rows)
        data = buf.getvalue().encode("utf-8-sig")  # BOM：Excel 直接认中文
        media, fname = "text/csv", f"logs-{project.code}.csv"

    return StreamingResponse(
        iter([data]),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/logs/{log_id}", response_model=LogDetail)
async def get_log_detail(
    log_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> RequestLog:
    """单条日志详情，含完整 request/response body。"""
    log = (
        await session.execute(
            select(RequestLog).where(RequestLog.id == log_id)
        )
    ).scalar_one_or_none()
    if log is None:
        raise AppError(ErrorCode.NOT_FOUND, f"日志 {log_id} 不存在")

    # project_id 为 None 的未命中日志，允许项目成员查看
    if log.project_id is not None:
        project = await load_project_or_404(session, log.project_id)
        await assert_member(session, project, current_user)
    else:
        # 未命中日志：仅校验当前用户已登录（上方已 Depends(get_current_user)）
        pass
    return log


@router.get(
    "/projects/{project_id}/logs/stats",
    response_model=LogStats,
)
async def log_stats(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LogStats:
    """日志统计：总数 / 最早 / 最近 / 体积估算。"""
    total = (
        await session.execute(
            select(func.count(RequestLog.id)).where(
                or_(RequestLog.project_id == project.id, RequestLog.project_id.is_(None))
            )
        )
    ).scalar_one()

    earliest = (
        await session.execute(
            select(func.min(RequestLog.created_at)).where(
                or_(RequestLog.project_id == project.id, RequestLog.project_id.is_(None))
            )
        )
    ).scalar_one()
    latest = (
        await session.execute(
            select(func.max(RequestLog.created_at)).where(
                or_(RequestLog.project_id == project.id, RequestLog.project_id.is_(None))
            )
        )
    ).scalar_one()

    # 估算 body 占用：request_body + response_body 的字节数之和
    # 用 length() 函数，跨 MySQL/SQLite 都可用
    size_expr = func.coalesce(
        func.sum(
            func.coalesce(func.length(RequestLog.request_body), 0)
            + func.coalesce(func.length(RequestLog.response_body), 0)
        ),
        0,
    )
    size = (
        await session.execute(
            select(size_expr).where(
                or_(RequestLog.project_id == project.id, RequestLog.project_id.is_(None))
            )
        )
    ).scalar_one()

    def _scope(stmt):
        return stmt.where(
            or_(RequestLog.project_id == project.id, RequestLog.project_id.is_(None))
        )

    matched_count = (
        await session.execute(
            _scope(select(func.count(RequestLog.id))).where(
                RequestLog.matched_rule.notin_(["not_found_api", "not_matched"])
            )
        )
    ).scalar_one()
    unmatched_count = total - matched_count
    s2xx = (
        await session.execute(
            _scope(select(func.count(RequestLog.id))).where(
                RequestLog.response_status >= 200, RequestLog.response_status < 300
            )
        )
    ).scalar_one()
    s4xx = (
        await session.execute(
            _scope(select(func.count(RequestLog.id))).where(
                RequestLog.response_status >= 400, RequestLog.response_status < 500
            )
        )
    ).scalar_one()
    s5xx = (
        await session.execute(
            _scope(select(func.count(RequestLog.id))).where(RequestLog.response_status >= 500)
        )
    ).scalar_one()
    avg_lat = (
        await session.execute(_scope(select(func.avg(RequestLog.latency_ms))))
    ).scalar_one()
    slow_rows = (
        await session.execute(
            _scope(
                select(RequestLog.request_path, RequestLog.latency_ms)
                .order_by(RequestLog.latency_ms.desc())
                .limit(5)
            )
        )
    ).all()
    miss_rows = (
        await session.execute(
            _scope(
                select(RequestLog.request_path, func.count(RequestLog.id).label("n"))
                .where(RequestLog.matched_rule.in_(["not_found_api", "not_matched"]))
                .group_by(RequestLog.request_path)
                .order_by(func.count(RequestLog.id).desc())
                .limit(5)
            )
        )
    ).all()

    return LogStats(
        total=total,
        earliest_at=earliest,
        latest_at=latest,
        estimated_bytes=int(size or 0),
        matched_count=matched_count,
        unmatched_count=unmatched_count,
        status_2xx=s2xx,
        status_4xx=s4xx,
        status_5xx=s5xx,
        avg_latency_ms=round(float(avg_lat or 0), 1),
        top_slow=[{"path": p, "latency_ms": ms} for p, ms in slow_rows],
        top_miss=[{"path": p, "count": n} for p, n in miss_rows],
    )


@router.post(
    "/projects/{project_id}/logs/clean-expired",
    response_model=LogDeleteResult,
)
async def clean_expired_logs(
    project: Annotated[Project, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LogDeleteResult:
    """REQ-023：按项目保留期清理过期日志。未设置保留期（NULL）则 400。"""
    from datetime import timedelta, timezone

    days = project.log_retention_days
    if not days:
        raise AppError(ErrorCode.BAD_REQUEST, "未设置日志保留期，请先在项目设置中配置")
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    result = await session.execute(
        delete(RequestLog).where(
            RequestLog.project_id == project.id, RequestLog.created_at < cutoff
        )
    )
    await session.commit()
    return LogDeleteResult(deleted=result.rowcount or 0)


@router.delete(
    "/projects/{project_id}/logs",
    response_model=LogDeleteResult,
)
async def clear_logs(
    project: Annotated[Project, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
    method: str | None = Query(None),
    status: int | None = Query(None, ge=100, le=599),
    path: str | None = Query(None),
    matched_rule: str | None = Query(None),
    api_id: int | None = Query(None),
    example_id: int | None = Query(None),
    api_name: str | None = Query(None, description="按接口名称模糊匹配"),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    unmatched_only: bool = Query(False, description="仅清理未命中日志"),
    ids: list[int] | None = Query(None),
) -> LogDeleteResult:
    """手动清理日志，支持与列表相同的筛选条件。

    传 ids = 只删指定的日志（用于列表勾选删除）；
    不传任何筛选条件也不传 ids = 删除整个项目的全部日志，请前端二次确认。
    """
    conds = _build_filters(
        project.id, method, status, path, since, until, matched_rule,
        api_id, example_id, unmatched_only, api_name,
    )
    if ids:
        conds.append(RequestLog.id.in_(ids))
    result = await session.execute(delete(RequestLog).where(and_(*conds)))
    await session.commit()
    # result.rowcount 在 sqlalchemy async + sqlite 上是可用的
    return LogDeleteResult(deleted=result.rowcount or 0)
