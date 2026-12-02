"""Example 管理路由。

接口设计：
- 列表：GET    /api/v1/apis/{api_id}/examples
- 创建：POST   /api/v1/apis/{api_id}/examples
- 修改：PUT    /api/v1/examples/{example_id}
- 删除：DELETE /api/v1/examples/{example_id}

约束：
- 一个 API 最多 1 个 is_default=True 的 example；新设 default 会把同 API 下旧的取消
- 没有显式 default 时，读取侧（select_example / match-test）把 id 最小的 example
  视同 default；不写库物化，删除默认后由剩余模板自动接替
- status_code 限制在 [100, 599]
- response_delay <= 60 秒（避免误填造成长期占用）
"""

import asyncio
import json
from typing import Annotated, Any, Literal
from datetime import datetime

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import select, update, func as sa_func
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import assert_member, assert_member_strict, get_current_user, load_project_or_404
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.utils.datetimes import utc_epoch
from app.models.api import Api
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.user import User
from app.schemas.example import (
    MAX_RESPONSE_BODY_CHARS,
    MAX_RESPONSE_HEADERS_BYTES,
    ExampleCreate,
    ExampleRead,
    ExampleUpdate,
    ExampleVersionDetail,
    ExampleVersionRead,
    response_headers_size,
)
from app.services import off_loop
from app.services.audit_writer import write_audit
from app.services import example_service
from app.services.example_defaults import clear_other_defaults, lock_api_for_write
from app.services.resource_delete import delete_examples
from app.services.upstream_snapshots import (
    refs_for_save_template,
    refs_to_column,
)
from app.services.example_versions import (
    latest_version_no,
    record_version,
    rollback_to_version,
)
from app.services.bank_vars import load_bank_vars
from app.services.match_conditions import render_conditions
from app.services.mock_router import (
    _MAX_MATCH_EXAMPLES,
    _cond_disabled,
    _example_match_score,
    _example_matches,
    _parse_body,
    _try_match,
    _warn_throttled,
    build_condition_results,
    effective_default,
    has_enabled_conditions,
    load_match_examples,
    select_example,
    validate_match_regexes,
)
from pydantic import BaseModel, Field

router = APIRouter()

# 无请求体语义的方法：Body 条件永真不了，存了就是死条件
BODYLESS_METHODS = frozenset({"GET", "HEAD", "DELETE", "OPTIONS"})


def _reject_body_conds_on_bodiless_method(method: str, match_body: Any) -> None:
    """bodyless 方法配 Body 条件 → 400（请先清除条件或改方法）。

    只看**生效**条件：全部被禁用（`enabled: false`）的 Body 条件是「保留但不
    生效」的摆设，不会造成死条件，用户取消勾选后应当仍能保存。
    """
    if (method or "").upper() not in BODYLESS_METHODS or not match_body:
        return
    conds = match_body.values() if isinstance(match_body, dict) else ()
    if not any(not _cond_disabled(cond) for cond in conds):
        return
    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"{(method or '').upper()} 请求一般不带 body，Body 条件永不命中；"
        "请先清除 Body 条件，或把接口改为 POST/PUT/PATCH 后再配。",
        key="errors.example.bodyCondOnMethod",
        params={"p1": str((method or '').upper())},
    )


async def _get_api_or_404(session: AsyncSession, api_id: int) -> Api:
    api = (
        await session.execute(select(Api).where(Api.id == api_id))
    ).scalar_one_or_none()
    if api is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"API {api_id} 不存在",
            key="errors.api.notFound",
            params={"p1": str(api_id)},
        )
    return api


async def _get_example_or_404(
    session: AsyncSession, example_id: int, *, for_update: bool = False
) -> ApiExample:
    stmt = select(ApiExample).where(ApiExample.id == example_id)
    if for_update:
        # 乐观锁比较与版本号写入必须在同一行锁内完成，否则并发 PUT 会同时
        # 读到旧版本号，随后撞 uq_example_version_no 变成 500。
        # populate_existing：调用方通常已经普通读过一次（identity map 里有旧
        # 实例），不加它这条锁定读只会拿回旧对象——锁拿到了，数据还是旧的
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    ex = (await session.execute(stmt)).scalar_one_or_none()
    if ex is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"响应模板 {example_id} 不存在",
            key="errors.example.notFound",
            params={"p1": str(example_id)},
        )
    return ex



@router.get("/apis/{api_id}/examples", response_model=list[ExampleRead])
async def list_examples(
    api_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[ApiExample]:
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)

    rows = (
        await session.execute(
            select(ApiExample)
            .where(ApiExample.api_id == api.id)
            .order_by(
                ApiExample.is_default.desc(),
                ApiExample.sort_order,
                ApiExample.created_at,
            )
        )
    ).scalars().all()
    return list(rows)

@router.get("/examples/{example_id}", response_model=ExampleRead)
async def get_example(
    example_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ApiExample:
    """获取单个 Stub（example）信息，含 api_id 用于前端跳转。"""
    ex = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, ex.api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)
    return ex


