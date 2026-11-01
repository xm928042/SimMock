"""审计日志查询路由。

接口：
- 列表：GET /api/v1/projects/{project_id}/audit-logs           （单项目）
- 聚合：GET /api/v1/audit-logs                                   （跨项目，按权限过滤）
- 还原：POST /api/v1/audit-logs/{audit_id}/restore               （单条记录还原）

权限：
- 单项目接口：需要是项目成员
- 聚合接口：返回当前用户能访问的所有项目的审计日志（owner / member / public）
- 还原接口：需要对该项目有写权限（成员），且原日志的资源类型在白名单内
"""

import asyncio
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    assert_member_strict,
    get_current_user,
    load_project_or_404,
    require_admin,
    require_member_strict,
)
from app.errors import AppError, ErrorCode
from app.utils.datetimes import to_local_text
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.api import ApiRead
from app.schemas.audit import AuditLogRead
from app.schemas.common import PaginatedResponse
from app.schemas.directory import DirectoryRead
from app.schemas.example import ExampleRead
from app.services.audit_writer import truncated_fields, write_audit
from app.services.recycle import (
    RESTORE_BLOCKED_KEY,
    restore_api_from_snapshot,
    restore_directory_tree,
    restore_example_from_snapshot,
    restore_project_from_snapshot,
)
from app.utils.pagination import MAX_PAGE, page_offset

router = APIRouter()


def _apply_filters(stmt, resource_type, action, user_id, project_id,
                    since=None, until=None, keyword=None):
    from sqlalchemy import String as _String

    if resource_type:
        stmt = stmt.where(AuditLog.resource_type == resource_type)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if project_id is not None:
        stmt = stmt.where(AuditLog.project_id == project_id)
    if since is not None:
        stmt = stmt.where(AuditLog.created_at >= since)
    if until is not None:
        stmt = stmt.where(AuditLog.created_at <= until)
    if keyword and keyword.strip():
        # 快照 JSON 全文模糊：CAST 成文本后 LIKE（MySQL/SQLite 通用）
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(
            AuditLog.resource_name.like(kw)
            | AuditLog.snapshot_before.cast(_String).like(kw)
            | AuditLog.snapshot_after.cast(_String).like(kw)
        )
    return stmt


async def _fetch_page(
    session: AsyncSession,
    base,
    *,
    page: int,
    page_size: int,
) -> list[AuditLog]:
    """分页取审计行：**先走窄索引拿 id，再按主键回表取宽行**（延迟联表）。

    为什么不能直接 ``select(AuditLog).order_by(...).offset().limit()``
    ----------------------------------------------------------
    审计行带着**整份变更前后快照**（snapshot_before / snapshot_after，JSON）。
    一旦把这些宽列拖进排序，优化器在大 LIMIT 下会退化成
    ``type: ALL`` + ``Using filesort``，把整行塞进 ``sort_buffer_size``
    （MySQL 默认 262144 = 256KB）。而实测库里 id=844 一行的 snapshot_after
    就有 16,000,425 字节（15.3MB，全表 15.85MB 的 96%）—— 单行根本装不进
    256KB，于是 ``ERROR 1038 Out of sort memory``，冒泡成通用兜底 500
    「服务器内部错误，请稍后再试」。

    现场边界（2026-10-08 实测）：全局列表 page_size ≤97 正常、≥98 崩；
    406 行的表上切换点在 100/200 之间。也就是**页大小越大越容易踩**，
    而上限刚好被放到 200。

    拆成两步后，排序对象只有 ``id``（几字节），256KB 绰绰有余；宽行改走
    主键回表，不经过 sort buffer。顺带修掉第二个问题：原排序只有
    ``created_at DESC`` 没有 id 兜底，而 created_at 大量并列（实测同一秒
    有多条），翻页会漏行/重行 —— 现在是 ``created_at DESC, id DESC``。

    ``base`` 是已应用筛选的 ``select(AuditLog)``；``with_only_columns`` 只把
    投影收窄成 id，WHERE 原样保留（keyword 的快照 CAST 仍在 WHERE 里，
    但那是行读取，不是排序，不占 sort buffer）。
    """
    offset = page_offset(page, page_size)
    ids = (
        await session.execute(
            base.with_only_columns(AuditLog.id)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(page_size)
        )
    ).scalars().all()
    if not ids:
        return []
    rows = (
        await session.execute(select(AuditLog).where(AuditLog.id.in_(ids)))
    ).scalars().all()
    # IN 查询不保证返回顺序，按窄查询给出的 id 顺序还原
    by_id = {r.id: r for r in rows}
    return [by_id[i] for i in ids if i in by_id]


