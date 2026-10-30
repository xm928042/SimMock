"""项目 CRUD 路由 - 创建/列表/详情/修改/删除项目。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, load_project_or_404, require_member, require_owner
from app.errors import AppError, ErrorCode
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.project import (
    ProjectCreate,
    ProjectRead,
    ProjectUpdate,
)
from app.services.audit_writer import write_audit
from app.template import faker_locales
from app.services.cascade import cascade_delete_projects
from app.services.recycle import dump_project_full
from app.utils.pagination import MAX_PAGE, page_offset

router = APIRouter()


def _require_supported_faker_locale(loc: str) -> None:
    """假数据语言必须是 Faker 当前支持的 locale（创建/更新同口径）。

    必须在写库前校验：合法值来自 Faker 的可用 locale，而那是个**会变的**
    集合（上游 Faker 升降级可能增删）。放进 DB 层 CHECK/ENUM 的话，
    「上游删了一个 locale」会变成「想改都得先改约束」。
    """
    if not faker_locales.is_supported(loc):
        # 出路信息拼进 message（而不是另开参数）：中文 message 是 AI 修复
        # 链路与日志的输入，必须自洽可读；可翻译的机器可读部分走 key+params。
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"不支持的假数据语言 {loc!r}；"
            f"可用值见 GET /api/v1/template/faker/locales"
            f"（共 {len(faker_locales.ALL_LOCALES)} 个）",
            key="errors.project.unsupportedFakerLocale",
            params={"p1": repr(loc), "p2": str(len(faker_locales.ALL_LOCALES))},
        )


@router.post("/projects", response_model=ProjectRead, status_code=201)
async def create_project(
    body: ProjectCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """创建项目。当前用户自动成为 owner。"""
    # 校验 code 是否已被占用
    exists = (
        await session.execute(select(Project).where(Project.code == body.code))
    ).scalar_one_or_none()
    if exists:
        raise AppError(
            ErrorCode.CONFLICT,
            f"项目编码 {body.code} 已存在",
            key="errors.project.codeExists",
            params={"p1": str(body.code)},
        )
    # 放在 code 冲突检查**之后**（2026-10-31 审计 P3）：**路由级**非法值
    # （格式合法但不在 Faker 支持集，如 xx_YY）与重复 code 同时出现时，保持
    # 旧的 409 优先级。schema 级非法（空串/超长/非字符串）在 Pydantic 层
    # 已经 422，到不了这里 —— 不承诺那种组合也 409。
    # strip：纯空白是「没选」，不是非法值（前端 `||` 只兜 falsy，兜不住 '  '）。
    loc = (body.faker_locale or "").strip()
    if loc:
        _require_supported_faker_locale(loc)

    project = Project(
        code=body.code,
        name=body.name,
        description=body.description,
        base_path=body.base_path,
        global_headers=body.global_headers,
        cors_origins=body.cors_origins,
        fallback_upstream=body.fallback_upstream,
        record_misses=body.record_misses,
        is_public=body.is_public,
        # 前端按界面语言传（D22）；缺省落中文，老客户端不变。
        faker_locale=loc or faker_locales.DEFAULT_LOCALE,
        # schema 里已 default=30；这里仍显式传，避免「漏传字段 → NULL=永久保留」
        # 与「新建默认 30」两条语义在 create 上打架（用户新建即永久保留，违背预期）
        log_retention_days=body.log_retention_days,
        owner_id=current_user.id,
    )
    session.add(project)
    await session.flush()
    snapshot = ProjectRead.model_validate(project).model_dump(mode="json")
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="create",
        resource_type="project",
        resource_id=project.id,
        resource_name=project.name,
        snapshot_before=None,
        snapshot_after=snapshot,
    )
    await session.commit()
    await session.refresh(project)
    from app.middleware.project_cors import invalidate

    invalidate(project.code)
    return project


async def _writable_project_ids(
    session: AsyncSession, user: User, projects: list[Project]
) -> set[int]:
    """返回当前用户可写（owner / 非 viewer 成员 / 平台管理员）的项目 id。

    用于响应脱敏：未命中透传的 headers 可能含 Authorization，只有能编辑项目
    配置的人才需要看到；公开项目访客、viewer 只返回空 headers。
    """
    if getattr(user, "is_admin", False):
        return {p.id for p in projects}
    owned = {p.id for p in projects if p.owner_id == user.id}
    rest = [p.id for p in projects if p.id not in owned]
    if not rest:
        return owned
    rows = await session.execute(
        select(ProjectMember.project_id, ProjectMember.role).where(
            ProjectMember.user_id == user.id,
            ProjectMember.project_id.in_(rest),
        )
    )
    return owned | {pid for pid, role in rows.all() if role != "viewer"}


def _project_read(project: Project, *, can_manage: bool) -> ProjectRead:
    """项目响应脱敏：无写权限者看不到透传 headers 的值。"""
    data = ProjectRead.model_validate(project)
    if not can_manage and data.fallback_upstream:
        cfg = dict(data.fallback_upstream)
        # headers 里可能有上游凭证；base_url 可能暴露内网地址。无写权限者
        # 只需要知道"是否启用透传"，不需要看到具体目标。
        if cfg.get("headers"):
            cfg["headers"] = {}
        if cfg.get("base_url"):
            cfg["base_url"] = ""
        data.fallback_upstream = cfg
    return data


@router.get("/projects", response_model=PaginatedResponse[ProjectRead])
async def list_projects(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    view: Annotated[
        Literal["mine", "joined", "public", "all"],
        Query(description="筛选视角：mine=我创建的, joined=我加入的, public=公开的, all=三者并集"),
    ] = "all",
    search: Annotated[str | None, Query(description="按 name/code 模糊搜索")] = None,
    page: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
    # 上限 200 = 前端 page-sizes 的最大档（ProjectListView.vue）。
    # 原来这里是 100，于是用户选「200条/页」必 422（前端有选项、后端不认）。
    # 与 apis.py / logs.py 的 200 保持一致，别再单独飘一个 100。
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
):
    """获取项目列表。

    支持四种视图：
    - mine: 我作为 owner 的项目
    - joined: 我在 project_members 表里有记录的项目
    - public: is_public=True 的项目
    - all: 三者并集（去重）
    """
    # 视图筛选对所有角色一视同仁（各 tab 必须名副其实）：
    # - public/mine/joined 是"定义式"过滤，管理员也不例外；
    # - 只有 all 给管理员开管理视角（全量），普通用户仍是 mine∪joined∪public 并集。
    # 之前管理员跳过全部筛选，导致"公开"下混入私有项目。
    conditions = []
    is_admin = bool(getattr(current_user, "is_admin", False))
    if view == "public":
        conditions.append(Project.is_public.is_(True))
    elif view == "mine":
        conditions.append(Project.owner_id == current_user.id)
    elif view == "joined":
        subq = select(ProjectMember.project_id).where(ProjectMember.user_id == current_user.id)
        conditions.append(Project.id.in_(subq))
    elif not is_admin:  # all + 非管理员
        joined_subq = select(ProjectMember.project_id).where(ProjectMember.user_id == current_user.id)
        conditions.append(
            or_(
                Project.owner_id == current_user.id,
                Project.id.in_(joined_subq),
                Project.is_public.is_(True),
            )
        )
    # all + 管理员：conditions 为空 = 全量，不过滤

    if search:
        like = f"%{search}%"
        conditions.append(or_(Project.name.like(like), Project.code.like(like)))

    base_query = select(Project)
    if conditions:
        base_query = base_query.where(*conditions)

    # total
    total = (await session.execute(
        select(func.count()).select_from(base_query.subquery())
    )).scalar_one()

    # page items
    offset = page_offset(page, page_size)
    items_result = await session.execute(
        base_query.order_by(Project.id.desc()).offset(offset).limit(page_size)
    )
    items = items_result.scalars().all()

    writable = await _writable_project_ids(session, current_user, list(items))
    return PaginatedResponse[ProjectRead](
        items=[_project_read(p, can_manage=p.id in writable) for p in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/projects/{project_id}", response_model=ProjectRead)
async def get_project_detail(
    project: Annotated[Project, Depends(require_member)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """获取项目详情。需要是成员（或项目公开）；透传 headers 只对可写成员可见。"""
    writable = await _writable_project_ids(session, current_user, [project])
    return _project_read(project, can_manage=project.id in writable)


class MyRole(BaseModel):
    """REQ-059：调用者在项目中的唯一角色口径。

    role：owner / member / viewer / guest（公开项目访客）；
    is_admin 另行返回（admin 旁路写权限，但角色仍按成员关系算）。
    """

    role: str
    is_admin: bool = False


@router.get("/projects/{project_id}/my-role", response_model=MyRole)
async def get_my_role(
    project_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> MyRole:
    """返回当前用户在本项目中的角色，前后端唯一口径。"""
    project = await load_project_or_404(session, project_id)
    is_admin = bool(getattr(current_user, "is_admin", False))
    if project.owner_id == current_user.id:
        return MyRole(role="owner", is_admin=is_admin)
    row = (
        await session.execute(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if row:
        return MyRole(role=row if row in ("member", "viewer") else "member",
                      is_admin=is_admin)
    return MyRole(role="guest", is_admin=is_admin)


@router.put("/projects/{project_id}", response_model=ProjectRead)
async def update_project(
    body: ProjectUpdate,
    project: Annotated[Project, Depends(require_owner)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """修改项目设置。仅 owner 可调用。

    code 是路由标识，V1 不允许修改（防止路由失效）；如需改 code 请重新创建项目。
    默认源（default_ai_binding_id/default_datasource_id）：AI 行可指本项目行
    或被授系统行（同表 id 有效；目标行须启用且有可用 Key，否则 400）；
    数据源行必须属于本项目且可用；NULL=清除默认。
    """
    snapshot_before = ProjectRead.model_validate(project).model_dump(mode="json")
    update_data = body.model_dump(exclude_unset=True)
    if "faker_locale" in update_data:
        loc = update_data["faker_locale"]
        # 显式 null 在这里仍是非法值（创建侧把 null 当缺省；两侧语义不同，
        # 但当前没有任何入口发 null，保持拒绝而不是静默重置成默认）。
        # 纯空白与创建侧同口径 = 「没选」，重置成默认；否则 `"  "` 在
        # create 落默认、在 update 却 400，同一字段两套语义。
        if isinstance(loc, str):
            loc = loc.strip() or faker_locales.DEFAULT_LOCALE
            update_data["faker_locale"] = loc
        _require_supported_faker_locale(loc)
    if "default_ai_binding_id" in update_data:
        bid = update_data["default_ai_binding_id"]
        if bid is not None:
            from app.models.ai_config import AIConfig
            from app.models.preset_grant import AIConfigGrant
            from app.services.ai_assist import _row_hosted

            row = (await session.execute(
                select(AIConfig).where(AIConfig.id == bid)
            )).scalar_one_or_none()
            if row is None:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "默认 AI 源不存在",
                    key="errors.project.defaultAiSourceMissing",
                )
            if getattr(row, "scope", None) == "project":
                if row.project_id != project.id:
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        "默认 AI 源不存在（或不属于本项目）",
                        key="errors.project.defaultAiSourceMissingOrForeign",
                    )
            elif getattr(row, "scope", None) == "system":
                grant = (await session.execute(
                    select(AIConfigGrant).where(
                        AIConfigGrant.system_config_id == bid,
                        AIConfigGrant.project_id == project.id,
                        AIConfigGrant.is_enabled.is_(True),
                    )
                )).scalar_one_or_none()
                if grant is None:
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        "默认 AI 源未被授权给本项目，请联系管理员授权",
                        key="errors.project.defaultAiSourceNotGranted",
                    )
            else:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "默认 AI 源不存在（或不属于本项目）",
                    key="errors.project.defaultAiSourceMissingOrForeign",
                )
            if not row.is_enabled:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"默认 AI 源「{row.name}」已禁用，请先启用",
                    key="errors.project.defaultAiSourceDisabled",
                    params={"p1": str(row.name)},
                )
            if not _row_hosted(row):
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"默认 AI 源「{row.name}」暂无可用 Key，不可设为默认",
                    key="errors.project.defaultAiSourceNoKey",
                    params={"p1": str(row.name)},
                )
    if "default_datasource_id" in update_data:
        dsid = update_data["default_datasource_id"]
        if dsid is not None:
            from app.models.data_source import DataSource

            ds = (await session.execute(
                select(DataSource).where(
                    DataSource.id == dsid,
                    DataSource.project_id == project.id,
                )
            )).scalar_one_or_none()
            if ds is None:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    "默认数据源不存在（或不属于本项目）",
                    key="errors.project.defaultDatasourceMissing",
                )
            if not getattr(ds, "is_enabled", True):
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"默认数据源「{ds.name}」已禁用，请先启用",
                    key="errors.project.defaultDatasourceDisabled",
                    params={"p1": str(ds.name)},
                )
    for key, value in update_data.items():
        setattr(project, key, value)
    await session.flush()
    await session.refresh(project)
    snapshot_after = ProjectRead.model_validate(project).model_dump(mode="json")
    # 无实际变更不写审计，避免列表里出现"无变更"记录
    if snapshot_after != snapshot_before:
        await write_audit(
            session,
            project_id=project.id,
            user=current_user,
            action="update",
            resource_type="project",
            resource_id=project.id,
            resource_name=project.name,
            snapshot_before=snapshot_before,
            snapshot_after=snapshot_after,
        )
    await session.commit()
    await session.refresh(project)
    from app.middleware.project_cors import invalidate

    invalidate(project.code)
    return project




@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(
    project: Annotated[Project, Depends(require_owner)],
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """删除项目。仅 owner 可调用。

    级联删除：DDL 不建外键，这里手动按 example→api→directory→member→audit_log→project
    顺序删子表（request_logs 无外键、不级联，保留原行为）。
    REQ-030：删前全量快照进审计（审计记录本身比项目活得久），误删后 admin 可还原。
    """
    snapshot_before = await dump_project_full(session, project)
    await write_audit(
        session,
        project_id=project.id,
        user=current_user,
        action="delete",
        resource_type="project",
        resource_id=None,
        resource_name=project.name,
        snapshot_before=snapshot_before,
        snapshot_after=None,
    )
    await cascade_delete_projects(session, [project.id])
    await session.commit()
    from app.middleware.project_cors import invalidate

    invalidate(project.code)
    # 204 No Content