@router.post(
    "/apis/{api_id}/examples",
    response_model=ExampleRead,
    status_code=201,
)
async def create_example(
    api_id: int,
    body: ExampleCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ApiExample:
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)
    _reject_body_conds_on_bodiless_method(api.method, body.match_body)
    try:
        await asyncio.to_thread(
            validate_match_regexes,
            body.match_headers, body.match_query, body.match_body,
            body.match_path_params, where="创建响应",
        )
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e

    example = ApiExample(
        api_id=api.id,        name=body.name,
        match_headers=body.match_headers,
        match_query=body.match_query,
        match_body=body.match_body,
        match_mode=body.match_mode or "all",
        match_path_params=body.match_path_params,
        pre_steps=body.pre_steps,
        status_code=body.status_code,
        response_headers=body.response_headers,
        response_body=body.response_body,
        response_format=body.response_format,
        response_delay=body.response_delay,
        delay_strategy=body.delay_strategy,
        delay_min=body.delay_min,
        delay_max=body.delay_max,
        is_default=body.is_default,
        # 模板级资源展示方式：显式列出来（**不要**改成 `**body.model_dump()`）。
        # 本构造是逐字段白名单的，改成整体 dump 会把 name 之外的默认值也一起
        # 灌进去，而「字段漏列」在这条路径上**没有任何报错** —— schema 校验通过、
        # 201 返回成功，只是那一列永远是 NULL。这是本仓库反复吃亏的那类静默丢失。
        asset_delivery=body.asset_delivery,
    )
    # 新 example 排到最后：取当前最大 sort_order + 1
    max_order = (
        await session.execute(
            select(sa_func.max(ApiExample.sort_order)).where(
                ApiExample.api_id == api.id
            )
        )
    ).scalar() or 0
    example.sort_order = max_order + 1
    # 保存扫描放线程：全量扫描是同步 CPU，不能占住事件循环。
    try:
        _refs = await asyncio.to_thread(
            refs_for_save_template, body.response_body, body.response_headers,
            strict=True,
        )
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    example.upstream_refs = refs_to_column(_refs)
    example._upstream_refs_precomputed = True
    # 先锁父 API 并确认仍存在：与删接口串行化，避免删除先提交后这里
    # INSERT 触发外键 1452 变成 500（R4 并发实测）。
    await lock_api_for_write(session, api.id)
    # 先清旧默认（并锁父 API 行）再插入新行：顺序反过来会形成
    # 「各持自己的新行锁、再互等父行锁」的 1213 死锁（R3 12 并发实测）。
    if body.is_default:
        await clear_other_defaults(session, api.id, keep_id=None)
    session.add(example)
    await session.flush()
    snapshot = ExampleRead.model_validate(example).model_dump(mode="json")
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="create",
        resource_type="example",
        resource_id=example.id,
        resource_name=example.name,
        snapshot_before=None,
        snapshot_after=snapshot,
    )
    # 历史版本：初始创建记 v1（source=create）
    await record_version(
        session, example, source="create", user_id=current_user.id
    )
    await session.commit()
    await session.refresh(example)
    return example