@router.get(
    "/projects/{project_id}/audit-logs",
    response_model=PaginatedResponse[AuditLogRead],
)
async def list_audit_logs(
    project: Annotated[Project, Depends(require_member_strict)],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1, le=MAX_PAGE),
    # 上限 200 = 前端 page-sizes 的最大档（ProjectSettingsView.vue 的审计列表）；同 projects.py
    page_size: int = Query(20, ge=1, le=200),
    resource_type: str | None = Query(None, description="project/api/example/directory/member"),
    action: str | None = Query(None, description="create/update/delete"),
    user_id: int | None = Query(None, description="操作人 ID"),
    since: datetime | None = Query(None, description="起始时间（含）"),
    until: datetime | None = Query(None, description="截止时间（含）"),
    keyword: str | None = Query(None, description="资源名/快照关键字模糊"),
) -> PaginatedResponse[AuditLogRead]:
    """列出项目下的审计日志，按时间倒序，支持按资源类型/操作/操作人筛选。

    审计快照可能包含项目配置（含透传 headers），只对可写成员开放；
    viewer 与公开项目访客不得读取，避免借历史快照绕过详情脱敏。
    """
    base = select(AuditLog).where(AuditLog.project_id == project.id)
    count_base = select(func.count(AuditLog.id)).where(
        AuditLog.project_id == project.id
    )
    base = _apply_filters(base, resource_type, action, user_id, None, since, until, keyword)
    count_base = _apply_filters(count_base, resource_type, action, user_id, None, since, until, keyword)

    total = (await session.execute(count_base)).scalar_one()
    rows = await _fetch_page(session, base, page=page, page_size=page_size)

    return PaginatedResponse[AuditLogRead](
        items=[AuditLogRead.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/audit-logs",
    response_model=PaginatedResponse[AuditLogRead],
)
async def list_all_audit_logs(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1, le=MAX_PAGE),
    # 上限 200 = 前端 page-sizes 的最大档（AuditLogsView.vue）；同 projects.py
    page_size: int = Query(20, ge=1, le=200),
    resource_type: str | None = Query(None),
    action: str | None = Query(None),
    user_id: int | None = Query(None),
    project_id: int | None = Query(None, description="只看某个项目"),
    since: datetime | None = Query(None, description="起始时间（含）"),
    until: datetime | None = Query(None, description="截止时间（含）"),
    keyword: str | None = Query(None, description="资源名/快照关键字模糊"),
) -> PaginatedResponse[AuditLogRead]:
    """聚合查询：当前用户可写项目的审计日志。

    可见范围 = owner 项目 ∪ 非 viewer 成员项目；admin 全局可读。
    审计快照含项目配置（可能含透传 Authorization），不向 viewer 与公开项目
    访客开放，避免绕过项目详情脱敏。
    """
    joined_subq = select(ProjectMember.project_id).where(
        ProjectMember.user_id == current_user.id,
        ProjectMember.role != "viewer",
    )
    accessible_projects = select(Project.id).where(
        or_(
            Project.owner_id == current_user.id,
            Project.id.in_(joined_subq),
        )
    )

    if getattr(current_user, "is_admin", False):
        # REQ-039：admin 全局可读（含已删项目余烬 project_id=NULL）；
        # 普通用户仍按可访问项目过滤
        base = select(AuditLog)
        count_base = select(func.count(AuditLog.id))
    else:
        scope = AuditLog.project_id.in_(accessible_projects)
        base = select(AuditLog).where(scope)
        count_base = select(func.count(AuditLog.id)).where(scope)
    base = _apply_filters(base, resource_type, action, user_id, project_id, since, until, keyword)
    count_base = _apply_filters(count_base, resource_type, action, user_id, project_id, since, until, keyword)

    total = (await session.execute(count_base)).scalar_one()
    rows = await _fetch_page(session, base, page=page, page_size=page_size)

    return PaginatedResponse[AuditLogRead](
        items=[AuditLogRead.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )



# ---------------------------------------------------------------------------
# 导出接口
# ---------------------------------------------------------------------------


@router.get("/audit-logs/export")
async def export_audit_logs(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    resource_type: str | None = Query(None),
    action: str | None = Query(None),
    user_id: int | None = Query(None),
    project_id: int | None = Query(None),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    keyword: str | None = Query(None),
):
    """REQ-040：按筛选导出审计 CSV（取证包），上限 20000 条。"""
    import csv
    import io

    from fastapi.responses import StreamingResponse

    # 与聚合列表同口径：owner ∪ 非 viewer 成员；公开项目的访客不能借
    # 导出接口把审计资源名带走（导出只投影 7 列，但仍属项目活动信息）。
    joined_subq = select(ProjectMember.project_id).where(
        ProjectMember.user_id == current_user.id,
        ProjectMember.role != "viewer",
    )
    accessible_projects = select(Project.id).where(
        or_(
            Project.owner_id == current_user.id,
            Project.id.in_(joined_subq),
        )
    )
    if getattr(current_user, "is_admin", False):
        stmt = select(AuditLog)
    else:
        stmt = select(AuditLog).where(AuditLog.project_id.in_(accessible_projects))
    stmt = _apply_filters(stmt, resource_type, action, user_id, project_id, since, until, keyword)
    # 只投影 CSV 真正写的那 7 列。`select(AuditLog)` 会把 snapshot_before/after
    # 两个 JSON 列**整份实例化进内存**（实测库里一条就是 15.3MB），而 CSV 一个字
    # 都不写它们 —— limit 20000 意味着这可以是几十 GB 的无用分配。
    rows = (
        (
            await session.execute(
                stmt.with_only_columns(
                    AuditLog.id,
                    AuditLog.project_id,
                    AuditLog.username,
                    AuditLog.action,
                    AuditLog.resource_type,
                    AuditLog.resource_name,
                    AuditLog.created_at,
                )
                .order_by(AuditLog.id.desc())
                .limit(20000)
            )
        )
        .all()
    )
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(["id", "project_id", "username", "action", "resource_type",
                "resource_name", "created_at"])
    def _cell(v: Any) -> Any:
        # 资源名/用户名由成员可控，Excel 打开 CSV 时 `=cmd|...` 会当公式执行。
        if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + v
        return v

    for r in rows:
        w.writerow([_cell(v) for v in (
            r.id, r.project_id or "", r.username, r.action, r.resource_type,
            r.resource_name or "",
            # 本机时区文本：与界面显示同口径（库里存 UTC，见 logs.py 同处）
            to_local_text(r.created_at) if r.created_at else "",
        )])
    data = buf.getvalue().encode("utf-8-sig")
    return StreamingResponse(
        iter([data]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit-logs.csv"'},
    )


# ---------------------------------------------------------------------------
# 保留清理接口
# ---------------------------------------------------------------------------


@router.post("/audit-logs/clean-expired", response_model=dict)
async def clean_expired_audit_logs(
    _: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: int = Query(180, ge=7, le=3650, description="保留天数"),
) -> dict:
    """REQ-041：清理超期审计（仅 admin）。

    保留规则：delete 动作永久保留（删项目/删成员可追溯），其余超期删除。
    建议先用导出接口取证归档。
    """
    from datetime import datetime, timedelta, timezone

    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    result = await session.execute(
        delete(AuditLog).where(
            AuditLog.created_at < cutoff, AuditLog.action != "delete"
        )
    )
    await session.commit()
    return {"deleted": result.rowcount or 0, "retention_days": days}


# ---------------------------------------------------------------------------
# 还原接口
# ---------------------------------------------------------------------------

# 允许还原的资源类型；member 不在白名单（project 可还原但仅 admin 可操作）
_RESTORABLE_TYPES = {"api", "example", "directory", "project"}

# 这些字段不应被快照覆盖（自动生成或不可变）
_PROTECTED_FIELDS = {"id", "created_at", "updated_at", "project_id", "api_id"}


def _parse_dt(value: Any) -> datetime | None:
    """快照里的 datetime 是 ISO 字符串，写回 ORM 前转回 datetime 对象。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _apply_snapshot_columns(row: Any, snapshot: dict[str, Any], model: Any) -> int:
    """把快照里属于该表列的键写回行，返回实际写回的字段数。

    第三轮审计 P1-4：旧实现直接 ``setattr`` 快照的每个键。撤销留痕的
    占位快照（``undone_action_id`` / ``via``）不是列，setattr 只会挂一个
    临时 Python 属性，flush 成功、接口 200 —— 用户看到"已还原"却零修改。
    只接受真实的表列，且一个都匹配不上时由调用方明确拒绝。
    """
    allowed = set(model.__table__.columns.keys())
    applied = 0
    for key, value in snapshot.items():
        if key in _PROTECTED_FIELDS or key not in allowed:
            continue
        setattr(row, key, value)
        applied += 1
    return applied


def _snapshot_payload_equal(
    before: Any, after: Any
) -> bool:
    """两个审计快照除来源键外是否完全相同。

    用于识别 M-2 修复前写入的 AI update 审计：当时 before 与 after 都读
    同一个已赋新值的 ORM 实例，两条快照双双失真成新值（第六轮审计
    P2-A）。这类行一旦被"还原"，会把 AI 应用后的值当作改前值写回去。
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    b = {k: v for k, v in before.items() if k != "via"}
    a = {k: v for k, v in after.items() if k != "via"}
    return bool(b) and b == a


async def _restore_api(
    session: AsyncSession, log: AuditLog, current_user: User
) -> tuple[Api, dict, dict | None]:
    snapshot = log.snapshot_before
    if not snapshot:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该日志无变更前快照，无法还原",
            key="errors.audit.noSnapshot",
        )

    # update 还原：对象应仍存在
    if log.action == "update":
        api = (
            await session.execute(select(Api).where(Api.id == log.resource_id))
        ).scalar_one_or_none()
        if api is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"API {log.resource_id} 已不存在，无法还原 update",
                key="errors.audit.apiGoneForUpdate",
                params={"p1": str(log.resource_id)},
            )
        before_dict = ApiRead.model_validate(api).model_dump(mode="json")
        applied = _apply_snapshot_columns(api, snapshot, Api)
        if applied == 0:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该审计快照没有可还原的 API 字段",
                key="errors.audit.snapshotNoRestorableFields",
            )
        await session.flush()
        await session.refresh(api)
        after_dict = ApiRead.model_validate(api).model_dump(mode="json")
        return api, before_dict, after_dict

    # delete 还原：重建对象（不复用旧 ID）+ 快照里的模板（原样恢复默认）
    if log.action == "delete":
        api = await restore_api_from_snapshot(session, log.project_id, snapshot)
        after_dict = ApiRead.model_validate(api).model_dump(mode="json")
        return api, None, after_dict

    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"action={log.action} 不支持还原",
        key="errors.audit.actionNotRestorable",
        params={"p1": str(log.action)},
    )


