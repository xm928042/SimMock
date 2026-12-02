"""API 接口管理路由。

接口设计：
- 列表：GET    /api/v1/projects/{project_id}/apis  （分页 + method/path 搜索）
- 详情：GET    /api/v1/apis/{api_id}
- 创建：POST   /api/v1/projects/{project_id}/apis
- 修改：PUT    /api/v1/apis/{api_id}
- 删除：DELETE /api/v1/apis/{api_id}
- 批量移动：POST /api/v1/projects/{project_id}/apis/batch-move

权限：项目 owner 或 member（与 require_member 一致）。
"""

import asyncio
import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    assert_member,
    assert_member_strict,
    get_current_user,
    load_project_or_404,
    require_member,
    require_member_strict,
)
from app.errors import (
    AppError,
    ErrorCode,
    app_error_from_value_error,
)
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services import api_service
from app.services.upstream_snapshots import (
    refs_for_save_template,
    refs_to_column,
)
from app.schemas.api import (
    ApiBatchMove,
    ApiCreate,
    ApiRead,
    ApiUpdate,
    dump_steps,
    validate_regex_path,
    validate_template_path,
)
from app.schemas.common import PaginatedResponse
from app.services import off_loop
from app.services.audit_writer import write_audit
from app.services.directory_locks import lock_directory_for_write
from app.services.example_defaults import lock_apis_for_delete
from app.services.cascade import (
    purge_comments_for_apis,
    purge_example_versions_for_apis,
    purge_interface_variables_for_apis,
)
from app.services.mock_router import (
    _MATCH_TYPE_WEIGHT,
    _match_contains,
    _match_regex,
)
from app.services.recycle import dump_api_full
from app.utils.pagination import MAX_PAGE, page_offset

logger = logging.getLogger(__name__)

router = APIRouter()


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


async def _validate_directory(
    session: AsyncSession, project_id: int, directory_id: int
) -> None:
    """确认 directory_id 要么是 0，要么属于同一个项目。

    **同时是「写前锁父目录」的唯一入口**（P1-3）：create / update /
    batch-move 三处都走这里，所以覆盖是调用关系保证的，不靠清单。

    锁定读（``FOR UPDATE``）而不是普通读：目录树删除会在锁内重算级联并
    删除父行，如果这里只做普通读，删除方提交后本请求仍可能把接口挂到已删
    目录上，留下孤儿（零外键，见 ``services.directory_locks``）。锁到行后
    再做归属判定，才能保住「不存在」与「跨项目」两种文案。
    """
    if directory_id == 0:
        return
    d = await lock_directory_for_write(session, directory_id)
    if d is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"目录 {directory_id} 不存在",
            key="errors.directory.notFound",
            params={"p1": str(directory_id)},
        )
    if d.project_id != project_id:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "目录不属于当前项目",
            key="errors.directory.foreign",
        )


def _validate_path_for_match_type(match_type: str, path: str) -> None:
    """若 match_type=regex，校验 path 可以编译为合法正则。"""
    if match_type == "regex":
        try:
            validate_regex_path(path)
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
    elif match_type == "template":
        try:
            validate_template_path(path)
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST)


def _steps_audit_snapshot(
    pre_steps: object, post_steps: object,
) -> dict[str, object]:
    """前后置步骤只放计数与有界 op_id，绝不放完整步骤配置。"""
    def _ids(items: object) -> list[object]:
        if not isinstance(items, list):
            return []
        picked: list[object] = []
        for item in items[:20]:
            picked.append(item.get("op_id") if isinstance(item, dict) else item)
        return picked

    pre = pre_steps if isinstance(pre_steps, list) else []
    post = post_steps if isinstance(post_steps, list) else []
    return {
        "pre": len(pre),
        "post": len(post),
        "pre_op_ids": _ids(pre),
        "post_op_ids": _ids(post),
    }