@router.put("/examples/{example_id}", response_model=ExampleRead)
async def update_example(
    example_id: int,
    body: ExampleUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    response: Response,
    source: str = Query("manual", description="变更来源：manual=手动保存 ai_apply=AI 应用"),
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> ApiExample:
    # 先读一次拿到 api_id；只有「设为默认」会清其它行，才需要按
    # 「父 API 行 → example 行」的固定顺序加锁。普通改名/改正文不加父锁，
    # 避免同一 API 的所有保存被串行化（R3 P2 性能回归）。
    example_probe = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, example_probe.api_id)
    if body.is_default is True:
        await session.execute(
            select(Api.id).where(Api.id == api.id).with_for_update()
        )
    example = await _get_example_or_404(
        session, example_id, for_update=if_match is not None
    )
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)
    # 乐观锁：If-Match 用最新版本号；不传保持旧行为（last-write-wins）。
    # 注意用 `is not None`：空串也是"显式传了"，不能静默退化成 last-write-wins。
    if if_match is not None:
        # 读 example 行上的版本计数器，**不发新 SQL**：上面的锁定读
        # （for_update=True + populate_existing）已经带回最新已提交值。
        # 不能普通读版本表 MAX()：REPEATABLE READ 旧快照会返回旧号，空版本集
        # 更会返回 0 —— 那样 `If-Match: "0"` 被接受、正确 ETag 反而 409
        # 。也不能对版本表做锁定读：空范围的
        # supremum gap 锁会让并发首版 1213 死锁。
        current_rev = latest_version_no(example)
        raw = if_match.strip()
        if raw == "*":
            # RFC 9110：If-Match: * 表示"只要资源存在就匹配"，不做版本比较。
            # 资源已在上面的 SELECT 中确认存在，直接放行。
            expected = None
        else:
            if raw[:2].upper() == "W/":
                raw = raw[2:].strip()
            expected = raw.strip('"').strip()
            if not expected:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "If-Match 不能为空",
                    key="errors.example.ifMatchRequired",
                )
            if not (expected.isascii() and expected.isdigit()):
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "If-Match 版本号必须是数字",
                    key="errors.example.ifMatchNotNumeric",
                )
        if expected is not None and expected != str(current_rev):
            raise AppError(
                ErrorCode.CONFLICT,
                f"模板已被他人修改（当前版本 {current_rev}，提交版本 {expected}），请刷新后重试",
                key="errors.example.versionConflict",
                params={"p1": str(current_rev), "p2": str(expected)},
            )
    if source not in ("manual", "ai_apply"):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "source 仅支持 manual / ai_apply",
            key="errors.example.badSource",
        )
    _reject_body_conds_on_bodiless_method(api.method, body.match_body)
    try:
        await asyncio.to_thread(
            validate_match_regexes,
            body.match_headers, body.match_query, body.match_body,
            body.match_path_params, where="更新响应",
        )
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e

    provided = body.model_dump(exclude_unset=True)
    # 存量 >1MB 模板/256KB 响应头的整表单 PUT 兼容：
    # schema 层不再设 max_length，这里拿旧行比较 —— 原样回传放行，
    # 与旧行不同、且修改后仍超限才拒绝。只按「传了该字段」判断，
    # name-only PUT 不触发。
    if "response_body" in provided and body.response_body is not None:
        if (
            len(body.response_body) > MAX_RESPONSE_BODY_CHARS
            and body.response_body != example.response_body
        ):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"响应体 {len(body.response_body)} 字符超过上限 "
                f"{MAX_RESPONSE_BODY_CHARS} 字符；存量模板未修改可原样保存，"
                "修改时请精简到上限以内",
                key="errors.example.bodyTooLarge",
                params={"p1": str(len(body.response_body)), "p2": str(MAX_RESPONSE_BODY_CHARS)},
            )
    if "response_headers" in provided and body.response_headers is not None:
        header_size = response_headers_size(body.response_headers)
        if (
            header_size > MAX_RESPONSE_HEADERS_BYTES
            and body.response_headers != example.response_headers
        ):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"响应头总大小 {header_size} 字节超过上限 "
                f"{MAX_RESPONSE_HEADERS_BYTES} 字节（256KB）；存量模板未修改"
                "可原样保存，修改时请精简响应头",
                key="errors.example.headersTooLarge",
                params={"p1": str(header_size), "p2": str(MAX_RESPONSE_HEADERS_BYTES)},
            )

    # 与 AI api_example.update 共用版本化更新核心（版本化前置、显式赋值、
    # 正文/响应头真变化时的引用扫描、体积兼容、flush/refresh 与前后快照）。
    # 、版本记录、默认模板处理与提交仍由本入口保留；clear 保持原顺序
    # （refs 扫描之后、flush 之前），由核心的 before_flush 钩子执行。
    async def _clear_defaults() -> None:
        if body.is_default is True:
            await clear_other_defaults(session, api.id, keep_id=example.id)

    try:
        snapshot_before, snapshot_after, _body_changed, _headers_changed = (
            await example_service.apply_example_update(
                session, example=example, update=body,
                user=current_user, track_headers=True,
                before_flush=_clear_defaults if body.is_default is True else None,
            )
        )
    except example_service.ExampleBodyTooLarge as exc:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"响应体 {exc.size} 字符超过上限 {exc.limit} 字符；"
            "存量模板未修改可原样保存，修改时请精简到上限以内",
            key="errors.example.bodyTooLarge",
            params={"p1": str(exc.size), "p2": str(exc.limit)},
        ) from exc
    except example_service.InvalidExampleBody as exc:
        raise app_error_from_value_error(
            exc.__cause__ or exc, ErrorCode.BAD_REQUEST,
        ) from exc
    # 无实际变更不写，避免列表里出现"无变更"记录
    if snapshot_after != snapshot_before:
        await write_audit(
            session,
            project_id=project.id,
            user=current_user,
            action="update",
            resource_type="example",
            resource_id=example.id,
            resource_name=example.name,
            snapshot_before=snapshot_before,
            snapshot_after=snapshot_after,
        )
    # 历史版本：内容与上一版相同则服务内部自动跳过
    await record_version(
        session, example, source=source, user_id=current_user.id
    )
    await session.commit()
    await session.refresh(example)
    # ETag 与 If-Match 同一真源：example 行上的计数器（refresh 后是提交值）。
    # 不再查版本表 MAX()：那既可能踩旧快照，又把「版本号」定义在两个地方。
    new_rev = latest_version_no(example)
    response.headers["ETag"] = f'"{new_rev}"'
    return example


@router.delete("/examples/{example_id}", status_code=204)
async def delete_example(
    example_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    example = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, example.api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    snapshot_before = ExampleRead.model_validate(example).model_dump(mode="json")
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="delete",
        resource_type="example",
        resource_id=None,
        resource_name=example.name,
        snapshot_before=snapshot_before,
        snapshot_after=None,
    )
    # 级联编排统一在 service 里（人工入口与 AI 删除共用同一份零外键清理谓词）。
    await delete_examples(
        session, api_id=api.id, project_id=project.id,
        example_ids=[example.id],
    )
    await session.commit()


# ---------------------------------------------------------------------------
# 历史版本：查看 / 回滚，防修改丢数据
# ---------------------------------------------------------------------------


async def _get_project_example_or_404(
    session: AsyncSession,
    example_id: int,
    current_user: User,
    strict: bool = False,
) -> tuple[ApiExample, Api]:
    """带项目成员校验的 example 加载（版本端点共用）。

    strict=True 时走写操作守卫（公开项目访客不可过），供回滚等变更端点用。
    """
    example = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, example.api_id)
    project = await load_project_or_404(session, api.project_id)
    if strict:
        await assert_member_strict(session, project, current_user)
    else:
        await assert_member(session, project, current_user)
    return example, api


