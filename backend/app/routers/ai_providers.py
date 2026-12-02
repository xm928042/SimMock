"""系统级 AI 配置管理（0075 两级化）。

只有系统管理员能看/管理；普通用户在「模型下拉」里只看到 name/model/scope。
系统配置可标记 `default_all`（默认全员）或按个人授权（grant），两者取并集。
不存在项目级配置、项目授权或项目默认指针。

- GET    /ai-providers                         列表（含 is_default/default_all/授权人数）
- POST   /ai-providers                         新建（首条且启用自动成为默认）
- PUT    /ai-providers/{id}                    更新（停用默认 → 默认转移）
- DELETE /ai-providers/{id}                    删除（清个人授权/用量引用/默认转移）
- PUT    /ai-providers/{id}/default            设为系统默认（必须启用）
- GET    /ai-providers/{id}/grant-candidates   授权页候选用户（q/project_id/granted/分页）
- GET    /ai-providers/{id}/user-grants        已授权个人
- POST   /ai-providers/{id}/user-grants        批量授权个人 {user_ids}
- DELETE /ai-providers/{id}/user-grants        批量取消授权 {user_ids}
- POST   /ai-providers/{id}/test               连通测试

授权只针对个人；项目筛选只决定“列出哪些用户”，不落任何项目授权。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import engine as _engine
from app.db import get_session
from app.deps import require_admin
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_config_user_pref import AIConfigUserPref
from app.models.ai_conversation import AIMessage
from app.models.ai_usage import AIUsage
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.context_budget import (
    MAX_CONTEXT_WINDOW,
    MIN_CONTEXT_WINDOW,
)
from app.utils.pagination import MAX_PAGE, page_offset
from app.utils.update_guard import reject_explicit_nulls

router = APIRouter()
logger = logging.getLogger(__name__)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[User, Depends(require_admin)]


class AIProviderPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] = "openai_chat"
    base_url: str = Field(..., min_length=1, max_length=500)
    model: str = Field(..., min_length=1, max_length=100)
    default_timeout_s: int = Field(180, ge=5, le=600)
    default_max_tokens: int | None = Field(None, ge=256, le=200_000)
    default_context_window: int | None = Field(
        None, ge=MIN_CONTEXT_WINDOW, le=MAX_CONTEXT_WINDOW,
    )
    default_proxy_url: str | None = Field(None, max_length=500)
    # 托管 Key（write-only）：缺省=纯模板；非空=托管可用（加密落库，永不回显）
    api_key: str | None = Field(None, max_length=500)
    is_enabled: bool = True
    # 默认全员：所有用户可用；个人授权行仍保留（权限判断取并集）
    default_all: bool = False
    # 该模型是否支持图片输入
    supports_vision: bool = False
    remark: str | None = Field(None, max_length=500)
    input_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    output_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)


class AIProviderUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] | None = None
    base_url: str | None = Field(None, min_length=1, max_length=500)
    model: str | None = Field(None, min_length=1, max_length=100)
    default_timeout_s: int | None = Field(None, ge=5, le=600)
    default_max_tokens: int | None = Field(None, ge=256, le=200_000)
    default_context_window: int | None = Field(
        None, ge=MIN_CONTEXT_WINDOW, le=MAX_CONTEXT_WINDOW,
    )
    default_proxy_url: str | None = Field(None, max_length=500)
    api_key: str | None = Field(None, max_length=500)
    is_enabled: bool | None = None
    default_all: bool | None = None
    supports_vision: bool | None = None
    remark: str | None = Field(None, max_length=500)
    input_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    output_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)


class AIProviderRead(BaseModel):
    id: int
    name: str
    api_format: str
    base_url: str
    model: str
    default_timeout_s: int
    default_max_tokens: int | None = None
    default_context_window: int | None = None
    default_proxy_url: str | None = None
    has_hosted_key: bool = False
    is_enabled: bool
    is_default: bool = False
    default_all: bool = False
    supports_vision: bool = False
    user_grant_count: int = 0
    remark: str | None = None
    input_price_per_1m: float | None = None
    output_price_per_1m: float | None = None


class ProviderTestRequest(BaseModel):
    api_key: str | None = Field(None, description="本次输入 Key；缺省用已存托管 Key")
    model: str | None = Field(None, description="缺省用系统配置的 model")


class AIUserGrantRead(BaseModel):
    id: int
    provider_id: int
    user_id: int
    username: str = ""
    display_name: str | None = None
    granted_by: int | None = None
    granted_by_name: str | None = None
    granted_at: Any | None = None


class AIUserGrantBatch(BaseModel):
    user_ids: list[int] = Field(..., min_length=1, max_length=500)


class AIUserGrantCandidate(BaseModel):
    user_id: int
    username: str
    display_name: str | None = None
    granted: bool
    grant_id: int | None = None
    granted_at: Any | None = None
    granted_by: int | None = None
    granted_by_name: str | None = None
    project_names: list[str] = Field(default_factory=list)


def _read(p: AIConfig, grant_count: int = 0) -> AIProviderRead:
    from app.services.ai_assist import _row_hosted

    return AIProviderRead(
        id=p.id, name=p.name, api_format=p.api_format, base_url=p.base_url,
        model=p.model, default_timeout_s=p.timeout_s,
        default_max_tokens=getattr(p, "max_tokens", None),
        default_context_window=getattr(p, "context_window", None),
        default_proxy_url=p.proxy_url,
        has_hosted_key=_row_hosted(p),
        is_enabled=p.is_enabled,
        is_default=bool(getattr(p, "is_default", False)),
        default_all=bool(getattr(p, "default_all", False)),
        supports_vision=bool(getattr(p, "supports_vision", False)),
        user_grant_count=grant_count,
        remark=p.remark,
        input_price_per_1m=(
            float(p.input_price_per_1m) if p.input_price_per_1m is not None else None),
        output_price_per_1m=(
            float(p.output_price_per_1m) if p.output_price_per_1m is not None else None),
    )


def _check_url(base_url: str) -> str:
    from app.services.ai_assist import validate_ai_base_url

    return validate_ai_base_url(base_url, "系统配置地址", "system configuration address")


def _check_proxy(proxy_url: str | None) -> str | None:
    if proxy_url is None:
        return None
    from app.services.system_settings import parse_proxy_url

    try:
        return parse_proxy_url(proxy_url, "默认出口代理", "Default outbound proxy") or None
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e


async def _get_system_config(session: AsyncSession, config_id: int) -> AIConfig:
    p = (await session.execute(
        select(AIConfig).where(
            AIConfig.id == config_id, AIConfig.scope == "system")
    )).scalar_one_or_none()
    if p is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"AI 系统配置 {config_id} 不存在",
            key="errors.ai.systemConfigMissing",
            params={"p1": str(config_id)},
        )
    return p


async def _has_system_default(
    session: AsyncSession, *, for_update: bool = False,
) -> bool:
    """当前是否已有系统默认。

    ``for_update=True``（持命名锁时）：用锁定读绕过 REPEATABLE READ 的旧快照。
    并发创建时三个事务都在拿锁前 INSERT，普通 SELECT 会读到各自开始时的
    快照（都看不到别人的默认），于是人人自封默认；锁定读总是读最新已提交
    数据，后到者能看到前一个事务刚提交的默认。
    """
    stmt = select(AIConfig.id).where(
        AIConfig.scope == "system",
        AIConfig.is_default.is_(True),
    ).limit(1)
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def _newest_enabled_system(
    session: AsyncSession, *, exclude_id: int | None = None,
) -> AIConfig | None:
    stmt = select(AIConfig).where(
        AIConfig.scope == "system",
        AIConfig.is_enabled.is_(True),
    )
    if exclude_id is not None:
        stmt = stmt.where(AIConfig.id != exclude_id)
    return (await session.execute(
        stmt.order_by(AIConfig.created_at.desc(), AIConfig.id.desc()).limit(1)
    )).scalar_one_or_none()


_SYSTEM_DEFAULT_LOCK = "simmock_ai_system_default"


@asynccontextmanager
async def _system_default_lock():
    """跨会话串行化「系统默认」的读改写（MySQL 命名锁，独立连接持有）。

    并发创建两条系统配置时，两个事务都会先读到「没有默认」再各自置
    is_default=1，最终出现两条默认。这里不用 ``SELECT ... FOR UPDATE``：
    创建流程会先 INSERT 新行，两个事务的范围锁与对方的插入意向锁会互相
    等待（实测 1213 死锁）。命名锁不参与行锁图，获取顺序固定。

    锁必须由**独立连接**持有：``session.commit()`` 会把连接还给池，之后
    RELEASE_LOCK 可能发到另一条连接上，锁泄漏到池里的旧连接。非 MySQL
    方言（测试用 SQLite）直接放行。
    """
    if _engine.dialect.name != "mysql":
        yield
        return
    from app.services.db_lock_name import mysql_named_lock

    def _busy() -> AppError:
        return AppError(
            ErrorCode.CONFLICT,
            "系统默认正在切换，请稍后重试",
            key="errors.ai.systemDefaultBusy",
        )

    async with mysql_named_lock(
        _SYSTEM_DEFAULT_LOCK, timeout_s=10, bind_engine=_engine, on_busy=_busy
    ):
        yield


async def _ensure_system_default(
    session: AsyncSession, *, prefer: AIConfig | None = None,
) -> None:
    """没有系统默认时补一条：优先 prefer（刚启用且无默认的当前行），否则最新启用行。

    调用方必须持有 ``_system_default_lock()``。这里必须用锁定读：请求在拿锁
    之前已经执行过 SELECT（鉴权加载用户），REPEATABLE READ 的快照停在那一刻，
    普通读会看不到前一个事务刚提交的默认。锁内没有其它写者，锁定读不会阻塞。
    """
    if await _has_system_default(
            session, for_update=_engine.dialect.name == "mysql"):
        return
    row = prefer if (prefer is not None and prefer.is_enabled) else await _newest_enabled_system(session)
    if row is not None:
        row.is_default = True


@router.get("/ai-providers", response_model=list[AIProviderRead])
async def list_providers(session: SessionDep, _: AdminDep):
    """系统配置列表（仅管理员；Key 永不回显）。"""
    rows = (await session.execute(
        select(AIConfig)
        .where(AIConfig.scope == "system")
        .order_by(AIConfig.created_at.desc(), AIConfig.id.desc())
    )).scalars().all()
    counts = dict((await session.execute(
        select(AIConfigUserGrant.system_config_id, func.count())
        .group_by(AIConfigUserGrant.system_config_id)
    )).all())
    return [_read(p, int(counts.get(p.id, 0))) for p in rows]


@router.post("/ai-providers", response_model=AIProviderRead, status_code=201)
async def create_provider(session: SessionDep, admin: AdminDep,
                          payload: AIProviderPayload):
    """新建系统配置：当前无默认且新行启用 → 自动成为默认。"""
    from app.services.secret_box import encrypt_secret

    api_key = (payload.api_key or "").strip()
    # 锁必须在 INSERT 之前拿：并发创建时「先插后锁」会与范围锁互相等待。
    async with _system_default_lock():
        p = AIConfig(
            scope="system",
            owner_user_id=None,
            name=payload.name,
            api_format=payload.api_format,
            base_url=_check_url(payload.base_url),
            model=payload.model,
            timeout_s=payload.default_timeout_s,
            max_tokens=payload.default_max_tokens,
            context_window=payload.default_context_window,
            proxy_url=_check_proxy(payload.default_proxy_url),
            api_key_enc=encrypt_secret(api_key) if api_key else None,
            is_enabled=payload.is_enabled,
            is_default=False,
            default_all=payload.default_all,
            supports_vision=payload.supports_vision,
            remark=payload.remark,
            input_price_per_1m=payload.input_price_per_1m,
            output_price_per_1m=payload.output_price_per_1m,
        )
        session.add(p)
        await session.flush()
        await _ensure_system_default(session, prefer=p)
        await session.commit()
        await session.refresh(p)
    return _read(p)


# 系统配置更新时不允许显式 null 的列（均为 NOT NULL）。值为 (中文, 英文)：
# 英文标签随 p1_en 下发，en 模板用 {p1_en}，避免英文界面显示中文标签。
_SYSTEM_UPDATE_REQUIRED = {
    "name": ("名称", "name"),
    "api_format": ("接口协议", "API protocol"),
    "base_url": ("服务地址", "service address"),
    "model": ("模型", "model"),
    "default_timeout_s": ("超时时间", "timeout"),
    "is_enabled": ("启用状态", "enabled status"),
    "default_all": ("默认全员", "default for all users"),
    "supports_vision": ("支持视觉", "vision support"),
}


@router.put("/ai-providers/{provider_id}", response_model=AIProviderRead)
async def update_provider(session: SessionDep, _: AdminDep,
                          provider_id: int, payload: AIProviderUpdate):
    from app.services.secret_box import encrypt_secret

    async with _system_default_lock():
        p = await _get_system_config(session, provider_id)
        data = payload.model_dump(exclude_unset=True)
        # 显式 null 不是「清空」：这些列 NOT NULL，写 None 会在 commit 时变成 500。
        reject_explicit_nulls(data, _SYSTEM_UPDATE_REQUIRED)
        if "base_url" in data:
            data["base_url"] = _check_url(data["base_url"])
        if "default_proxy_url" in data:
            p.proxy_url = _check_proxy(data.pop("default_proxy_url"))
        if "default_timeout_s" in data:
            p.timeout_s = data.pop("default_timeout_s")
        if "default_max_tokens" in data:
            p.max_tokens = data.pop("default_max_tokens")
        if "default_context_window" in data:
            p.context_window = data.pop("default_context_window")
        if "api_key" in data:
            raw = data.pop("api_key")
            if raw is not None and raw.strip():
                p.api_key_enc = encrypt_secret(raw.strip())
            elif raw is not None:
                p.api_key_enc = None
        was_default = bool(p.is_default)
        was_enabled = bool(p.is_enabled)
        for k, v in data.items():
            setattr(p, k, v)
        if was_default and not p.is_enabled:
            p.is_default = False
            await session.flush()
            await _ensure_system_default(session)
        elif not was_enabled and p.is_enabled:
            await session.flush()
            await _ensure_system_default(session, prefer=p)
        await session.commit()
        await session.refresh(p)
    count = (await session.execute(
        select(func.count()).select_from(AIConfigUserGrant).where(
            AIConfigUserGrant.system_config_id == provider_id)
    )).scalar_one()
    return _read(p, int(count))


@router.delete("/ai-providers/{provider_id}")
async def delete_provider(session: SessionDep, _: AdminDep,
                          provider_id: int) -> dict[str, Any]:
    """删除系统配置：清个人授权、用量引用，默认转移。对话 pin 保留为失效态。"""
    async with _system_default_lock():
        p = await _get_system_config(session, provider_id)
        grant_count = (await session.execute(
            select(func.count()).select_from(AIConfigUserGrant).where(
                AIConfigUserGrant.system_config_id == provider_id)
        )).scalar_one()
        await session.execute(
            delete(AIConfigUserGrant).where(
                AIConfigUserGrant.system_config_id == provider_id)
        )
        # 零外键契约：系统配置删除后，用户侧的个人启停偏好一并清掉。
        await session.execute(
            delete(AIConfigUserPref).where(
                AIConfigUserPref.system_config_id == provider_id)
        )
        # 用量行 ai_config_id 是 SET NULL 语义；零外键库必须显式置空。
        await session.execute(
            update(AIUsage)
            .where(AIUsage.ai_config_id == provider_id)
            .values(ai_config_id=None)
        )
        await session.execute(
            update(AIMessage)
            .where(AIMessage.ai_config_id == provider_id)
            .values(ai_config_id=None)
        )
        # 零外键契约：同库内显式清理指向本行的个人默认指针。
        await session.execute(
            update(User)
            .where(User.default_ai_config_id == provider_id)
            .values(default_ai_config_id=None)
        )
        was_default = bool(p.is_default)
        await session.delete(p)
        await session.flush()
        if was_default:
            await _ensure_system_default(session)
        await session.commit()
    return {"deleted": True, "revoked_users": int(grant_count),
            "was_default": was_default}


@router.put("/ai-providers/{provider_id}/default", response_model=AIProviderRead)
async def set_default(session: SessionDep, _: AdminDep, provider_id: int):
    """设为系统默认（必须启用；同一时间最多一条）。"""
    async with _system_default_lock():
        p = await _get_system_config(session, provider_id)
        if not p.is_enabled:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "停用的系统配置不能设为默认，请先启用",
                key="errors.ai.defaultMustBeEnabled",
            )
        await session.execute(
            update(AIConfig)
            .where(AIConfig.scope == "system")
            .values(is_default=False)
        )
        p.is_default = True
        await session.commit()
        await session.refresh(p)
    return _read(p)


# ---- 个人授权（只有个人；项目只是筛选条件） ----


def _grant_read(
    g: AIConfigUserGrant, user: User | None = None,
    granted_by_name: str | None = None,
) -> AIUserGrantRead:
    return AIUserGrantRead(
        id=g.id, provider_id=g.system_config_id, user_id=g.user_id,
        username=(user.username if user else ""),
        display_name=(user.display_name if user else None),
        granted_by=g.granted_by,
        granted_by_name=granted_by_name,
        granted_at=g.created_at,
    )


async def _granted_by_names(
    session: AsyncSession, grants: list[AIConfigUserGrant],
) -> dict[int, str]:
    ids = {g.granted_by for g in grants if g.granted_by is not None}
    if not ids:
        return {}
    rows = (await session.execute(
        select(User.id, User.username).where(User.id.in_(ids))
    )).all()
    return {uid: name for uid, name in rows}


@router.get("/ai-providers/{provider_id}/user-grants",
            response_model=list[AIUserGrantRead])
async def list_user_grants(session: SessionDep, _: AdminDep, provider_id: int):
    """已授权个人列表。"""
    await _get_system_config(session, provider_id)
    rows = (await session.execute(
        select(AIConfigUserGrant, User)
        .outerjoin(User, User.id == AIConfigUserGrant.user_id)
        .where(AIConfigUserGrant.system_config_id == provider_id)
        .order_by(AIConfigUserGrant.id)
    )).all()
    grants = [g for g, _ in rows]
    names = await _granted_by_names(session, grants)
    return [
        _grant_read(g, u, names.get(g.granted_by) if g.granted_by else None)
        for g, u in rows
    ]


def _candidate_user_ids_for_project(project_id: int) -> Any:
    """项目候选集：成员 ∪ owner（16.9）。

        注意：只构造 SQL 条件，**不能**声明成 async —— 调用点同步用它当 WHERE，
        写成协程会得到一个永远无法执行的条件对象。
    """
    member_ids = select(ProjectMember.user_id).where(
        ProjectMember.project_id == project_id)
    owner_ids = select(Project.owner_id).where(Project.id == project_id)
    return or_(User.id.in_(member_ids), User.id.in_(owner_ids))


@router.get("/ai-providers/{provider_id}/grant-candidates",
            response_model=dict)
async def grant_candidates(
    session: SessionDep,
    _: AdminDep,
    provider_id: int,
    q: str = "",
    project_id: int | None = None,
    granted: bool | None = None,
    page: int = Query(1, ge=1, le=MAX_PAGE),
    page_size: int = Query(20, ge=1, le=200),
):
    """"""
    await _get_system_config(session, provider_id)
    grant_subq = select(AIConfigUserGrant.user_id).where(
        AIConfigUserGrant.system_config_id == provider_id)
    stmt = select(User)
    count_stmt = select(func.count(User.id))
    conditions = []
    if q and q.strip():
        like = f"%{q.strip()}%"
        conditions.append(or_(User.username.like(like), User.display_name.like(like)))
    if project_id is not None:
        proj = (await session.execute(
            select(Project.id).where(Project.id == project_id)
        )).scalar_one_or_none()
        if proj is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"项目 {project_id} 不存在",
                key="errors.project.notFound",
                params={"p1": str(project_id)},
            )
        conditions.append(_candidate_user_ids_for_project(project_id))
    if granted is True:
        conditions.append(User.id.in_(grant_subq))
    elif granted is False:
        conditions.append(User.id.not_in(grant_subq))
    for cond in conditions:
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = (await session.execute(count_stmt)).scalar_one()
    users = list((await session.execute(
        stmt.order_by(User.id.asc())
        .offset(page_offset(page, page_size)).limit(page_size)
    )).scalars().all())
    user_ids = [u.id for u in users]

    grant_rows = [] if not user_ids else list((await session.execute(
        select(AIConfigUserGrant).where(
            AIConfigUserGrant.system_config_id == provider_id,
            AIConfigUserGrant.user_id.in_(user_ids),
        )
    )).scalars().all())
    grants_by_user = {g.user_id: g for g in grant_rows}
    names = await _granted_by_names(session, grant_rows)

    project_names: dict[int, list[str]] = {uid: [] for uid in user_ids}
    if user_ids:
        rows = (await session.execute(
            select(ProjectMember.user_id, Project.name)
            .join(Project, Project.id == ProjectMember.project_id)
            .where(ProjectMember.user_id.in_(user_ids))
        )).all()
        for uid, name in rows:
            project_names.setdefault(uid, []).append(name)
        owners = (await session.execute(
            select(Project.owner_id, Project.name).where(
                Project.owner_id.in_(user_ids))
        )).all()
        for uid, name in owners:
            names_list = project_names.setdefault(uid, [])
            if name not in names_list:
                names_list.append(name)

    items = []
    for u in users:
        g = grants_by_user.get(u.id)
        items.append(AIUserGrantCandidate(
            user_id=u.id, username=u.username, display_name=u.display_name,
            granted=g is not None, grant_id=(g.id if g else None),
            granted_at=(g.created_at if g else None),
            granted_by=(g.granted_by if g else None),
            granted_by_name=(names.get(g.granted_by) if g and g.granted_by else None),
            project_names=project_names.get(u.id, []),
        ))
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/ai-providers/{provider_id}/user-grants",
             response_model=list[AIUserGrantRead], status_code=201)
async def grant_users(session: SessionDep, admin: AdminDep,
                      provider_id: int, payload: AIUserGrantBatch):
    """批量授权个人；已存在跳过（幂等）。"""
    from app.services.audit_writer import write_audit

    p = await _get_system_config(session, provider_id)
    out: list[AIUserGrantRead] = []
    for uid in dict.fromkeys(payload.user_ids):
        u = (await session.execute(
            select(User).where(User.id == uid)
        )).scalar_one_or_none()
        if u is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"用户 {uid} 不存在",
                key="errors.user.notFound",
                params={"p1": str(uid)},
            )
        g = (await session.execute(
            select(AIConfigUserGrant).where(
                AIConfigUserGrant.system_config_id == provider_id,
                AIConfigUserGrant.user_id == uid,
            )
        )).scalar_one_or_none()
        if g is None:
            candidate = AIConfigUserGrant(
                system_config_id=provider_id, user_id=uid,
                granted_by=admin.id,
            )
            try:
                async with session.begin_nested():
                    session.add(candidate)
                    await session.flush()
                    await write_audit(
                        session, project_id=None, user=admin, action="create",
                        resource_type="ai_user_grant",
                        resource_id=candidate.id,
                        resource_name=(
                            f"授权用户「{u.username}」使用系统配置「{p.name}」"),
                        snapshot_before=None,
                        snapshot_after={"system_config_id": provider_id,
                                        "user_id": uid},
                    )
            except IntegrityError:
                g = (await session.execute(
                    select(AIConfigUserGrant).where(
                        AIConfigUserGrant.system_config_id == provider_id,
                        AIConfigUserGrant.user_id == uid,
                    )
                )).scalar_one_or_none()
                if g is None:
                    raise AppError(
                        ErrorCode.CONFLICT,
                        "授权写入冲突，请刷新后重试",
                        key="errors.grant.writeConflict",
                    )
            else:
                g = candidate
        out.append(_grant_read(g, u, admin.username))
    await session.commit()
    return out


@router.delete("/ai-providers/{provider_id}/user-grants")
async def revoke_user_grants(session: SessionDep, admin: AdminDep,
                             provider_id: int,
                             payload: AIUserGrantBatch) -> dict[str, Any]:
    """批量取消个人授权；不存在的跳过。返回真实删除数。"""
    from app.services.audit_writer import write_audit

    p = await _get_system_config(session, provider_id)
    revoked = 0
    for uid in dict.fromkeys(payload.user_ids):
        g = (await session.execute(
            select(AIConfigUserGrant).where(
                AIConfigUserGrant.system_config_id == provider_id,
                AIConfigUserGrant.user_id == uid,
            )
        )).scalar_one_or_none()
        if g is None:
            continue
        await session.delete(g)
        revoked += 1
        await write_audit(
            session, project_id=None, user=admin, action="delete",
            resource_type="ai_user_grant", resource_id=None,
            resource_name=f"取消用户 {uid} 使用系统配置「{p.name}」的授权",
            snapshot_before={"system_config_id": provider_id, "user_id": uid},
            snapshot_after=None,
        )
    await session.commit()
    return {"revoked": revoked}


@router.post("/ai-providers/{provider_id}/test")
async def test_provider(session: SessionDep, _: AdminDep,
                        provider_id: int, payload: ProviderTestRequest) -> dict[str, Any]:
    """系统配置连通测试：用已存托管 Key 或本次输入 Key（二选一）；走 SSRF 检查。"""
    from app.services.ai_assist import _effective_proxy_url, test_connectivity
    from app.services.secret_box import decrypt_secret

    p = await _get_system_config(session, provider_id)
    api_key = (payload.api_key or "").strip()
    if not api_key:
        stored = (getattr(p, "api_key_enc", None) or "").strip()
        if not stored:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该系统配置未保存托管 Key：请在本次测试中提供 Key，或先保存托管 Key",
                key="errors.ai.managedKeyMissing",
            )
        try:
            api_key = decrypt_secret(stored)
        except ValueError:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该系统配置托管 Key 密文无效，请重新保存托管 Key 后再测",
                key="errors.ai.managedKeyCipherInvalid",
            )
    proxy = await _effective_proxy_url(session, p.proxy_url)
    return await test_connectivity(
        p.base_url, api_key, payload.model or p.model, "auto",
        getattr(p, "api_format", "openai_chat") or "openai_chat", proxy,
    )