async def _restore_example(
    session: AsyncSession, log: AuditLog, current_user: User
) -> tuple[ApiExample, dict, dict | None]:
    snapshot = log.snapshot_before
    if not snapshot:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该日志无变更前快照，无法还原",
            key="errors.audit.noSnapshot",
        )

    if log.action == "update":
        example = (
            await session.execute(
                select(ApiExample).where(ApiExample.id == log.resource_id)
            )
        ).scalar_one_or_none()
        if example is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"响应模板 {log.resource_id} 已不存在",
                key="errors.audit.stubGone",
                params={"p1": str(log.resource_id)},
            )
        before_dict = ExampleRead.model_validate(example).model_dump(mode="json")
        applied = _apply_snapshot_columns(example, snapshot, ApiExample)
        if applied == 0:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该审计快照没有可还原的模板字段",
                key="errors.audit.snapshotNoRestorableFields",
            )
        from app.services.upstream_snapshots import (
            refs_for_save_template, refs_to_column,
        )

        _report: list[bool] = []
        _refs = await asyncio.to_thread(
            refs_for_save_template,
            example.response_body, example.response_headers,
            report=_report,
        )
        example.upstream_refs = None if _report else refs_to_column(_refs)
        example._upstream_refs_precomputed = True
        await session.flush()
        await session.refresh(example)
        after_dict = ExampleRead.model_validate(example).model_dump(mode="json")
        return example, before_dict, after_dict

    if log.action == "delete":
        # delete 还原需要 api_id 仍存在（整树删除请从目录/接口的审计还原）
        example = await restore_example_from_snapshot(session, snapshot)
        after_dict = ExampleRead.model_validate(example).model_dump(mode="json")
        return example, None, after_dict

    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"action={log.action} 不支持还原",
        key="errors.audit.actionNotRestorable",
        params={"p1": str(log.action)},
    )