@router.get("/examples/{example_id}/versions", response_model=list[ExampleVersionRead])
async def list_example_versions(
    example_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: int = Query(50, ge=1, le=100),
) -> list[ExampleVersionRead]:
    """版本列表（新→旧），含操作人与摘要；不含快照体。"""
    example, _ = await _get_project_example_or_404(session, example_id, current_user)
    rows = (
        await session.execute(
            select(ExampleVersion, User.username, User.display_name)
            .outerjoin(User, User.id == ExampleVersion.created_by)
            .where(ExampleVersion.example_id == example.id)
            .order_by(ExampleVersion.version_no.desc())
            .limit(limit)
        )
    ).all()
    out: list[ExampleVersionRead] = []
    for v, username, display_name in rows:
        snap = v.snapshot or {}
        body = snap.get("response_body") or ""
        out.append(
            ExampleVersionRead(
                id=v.id,
                example_id=v.example_id,
                version_no=v.version_no,
                source=v.source,
                created_by=v.created_by,
                created_by_name=username,
                display_name=display_name,
                created_at=v.created_at,
                body_chars=len(body),
                status_code=snap.get("status_code"),
                name=snap.get("name"),
            )
        )
    return out


@router.get(
    "/examples/{example_id}/versions/{version_no}",
    response_model=ExampleVersionDetail,
)
async def get_example_version(
    example_id: int,
    version_no: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ExampleVersionDetail:
    """版本详情（完整快照，查看用）。"""
    example, _ = await _get_project_example_or_404(session, example_id, current_user)
    v = (
        await session.execute(
            select(ExampleVersion).where(
                ExampleVersion.example_id == example.id,
                ExampleVersion.version_no == version_no,
            )
        )
    ).scalar_one_or_none()
    if v is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"版本 {version_no} 不存在",
            key="errors.example.versionMissing",
            params={"p1": str(version_no)},
        )
    operator = (
        await session.execute(
            select(User.username, User.display_name).where(User.id == v.created_by)
        )
    ).one_or_none()
    username, display_name = operator if operator is not None else (None, None)
    snap = v.snapshot or {}
    return ExampleVersionDetail(
        id=v.id,
        example_id=v.example_id,
        version_no=v.version_no,
        source=v.source,
        created_by=v.created_by,
        created_by_name=username,
        display_name=display_name,
        created_at=v.created_at,
        body_chars=len(snap.get("response_body") or ""),
        status_code=snap.get("status_code"),
        name=snap.get("name"),
        snapshot=snap,
    )


@router.get("/examples/{example_id}/versions/{base_no}/diff/{target_no}")
async def diff_example_versions(
    example_id: int,
    base_no: int,
    target_no: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """左右对比两个版本快照，返回字段级变化（仅列有差异的字段）。"""
    example, _ = await _get_project_example_or_404(session, example_id, current_user)
    rows = (
        await session.execute(
            select(ExampleVersion).where(
                ExampleVersion.example_id == example.id,
                ExampleVersion.version_no.in_([base_no, target_no]),
            )
        )
    ).scalars().all()
    by_no = {v.version_no: v for v in rows}
    if base_no not in by_no or target_no not in by_no:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "版本不存在",
            key="errors.example.versionNotFound",
        )
    left = by_no[base_no].snapshot or {}
    right = by_no[target_no].snapshot or {}
    changes = []
    for key in sorted(set(left) | set(right)):
        lv, rv = left.get(key), right.get(key)
        if lv != rv:
            changes.append({"field": key, "base": lv, "target": rv})
    return {
        "example_id": example.id,
        "base_no": base_no,
        "target_no": target_no,
        "changes": changes,
    }


