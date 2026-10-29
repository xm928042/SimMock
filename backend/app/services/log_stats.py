"""调用日志聚合统计（WP5）。

只读、按项目隔离；所有时间按 UTC naive 比较（与 RequestLog.created_at 一致）。
查询范围默认最近 24h，最长 90 天；大范围由日粒度承接，避免一次拉全表。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.example import ApiExample
from app.models.request_log import RequestLog
from app.utils.redact import redact_path
from app.schemas.log import (
    LogNeverHitStub,
    LogSlowApi,
    LogStatsPoint,
    LogStatsResponse,
    LogStatsSummary,
    LogStatusCount,
    LogUnmatchedPath,
)

MAX_RANGE_DAYS = 90


def _naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def normalize_range(
    since: datetime | None, until: datetime | None
) -> tuple[datetime, datetime]:
    end = _naive_utc(until) if until is not None else datetime.now(timezone.utc).replace(tzinfo=None)
    start = _naive_utc(since) if since is not None else end - timedelta(hours=24)
    if start > end:
        from app.errors import AppError, ErrorCode

        raise AppError(
            ErrorCode.BAD_REQUEST,
            "起始时间不能晚于截止时间",
            key="errors.stats.startAfterEnd",
        )
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        from app.errors import AppError, ErrorCode

        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"统计范围最长 {MAX_RANGE_DAYS} 天",
            key="errors.stats.rangeTooLong",
            params={"p1": str(MAX_RANGE_DAYS)},
        )
    return start, end


def _bucket_expr(bucket: str):
    fmt = "%Y-%m-%d %H:00:00" if bucket == "hour" else "%Y-%m-%d 00:00:00"
    return func.date_format(RequestLog.created_at, fmt)


def _floor(dt: datetime, bucket: str) -> datetime:
    if bucket == "hour":
        return dt.replace(minute=0, second=0, microsecond=0)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _iso_bucket(raw: str) -> str:
    return raw.replace(" ", "T") + "Z"


async def compute_stats(
    session: AsyncSession,
    project_id: int,
    since: datetime | None = None,
    until: datetime | None = None,
    bucket: str | None = None,
) -> LogStatsResponse:
    start, end = normalize_range(since, until)
    span = end - start
    if bucket not in (None, "hour", "day"):
        from app.errors import AppError, ErrorCode

        raise AppError(
            ErrorCode.BAD_REQUEST,
            "bucket 只支持 hour/day",
            key="errors.stats.badBucket",
        )
    if bucket is None:
        bucket = "hour" if span <= timedelta(hours=48) else "day"
    if bucket == "hour" and span > timedelta(days=7):
        # 避免 90 天 × 24 个点；大范围自动降日粒度
        bucket = "day"

    conds = [
        RequestLog.project_id == project_id,
        RequestLog.created_at >= start,
        RequestLog.created_at <= end,
    ]
    where = and_(*conds)

    # 总量 / 5xx / 未命中 / 平均耗时
    summary_row = (
        await session.execute(
            select(
                func.count(RequestLog.id).label("total"),
                func.sum(
                    case((RequestLog.response_status >= 500, 1), else_=0)
                ).label("errors"),
                func.sum(case((RequestLog.api_id.is_(None), 1), else_=0)).label(
                    "unmatched"
                ),
                func.avg(RequestLog.latency_ms).label("avg_ms"),
            ).where(where)
        )
    ).one()
    total = int(summary_row.total or 0)
    errors = int(summary_row.errors or 0)
    unmatched = int(summary_row.unmatched or 0)

    # MySQL 8 窗口函数求分位；latency_ms 为空的行不参与
    ranked = (
        select(
            RequestLog.latency_ms.label("v"),
            func.row_number()
            .over(order_by=RequestLog.latency_ms)
            .label("rn"),
            func.count().over().label("n"),
        )
        .where(where, RequestLog.latency_ms.isnot(None))
        .subquery()
    )
    pct_row = (
        await session.execute(
            select(
                func.max(
                    case((ranked.c.rn == func.ceil(ranked.c.n * 0.50), ranked.c.v))
                ).label("p50"),
                func.max(
                    case((ranked.c.rn == func.ceil(ranked.c.n * 0.95), ranked.c.v))
                ).label("p95"),
                func.max(
                    case((ranked.c.rn == func.ceil(ranked.c.n * 0.99), ranked.c.v))
                ).label("p99"),
            )
        )
    ).one()

    seconds = max(1.0, span.total_seconds())
    summary = LogStatsSummary(
        total=total,
        matched=total - unmatched,
        unmatched=unmatched,
        errors=errors,
        error_rate=round(errors / total, 4) if total else 0.0,
        qps=round(total / seconds, 3),
        avg_ms=round(float(summary_row.avg_ms), 1) if summary_row.avg_ms is not None else None,
        p50_ms=int(pct_row.p50) if pct_row.p50 is not None else None,
        p95_ms=int(pct_row.p95) if pct_row.p95 is not None else None,
        p99_ms=int(pct_row.p99) if pct_row.p99 is not None else None,
    )

    # 时间序列（补零）
    bucket_expr = _bucket_expr(bucket)
    tl_rows = (
        await session.execute(
            select(
                bucket_expr.label("bucket"),
                func.count(RequestLog.id).label("total"),
                func.sum(case((RequestLog.response_status >= 500, 1), else_=0)).label(
                    "errors"
                ),
                func.sum(case((RequestLog.api_id.is_(None), 1), else_=0)).label(
                    "unmatched"
                ),
                func.avg(RequestLog.latency_ms).label("avg_ms"),
            )
            .where(where)
            .group_by(bucket_expr)
            .order_by(bucket_expr)
        )
    ).all()
    by_bucket = {
        _iso_bucket(str(r.bucket)): r
        for r in tl_rows
        if r.bucket is not None
    }
    timeline: list[LogStatsPoint] = []
    cursor = _floor(start, bucket)
    step = timedelta(hours=1) if bucket == "hour" else timedelta(days=1)
    # 上限防御：即使调用方绕过 90 天校验，也不会生成无限点
    for _ in range(MAX_RANGE_DAYS * 24 + 2):
        if cursor > end:
            break
        key = cursor.strftime("%Y-%m-%dT%H:00:00Z" if bucket == "hour" else "%Y-%m-%dT00:00:00Z")
        row = by_bucket.get(key)
        timeline.append(
            LogStatsPoint(
                bucket=key,
                total=int(row.total or 0) if row else 0,
                errors=int(row.errors or 0) if row else 0,
                unmatched=int(row.unmatched or 0) if row else 0,
                avg_ms=round(float(row.avg_ms), 1)
                if row and row.avg_ms is not None
                else None,
            )
        )
        cursor += step

    status_rows = (
        await session.execute(
            select(
                RequestLog.response_status.label("status"),
                func.count(RequestLog.id).label("count"),
            )
            .where(where, RequestLog.response_status.isnot(None))
            .group_by(RequestLog.response_status)
            .order_by(func.count(RequestLog.id).desc())
            .limit(20)
        )
    ).all()
    status_codes = [
        LogStatusCount(status=int(r.status), count=int(r.count)) for r in status_rows
    ]

    unmatched_rows = (
        await session.execute(
            select(
                RequestLog.request_path.label("path"),
                func.count(RequestLog.id).label("count"),
            )
            .where(where, RequestLog.api_id.is_(None))
            .group_by(RequestLog.request_path)
            .order_by(func.count(RequestLog.id).desc())
            .limit(10)
        )
    ).all()
    top_unmatched = [
        LogUnmatchedPath(path=redact_path(r.path) or "(空路径)", count=int(r.count))
        for r in unmatched_rows
    ]

    slow_rows = (
        await session.execute(
            select(
                RequestLog.api_id,
                RequestLog.api_name,
                RequestLog.request_method,
                RequestLog.request_path,
                func.count(RequestLog.id).label("count"),
                func.avg(RequestLog.latency_ms).label("avg_ms"),
                func.max(RequestLog.latency_ms).label("max_ms"),
            )
            .where(
                where,
                RequestLog.api_id.isnot(None),
                RequestLog.latency_ms.isnot(None),
            )
            .group_by(
                RequestLog.api_id,
                RequestLog.api_name,
                RequestLog.request_method,
                RequestLog.request_path,
            )
            .order_by(func.avg(RequestLog.latency_ms).desc())
            .limit(10)
        )
    ).all()
    top_slow = [
        LogSlowApi(
            api_id=int(r.api_id),
            api_name=r.api_name,
            method=r.request_method,
            path=redact_path(r.request_path),
            count=int(r.count),
            avg_ms=round(float(r.avg_ms), 1) if r.avg_ms is not None else None,
            max_ms=int(r.max_ms) if r.max_ms is not None else None,
        )
        for r in slow_rows
    ]

    # 从未命中的 Stub：所选范围内 example_id 没出现在日志里
    hit = (
        select(RequestLog.example_id)
        .where(where, RequestLog.example_id.isnot(None))
        .distinct()
    )
    stub_rows = (
        await session.execute(
            select(
                ApiExample.id,
                ApiExample.name,
                Api.id.label("api_id"),
                Api.name.label("api_name"),
                Api.method,
                Api.path,
            )
            .join(Api, Api.id == ApiExample.api_id)
            .where(Api.project_id == project_id, ~ApiExample.id.in_(hit))
            .order_by(ApiExample.id.desc())
            .limit(50)
        )
    ).all()
    never_hit = [
        LogNeverHitStub(
            id=int(r.id),
            name=r.name,
            api_id=int(r.api_id),
            api_name=r.api_name,
            method=r.method,
            path=r.path,
        )
        for r in stub_rows
    ]

    return LogStatsResponse(
        since=start,
        until=end,
        bucket=bucket,
        summary=summary,
        timeline=timeline,
        status_codes=status_codes,
        top_unmatched=top_unmatched,
        top_slow=top_slow,
        never_hit_stubs=never_hit,
    )