async def _restore_directory(
    session: AsyncSession, log: AuditLog, current_user: User
) -> tuple[Directory, dict, dict | None]:
    snapshot = log.snapshot_before
    if not snapshot:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该日志无变更前快照，无法还原",
            key="errors.audit.noSnapshot",
        )

    if log.action == "update":
        directory = (
            await session.execute(
                select(Directory).where(Directory.id == log.resource_id)
            )
        ).scalar_one_or_none()
        if directory is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"目录 {log.resource_id} 已不存在",
                key="errors.audit.directoryGone",
                params={"p1": str(log.resource_id)},
            )
        before_dict = DirectoryRead.model_validate(directory).model_dump(mode="json")
        directory.name = snapshot.get("name") or directory.name
        directory.parent_id = snapshot.get("parent_id", directory.parent_id)
        await session.flush()
        await session.refresh(directory)
        after_dict = DirectoryRead.model_validate(directory).model_dump(mode="json")
        return directory, before_dict, after_dict

    if log.action == "delete":
        # 整树快照（tree 键）→ 重建整棵子树；老格式快照 → 空壳重建（向后兼容）
        if snapshot.get("tree") or snapshot.get("subdirectories") is not None:
            directory = await restore_directory_tree(session, log.project_id, snapshot)
        else:
            directory = Directory(
                project_id=log.project_id,
                parent_id=snapshot.get("parent_id", 0),
                name=snapshot.get("name") or "已还原目录",
            )
            session.add(directory)
            await session.flush()
            await session.refresh(directory)
        after_dict = DirectoryRead.model_validate(directory).model_dump(mode="json")
        return directory, None, after_dict

    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"action={log.action} 不支持还原",
        key="errors.audit.actionNotRestorable",
        params={"p1": str(log.action)},
    )