@router.post(
    "/examples/{example_id}/versions/{version_no}/rollback",
    response_model=ExampleRead,
)
async def rollback_example(
    example_id: int,
    version_no: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ApiExample:
    """回滚到指定版本：写回快照字段并记录 rollback 版本。"""
    example, api = await _get_project_example_or_404(
        session, example_id, current_user, strict=True
    )
    example, before = await rollback_to_version(
        session, example, version_no, user_id=current_user.id
    )
    snapshot_after = ExampleRead.model_validate(example).model_dump(mode="json")
    await write_audit(
        session,
        project_id=api.project_id,
        user=current_user,
        action="rollback",
        resource_type="example",
        resource_id=example.id,
        resource_name=example.name,
        snapshot_before=before,
        snapshot_after=snapshot_after,
    )
    await session.commit()
    await session.refresh(example)
    return example


@router.post(
    "/examples/{example_id}/clone",
    response_model=ExampleRead,
    status_code=201,
)
async def clone_example(
    example_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ApiExample:
    """在同 API 下复制一个 example。

        用法：调好的"成功响应"想衍生一个"超时 / 错误"变体，又不想从头
        重写 headers 匹配。复制后只改差异部分即可。

        实现细节：
        name 末尾追加"（副本）"；如同 API 下已有同名复本，再加 -2、-3...
        is_default 强制 False：避免与现有 default 冲突
        match_headers / match_query 原样保留；用户通常会立刻去改它们来
          让新 example 命中不同请求
        **asset_delivery 原样复制**：它和 match_headers 同属
          「用户已经做出的决定」，不是「这个副本要重新定的默认值」。漏掉它 ⇒
          副本静默回落成「跟随资源库」，而副本的正文、匹配条件全都对得上，
    """
    source = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, source.api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    # 取同 API 下所有 example name，组装出不冲突的新 name
    existing_names = {
        row[0]
        for row in (
            await session.execute(
                select(ApiExample.name).where(ApiExample.api_id == api.id)
            )
        ).all()
    }
    base_name = f"{source.name}（副本-{datetime.now().strftime('%H%M')}）"
    new_name = base_name
    suffix = 2
    while new_name in existing_names:
        new_name = f"{base_name}-{suffix}"
        suffix += 1

    from app.services.copy_guard import warn_unsafe_copy

    warn_unsafe_copy(source, f"克隆响应模板 {source.name}")

    cloned = ApiExample(
        api_id=source.api_id,
        name=new_name,
        match_headers=source.match_headers,
        match_query=source.match_query,
        match_body=source.match_body,
        match_mode=source.match_mode or "all",
        match_path_params=source.match_path_params,
        pre_steps=source.pre_steps,
        status_code=source.status_code,
        response_headers=source.response_headers,
        response_body=source.response_body,
        response_format=source.response_format,
        upstream_refs=source.upstream_refs,
        response_delay=source.response_delay,
        delay_strategy=source.delay_strategy,
        delay_min=source.delay_min,
        delay_max=source.delay_max,
        is_default=False,
        # 克隆要**连展示档位一起复制**：副本的存在意义就是「拿现有的改一改」，
        # 而档位是用户已经做出的决定。漏掉它 ⇒ 副本静默回落成「跟随资源库」，
        asset_delivery=source.asset_delivery,
        is_recorded=source.is_recorded,
    )
    # 复制源行引用列：克隆不得在事件循环里同步重扫（第 21/22 轮 P2）
    if source.upstream_refs is not None:
        cloned._upstream_refs_precomputed = True
    else:
        try:
            _refs = await asyncio.to_thread(
                refs_for_save_template, source.response_body,
                source.response_headers, strict=True,
            )
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
        cloned.upstream_refs = refs_to_column(_refs)
        cloned._upstream_refs_precomputed = True
    # 排到同 API 下最后
    max_order = (
        await session.execute(
            select(sa_func.max(ApiExample.sort_order)).where(
                ApiExample.api_id == source.api_id
            )
        )
    ).scalar() or 0
    cloned.sort_order = max_order + 1
    session.add(cloned)
    await session.flush()
    snapshot = ExampleRead.model_validate(cloned).model_dump(mode="json")
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="create",
        resource_type="example",
        resource_id=cloned.id,
        resource_name=cloned.name,
        snapshot_before=None,
        snapshot_after=snapshot,
    )
    await session.commit()
    await session.refresh(cloned)
    return cloned


# ---------------------------------------------------------------------------
# M14：命中测试 —— 给前端 ExampleEditor 上的「测试该 example 能命中」按钮用
# ---------------------------------------------------------------------------


class MatchTestBodyRow(BaseModel):
    """form_data 预判的一行（与前端 BodyKvRows 的行同形）。

    ``type == "file"`` 的行**不参与**匹配正文：真跑时文件字段的值不是字符串，
    而是文件名/字节，`match_body` 对它的判定没有意义；把它当文本拼进正文只会
    制造「预判说命中/真跑说不命中」的分裂。
    """

    key: str = ""
    value: str = ""
    enabled: bool = True
    type: str | None = None


def form_body_preview(rows: list[MatchTestBodyRow]) -> str:
    """把 form_data 行组装成与真跑同字段集的 JSON 正文（last-wins）。

    为什么是 JSON 而不是 `k=v&k2=v2`：真跑时 multipart 正文由
    ``mock_router._parse_multipart`` 解析成 **dict** 再求值，键里可以含 `=`
    或 `&`；用 urlencoded 串中转会被这些字符切坏。JSON 是这里的无损中转。

    与真跑同口径：停用行不发（前端不 append）、重复 key 后值覆盖
    （``form_data_preview`` 与 ``_parse_multipart`` 都是 last-wins）、文件行
    不进文本字段集。
    """
    form: dict[str, str] = {}
    for row in rows:
        if not row.enabled:
            continue
        if (row.type or "").lower() == "file":
            continue
        if not row.key:
            continue
        form[row.key] = row.value
    return json.dumps(form, ensure_ascii=False)


class MatchTestRequest(BaseModel):
    """请求体：模拟请求的 method/headers/query/body/path，问后端会不会选中本 example。

    设计取舍：
    - method 可选（默认 GET），用于限制同 API 下 example 选择时的候选范围。
      之前不传 method 导致"填了 POST 仍提示会命中 GET 接口"的困扰。
    - headers/query/body 用于匹配 example 级的 match_headers/match_query/match_body 条件。
    - path 可选：传了才解析路径参数（template/regex 接口提取 path_params，
      供 match_path_params 条件使用）；不传则 path_params 为空。
    """

    method: str = Field("GET", min_length=1, max_length=10)
    headers: dict[str, str] = Field(default_factory=dict)
    query: dict[str, str] = Field(default_factory=dict)
    body: str | None = None
    path: str | None = Field(None, description="模拟请求路径，如 /orders/123；用于提取路径参数")
    # form_data 预判：前端把**解析后的行**直接传来，
    # 后端按 multipart 语义组装正文 —— 与真跑同一条 `_parse_body` 路径。
    # urlencoded 仍走 `body`（前端已有序列化串），不传这两个字段。
    body_format: Literal["none", "raw", "urlencoded", "form_data"] | None = None
    body_rows: list[MatchTestBodyRow] | None = Field(None, max_length=1000)


class MatchCandidate(BaseModel):
    """候选链一项：精确度 (条件数, 强约束数, 值长度)，越大越优先。"""

    example_id: int
    example_name: str
    is_default: bool
    score: list[int] | None = None  # None=不命中
    selected: bool = False


class MatchConditionResult(BaseModel):
    """目标模板的一条生效条件：raw 是模板，rendered/actual 分别供展示与诊断。"""

    group: str
    key: str
    operator: str
    raw: str
    rendered: str | None
    actual: str | None
    ok: bool
    error: str | None
    missing: list[str]


class MatchTestResponse(BaseModel):
    matches: bool  # 本 example 的 match_headers/match_query 是否被请求满足
    would_be_selected: bool  # 在同 API 下排序选择后，是否真的会被路由到本 example
    selected_example_id: int | None = None
    selected_example_name: str | None = None
    reason: str  # 中文人话，便于前端直接展示给测试工程师
    candidates: list[MatchCandidate] = Field(default_factory=list)  # 命中链
    #: 目标模板的逐条件后端判定；前端不再复刻算子。
    conditions: list[MatchConditionResult] = Field(default_factory=list)
    #: 候选链是否被评估上限截断：为 true 时 UI 必须提示
    #: "结论只基于前 N 条模板"，不能把它当成完整结论。
    candidates_truncated: bool = False


@router.post(
    "/examples/{example_id}/match-test",
    response_model=MatchTestResponse,
)
async def match_test(
    example_id: int,
    body: MatchTestRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> MatchTestResponse:
    """    1. 本 example 的匹配条件**是否被满足**
           这一步只看自己的条件够不够严格
        2. 在同 API 下按「条件精确度统一排序」的实际选择顺序里，
           是否最终就会路由到本 example —— 这一步揭示「条件满足但被别的
           example 以更高精确度抢先」这种迷惑场景

        ``reason`` 字段给出**补充解释**（该改哪个条件），命中时为空串
        结论由 would_be_selected / matches 两个布尔表达，UI 侧另有标题，
        reason 再重复一遍结论就是同一句话说三遍。
    """
    target = await _get_example_or_404(session, example_id)
    api = await _get_api_or_404(session, target.api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)
    g, i = await load_bank_vars(session, api.project_id, api.id)
    vars_ctx = {"global": g, "interface": i}

    method = (body.method or "GET").upper()
    headers = body.headers or {}
    query = body.query or {}
    # form_data 预判：把行组装成与真跑同字段集的正文。三处求值（条件明细 /
    # 自身匹配 / 候选选择）必须用**同一个** preview_body，否则预判与真跑
    # 会给出互相矛盾的结论（P1-4 的根因就是「只改一处」）。
    preview_body = body.body
    if body.body_format == "form_data" and body.body_rows is not None:
        preview_body = form_body_preview(body.body_rows)

    # 第 2 层：把同 API 下全部 example 拉出来，按真实路由逻辑选一遍
    # 注意：只选与本 API method 一致的 example（同一个 API 下 method 相同，
    # 但稳妥起见仍然用 api.method 做 filter，防御未来 API 表允许同 method
    # 不同 path 的变更方向）。
    # ⚠️ 上限 + 与选择语义一致的排序：
    # 每个 example 的 matches 求值最坏 250ms，导入接口不限制 examples 条数。
    # 截断顺序必须与 `select_example` 同口径（default 优先保留），否则第 201 位
    # 的 default / 唯一命中模板会被静默丢掉。SQL 里 LIMIT（不是 .all() 后切片）。
    examples, candidates_truncated = await load_match_examples(session, api.id)
    if candidates_truncated:
        # 被测目标必须参与评估：否则 match-test 会把"没评估到"说成
        # "对方更精确/没有模板能匹配"。
        if all(ex.id != target.id for ex in examples):
            # 替换最后一个"非虚拟默认"的槽位：虚拟默认被挤掉会让 match-test
            # 的候选链与实际 /mock 路由不一致（按新规则它才是兜底）。
            fallback_ex = effective_default(examples)
            drop_idx = None
            if fallback_ex is not None:
                drop_idx = next(
                    (i for i in range(len(examples) - 1, -1, -1)
                     if examples[i] is not fallback_ex),
                    None,
                )
            if drop_idx is None:
                # 空列表 / 只有虚拟默认：直接追加，宁可多评估一条
                examples = examples + [target]
            else:
                examples = (
                    examples[:drop_idx] + examples[drop_idx + 1:] + [target]
                )
        _warn_throttled(("match-test", str(api.id)), (
            "match-test 的响应模板超过上限 %d（api=%s），本次评估 %d 条",
            _MAX_MATCH_EXAMPLES, api.id, len(examples),
        ))

    # ⚠️ 整块计算丢线程：`_try_match` / `select_example` /
    # `_diagnose_mismatch` / `_build_candidates` 都会求值正则（子进程，但
    # `conn.poll` 同步）。实测 5 条 `a*aa*b` 条件让事件循环停顿 2339ms。
    def _compute() -> tuple[
        bool, Any, str, list[MatchCandidate], list[MatchConditionResult]
    ]:
        # 路径参数：传了 path 才按本 API 的匹配方式提取（template/regex 能提出
        # 参数，exact/contains 提不出）；不传则 path_params 为空，配了路径参数
        # 条件的 example 会因"字段缺失"而不命中（absent 算子除外）。
        path_params: dict[str, str] = {}
        if body.path:
            path_params = _try_match(api, body.path) or {}

        rendered_target = render_conditions(target, vars_ctx)
        condition_rows = build_condition_results(
            target, headers, query, preview_body, path_params, vars_ctx,
            rendered=rendered_target,
        )

        # 第 1 层：单看本 example 的条件够不够
        matches_self = _example_matches(
            target, headers, query, preview_body, path_params,
            rendered=rendered_target,
        )

        # 第 2 层：按真实路由逻辑在同 API 的 examples 里选一遍
        selected = select_example(
            examples, headers, query, preview_body, path_params,
            vars_ctx=vars_ctx,
        )

        # 额外校验 method 是否匹配：如果用户模拟的 method 与本 API 注册的 method
        # 不一致，即使 example 条件全满足，在真实路由中也不会被选到（API 级 method
        # 过滤在 match_request 中，早于 example 选择）。补一条引导提示。
        method_mismatch = method != api.method
        would_be_selected = selected is not None and selected.id == target.id
        # 与 select_example 同口径：无显式默认时，最小 id 的模板就是默认
        fallback = effective_default(examples)
        target_is_default = target.is_default or target is fallback

        # 组装补充解释（结论由布尔字段与 UI 标题表达，这里只说"该改什么"）
        if method_mismatch:
            reason = (
                f"模拟请求用了 {method}，但本 API 注册的请求方法是 "
                f"{api.method}；只有 method 一致才会进入本 API 的响应模板选择。"
            )
        elif would_be_selected:
            reason = ""
        elif not target_is_default and not has_enabled_conditions(target):
            # 「保留但不生效」：全部条件被取消勾选 = 无条件的副本模板，
            # select_example 按既有规则不参选 —— 否则用户只会看到一句
            # 「条件满足但没被选中」的谜语。
            reason = (
                "本响应模板的匹配条件已全部取消勾选（等同无条件的副本模板），"
                "按规则不参与选择；请勾选至少一条条件，或把它设为默认模板。"
            )
        elif (matches_self and target_is_default and selected is not None
              and not (selected.is_default or selected is fallback)):
            reason = (
                f"当前请求同时命中本 default 与非默认响应模板"
                f"「{selected.name}」，但对方胜出（条件更精确，或精确度并列时非默认优先）；"
                f"如需本 default 胜出，请给它补更精确的条件。"
            )
        elif not matches_self:
            # 主要排查方向放最前，再加一行明确指引
            reason = _diagnose_mismatch(
                target, headers, query, preview_body, path_params,
                vars_ctx=vars_ctx, conditions=condition_rows,
            )
        elif selected is not None and selected.id != target.id:
            reason = (
                f"本响应模板的条件满足，但同 API 下另一个响应模板"
                f"「{selected.name}」条件更精确（或排序更靠前）而胜出。可以给本响应模板"
                f"加更精确的条件，或调整响应模板顺序。"
            )
        elif selected is None:
            reason = (
                "同 API 下没有任何响应模板能匹配该请求。"
                if not examples else
                "同 API 下没有任何响应模板能匹配该请求；ID 最小的模板自带条件"
                "且未满足，按规则也不兜底。"
            )
        else:
            # 兜底分支，正常路径不应到达；保留以防未来 select_example 调整
            reason = "未知原因，请检查响应模板配置。"

        candidates = _build_candidates(
            examples, headers, query, preview_body, path_params,
            selected.id if selected else None, vars_ctx=vars_ctx,
        )
        return matches_self, selected, reason, candidates, condition_rows

    # match-test 会对每个 example 的 matches 求值（实测 61 条 9.1s，
    # `_build_candidates` 还会二次求值）—— 必须包进请求预算。
    from app.services.regex_isolated import request_budget

    with request_budget():
        matches_self, selected, reason, candidates, condition_rows = (
            await off_loop.run_long(_compute)
        )

    return MatchTestResponse(
        matches=matches_self,
        would_be_selected=selected is not None and selected.id == target.id,
        selected_example_id=selected.id if selected else None,
        selected_example_name=selected.name if selected else None,
        reason=reason,
        candidates=candidates,
        conditions=condition_rows,
        candidates_truncated=candidates_truncated,
    )


def _build_candidates(
    examples: list[ApiExample],
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None,
    path_params: dict[str, str],
    selected_id: int | None,
    *,
    vars_ctx: dict | None = None,
) -> list[MatchCandidate]:
    """逐个打分拼命中链（与 select_example 同序：精确度降序，
        精确度并列时非 default 优先，再按 sort_order/created_at）。
    """
    scored: list[tuple[tuple[int, int, int] | None, int, float, float, MatchCandidate]] = []
    # 与 select_example 同口径：无显式默认时，最小 id 的模板视同默认
    fallback = effective_default(examples)
    for ex in examples:
        # 与 select_example 资格对齐：无（生效）条件的非默认不参选；
        # 空条件默认是纯兜底。条件全被禁用也算「无条件」，否则 match-test
        # 会给一个实际不参选的模板打出 (0,0,0) 分数，误导用户。
        is_default = ex.is_default or ex is fallback
        has_conds = has_enabled_conditions(ex)
        rendered = render_conditions(ex, vars_ctx) if vars_ctx is not None else None
        score = _example_match_score(
            ex, headers, query, body, path_params, rendered=rendered,
        ) if (has_conds or is_default) else None
        cand = MatchCandidate(
            example_id=ex.id,
            example_name=ex.name,
            is_default=bool(is_default),
            score=list(score) if score is not None else None,
            selected=ex.id == selected_id,
        )
        scored.append((
            score,
            0 if is_default else 1,
            -(ex.sort_order or 0),
            -(utc_epoch(ex.created_at)),
            cand,
        ))
    # 精确度高的优先；精确度并列则非 default 优先；仍并列 sort_order 小者优先，
    # 再 created_at 早者优先（用负数统一为降序；None 分数沉底）。
    def _key(trio: tuple) -> tuple:
        score, nond, neg_order, neg_ts, _ = trio
        return (
            score is not None,
            tuple(score) if score is not None else (),
            nond,
            neg_order,
            neg_ts,
        )
    scored.sort(key=_key, reverse=True)
    return [cand for _, _, _, _, cand in scored]


def _diagnose_mismatch(
    example: ApiExample,
    headers: dict[str, str],
    query: dict[str, str],
    body: str | None = None,
    path_params: dict[str, str] | None = None,
    *,
    vars_ctx: dict | None = None,
    conditions: list[dict] | None = None,
) -> str:
    """用逐条件结果的第一处失败给一句最有用的中文原因。

    变量错误只点名变量，绝不回显已解析的变量值；非变量失败沿用既有
    「缺少/实际为/期望」句式，期望侧展示条件模板 ``raw`` 而不是渲染值。
    """
    rows = conditions if conditions is not None else build_condition_results(
        example, headers, query, body, path_params, vars_ctx,
    )
    first = next((row for row in rows if not row["ok"]), None)
    if first is None:
        return "各匹配条件全部满足，但本响应模板仍未被选中。"
    group, key = first["group"], first["key"]
    operator = first["operator"]
    expected = first["raw"]
    actual = first["actual"]
    if group == "headers":
        original = next(
            (k for k in (example.match_headers or {})
             if str(k).lower() == str(key).lower()),
            key,
        )
        key = str(original)
    if first["error"] == "variable_undefined":
        names = "、".join(first["missing"]) or expected
        return f"变量 {names} 未定义。"
    if first["error"] == "bad_expr":
        return f"{expected} 不是受支持的变量引用。"

    if group == "headers" and actual is None:
        if operator == "exists":
            return f"缺少请求头 {key}（条件要求该请求头存在）。"
        return f"缺少请求头 {key}（期望 {expected}）。"
    if group == "headers" and operator == "absent":
        return f"请求头 {key} 不应出现，实际为 {actual}。"
    if group == "headers":
        return f"请求头 {key} 实际为 {actual}，期望 {expected}。"
    if group == "query" and actual is None:
        if operator == "exists":
            return f"缺少查询参数 {key}（条件要求该参数存在）。"
        return f"缺少查询参数 {key}（期望 {expected}）。"
    if group == "query" and operator == "absent":
        return f"查询参数 {key} 不应出现，实际为 {actual}。"
    if group == "query":
        return f"查询参数 {key} 实际为 {actual}，期望 {expected}。"
    if group == "body":
        _json, fmt = _parse_body(body)
        if fmt in ("text", "empty") and key != "$raw":
            return (
                f"请求体不是 JSON/表单/XML（{fmt}），"
                f"字段 {key} 无值可比；纯文本请用 $raw 整文匹配。"
            )
        if actual is None:
            return f"正文字段 {key} 缺失（期望 {expected}）。"
        return f"正文字段 {key} 实际为 {actual}，期望 {expected}。"
    if not (path_params or {}):
        return (
            f"本响应模板配了路径参数条件 {key}，但命中测试没传 path，"
            f"提不出路径参数；请在 path 里填如 /orders/123 的真实路径。"
        )
    if actual is None:
        return f"路径参数 {key} 缺失（期望 {expected}）。"
    return f"路径参数 {key} 实际为 {actual}，期望 {expected}。"


# ---------------------------------------------------------------------------
# M19：批量重排序 example
# ---------------------------------------------------------------------------


class ReorderItem(BaseModel):
    id: int
    sort_order: int


class ReorderRequest(BaseModel):
    items: list[ReorderItem]


@router.post("/apis/{api_id}/examples/reorder", status_code=204)
async def reorder_examples(
    api_id: int,
    body: ReorderRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    """批量更新同 API 下 example 的 sort_order。"""
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    for item in body.items:
        await session.execute(
            update(ApiExample)
            .where(ApiExample.id == item.id, ApiExample.api_id == api_id)
            .values(sort_order=item.sort_order)
        )
    await session.commit()


# ---------------------------------------------------------------------------
# 批量删除 example
# ---------------------------------------------------------------------------


class BatchDeleteRequest(BaseModel):
    ids: list[int]


@router.post("/apis/{api_id}/examples/batch-delete", status_code=204)
async def batch_delete_examples(
    api_id: int,
    body: BatchDeleteRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    """批量删除同 API 下的 example。"""
    if not body.ids:
        return
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    # 归属过滤在 service 内（body.ids 是调用方给的，可能混入别的接口的 id）。
    await delete_examples(
        session, api_id=api.id, project_id=project.id, example_ids=body.ids)
    await session.commit()
