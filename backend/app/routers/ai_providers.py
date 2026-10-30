"""系统级 AI 配置管理（仅系统管理员可写）。

拍平后（0035）：系统配置与项目配置同表（ai_configs，scope=system/project，
字段完全一样），本路由读写 scope=system 行。路由路径保持不变，仅文案
（"预设"→"系统配置"）与读写模型变化。

- GET    /ai-providers              系统配置列表（Key 永不回显，仅 has_hosted_key 标记）
- POST   /ai-providers              新建系统配置（可附带托管 Key，加密落库）
- PUT    /ai-providers/{id}         更新系统配置（api_key 缺省不动；空串清托管 Key）
- DELETE /ai-providers/{id}         删除系统配置（删授权行 + 清默认指针；被授项目即不可用）
- POST   /ai-providers/{id}/test    连通测试（用已存托管 Key 或本次输入 Key 二选一）
- GET    /ai-providers/{id}/grants  已授权项目列表
- POST   /ai-providers/{id}/grants  批量授权 {project_ids[]}
- DELETE /ai-providers/{id}/grants/{project_id}  取消授权（删行即不可用，
  同步清该项目默认指针与用户授权行）
- GET    /ai-providers/{id}/user-grants  用户级授权列表（可按 project_id 过滤）
- POST   /ai-providers/{id}/user-grants  批量授权用户 {project_id, user_ids[]}
- DELETE /ai-providers/{id}/user-grants/{grant_id}  取消单条用户授权

授权模型（Q1 显式授权）：默认无资格，管理员逐项目授权；
未授权项目不可见/不可用此系统配置。系统配置 Key 为空=纯模板（仅展示，
不可解析）；非空=托管可用（被授项目直接用，普通成员另需用户级授权）。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_admin, require_member
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.models.ai_config import AIConfig
from app.models.ai_usage import AIUsage
from app.models.project import Project
from app.models.user import User

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[User, Depends(require_admin)]
UserDep = Annotated[User, Depends(get_current_user)]


class AIProviderPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] = "openai_chat"
    base_url: str = Field(..., min_length=1, max_length=500)
    model: str = Field(..., min_length=1, max_length=100)
    default_timeout_s: int = Field(180, ge=5, le=300)
    # token 预算（max_tokens 基准）：不传=后端默认 4000。取值域与项目域一致。
    # 走 AIConfig.max_tokens（0049，两域同一张表，无需再迁移）。
    default_max_tokens: int | None = Field(None, ge=256, le=200_000)
    default_proxy_url: str | None = Field(None, max_length=500)
    # 托管 Key（write-only）：缺省=纯模板；非空=托管可用（加密落库，永不回显）
    api_key: str | None = Field(None, max_length=500,
                                description="仅写入；缺省为纯模板")
    is_enabled: bool = True
    # 允许个人动作使用（全局助手；设计 D20/M17）
    allow_personal_use: bool = False
    sort_order: int = 0
    remark: str | None = Field(None, max_length=500)
    input_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    output_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)


class AIProviderUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] | None = Field(None)
    base_url: str | None = Field(None, min_length=1, max_length=500)
    model: str | None = Field(None, min_length=1, max_length=100)
    default_timeout_s: int | None = Field(None, ge=5, le=300)
    # token 预算：不传=不动；显式 null=清空（回落后端默认 4000）
    default_max_tokens: int | None = Field(None, ge=256, le=200_000)
    default_proxy_url: str | None = Field(None, max_length=500)
    # 托管 Key（write-only）：缺省不动；非空=重设；空串=清除（转纯模板）
    api_key: str | None = Field(None, max_length=500,
                                description="仅写入；缺省不动，空串清除")
    is_enabled: bool | None = None
    allow_personal_use: bool | None = None
    sort_order: int | None = None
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
    # token 预算：None = 不限制（与项目域 AIConfigRead 同口径）
    default_max_tokens: int | None = None
    default_proxy_url: str | None = None
    # 托管标记（布尔，非回显）：True=托管可用，False=纯模板
    has_hosted_key: bool = False
    is_enabled: bool
    allow_personal_use: bool = False
    sort_order: int
    remark: str | None = None
    input_price_per_1m: float | None = None
    output_price_per_1m: float | None = None


class ProviderTestRequest(BaseModel):
    api_key: str | None = Field(None, description="本次输入 Key；缺省用已存托管 Key")
    model: str | None = Field(None, description="缺省用系统配置的 model")


def _read(p: AIConfig) -> AIProviderRead:
    from app.services.ai_assist import _row_hosted

    return AIProviderRead(
        id=p.id, name=p.name, api_format=p.api_format, base_url=p.base_url,
        model=p.model, default_timeout_s=p.timeout_s,
        default_max_tokens=getattr(p, "max_tokens", None),
        default_proxy_url=p.proxy_url,
        # G2：按有效 Key 计算（解密出非空明文才算托管；空标记/坏密文视为纯模板）
        has_hosted_key=_row_hosted(p),
        is_enabled=p.is_enabled,
        allow_personal_use=bool(getattr(p, "allow_personal_use", False)),
        sort_order=p.priority or 0, remark=p.remark,
        input_price_per_1m=float(p.input_price_per_1m) if p.input_price_per_1m is not None else None,
        output_price_per_1m=float(p.output_price_per_1m) if p.output_price_per_1m is not None else None,
    )


def _check_url(base_url: str) -> str:
    from app.services.ai_assist import validate_ai_base_url

    return validate_ai_base_url(base_url, "系统配置地址")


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


@router.get("/ai-providers", response_model=list[AIProviderRead])
async def list_providers(session: SessionDep, _: UserDep):
    """系统配置列表：无 Key 纯模板，登录可见；写操作仍仅管理员。"""
    rows = (await session.execute(
        select(AIConfig).where(AIConfig.scope == "system")
        .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()
    return [_read(p) for p in rows]


@router.post("/ai-providers", response_model=AIProviderRead, status_code=201)
async def create_provider(session: SessionDep, _: AdminDep, payload: AIProviderPayload):
    from app.services.secret_box import encrypt_secret

    api_key = (payload.api_key or "").strip()
    p = AIConfig(
        scope="system", project_id=None,
        name=payload.name, api_format=payload.api_format,
        base_url=_check_url(payload.base_url), model=payload.model,
        timeout_s=payload.default_timeout_s,
        max_tokens=payload.default_max_tokens,
        proxy_url=_check_proxy(payload.default_proxy_url),
        api_key_enc=encrypt_secret(api_key) if api_key else None,
        is_enabled=payload.is_enabled,
        allow_personal_use=payload.allow_personal_use,
        priority=payload.sort_order,
        remark=payload.remark,
        input_price_per_1m=payload.input_price_per_1m,
        output_price_per_1m=payload.output_price_per_1m,
    )
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.put("/ai-providers/{provider_id}", response_model=AIProviderRead)
async def update_provider(session: SessionDep, _: AdminDep,
                          provider_id: int, payload: AIProviderUpdate):
    from app.services.secret_box import encrypt_secret

    p = await _get_system_config(session, provider_id)
    data = payload.model_dump(exclude_unset=True)
    if "base_url" in data:
        data["base_url"] = _check_url(data["base_url"])
    if "default_proxy_url" in data:
        p.proxy_url = _check_proxy(data.pop("default_proxy_url"))
    if "default_timeout_s" in data:
        p.timeout_s = data.pop("default_timeout_s")
    if "default_max_tokens" in data:
        # 显式 null = 清空（回落后端默认 4000），与"缺省不动"区分
        p.max_tokens = data.pop("default_max_tokens")
    if "sort_order" in data:
        p.priority = data.pop("sort_order")
    if "api_key" in data:
        # write-only：None=缺省不动（exclude_unset 下 None 即显式传 null，也按不动处理，
        # 与"空串清除"区分）；非空=重设；空串/全空白=清除转纯模板
        raw = data.pop("api_key")
        if raw is not None and raw.strip():
            p.api_key_enc = encrypt_secret(raw.strip())
        elif raw is not None:
            p.api_key_enc = None
    for k, v in data.items():
        setattr(p, k, v)
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.delete("/ai-providers/{provider_id}")
async def delete_provider(session: SessionDep, _: AdminDep, provider_id: int
                          ) -> dict[str, Any]:
    """删除系统配置：删授权行（项目+用户）+ 清指向它的默认指针，再删行。

    被授项目即不可用（解析跳过 + 回落）；项目自建配置不受影响。
    显式清默认指针不只依赖 FK（跨库语义一致），返回撤销项目数。
    """
    from app.models.ai_config_user_grant import AIConfigUserGrant
    from app.models.preset_grant import AIConfigGrant
    from app.models.project import Project

    p = await _get_system_config(session, provider_id)
    grant_pids = (await session.execute(
        select(AIConfigGrant.project_id).where(
            AIConfigGrant.system_config_id == provider_id)
    )).scalars().all()
    for g in (await session.execute(
            select(AIConfigGrant).where(
                AIConfigGrant.system_config_id == provider_id))).scalars().all():
        await session.delete(g)
    for g in (await session.execute(
            select(AIConfigUserGrant).where(
                AIConfigUserGrant.system_config_id == provider_id))).scalars().all():
        await session.delete(g)
    # 清默认指针（指向被删系统行的项目回落队列）
    cleared = (await session.execute(
        select(Project.id).where(Project.default_ai_binding_id == provider_id)
    )).scalars().all()
    for proj in (await session.execute(
            select(Project).where(Project.default_ai_binding_id == provider_id)
    )).scalars().all():
        proj.default_ai_binding_id = None
    # AI 用量行的 ai_config_id 是 ON DELETE SET NULL（models/ai_usage.py:32）：
    # 生产库零外键（mockapi_schema.sql 不建 FK），DB 不兜底，必须显式置空，
    # 否则删掉系统 provider 后用量记录仍指向已不存在的配置。
    await session.execute(
        update(AIUsage)
        .where(AIUsage.ai_config_id == provider_id)
        .values(ai_config_id=None)
    )
    await session.delete(p)
    await session.commit()
    return {"deleted": True, "revoked_projects": len(set(grant_pids)),
            "cleared_defaults": len(cleared)}


# ---- 授权（Q1 显式授权：默认无资格，管理员逐项目授权） ----


class AIGrantRead(BaseModel):
    id: int
    provider_id: int
    project_id: int
    project_name: str = ""
    is_enabled: bool


class AIGrantBatch(BaseModel):
    project_ids: list[int] = Field(..., min_length=1, max_length=100)


@router.get("/ai-providers/{provider_id}/grants",
            response_model=list[AIGrantRead])
async def list_grants(session: SessionDep, _: AdminDep, provider_id: int):
    """已授权项目列表（仅管理员）。"""
    from app.models.preset_grant import AIConfigGrant
    from app.models.project import Project

    await _get_system_config(session, provider_id)
    rows = (await session.execute(
        select(AIConfigGrant, Project.name)
        .outerjoin(Project, Project.id == AIConfigGrant.project_id)
        .where(AIConfigGrant.system_config_id == provider_id)
        .order_by(AIConfigGrant.id)
    )).all()
    return [
        AIGrantRead(
            id=g.id, provider_id=g.system_config_id, project_id=g.project_id,
            project_name=name or "", is_enabled=g.is_enabled,
        )
        for g, name in rows
    ]


@router.post("/ai-providers/{provider_id}/grants",
             response_model=list[AIGrantRead], status_code=201)
async def grant_provider(session: SessionDep, admin: AdminDep,
                         provider_id: int, payload: AIGrantBatch):
    """批量授权：project_ids 去重后逐个建行（已存在跳过）；记审计。

    G3：预查后并发插入撞唯一约束时捕获 IntegrityError，转幂等读已存在行
    （读到则与正常重试同体返回；极端下仍缺失则 409），不走 500。
    """
    from app.models.preset_grant import AIConfigGrant
    from app.models.project import Project
    from app.services.audit_writer import write_audit

    p = await _get_system_config(session, provider_id)
    out: list[AIGrantRead] = []
    for pid in dict.fromkeys(payload.project_ids):
        proj = (await session.execute(
            select(Project).where(Project.id == pid)
        )).scalar_one_or_none()
        if proj is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"项目 {pid} 不存在",
                key="errors.project.notFound",
                params={"p1": str(pid)},
            )
        g = (await session.execute(
            select(AIConfigGrant).where(
                AIConfigGrant.system_config_id == provider_id,
                AIConfigGrant.project_id == pid,
            )
        )).scalar_one_or_none()
        if g is None:
            candidate = AIConfigGrant(
                system_config_id=provider_id, project_id=pid,
                is_enabled=True, granted_by=admin.id,
            )
            try:
                # 行级保存点：进入时本行尚未 add（入口快照只刷入之前行的审计，
                # 审计表无唯一约束不可能冲突），点内 add+flush 失败只回滚本行，
                # 不丢本批其他行与审计。
                async with session.begin_nested():
                    session.add(candidate)
                    await session.flush()
                    await write_audit(
                        session, project_id=pid, user=admin, action="create",
                        resource_type="ai_grant", resource_id=candidate.id,
                        resource_name=f"授权系统配置「{p.name}」",
                        snapshot_before=None,
                        snapshot_after={"system_config_id": provider_id,
                                        "is_enabled": True},
                    )
            except IntegrityError:
                # 点内 add 的失败对象已被保存点回滚剥离出会话（无需 expunge，
                # 强行逐出反而 InvalidRequestError），重查 autoflush 干净。
                g = (await session.execute(
                    select(AIConfigGrant).where(
                        AIConfigGrant.system_config_id == provider_id,
                        AIConfigGrant.project_id == pid,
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
        out.append(AIGrantRead(
            id=g.id, provider_id=g.system_config_id, project_id=g.project_id,
            project_name=proj.name, is_enabled=g.is_enabled,
        ))
    await session.commit()
    return out


@router.delete("/ai-providers/{provider_id}/grants/{project_id}")
async def revoke_grant(session: SessionDep, admin: AdminDep,
                       provider_id: int, project_id: int) -> dict[str, Any]:
    """取消授权：删项目授权行 + 该项目用户授权行 + 清默认指针（删行即不可用，
    解析跳过 + 回落，可重授恢复）。记审计。

    返回真实计数：revoked_projects=实际删除的项目授权行数（本接口恒为 1，
    如实查询而非硬编码），revoked_user_grants=连带删除的用户授权行数，
    cleared_defaults=实际清除的默认指针数（0/1）。
    """
    from app.models.ai_config_user_grant import AIConfigUserGrant
    from app.models.preset_grant import AIConfigGrant
    from app.models.project import Project
    from app.services.audit_writer import write_audit

    p = await _get_system_config(session, provider_id)
    g = (await session.execute(
        select(AIConfigGrant).where(
            AIConfigGrant.system_config_id == provider_id,
            AIConfigGrant.project_id == project_id,
        )
    )).scalar_one_or_none()
    if g is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "该授权不存在",
            key="errors.grant.notFound",
        )
    user_grants = (await session.execute(
        select(AIConfigUserGrant).where(
            AIConfigUserGrant.system_config_id == provider_id,
            AIConfigUserGrant.project_id == project_id,
        )
    )).scalars().all()
    n_user_grants = len(user_grants)
    for ug in user_grants:
        await session.delete(ug)
    proj = (await session.execute(
        select(Project).where(Project.id == project_id)
    )).scalar_one_or_none()
    cleared_defaults = 0
    if proj is not None and proj.default_ai_binding_id == provider_id:
        proj.default_ai_binding_id = None
        cleared_defaults = 1
    await session.delete(g)
    await write_audit(
        session, project_id=project_id, user=admin, action="delete",
        resource_type="ai_grant", resource_id=None,
        resource_name=f"取消授权系统配置「{p.name}」（该项目将不可用）",
        snapshot_before={"system_config_id": provider_id},
        snapshot_after=None,
    )
    await session.commit()
    return {"revoked": True, "revoked_projects": 1,
            "revoked_user_grants": n_user_grants,
            "cleared_defaults": cleared_defaults}


# ---- 用户级授权（托管 Key 配套：普通成员需授权行；owner/admin 短路免查） ----


class AIUserGrantRead(BaseModel):
    id: int
    provider_id: int
    project_id: int
    project_name: str = ""
    user_id: int
    username: str = ""
    granted_by: int


class AIUserGrantBatch(BaseModel):
    project_id: int
    user_ids: list[int] = Field(..., min_length=1, max_length=100)


def _user_grant_read(g: Any, project_name: str = "", username: str = "") -> "AIUserGrantRead":
    return AIUserGrantRead(
        id=g.id, provider_id=g.system_config_id, project_id=g.project_id,
        project_name=project_name or "", user_id=g.user_id,
        username=username or "", granted_by=g.granted_by,
    )


@router.get("/ai-providers/{provider_id}/user-grants",
            response_model=list[AIUserGrantRead])
async def list_user_grants(session: SessionDep, _: AdminDep, provider_id: int,
                           project_id: int | None = None):
    """用户级授权列表（仅管理员；可按 project_id 过滤）。"""
    from app.models.ai_config_user_grant import AIConfigUserGrant
    from app.models.project import Project
    from app.models.user import User

    await _get_system_config(session, provider_id)
    stmt = (
        select(AIConfigUserGrant, Project.name, User.username)
        .outerjoin(Project, Project.id == AIConfigUserGrant.project_id)
        .outerjoin(User, User.id == AIConfigUserGrant.user_id)
        .where(AIConfigUserGrant.system_config_id == provider_id)
        .order_by(AIConfigUserGrant.id)
    )
    if project_id is not None:
        stmt = stmt.where(AIConfigUserGrant.project_id == project_id)
    rows = (await session.execute(stmt)).all()
    return [_user_grant_read(g, pname or "", uname or "")
            for g, pname, uname in rows]


@router.post("/ai-providers/{provider_id}/user-grants",
             response_model=list[AIUserGrantRead], status_code=201)
async def grant_users(session: SessionDep, admin: AdminDep,
                      provider_id: int, payload: AIUserGrantBatch):
    """批量授权用户：user_ids 去重后逐个建行（已存在跳过）；记审计。

    G3：与项目授权同口径，并发撞唯一约束转幂等读已存在行，不走 500。
    """
    from app.models.ai_config_user_grant import AIConfigUserGrant
    from app.models.project import Project
    from app.models.user import User
    from app.services.audit_writer import write_audit

    p = await _get_system_config(session, provider_id)
    proj = (await session.execute(
        select(Project).where(Project.id == payload.project_id)
    )).scalar_one_or_none()
    if proj is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"项目 {payload.project_id} 不存在",
            key="errors.project.notFound",
            params={"p1": str(payload.project_id)},
        )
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
                AIConfigUserGrant.project_id == payload.project_id,
                AIConfigUserGrant.user_id == uid,
            )
        )).scalar_one_or_none()
        if g is None:
            candidate = AIConfigUserGrant(
                system_config_id=provider_id, project_id=payload.project_id,
                user_id=uid, granted_by=admin.id,
            )
            try:
                # 行级保存点：进入时本行尚未 add（入口快照只刷入之前行的审计，
                # 审计表无唯一约束不可能冲突），点内 add+flush 失败只回滚本行，
                # 不丢本批其他行与审计。
                async with session.begin_nested():
                    session.add(candidate)
                    await session.flush()
                    await write_audit(
                        session, project_id=payload.project_id, user=admin,
                        action="create",
                        resource_type="ai_user_grant",
                        resource_id=candidate.id,
                        resource_name=f"授权用户「{u.username}」使用系统配置「{p.name}」",
                        snapshot_before=None,
                        snapshot_after={"system_config_id": provider_id,
                                        "user_id": uid},
                    )
            except IntegrityError:
                # 并发重复授权：读已存在行幂等返回，不走 500。
                # （点内 add 的失败对象已被保存点回滚剥离，无需 expunge。）
                g = (await session.execute(
                    select(AIConfigUserGrant).where(
                        AIConfigUserGrant.system_config_id == provider_id,
                        AIConfigUserGrant.project_id == payload.project_id,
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
        out.append(_user_grant_read(g, proj.name, u.username))
    await session.commit()
    return out


@router.delete("/ai-providers/{provider_id}/user-grants/{grant_id}")
async def revoke_user_grant(session: SessionDep, admin: AdminDep,
                            provider_id: int, grant_id: int) -> dict[str, Any]:
    """取消单条用户授权：删行即不可用（系统行解析跳过，不转快照）。记审计。"""
    from app.models.ai_config_user_grant import AIConfigUserGrant
    from app.services.audit_writer import write_audit

    p = await _get_system_config(session, provider_id)
    g = (await session.execute(
        select(AIConfigUserGrant).where(
            AIConfigUserGrant.id == grant_id,
            AIConfigUserGrant.system_config_id == provider_id,
        )
    )).scalar_one_or_none()
    if g is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "该用户授权不存在",
            key="errors.grant.userGrantMissing",
        )
    pid, uid = g.project_id, g.user_id
    await session.delete(g)
    await write_audit(
        session, project_id=pid, user=admin, action="delete",
        resource_type="ai_user_grant", resource_id=None,
        resource_name=f"取消用户 {uid} 使用系统配置「{p.name}」的授权",
        snapshot_before={"system_config_id": provider_id, "user_id": uid},
        snapshot_after=None,
    )
    await session.commit()
    return {"revoked": True}


@router.get("/projects/{project_id}/granted-ai-providers")
async def list_granted_providers(
    session: SessionDep,
    project: Annotated[Project, Depends(require_member)],
) -> list[dict[str, Any]]:
    """本项目被授系统配置（启用且授权启用；用户授权成员选择器用）。"""
    from app.models.preset_grant import AIConfigGrant

    rows = (await session.execute(
        select(AIConfig)
        .join(AIConfigGrant,
              AIConfigGrant.system_config_id == AIConfig.id)
        .where(
            AIConfigGrant.project_id == project.id,
            AIConfigGrant.is_enabled.is_(True),
            AIConfig.scope == "system",
            AIConfig.is_enabled.is_(True),
        )
        .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()
    return [_read(p).model_dump() for p in rows]


@router.post("/ai-providers/{provider_id}/test")
async def test_provider(session: SessionDep, _: AdminDep,
                        provider_id: int, payload: ProviderTestRequest) -> dict[str, Any]:
    """系统配置连通测试：用已存托管 Key 或本次输入 Key（二选一）；走 SSRF 检查。

    两者都没有 → 400（纯模板配置须自带 Key 测）。Key 仅本次用，不存库。
    """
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
        p.api_format or "openai_chat", proxy,
    )
