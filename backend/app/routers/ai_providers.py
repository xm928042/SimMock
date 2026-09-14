"""系统级 AI 供应商预设管理（仅系统管理员）。

- GET    /ai-providers              预设列表（Key 不涉及，纯模板）
- POST   /ai-providers              新建预设
- PUT    /ai-providers/{id}         更新预设
- DELETE /ai-providers/{id}         删除预设（被项目队列引用时 SET NULL，行保留）
- POST   /ai-providers/{id}/test    连通测试（需自带 Key，不存库）
- GET    /ai-providers/{id}/grants  已授权项目列表
- POST   /ai-providers/{id}/grants  批量授权 {project_ids[]}
- DELETE /ai-providers/{id}/grants/{project_id}  取消授权（返回受影响 follow 行数）

授权模型（Q1 显式授权）：默认无资格，管理员逐项目授权；
未授权项目不可实例化此预设。预设不存 Key：项目从预设实例化
（ai-bindings）时填写 Key，落库到 AIConfig.api_key_enc。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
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
    is_enabled: bool
    sort_order: int
    remark: str | None = None


class ProviderTestRequest(BaseModel):
    api_key: str = Field(..., min_length=1, description="仅本次测试用，不存库")
    model: str | None = Field(None, description="缺省用预设的 model")


def _read(p: AIProvider) -> AIProviderRead:
    return AIProviderRead(
        id=p.id, name=p.name, api_format=p.api_format, base_url=p.base_url,
        model=p.model, default_timeout_s=p.default_timeout_s,
        default_proxy_url=p.default_proxy_url, is_enabled=p.is_enabled,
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
    p = AIProvider(
        name=payload.name, api_format=payload.api_format,
        base_url=_check_url(payload.base_url), model=payload.model,
        default_timeout_s=payload.default_timeout_s,
        default_proxy_url=_check_proxy(payload.default_proxy_url),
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
    for k, v in data.items():
        setattr(p, k, v)
    await session.commit()
    await session.refresh(p)
    return _read(p)


@router.delete("/ai-providers/{provider_id}", status_code=204)
async def delete_provider(session: SessionDep, _: AdminDep, provider_id: int):
    p = (await session.execute(
        select(AIProvider).where(AIProvider.id == provider_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"AI 供应商预设 {provider_id} 不存在")
    await session.delete(p)
    await session.commit()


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
    """批量授权：project_ids 去重后逐个建行（已存在跳过）；记审计。"""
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
            g = AIProviderGrant(
                provider_id=provider_id, project_id=pid,
                is_enabled=True, granted_by=admin.id,
            )
            session.add(g)
            await session.flush()
            await write_audit(
                session, project_id=pid, user=admin, action="create",
                resource_type="ai_grant", resource_id=g.id,
                resource_name=f"授权预设「{p.name}」",
                snapshot_before=None,
                snapshot_after={"provider_id": provider_id, "is_enabled": True},
            )
        out.append(AIGrantRead(
            id=g.id, provider_id=g.provider_id, project_id=g.project_id,
            project_name=proj.name, is_enabled=g.is_enabled,
        ))
    await session.commit()
    return out


@router.delete("/ai-providers/{provider_id}/grants/{project_id}")
async def revoke_grant(session: SessionDep, admin: AdminDep,
                       provider_id: int, project_id: int) -> dict[str, Any]:
    """取消授权：删行；引用此预设的 follow 行自动转快照（不断服务）；
    返回受影响 follow 行数供前端二次确认展示。记审计。"""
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
    # follow 行转快照：已复制值保留， continuity 不断（spec §2.2）
    follow_rows = (await session.execute(
        select(AIConfig).where(
            AIConfig.scope == "project",
            AIConfig.project_id == project_id,
            AIConfig.provider_id == provider_id,
            AIConfig.follow_preset.is_(True),
        )
    )).scalars().all()
    for row in follow_rows:
        row.follow_preset = False
    await session.delete(g)
    await write_audit(
        session, project_id=project_id, user=admin, action="delete",
        resource_type="ai_grant", resource_id=None,
        resource_name=f"取消授权预设「{p.name}」（{len(follow_rows)} 行转快照）",
        snapshot_before={"provider_id": provider_id},
        snapshot_after=None,
    )
    await session.commit()
    return {"revoked": True, "affected_follow_rows": len(follow_rows)}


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
    """预设连通测试：Key 仅本次用，不存库；走 SSRF 检查。"""
    from app.services.ai_assist import _effective_proxy_url, test_connectivity

    p = (await session.execute(
        select(AIProvider).where(AIProvider.id == provider_id)
    )).scalar_one_or_none()
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, f"AI 供应商预设 {provider_id} 不存在")
    proxy = await _effective_proxy_url(session, p.default_proxy_url)
    return await test_connectivity(
        p.base_url, payload.api_key, payload.model or p.model, "auto",
        p.api_format or "openai_chat", proxy,
    )