@router.post(
    "/projects/{project_id}/apis",
    response_model=ApiRead,
    status_code=201,
)
async def create_api(
    body: ApiCreate,
    project: Annotated[Project, Depends(require_member_strict)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Api:
    """创建 API。"""
    await _validate_directory(session, project.id, body.directory_id)
    # regex 分支内含试跑（同步 spawn ~0.4s），不能留在事件循环里。
    await asyncio.to_thread(
        _validate_path_for_match_type, body.match_type, body.path
    )

    api = Api(
        project_id=project.id,
        directory_id=body.directory_id,
        method=body.method,
        path=body.path,
        match_type=body.match_type,
        priority=body.priority,
        name=body.name or body.path[:100],
        description=body.description,
        pre_steps=dump_steps(body.pre_steps),
        post_steps=dump_steps(body.post_steps),
    )
    session.add(api)
    await session.flush()
    snapshot = ApiRead.model_validate(api).model_dump(mode="json")
    resource_name = f"{api.method} {api.path}"
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="create",
        resource_type="api",
        resource_id=api.id,
        resource_name=resource_name,
        snapshot_before=None,
        snapshot_after=snapshot,
    )
    if api.pre_steps or api.post_steps:
        await write_audit(
            session,
            project_id=project.id,
            user=current_user,
            action="update",
            resource_type="api_steps",
            resource_id=api.id,
            resource_name=api.name or resource_name,
            snapshot_before=None,
            snapshot_after=_steps_audit_snapshot(
                api.pre_steps, api.post_steps),
        )
    await session.commit()
    await session.refresh(api)
    return api


@router.get(
    "/projects/{project_id}/apis/shadow-preview",
    response_model=list[ApiRead],
)
async def shadow_preview(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
    method: str = Query(..., description="新接口的 method"),
    exclude_api_id: int | None = Query(None, description="排除自身 id"),
    path: str = Query("", description="切换后的新 pattern（path 栏当前值）"),
    match_type: str = Query("contains", description="切换后的匹配方式"),
) -> list[ApiRead]:
    """切到 contains/regex 前的覆盖预览。

        只返回真正可能被吞流量的接口：拿对方 path 字面量当一条模拟请求，
        用切换后的 pattern + 真实匹配语义去试——contains 是子串包含
        （`abc` 命中 `dabc`、不命中 `acb`），regex 是 re.fullmatch；
        能命中才告警。另按路由权重过滤：match_type 权重严格更高的对方
        （exact/template 相对 contains/regex）永远优先命中，不可能被盖掉。
    """
    new_mt = (match_type or "").strip().lower()
    new_path = path or ""
    stmt = select(Api).where(
        Api.project_id == project.id, Api.method == method.strip().upper()
    ).order_by(Api.path)
    if exclude_api_id:
        stmt = stmt.where(Api.id != exclude_api_id)
    rows = (await session.execute(stmt)).scalars().all()

    if not new_path or new_mt not in ("contains", "regex"):
        # exact/template 不可能吞别人流量；空 pattern 的 contains 永不命中
        return []
    matcher = _match_contains if new_mt == "contains" else _match_regex
    new_w = _MATCH_TYPE_WEIGHT.get(new_mt, 0)
    # ⚠️ 丢线程：正则求值在子进程里但 `poll` 是同步的，
    # 在事件循环里逐行调会把一次预览放大成 N × 250ms。
    #
    # 原来是**先截断再过滤** —— 第 201 条起真正会被吞的接口
    # 永远不出现在告警里（用户以为安全）。改成先过滤、后截断**结果**，并给
    # 扫描一个墙钟预算：regex 每条最坏 250ms，2000 条就是 500s，所以按时间
    # 停而不是按条数停。截断必须可观测（返回体里没法带，至少打 warning）。
    _MAX_PREVIEW_OUT = 200
    _SCAN_BUDGET_S = 2.0

    def _shadow() -> tuple[list, bool, int]:
        out: list = []
        scanned = 0
        deadline = time.monotonic() + _SCAN_BUDGET_S
        for a in rows:
            if time.monotonic() > deadline:
                return out[:_MAX_PREVIEW_OUT], True, scanned
            scanned += 1
            if _MATCH_TYPE_WEIGHT.get(a.match_type, 0) > new_w:
                continue
            if matcher(new_path, a.path) is not None:
                out.append(a)
        return out[:_MAX_PREVIEW_OUT], len(out) > _MAX_PREVIEW_OUT, scanned

    out, truncated, scanned = await off_loop.run_long(_shadow)
    if truncated:
        # 截断必须**对调用方可见** —— 响应体是裸 list，前端把
        # `length` 当总数展示。加响应头（前端可据此提示"仅显示前 N 条"）。
        response.headers["X-Shadow-Truncated"] = "true"
        logger.warning(
            "覆盖预览已截断（project=%s method=%s 扫描 %d/%d 条，结果上限 %d）",
            project.id, method, scanned, len(rows), _MAX_PREVIEW_OUT,
        )
    return [ApiRead.model_validate(a) for a in out]


@router.get(
    "/apis/{api_id}/example-hits",
    response_model=dict[int, int],
)
async def example_hits(
    api_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
    days: int = Query(7, ge=1, le=90),
) -> dict[int, int]:
    """接口下各模板近 N 天命中数（Stub 卡健康信号）。"""
    from datetime import datetime, timedelta, timezone

    from app.models.request_log import RequestLog

    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    rows = (
        await session.execute(
            select(RequestLog.example_id, func.count(RequestLog.id))
            .where(RequestLog.api_id == api_id, RequestLog.created_at >= cutoff)
            .group_by(RequestLog.example_id)
        )
    ).all()
    return {eid: n for eid, n in rows if eid is not None}


@router.get(
    "/projects/{project_id}/apis",
    response_model=PaginatedResponse[ApiRead],
)
async def list_apis(
    project: Annotated[Project, Depends(require_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1, le=MAX_PAGE),
    page_size: int = Query(20, ge=1, le=200),
    q: str | None = Query(None, description="按 path / name 模糊搜索"),
    method: str | None = Query(None, description="按 method 过滤"),
    directory_id: int | None = Query(None, ge=0, description="按目录过滤"),
) -> PaginatedResponse[ApiRead]:
    """列出项目下 API；分页 + 过滤。"""
    base = select(Api).where(Api.project_id == project.id)
    count_base = select(func.count(Api.id)).where(Api.project_id == project.id)

    if method:
        method = method.strip().upper()
        base = base.where(Api.method == method)
        count_base = count_base.where(Api.method == method)
    if directory_id is not None:
        base = base.where(Api.directory_id == directory_id)
        count_base = count_base.where(Api.directory_id == directory_id)
    if q:
        like = f"%{q}%"
        base = base.where(or_(Api.path.like(like), Api.name.like(like)))
        count_base = count_base.where(
            or_(Api.path.like(like), Api.name.like(like))
        )

    total = (await session.execute(count_base)).scalar_one()
    rows = (
        await session.execute(
            base.order_by(Api.priority.desc(), Api.created_at)
            .offset(page_offset(page, page_size))
            .limit(page_size)
        )
    ).scalars().all()
    return PaginatedResponse[ApiRead](
        items=[ApiRead.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/apis/{api_id}", response_model=ApiRead)
async def get_api(
    api_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Api:
    """单个 API 详情。"""
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member(session, project, current_user)
    return api


@router.put("/apis/{api_id}", response_model=ApiRead)
async def update_api(
    api_id: int,
    body: ApiUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Api:
    """修改 API（任意字段可选）。"""
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    if body.directory_id is not None and body.directory_id != api.directory_id:
        await _validate_directory(session, project.id, body.directory_id)

    # 与 AI api.update 共用同一段更新业务（组合路径校验、显式字段写入、
    # flush 与前后快照）；本入口保留授权、目录锁、与提交。
    try:
        snapshot_before, snapshot_after = await api_service.apply_api_update(
            session, api=api, update=body,
        )
    except api_service.InvalidMatchPath as exc:
        raise app_error_from_value_error(
            exc.__cause__ or exc, ErrorCode.BAD_REQUEST,
        ) from exc
    resource_name = f"{api.method} {api.path}"
    # 无实际变更（点保存但没改任何字段）不写，避免列表里出现"无变更"记录
    if snapshot_after != snapshot_before:
        await write_audit(
            session,
            project_id=api.project_id,
            user=current_user,
            action="update",
            resource_type="api",
            resource_id=api.id,
            resource_name=resource_name,
            snapshot_before=snapshot_before,
            snapshot_after=snapshot_after,
        )
    # 变化判据用**原始** pre/post 列表：required/fallback/timeout 这类
    # 配置变化也属于步骤变更，不能用有界快照（只含计数/op_id）反推。
    steps_changed = (
        snapshot_before.get("pre_steps") != snapshot_after.get("pre_steps")
        or snapshot_before.get("post_steps") != snapshot_after.get("post_steps")
    )
    steps_before = _steps_audit_snapshot(
        snapshot_before.get("pre_steps"), snapshot_before.get("post_steps"))
    steps_after = _steps_audit_snapshot(
        snapshot_after.get("pre_steps"), snapshot_after.get("post_steps"))
    if steps_changed:
        await write_audit(
            session,
            project_id=api.project_id,
            user=current_user,
            action="update",
            resource_type="api_steps",
            resource_id=api.id,
            resource_name=api.name or resource_name,
            snapshot_before=steps_before,
            snapshot_after=steps_after,
        )
    await session.commit()
    await session.refresh(api)
    return api


@router.delete("/apis/{api_id}", status_code=204)
async def delete_api(
    api_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    """删除 API。DDL 不建外键，这里手动先删关联 example 再删 API。"""
    api = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, api.project_id)
    await assert_member_strict(session, project, current_user)

    snapshot_before = await dump_api_full(session, api)
    resource_name = f"{api.method} {api.path}"
    await write_audit(
        session,
        project_id=api.project_id,
        user=current_user,
        action="delete",
        resource_type="api",
        resource_id=None,
        resource_name=resource_name,
        snapshot_before=snapshot_before,
        snapshot_after=None,
    )
    await lock_apis_for_delete(session, [api.id])
    # 评论与模板历史版本要在模板删掉之前清：挂在模板上的评论与版本靠 example_id
    # 反查，模板行没了就查不到（生产库零外键，DB 级 CASCADE 不生效）。
    await purge_comments_for_apis(session, [api.id])
    await purge_example_versions_for_apis(session, [api.id])
    await session.execute(delete(ApiExample).where(ApiExample.api_id == api.id))
    # 0051：api_id 无外键，
    # 删接口不会带走它的 interface 变量行 —— 不显式清就留孤儿，而孤儿的
    # api_key 槽位会被后续拿到同一 id 的新接口"继承"。
    await purge_interface_variables_for_apis(session, [api.id])
    await session.execute(delete(Api).where(Api.id == api.id))
    await session.commit()


@router.post("/projects/{project_id}/apis/batch-move", status_code=204)
async def batch_move_apis(
    body: ApiBatchMove,
    project: Annotated[Project, Depends(require_member_strict)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """把一批 API 移动到目标目录下。"""
    await _validate_directory(session, project.id, body.target_directory_id)

    # 只允许移动当前项目下的 API；用 where 过滤防止跨项目越权
    rows = (
        await session.execute(
            select(Api.id)
            .where(Api.project_id == project.id, Api.id.in_(body.api_ids))
        )
    ).all()
    valid_ids = [r[0] for r in rows]
    if not valid_ids:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "未找到属于当前项目的 API",
            key="errors.api.notInProject",
        )

    await session.execute(
        update(Api)
        .where(Api.id.in_(valid_ids))
        .values(directory_id=body.target_directory_id)
    )
    await session.commit()


# 路径 / method / directory / 等 ASCII 列表里允许使用的字符；其它字符不允许；
# 用 ASCII whitelist 而非黑名单避免被绕过。
_CLONE_NAME_SUFFIX = "（副本）"


def _next_name_unique(existing_names: set[str], original_name: str) -> str:
    """生成同项目下不冲突的新接口名称。

    策略：原名称末尾追加 ``（副本）``、再追加 ``（副本）-2``、
    ``（副本）-3``……直到不与现有名称冲突。名称上限 100 字符，
    超长时截断原名称部分保留后缀。
    """
    base = f"{original_name}{_CLONE_NAME_SUFFIX}"
    if base not in existing_names:
        return base[:100]
    i = 2
    while True:
        candidate = f"{base}-{i}"
        if candidate not in existing_names:
            return candidate[:100]
        i += 1


@router.post(
    "/apis/{api_id}/clone",
    response_model=ApiRead,
    status_code=201,
)
async def clone_api(
    api_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Api:
    """克隆一个 API 及其所有 example。

    用法场景：测试工程师常会"基于一个已有 mock 做小改"——只想换状态
    码或者 body，但保留路径形态、headers 匹配等。手动复制非常痛苦。

    实现：
    - 在同项目 / 同目录下创建新 Api，path 与源完全相同（不追加后缀，
      用户复制后手动改路径）；名称末尾追加 ``（副本）``，同项目下重名
      则追加 ``-2``、``-3``……保证树列表可区分。
    - 拷贝所有 example：name 后缀加"（副本）"，源的默认兜底在克隆里
      仍是默认（"同一 API 最多一个默认"约束按 api_id 生效，新 API 下
      不可能冲突；源有兜底则克隆也有兜底，否则克隆后条件外请求会 406）。
    - 不复制日志：日志按"调用一次写一条"语义，复制没意义。
    """
    source = await _get_api_or_404(session, api_id)
    project = await load_project_or_404(session, source.project_id)
    await assert_member_strict(session, project, current_user)

    # 收集同项目下已有名称，给 _next_name_unique 用，保证克隆后名称可区分
    existing = (
        await session.execute(
            select(Api.name).where(
                Api.project_id == source.project_id,
            )
        )
    ).all()
    base_name = source.name or source.path
    new_name = _next_name_unique(
        {row[0] for row in existing if row[0]}, base_name
    )

    # P1-3：克隆是目录归属写 —— 锁定读复核源目录仍在（零外键）。源目录已被
    # 删除/移出本项目时克隆到根，不写悬空 directory_id。
    target_directory_id = source.directory_id or 0
    if target_directory_id:
        locked_dir = await lock_directory_for_write(
            session, target_directory_id, project_id=source.project_id)
        if locked_dir is None:
            target_directory_id = 0

    cloned = Api(
        project_id=source.project_id,
        directory_id=target_directory_id,
        method=source.method,
        path=source.path,
        match_type=source.match_type,
        priority=source.priority,
        sort_order=source.sort_order or 0,
        name=new_name,
        description=source.description,
        pre_steps=source.pre_steps,
        post_steps=source.post_steps,
    )
    # 复制已存数据不过保存期校验 —— 静态体检 + 响亮日志
    from app.services.copy_guard import warn_unsafe_copy

    warn_unsafe_copy(source, f"克隆接口 {source.method} {source.path}")

    session.add(cloned)
    await session.flush()  # 拿到 cloned.id 才能挂 example

    # 复制全部 example（按 sort_order/created_at 稳定排序，并原样保留 sort_order，
    # 否则克隆后拖拽顺序塌成全 0，匹配兜底顺序与原接口不一致）
    src_examples = (
        await session.execute(
            select(ApiExample)
            .where(ApiExample.api_id == source.id)
            .order_by(ApiExample.sort_order, ApiExample.created_at)
        )
    ).scalars().all()
    # 模板里的 matches 条件同样要体检（它们随克隆一起复制）
    from app.services.copy_guard import warn_unsafe_copy as _warn_copy

    for _ex in src_examples:
        _warn_copy(_ex, f"克隆接口的模板 {_ex.name}")

    # 源最多 1 个默认（约束按 api_id 生效）；把源默认的副本标为默认，
    # 即使脏数据有多默认也只保留第 1 个，新 API 下不可能产生冲突。
    default_kept = False
    for ex in src_examples:
        keep_default = bool(ex.is_default) and not default_kept
        default_kept = default_kept or keep_default
        _cloned_example = ApiExample(
                api_id=cloned.id,
                name=f"{ex.name}{_CLONE_NAME_SUFFIX}",
                match_headers=ex.match_headers,
                match_query=ex.match_query,
                match_body=ex.match_body,
                match_mode=ex.match_mode or "all",
                match_path_params=ex.match_path_params,
                pre_steps=ex.pre_steps,
                status_code=ex.status_code,
                response_headers=ex.response_headers,
                response_body=ex.response_body,
                response_format=ex.response_format,
                upstream_refs=ex.upstream_refs,
                response_delay=ex.response_delay,
                delay_strategy=ex.delay_strategy,
                delay_min=ex.delay_min,
                delay_max=ex.delay_max,
                asset_delivery=ex.asset_delivery,
                sort_order=ex.sort_order or 0,
                is_default=keep_default,
            )
        # 源列存在才复制；legacy NULL 在本次请求里线程预计算，不要留给事件同步扫
        if ex.upstream_refs is not None:
            _cloned_example._upstream_refs_precomputed = True
        else:
            _report: list[bool] = []
            _refs = await asyncio.to_thread(
                refs_for_save_template, ex.response_body, ex.response_headers,
                report=_report,
            )
            # 截断写 NULL，让运行时回退扫描；写残缺列会永久漏引用。
            _cloned_example.upstream_refs = (
                None if _report else refs_to_column(_refs)
            )
            _cloned_example._upstream_refs_precomputed = True
        session.add(_cloned_example)

    snapshot = ApiRead.model_validate(cloned).model_dump(mode="json")
    resource_name = f"{cloned.method} {cloned.path}"
    await write_audit(
        session,
        project_id=cloned.project_id,
        user=current_user,
        action="create",
        resource_type="api",
        resource_id=cloned.id,
        resource_name=resource_name,
        snapshot_before=None,
        snapshot_after=snapshot,
    )
    await session.commit()
    await session.refresh(cloned)
    return cloned
