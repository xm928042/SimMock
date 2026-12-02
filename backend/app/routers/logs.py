"""调用日志查询与清理路由。

接口设计：
- 列表：GET    /api/v1/projects/{project_id}/logs        （多条件筛选 + 分页）
- 详情：GET    /api/v1/logs/{log_id}
- 清理：DELETE /api/v1/projects/{project_id}/logs        （手动，不自动 TTL）

权限：
- 列表 / 详情：项目真实成员（含 viewer；公开项目访客不放行）
- 清理：仅 owner（避免误删历史排查数据）

详情接口拿到 log 后还会校验关联项目权限，避免猜测 ID 越权。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.db import get_session
from app.utils.redact import redact_path
from app.deps import (
    assert_member_only,
    get_current_user,
    load_project_or_404,
    require_admin,
    require_member_only,
    require_member_strict,
    require_owner,
)
from app.errors import AppError, ErrorCode
from app.utils.datetimes import to_local_text
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.example import ExampleRead
from app.schemas.log import (
    LastRequestContext,
    LogBrief,
    LogDeleteResult,
    LogDetail,
    LogStatsResponse,
    LogToExampleRequest,
)
from app.services.audit_writer import write_audit
from app.utils.pagination import MAX_PAGE, page_offset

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
    matched_only: bool = False,
):
    """组装 where 条件列表，方便 list/stats/delete 共享。

        P0-1：默认只查本项目（project_id == id）。project_id IS NULL 的孤儿日志
        （project_code 完全不存在时的外部探测）只进 admin 全局视口，
        不再混入任何项目的列表/统计/导出/清理。
    """
    conds = [RequestLog.project_id == project_id]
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
    if matched_only:
        conds.append(RequestLog.api_id.is_not(None))
    if api_name_like:
        conds.append(RequestLog.api_name.like(f"%{api_name_like}%"))
    return conds


def _recordable_headers(raw: object) -> dict | None:
    """录制响应头：丢弃脱敏占位与敏感头，避免把 *** 写进 Stub 永久回放。"""
    if not isinstance(raw, dict):
        return None
    from app.services.log_writer import _sensitive_name

    out = {}
    for key, value in raw.items():
        if _sensitive_name(str(key)):
            continue
        if isinstance(value, str) and value.strip() == "***":
            continue
        out[key] = value
    return out or None


@router.get(
    "/projects/{project_id}/logs/stats",
    response_model=LogStatsResponse,
)
async def log_stats(
    project: Annotated[Project, Depends(require_member_only)],
    session: Annotated[AsyncSession, Depends(get_session)],
    since: datetime | None = Query(None, description="起始时间（含）"),
    until: datetime | None = Query(None, description="截止时间（含）"),
    bucket: str | None = Query(None, description="hour/day；不传按范围自动"),
) -> LogStatsResponse:
    """项目级调用统计：QPS、错误率、P50/P95/P99、404 Top、慢接口、僵尸 Stub。"""
    from app.services.log_stats import compute_stats

    return await compute_stats(session, project.id, since, until, bucket)


@router.get(
    "/projects/{project_id}/logs",
    response_model=PaginatedResponse[LogBrief],
)
async def list_logs(
    project: Annotated[Project, Depends(require_member_only)],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1, le=MAX_PAGE),
    page_size: int = Query(20, ge=1, le=200),
    method: str | None = Query(None, description="按 method 过滤"),
    status: int | None = Query(None, ge=100, le=599, description="按响应状态码过滤"),
    path: str | None = Query(None, description="按请求路径模糊匹配"),
    matched_rule: str | None = Query(
        None, description="exact/template/regex/not_matched"
    ),
    api_id: int | None = Query(None, description="按接口 ID 过滤"),
    example_id: int | None = Query(None, description="按模板 ID 过滤"),
    api_name: str | None = Query(None, description="按接口名称模糊匹配"),
    since: datetime | None = Query(None, description="起始时间（含）"),
    until: datetime | None = Query(None, description="截止时间（含）"),
    unmatched_only: bool = Query(False, description="仅显示未命中日志"),
    matched_only: bool = Query(False, description="仅显示已命中日志"),
) -> PaginatedResponse[LogBrief]:
    """日志列表（按 created_at 倒序）。"""
    conds = _build_filters(
        project.id, method, status, path, since, until, matched_rule,
        api_id, example_id, unmatched_only, api_name, matched_only,
    )

    total = (
        await session.execute(
            select(func.count(RequestLog.id)).where(and_(*conds))
        )
    ).scalar_one()

    rows = (
        await session.execute(
            select(RequestLog)
            .options(
                load_only(
                    RequestLog.id,
                    RequestLog.project_id,
                    RequestLog.api_id,
                    RequestLog.api_name,
                    RequestLog.example_id,
                    RequestLog.example_name,
                    RequestLog.request_method,
                    RequestLog.request_path,
                    RequestLog.response_status,
                    RequestLog.latency_ms,
                    RequestLog.delay_ms,
                    RequestLog.total_ms,
                    RequestLog.client_ip,
                    RequestLog.matched_rule,
                    RequestLog.ai_step_id,
                    RequestLog.ai_actor,
                    RequestLog.created_at,
                )
            )
            .where(and_(*conds))
            .order_by(RequestLog.created_at.desc(), RequestLog.id.desc())
            .offset(page_offset(page, page_size))
            .limit(page_size)
        )
    ).scalars().all()

    return PaginatedResponse[LogBrief](
        items=[LogBrief.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/projects/{project_id}/logs/last-request",
    response_model=LastRequestContext | None,
)
async def get_last_request_context(
    project: Annotated[Project, Depends(require_member_only)],
    session: Annotated[AsyncSession, Depends(get_session)],
    api_id: int = Query(..., ge=1, description="接口 ID（必须属于路径中的项目）"),
) -> LastRequestContext | None:
    """该接口最近一次调用的请求上下文，供编辑器实时预览回显。

    - 权限与日志列表一致：项目真实成员（含 viewer）。
    - `api_id` 必须属于本项目，否则按 404 处理，避免借接口 ID 探测他人日志。
    - 无记录返回 `null`，前端据此走「没有调用记录」的提示。
    - 只返回预览需要的请求上下文（方法/路径/头/query/body/IP）；
      头/query/body 复用日志读侧的脱敏函数。
    """
    api = (
        await session.execute(select(Api).where(Api.id == api_id))
    ).scalar_one_or_none()
    if api is None or api.project_id != project.id:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"API {api_id} 不存在",
            key="errors.api.notFound",
            params={"p1": str(api_id)},
        )
    log = (
        await session.execute(
            select(RequestLog)
            .options(
                load_only(
                    RequestLog.id,
                    RequestLog.created_at,
                    RequestLog.request_method,
                    RequestLog.request_path,
                    RequestLog.request_headers,
                    RequestLog.request_query,
                    RequestLog.request_body,
                    RequestLog.client_ip,
                )
            )
            .where(
                RequestLog.project_id == project.id,
                RequestLog.api_id == api.id,
            )
            .order_by(RequestLog.created_at.desc(), RequestLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if log is None:
        return None
    return LastRequestContext(
        log_id=log.id,
        created_at=log.created_at,
        request_method=log.request_method,
        request_path=log.request_path,
        request_headers=log.request_headers,
        request_query=log.request_query,
        request_body=log.request_body,
        client_ip=log.client_ip,
    )


def _csv_cell(value: Any) -> Any:
    # CSV 公式注入：client_ip 来自可伪造的 X-Forwarded-For，request_path/
    # api_name 也由用户可控。Excel 会把 = + - @ 开头当公式/DDE 执行。
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@router.get("/projects/{project_id}/logs/export")
async def export_logs(
    project: Annotated[Project, Depends(require_member_only)],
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
    matched_only: bool = Query(False),
    format: str = Query("csv", pattern="^(csv|json)$"),
) -> StreamingResponse:
    """按当前筛选导出日志（CSV/JSON），上限 20000 条防爆内存。"""
    import csv
    import io
    import json as _json

    conds = _build_filters(
        project.id, method, status, path, since, until, matched_rule,
        api_id, example_id, unmatched_only, api_name, matched_only,
    )
    rows = (
        await session.execute(
            select(
                RequestLog.id,
                RequestLog.created_at,
                RequestLog.request_method,
                RequestLog.request_path,
                RequestLog.api_name,
                RequestLog.example_name,
                RequestLog.response_status,
                RequestLog.latency_ms,
                RequestLog.matched_rule,
                RequestLog.client_ip,
            )
            .where(and_(*conds))
            .order_by(RequestLog.created_at.desc(), RequestLog.id.desc())
            .limit(20000)
        )
    ).all()

    cols = ["id", "created_at", "request_method", "request_path", "api_name",
            "example_name", "response_status", "latency_ms", "matched_rule", "client_ip"]

    def _values(r: Any) -> list:
        # created_at 转本机时区文本：库里是 UTC，直接 isoformat() 导出的是
        # UTC 墙钟，用户在本机（UTC+8）打开 Excel 看到的时间比界面少 8 小时
        # 与 mock 响应体/变量值同一口径。
        return [
            r.id, to_local_text(r.created_at) if r.created_at else "",
            r.request_method, redact_path(r.request_path), r.api_name or "",
            r.example_name or "", r.response_status, r.latency_ms,
            r.matched_rule or "", r.client_ip or "",
        ]

    if format == "json":
        # JSON 是机器可读格式，不能套 CSV 的公式注入前缀（会把 "-x" 变成 "'-x"）。
        buf = io.StringIO()
        _json.dump([dict(zip(cols, _values(r))) for r in rows], buf, ensure_ascii=False)
        data = buf.getvalue().encode("utf-8")
        media, fname = "application/json", f"logs-{project.code}.json"
    else:
        buf = io.StringIO(newline="")
        w = csv.writer(buf)
        w.writerow(cols)
        w.writerows([_csv_cell(v) for v in _values(r)] for r in rows)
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
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"日志 {log_id} 不存在",
            key="errors.log.notFound",
            params={"p1": str(log_id)},
        )

    if log.project_id is not None:
        project = await load_project_or_404(session, log.project_id)
        await assert_member_only(session, project, current_user)
    elif not getattr(current_user, "is_admin", False):
        # project_id 为 NULL 的未命中日志不属于任何项目，无法用项目成员
        # 关系判定归属；若只校验"已登录"，任意账号可枚举 id 读取他人
        # 请求头/body（CI 打错项目编码时 Authorization 会直接泄漏）。
        # 只有管理员能看，且用 404 避免暴露日志是否存在。
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"日志 {log_id} 不存在",
            key="errors.log.notFound",
            params={"p1": str(log_id)},
        )
    return log


@router.post(
    "/projects/{project_id}/logs/{log_id}/to-example",
    response_model=ExampleRead,
)
async def log_to_example(
    log_id: int,
    project: Annotated[Project, Depends(require_member_strict)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: Annotated[LogToExampleRequest | None, Body()] = None,
) -> ApiExample:
    """把一条调用日志录成该接口下的默认 Stub。

        仅项目可写成员；无 api_id（未命中）或响应体为空时 400，提示先建接口。
        同 api + 状态码 + 正文已存在则直接返回，避免重复点击产生重复模板。

        日志详情展示的是脱敏副本，而录制优先写 ``response_body_raw``。两者确有
        差异时必须先确认（409 ``errors.log.rawConfirmRequired``）；确认后才写，
        且权限、展示脱敏、mock 读取都不因此放宽。无差异时保持原静默幂等。
    """
    confirm_raw = bool(payload.confirm_raw) if payload is not None else False
    log = (
        await session.execute(select(RequestLog).where(RequestLog.id == log_id))
    ).scalar_one_or_none()
    if log is None or log.project_id != project.id:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"日志 {log_id} 不存在",
            key="errors.log.notFound",
            params={"p1": str(log_id)},
        )
    if log.api_id is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该日志未命中接口，请先创建接口再录制",
            key="errors.log.noApiForRecord",
        )
    if (log.matched_rule or "") == "not_matched":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该日志是未命中任何模板的兜底响应，录制会变成永久错误默认值；请先补全匹配条件",
            key="errors.log.fallbackNotRecordable",
        )
    api = (
        await session.execute(
            select(Api).where(Api.id == log.api_id, Api.project_id == project.id)
        )
    ).scalar_one_or_none()
    if api is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "日志关联的接口不存在",
            key="errors.log.apiMissing",
        )
    # response_body 是脱敏后的展示副本（可能含 ***），录制必须用原始副本；
    # 旧日志没有 raw 列时退回展示副本，并在发现 *** 时拒绝，避免把脱敏占位
    # 写进 Stub 变成永久错误数据。
    raw_body = getattr(log, "response_body_raw", None)
    body = raw_body if raw_body is not None else (log.response_body or "")
    if not body:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该日志没有响应体，无法录制",
            key="errors.log.emptyBody",
        )
    if raw_body is None and "***" in body:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该日志的响应体已脱敏，无法还原为模板；请重新发起一次调用后再录制",
            key="errors.log.maskedBody",
        )
    status = int(log.response_status or 200)
    # 写侧正文有 1MB 上限；查重必须用同一份截断后的正文，否则大响应体
    # 永远命中不了已有模板，用户每次点击都要重新确认并叠加一条新模板。
    stored_body = body[:1_000_000]
    from app.services.example_defaults import lock_api_for_write

    # 先锁父 API 串行化同一接口的录制；再用 locking read 查重（普通 SELECT
    # 在 REPEATABLE READ 下用的是等锁前的旧快照，会看不到并发方刚插入的行，
    # 12 并发实测会生成 12 条同 body 的 Stub）。
    await lock_api_for_write(session, api.id)
    existing = (
        await session.execute(
            select(ApiExample).where(
                ApiExample.api_id == api.id,
                ApiExample.status_code == status,
                ApiExample.response_body == stored_body,
            ).limit(1).with_for_update()
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    if raw_body is None:
        # 0067 之前的历史行没有 raw 列，存储体可能是未脱敏原文；而日志详情
        # （响应头同理），必须按旧口径拒绝，不能让「raw is None」成为绕过
        # 知情确认的通道。放在 existing 之后：已有同正文模板时没有新发布，
        # 保持原幂等语义。
        from app.services.log_writer import redact_body, redact_response_headers

        displayed_headers = redact_response_headers(
            log.response_headers if isinstance(log.response_headers, dict) else None
        ) or {}
        displayed_body = redact_body(log.response_body, displayed_headers)
        # 只比较真正会被写进模板的头（_recordable_headers 会丢弃敏感头与
        # "***" 占位）。Set-Cookie 这类展示时被掩码、写入时被丢弃的头不构成
        # 「发布未展示内容」，不能因全字典不等而误杀安全的历史行。
        recordable_headers = _recordable_headers(log.response_headers) or {}
        headers_hidden = any(
            displayed_headers.get(key) != value
            for key, value in recordable_headers.items()
        )
        if (displayed_body or "") != (log.response_body or "") or headers_hidden:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该日志的响应体已脱敏，无法还原为模板；请重新发起一次调用后再录制",
                key="errors.log.maskedBody",
            )
    # 日志详情展示的是 ``response_body``（写入时脱敏的副本），录制用的是
    # ``response_body_raw``。两者确有差异时，用户点击那一刻只看到了掩码，
    # 必须先把「将发布未脱敏原文」说清楚并拿到显式确认；公开项目的模板
    # 可免认证读取，这一差异尤其需要知情。无差异（含两边相同）不弹确认，
    # 保持原静默幂等；旧日志没有 raw 时仍走上面的 maskedBody 400。
    if (
        raw_body is not None
        and raw_body != (log.response_body or "")
        and not confirm_raw
    ):
        raise AppError(
            ErrorCode.CONFLICT,
            "该日志的详情显示的是脱敏副本；录制会把未脱敏的原始响应发布为默认模板"
            "（公开项目的调用方可直接读取）。确认继续？",
            key="errors.log.rawConfirmRequired",
        )
    fmt = "json"
    try:
        import json as _json
        _json.loads(body)
    except (ValueError, TypeError):
        fmt = "text"
    from app.services.example_defaults import clear_other_defaults

    # 与 fallback 录制同口径：新录制的默认 Stub 必须顶掉旧默认，
    # 否则多默认时旧行按 created_at 先赢，录制结果不生效。
    await clear_other_defaults(session, api.id, keep_id=None)
    ex = ApiExample(
        api_id=api.id,
        name=f"录制 {log.request_method or 'GET'} {redact_path(log.request_path) or api.path}"[:100],
        status_code=status,
        response_headers=_recordable_headers(log.response_headers),
        response_body=stored_body,
        response_format=fmt,
        is_default=True,
        is_recorded=True,
    )
    session.add(ex)
    await session.flush()
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="create_from_log",
        resource_type="example",
        resource_id=ex.id,
        resource_name=ex.name,
        snapshot_before={"log_id": log_id},
        snapshot_after=ExampleRead.model_validate(ex).model_dump(mode="json"),
    )
    await session.commit()
    await session.refresh(ex)
    return ex


@router.post(
    "/projects/{project_id}/logs/clean-expired",
    response_model=LogDeleteResult,
)
async def clean_expired_logs(
    project: Annotated[Project, Depends(require_owner)],
) -> LogDeleteResult:
    """按项目保留期清理过期日志。未设置保留期（NULL）则 400。

        起改为分批 DELETE（每批 5000），避免千万级单条 DELETE 长时间锁表。
    """
    if not project.log_retention_days:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "未设置日志保留期，请先在项目设置中配置",
            key="errors.log.retentionUnset",
        )
    from app.services.log_retention import cleanup_once

    result = await cleanup_once(project_id=project.id)
    if result.get("locked"):
        raise AppError(
            ErrorCode.CONFLICT,
            "已有日志清理任务在运行，请稍后重试",
            key="errors.log.cleanupRunning",
        )
    return LogDeleteResult(deleted=int(result.get("deleted", 0)))


@router.post("/system/logs/cleanup")
async def cleanup_all_expired_logs(
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    """管理员手动触发全量清理（所有设置了保留期的项目）。"""
    from app.services.log_retention import DEFAULT_BATCH_SIZE, cleanup_once
    from app.services.system_settings import get_int_setting

    batch = await get_int_setting(session, "log_cleanup_batch", DEFAULT_BATCH_SIZE)
    result = await cleanup_once(batch_size=max(100, min(50000, batch)))
    return {
        "deleted": int(result.get("deleted", 0)),
        "projects": int(result.get("projects", 0)),
        "batches": int(result.get("batches", 0)),
        "locked": bool(result.get("locked", False)),
    }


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
    matched_only: bool = Query(False, description="仅清理已命中日志"),
    ids: list[int] | None = Query(None),
) -> LogDeleteResult:
    """手动清理日志，支持与列表相同的筛选条件。

    传 ids = 只删指定的日志（用于列表勾选删除）；
    不传任何筛选条件也不传 ids = 删除整个项目的全部日志，请前端二次确认。
    """
    conds = _build_filters(
        project.id, method, status, path, since, until, matched_rule,
        api_id, example_id, unmatched_only, api_name, matched_only,
    )
    if ids:
        conds.append(RequestLog.id.in_(ids))
    result = await session.execute(delete(RequestLog).where(and_(*conds)))
    await session.commit()
    from app.services import log_stats

    log_stats.clear_cache(project.id)
    # result.rowcount 在 sqlalchemy async + sqlite 上是可用的
    return LogDeleteResult(deleted=result.rowcount or 0)
