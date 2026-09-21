"""系统级 AI 供应商预设管理（仅系统管理员）。

- GET    /ai-providers              预设列表（Key 永不回显，仅 has_hosted_key 标记）
- POST   /ai-providers              新建预设（可附带托管 Key，加密落库）
- PUT    /ai-providers/{id}         更新预设（api_key 缺省不动；空串清托管 Key）
- DELETE /ai-providers/{id}         删除预设（先显式将引用行 provider_id 置 NULL，
  行保留；返回置空行数，不只依赖 FK）
- POST   /ai-providers/{id}/test    连通测试（用已存托管 Key 或本次输入 Key 二选一）
- GET    /ai-providers/{id}/grants  已授权项目列表
- POST   /ai-providers/{id}/grants  批量授权 {project_ids[]}
- DELETE /ai-providers/{id}/grants/{project_id}  取消授权（删行；引用行不可用，
  返回将不可用行数）
- GET    /ai-providers/{id}/user-grants  用户级授权列表（可按 project_id 过滤）
- POST   /ai-providers/{id}/user-grants  批量授权用户 {project_id, user_ids[]}
- DELETE /ai-providers/{id}/user-grants/{grant_id}  取消单条用户授权

授权模型（Q1 显式授权）：默认无资格，管理员逐项目授权；
未授权项目不可实例化此预设。预设托管 Key 为空=纯模板（项目实例化时自填 Key）；
非空=托管可用（项目活引用免填 Key，普通成员另需用户级授权）。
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
from app.errors import AppError, ErrorCode
from app.models.ai_provider import AIProvider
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
    default_timeout_s: int = Field(60, ge=5, le=300)
    default_proxy_url: str | None = Field(None, max_length=500)
    # 托管 Key（write-only）：缺省=纯模板；非空=托管可用（加密落库，永不回显）
    api_key: str | None = Field(None, max_length=500,
                                description="仅写入；缺省为纯模板（项目自填 Key）")
    is_enabled: bool = True
    sort_order: int = 0
    remark: str | None = Field(None, max_length=500)


class AIProviderUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] | None = Field(None)
    base_url: str | None = Field(None, min_length=1, max_length=500)
    model: str | None = Field(None, min_length=1, max_length=100)
    default_timeout_s: int | None = Field(None, ge=5, le=300)
    default_proxy_url: str | None = Field(None, max_length=500)
    # 托管 Key（write-only）：缺省不动；非空=重设；空串=清除（转纯模板）
    api_key: str | None = Field(None, max_length=500,
                                description="仅写入；缺省不动，空串清除")
    is_enabled: bool | None = None
    sort_order: int | None = None
    remark: str | None = Field(None, max_length=500)


class AIProviderRead(BaseModel):
    id: int
    name: str
    api_format: str
    base_url: str
    model: str
    default_timeout_s: int
    default_proxy_url: str | None = None
    # 托管标记（布尔，非回显）：True=托管可用（活引用免填），False=纯模板
    has_hosted_key: bool = False
    is_enabled: bool
    sort_order: int
    remark: str | None = None


class ProviderTestRequest(BaseModel):
    api_key: str | None = Field(None, description="本次输入 Key；缺省用已存托管 Key")
    model: str | None = Field(None, description="缺省用预设的 model")


def _read(p: AIProvider) -> AIProviderRead:
    from app.services.ai_assist import _provider_hosted

    return AIProviderRead(
        id=p.id, name=p.name, api_format=p.api_format, base_url=p.base_url,
        model=p.model, default_timeout_s=p.default_timeout_s,
        default_proxy_url=p.default_proxy_url,
        # G2：按有效 Key 计算（解密出非空明文才算托管；空标记/坏密文视为纯模板）
        has_hosted_key=_provider_hosted(p),
        is_enabled=p.is_enabled,
        sort_order=p.sort_order or 0, remark=p.remark,
    )


def _check_url(base_url: str) -> str:
    v = (base_url or "").strip()
    if not v:
        raise AppError(ErrorCode.BAD_REQUEST, "供应商地址不能为空（或全空白）")
    return v


def _check_proxy(proxy_url: str | None) -> str | None:
    if proxy_url is None:
        return None
    from app.services.system_settings import parse_proxy_url

    try:
        return parse_proxy_url(proxy_url, "默认出口代理") or None
    except ValueError as e:
        raise AppError(ErrorCode.BAD_REQUEST, str(e))


@router.get("/ai-providers", response_model=list[AIProviderRead])
async def list_providers(session: SessionDep, _: UserDep):
    """预设列表：无 Key 纯模板，登录可见（项目实例化时选预设用）；写操作仍仅管理员。"""
    rows = (await session.execute(
        select(AIProvider).order_by(AIProvider.sort_order, AIProvider.id)
    )).scalars().all()
    return [_read(p) for p in rows]


@router.post("/ai-providers", response_model=AIProviderRead, status_code=201)
async def create_provider(session: SessionDep, _: AdminDep, payload: AIProviderPayload):
    from app.services.secret_box import encrypt_secret

    api_key = (payload.api_key or "").strip()
    p = AIProvider(
        name=payload.name, api_format=payload.api_format,
        base_url=_check_url(payload.base_url), model=payload.model,
        default_timeout_s=payload.default_timeout_s,
        default_proxy_url=_check_proxy(payload.default_proxy_url),
        api_key_enc=encrypt_secret(api_key) if api_key else None,
        is_enabled=payload.is_enabled, sort_order=payload.sort_order,
        remark=payload.remark,
    )
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.put("/ai-providers/{provider_id}", response_model=AIProviderRead)
async def update_provider(session: SessionDep, _: AdminDep,
                          provider_id: int, payload: AIProviderUpdate):
    from app.services.secret_box import encrypt_secret

    p = (await session.execute(
        select(AIProvider).where(AIProvider.id == provider_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"AI 供应商预设 {provider_id} 不存在")
    data = payload.model_dump(exclude_unset=True)
    if "base_url" in data:
        data["base_url"] = _check_url(data["base_url"])
    if "default_proxy_url" in data:
        data["default_proxy_url"] = _check_proxy(data["default_proxy_url"])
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
    """删除预设：先显式将引用行 provider_id 置 NULL（行保留，可独立使用），
    再删预设行。显式 UPDATE 不只依赖 FK（跨库语义一致），返回置空行数。"""
    from app.models.ai_config import AIConfig

    p = (await session.execute(
        select(AIProvider).where(AIProvider.id == provider_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"AI 供应商预设 {provider_id} 不存在")
    ref_ids = (await session.execute(
        select(AIConfig.id).where(AIConfig.provider_id == provider_id)
    )).scalars().all()
    if ref_ids:
        await session.execute(
            update(AIConfig)
            .where(AIConfig.provider_id == provider_id)
            .values(provider_id=None)
        )
    await session.delete(p)
    await session.commit()
    return {"deleted": True, "nullified_bindings": len(ref_ids)}


# ---- 授权（Q1 显式授权：默认无资格，管理员逐项目授权） ----


class AIGrantRead(BaseModel):
    id: int
    provider_id: int
    project_id: int
    project_name: str = ""
    is_enabled: bool


class AIGrantBatch(BaseModel):
    project_ids: list[int] = Field(..., min_length=1, max_length=100)


async def _get_provider(session: AsyncSession, provider_id: int) -> AIProvider:
    p = (await session.execute(
        select(AIProvider).where(AIProvider.id == provider_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"AI 供应商预设 {provider_id} 不存在")
    return p


@router.get("/ai-providers/{provider_id}/grants",
            response_model=list[AIGrantRead])
async def list_grants(session: SessionDep, _: AdminDep, provider_id: int):
    """已授权项目列表（仅管理员）。"""
    from app.models.preset_grant import AIProviderGrant
    from app.models.project import Project

    await _get_provider(session, provider_id)
    rows = (await session.execute(
        select(AIProviderGrant, Project.name)
        .outerjoin(Project, Project.id == AIProviderGrant.project_id)
        .where(AIProviderGrant.provider_id == provider_id)
        .order_by(AIProviderGrant.id)
    )).all()
    return [
        AIGrantRead(
            id=g.id, provider_id=g.provider_id, project_id=g.project_id,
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
    from app.models.preset_grant import AIProviderGrant
    from app.models.project import Project
    from app.services.audit_writer import write_audit

    p = await _get_provider(session, provider_id)
    out: list[AIGrantRead] = []
    for pid in dict.fromkeys(payload.project_ids):
        proj = (await session.execute(
            select(Project).where(Project.id == pid)
        )).scalar_one_or_none()
        if proj is None:
            raise AppError(ErrorCode.NOT_FOUND, f"项目 {pid} 不存在")
        g = (await session.execute(
            select(AIProviderGrant).where(
                AIProviderGrant.provider_id == provider_id,
                AIProviderGrant.project_id == pid,
            )
        )).scalar_one_or_none()
        if g is None:
            candidate = AIProviderGrant(
                provider_id=provider_id, project_id=pid,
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
                        resource_name=f"授权预设「{p.name}」",
                        snapshot_before=None,
                        snapshot_after={"provider_id": provider_id,
                                        "is_enabled": True},
                    )
            except IntegrityError:
                # 点内 add 的失败对象已被保存点回滚剥离出会话（无需 expunge，
                # 强行逐出反而 InvalidRequestError），重查 autoflush 干净。
                g = (await session.execute(
                    select(AIProviderGrant).where(
                        AIProviderGrant.provider_id == provider_id,
                        AIProviderGrant.project_id == pid,
                    )
                )).scalar_one_or_none()
                if g is None:
                    raise AppError(
                        ErrorCode.CONFLICT,
                        "授权写入冲突，请刷新后重试",
                    )
            else:
                g = candidate
        out.append(AIGrantRead(
            id=g.id, provider_id=g.provider_id, project_id=g.project_id,
            project_name=proj.name, is_enabled=g.is_enabled,
        ))
    await session.commit()
    return out


@router.delete("/ai-providers/{provider_id}/grants/{project_id}")
async def revoke_grant(session: SessionDep, admin: AdminDep,
                       provider_id: int, project_id: int) -> dict[str, Any]:
    """取消授权：删行；引用此预设的活引用行不再转快照——删行即不可用
    （解析跳过 + 源切换器置灰），前端按“将不可用行数”二次确认。
    返回将不可用行数供前端展示。记审计。"""
    from app.models.ai_config import AIConfig
    from app.models.preset_grant import AIProviderGrant
    from app.services.audit_writer import write_audit

    p = await _get_provider(session, provider_id)
    g = (await session.execute(
        select(AIProviderGrant).where(
            AIProviderGrant.provider_id == provider_id,
            AIProviderGrant.project_id == project_id,
        )
    )).scalar_one_or_none()
    if g is None:
        raise AppError(ErrorCode.NOT_FOUND, "该授权不存在")
    # 将不可用行数：引用此预设的活引用行（删授权后解析即跳过）
    follow_rows = (await session.execute(
        select(AIConfig.id).where(
            AIConfig.scope == "project",
            AIConfig.project_id == project_id,
            AIConfig.provider_id == provider_id,
            AIConfig.follow_preset.is_(True),
        )
    )).scalars().all()
    await session.delete(g)
    await write_audit(
        session, project_id=project_id, user=admin, action="delete",
        resource_type="ai_grant", resource_id=None,
        resource_name=f"取消授权预设「{p.name}」（{len(follow_rows)} 行将不可用）",
        snapshot_before={"provider_id": provider_id},
        snapshot_after=None,
    )
    await session.commit()
    return {"revoked": True, "affected_follow_rows": len(follow_rows)}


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
        id=g.id, provider_id=g.provider_id, project_id=g.project_id,
        project_name=project_name or "", user_id=g.user_id,
        username=username or "", granted_by=g.granted_by,
    )


@router.get("/ai-providers/{provider_id}/user-grants",
            response_model=list[AIUserGrantRead])
async def list_user_grants(session: SessionDep, _: AdminDep, provider_id: int,
                           project_id: int | None = None):
    """用户级授权列表（仅管理员；可按 project_id 过滤）。"""
    from app.models.ai_provider_user_grant import AIProviderUserGrant
    from app.models.project import Project
    from app.models.user import User

    await _get_provider(session, provider_id)
    stmt = (
        select(AIProviderUserGrant, Project.name, User.username)
        .outerjoin(Project, Project.id == AIProviderUserGrant.project_id)
        .outerjoin(User, User.id == AIProviderUserGrant.user_id)
        .where(AIProviderUserGrant.provider_id == provider_id)
        .order_by(AIProviderUserGrant.id)
    )
    if project_id is not None:
        stmt = stmt.where(AIProviderUserGrant.project_id == project_id)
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
    from app.models.ai_provider_user_grant import AIProviderUserGrant
    from app.models.project import Project
    from app.models.user import User
    from app.services.audit_writer import write_audit

    p = await _get_provider(session, provider_id)
    proj = (await session.execute(
        select(Project).where(Project.id == payload.project_id)
    )).scalar_one_or_none()
    if proj is None:
        raise AppError(ErrorCode.NOT_FOUND, f"项目 {payload.project_id} 不存在")
    out: list[AIUserGrantRead] = []
    for uid in dict.fromkeys(payload.user_ids):
        u = (await session.execute(
            select(User).where(User.id == uid)
        )).scalar_one_or_none()
        if u is None:
            raise AppError(ErrorCode.NOT_FOUND, f"用户 {uid} 不存在")
        g = (await session.execute(
            select(AIProviderUserGrant).where(
                AIProviderUserGrant.provider_id == provider_id,
                AIProviderUserGrant.project_id == payload.project_id,
                AIProviderUserGrant.user_id == uid,
            )
        )).scalar_one_or_none()
        if g is None:
            candidate = AIProviderUserGrant(
                provider_id=provider_id, project_id=payload.project_id,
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
                        resource_name=f"授权用户「{u.username}」使用预设「{p.name}」",
                        snapshot_before=None,
                        snapshot_after={"provider_id": provider_id,
                                        "user_id": uid},
                    )
            except IntegrityError:
                # 并发重复授权：读已存在行幂等返回，不走 500。
                # （点内 add 的失败对象已被保存点回滚剥离，无需 expunge。）
                g = (await session.execute(
                    select(AIProviderUserGrant).where(
                        AIProviderUserGrant.provider_id == provider_id,
                        AIProviderUserGrant.project_id == payload.project_id,
                        AIProviderUserGrant.user_id == uid,
                    )
                )).scalar_one_or_none()
                if g is None:
                    raise AppError(
                        ErrorCode.CONFLICT,
                        "授权写入冲突，请刷新后重试",
                    )
            else:
                g = candidate
        out.append(_user_grant_read(g, proj.name, u.username))
    await session.commit()
    return out


@router.delete("/ai-providers/{provider_id}/user-grants/{grant_id}")
async def revoke_user_grant(session: SessionDep, admin: AdminDep,
                            provider_id: int, grant_id: int) -> dict[str, Any]:
    """取消单条用户授权：删行即不可用（引用行跳过，不转快照）。记审计。"""
    from app.models.ai_provider_user_grant import AIProviderUserGrant
    from app.services.audit_writer import write_audit

    p = await _get_provider(session, provider_id)
    g = (await session.execute(
        select(AIProviderUserGrant).where(
            AIProviderUserGrant.id == grant_id,
            AIProviderUserGrant.provider_id == provider_id,
        )
    )).scalar_one_or_none()
    if g is None:
        raise AppError(ErrorCode.NOT_FOUND, "该用户授权不存在")
    pid, uid = g.project_id, g.user_id
    await session.delete(g)
    await write_audit(
        session, project_id=pid, user=admin, action="delete",
        resource_type="ai_user_grant", resource_id=None,
        resource_name=f"取消用户 {uid} 使用预设「{p.name}」的授权",
        snapshot_before={"provider_id": provider_id, "user_id": uid},
        snapshot_after=None,
    )
    await session.commit()
    return {"revoked": True}


@router.get("/projects/{project_id}/granted-ai-providers")
async def list_granted_providers(
    session: SessionDep,
    project: Annotated[Project, Depends(require_member)],
) -> list[dict[str, Any]]:
    """本项目被授 AI 预设（启用且授权启用的；项目实例化下拉用）。"""
    from app.models.preset_grant import AIProviderGrant

    rows = (await session.execute(
        select(AIProvider)
        .join(AIProviderGrant,
              AIProviderGrant.provider_id == AIProvider.id)
        .where(
            AIProviderGrant.project_id == project.id,
            AIProviderGrant.is_enabled.is_(True),
            AIProvider.is_enabled.is_(True),
        )
        .order_by(AIProvider.sort_order, AIProvider.id)
    )).scalars().all()
    return [_read(p).model_dump() for p in rows]


@router.post("/ai-providers/{provider_id}/test")
async def test_provider(session: SessionDep, _: AdminDep,
                        provider_id: int, payload: ProviderTestRequest) -> dict[str, Any]:
    """预设连通测试：用已存托管 Key 或本次输入 Key（二选一）；走 SSRF 检查。

    两者都没有 → 400（纯模板预设须自带 Key 测）。Key 仅本次用，不存库。
    """
    from app.services.ai_assist import _effective_proxy_url, test_connectivity
    from app.services.secret_box import decrypt_secret

    p = (await session.execute(
        select(AIProvider).where(AIProvider.id == provider_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"AI 供应商预设 {provider_id} 不存在")
    api_key = (payload.api_key or "").strip()
    if not api_key:
        stored = (getattr(p, "api_key_enc", None) or "").strip()
        if not stored:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该预设未保存托管 Key：请在本次测试中提供 Key，或先保存托管 Key",
            )
        try:
            api_key = decrypt_secret(stored)
        except ValueError:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该预设托管 Key 密文无效，请重新保存托管 Key 后再测",
            )
    proxy = await _effective_proxy_url(session, p.default_proxy_url)
    return await test_connectivity(
        p.base_url, api_key, payload.model or p.model, "auto",
        p.api_format or "openai_chat", proxy,
    )