@router.post(
    "/audit-logs/{audit_id}/restore",
    response_model=AuditLogRead,
)
async def restore_audit_log(
    audit_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AuditLog:
    """根据审计日志的 snapshot_before 还原资源。

    支持范围：
    - action=update：把目标资源覆盖回快照
    - action=delete：用快照重建资源（新 ID）

    不支持：
    - action=create（用户可直接删除）
    - 项目 update（快照不含目录/API 结构，只能从 delete 还原）
    - member / bank_operation（不在白名单）
    - AI 助手删除/撤销写入的留痕快照（结构不完整，明确拒绝假成功）
    """
    log = (
        await session.execute(select(AuditLog).where(AuditLog.id == audit_id))
    ).scalar_one_or_none()
    if log is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"审计日志 {audit_id} 不存在",
            key="errors.audit.notFound",
            params={"p1": str(audit_id)},
        )

    if log.resource_type not in _RESTORABLE_TYPES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"resource_type={log.resource_type} 不支持还原（仅支持 {sorted(_RESTORABLE_TYPES)}）",
            key="errors.audit.typeNotRestorable",
            params={"p1": str(log.resource_type), "p2": str(sorted(_RESTORABLE_TYPES))},
        )
    if log.action == "create":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "create 操作不支持还原，请直接删除资源",
            key="errors.audit.createNotRestorable",
        )

    # 权限：项目还原（原项目已不存在）仅 admin 可操作，其余必须是项目成员
    if log.resource_type == "project":
        if not getattr(current_user, "is_admin", False):
            raise AppError(
                ErrorCode.FORBIDDEN,
                "仅管理员可还原已删除的项目",
                key="errors.audit.adminOnlyProjectRestore",
            )
        project = None
    else:
        project = await load_project_or_404(session, log.project_id)
        await assert_member_strict(session, project, current_user)

    # 截断过的快照**不能**还原：它缺了载荷字段的尾部，还原等于把一个被砍掉
    # 尾部的响应体写回示例 —— 那是真实的数据损坏，而且用户完全看不出。
    # 宁可在这里明确拒绝，也不静默写半份。权限已过，所以这条消息只对该看得到
    # 的人说（放在权限校验之后）。
    cut = truncated_fields(log.snapshot_before)
    if cut:
        listed = "、".join(cut[:5]) + ("…" if len(cut) > 5 else "")
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"这条审计的改前快照里 {listed} 过大已被截断，无法完整还原。"
            "如需还原，请直接改当前内容或重新保存一次（会记一条完整的新审计）",
            key="errors.audit.snapshotTruncated",
            params={"p1": str(listed)},
        )

    # AI 助手写入的删除快照只作留痕：C7 不承诺撤销，快照也不含完整级联面
    # （数据源/令牌/评论/AI 会话等），"还原成功"会是假成功。
    # 三个条件：
    # - marker：新快照自带的显式标记（删除与撤销留痕）；
    # - ai: + user_id 空 + delete：升级前已落库的 AI 删除审计没有 marker
    #   （第四轮审计 P1），读时按来源兜底；user_id 空可避免误伤真实用户
    #   恰好以 ai: 开头（第五轮审计 P2-2）。
    # - undone_action_id：旧版撤销占位快照（无 marker、action=update），
    #   没有真实列字段，放行只会零修改假成功。
    # AI 的 C4/C5 apply 审计（update、含真实列字段）保持原可还原行为
    # （第五轮审计 P2-1：不能一刀切拦掉所有 AI 审计）。
    snapshot = log.snapshot_before or {}
    ai_authored_delete = (
        str(log.username or "").startswith("ai:")
        and log.user_id is None
        and log.action == "delete"
    )
    legacy_undo_marker = "undone_action_id" in snapshot
    # M-2 修复前的 AI update 审计：before/after 双双是应用后的新值，快照
    # 不承载改前状态，还原等于写回"假 before"（第六轮审计 P2-A）。
    untrusted_ai_update = (
        str(log.username or "").startswith("ai:")
        and log.user_id is None
        and log.action == "update"
        and _snapshot_payload_equal(log.snapshot_before, log.snapshot_after)
    )
    if untrusted_ai_update:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "这条 AI 执行审计的改前/改后快照相同（旧版本缺陷），不能作为还原依据；"
            "请手工编辑当前内容",
            key="errors.audit.aiSnapshotUntrusted",
        )
    if ai_authored_delete or legacy_undo_marker or snapshot.get(RESTORE_BLOCKED_KEY):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "这条审计来自 AI 助手的删除或撤销，快照仅用于留痕，不支持一键还原；"
            "请使用该动作的撤销入口或手工重建",
            key="errors.audit.aiDeleteNotRestorable",
        )

    if log.resource_type == "project":
        # 项目 update 审计的快照是 ProjectRead，不含目录/API 结构；按删除
        # 路径重建只会得到一个同名的空项目（第三轮审计 P1-4）。项目只允许
        # 从 delete 审计还原。
        if log.action != "delete":
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "项目仅支持从删除审计还原",
                key="errors.audit.projectUpdateNotRestorable",
            )
        snap = log.snapshot_before or {}
        if not snap.get("code") or not snap.get("name"):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该审计快照缺少项目 code/name，无法还原",
                key="errors.audit.projectSnapshotIncomplete",
            )
        resource = await restore_project_from_snapshot(
            session, snap, fallback_owner_id=current_user.id
        )
        resource_name = resource.name
        resource_id = resource.id
        before_snapshot, after_snapshot = None, {"id": resource.id, "code": resource.code}
    elif log.resource_type == "api":
        resource, before_snapshot, after_snapshot = await _restore_api(
            session, log, current_user
        )
        resource_name = f"{resource.method} {resource.path}"
        resource_id = resource.id
    elif log.resource_type == "example":
        resource, before_snapshot, after_snapshot = await _restore_example(
            session, log, current_user
        )
        resource_name = resource.name
        resource_id = resource.id
    elif log.resource_type == "directory":
        resource, before_snapshot, after_snapshot = await _restore_directory(
            session, log, current_user
        )
        resource_name = resource.name
        resource_id = resource.id
    else:
        # 上面已经过白名单校验，理论不应到这
        raise AppError(
            ErrorCode.INTERNAL,
            "unreachable",
            key="errors.audit.unreachable",
        )

    # 还原本身写一条审计：action 沿用 update（即"把当前状态改为快照"）
    audit_entry = await write_audit(
        session,
        project_id=log.project_id,
        user=current_user,
        action="update",
        resource_type=log.resource_type,
        resource_id=resource_id,
        resource_name=f"[还原 #{log.id}] {resource_name}",
        snapshot_before=before_snapshot,
        snapshot_after=after_snapshot,
    )
    await session.commit()
    await session.refresh(audit_entry)
    return audit_entry
