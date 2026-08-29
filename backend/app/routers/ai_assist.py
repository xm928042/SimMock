"""数据银行：AI 供应商配置管理（CC-switch 式多配置 + 激活切换）。

- GET    /ai-configs                  列表（key 不回显；登录即可见）
- POST   /ai-configs                  新增（public→admin；project→项目成员）
- PUT    /ai-configs/{id}             更新（api_key 留空 = 不修改；权限同上）
- DELETE /ai-configs/{id}             删除（权限同上）
- POST   /ai-configs/{id}/activate    切换激活（同 scope 维度内唯一）
- GET    /ai-configs/current          当前生效配置（masked，供前端展示）

生效优先级：项目激活配置 > 公共激活配置 > 环境变量（MOCKAPI_AI_*）。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_member
from app.errors import AppError, ErrorCode
from app.models.ai_config import AIConfig
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assist import assist, resolve_ai_settings
from app.services.secret_box import decrypt_secret, encrypt_secret

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(get_current_user)]


class AIConfigPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    scope: Literal["public", "project"] = "public"
    project_id: int | None = None
    base_url: str = Field(..., min_length=1, max_length=500)
    api_key: str = Field(..., min_length=1, description="仅写入；任何接口不回显")
    model: str = Field(..., min_length=1, max_length=100)
    timeout_s: int = Field(60, ge=5, le=300)
    remark: str | None = Field(None, max_length=500)
    # 创建后立即激活（同维度内唯一）；默认 True 符合 CC-switch 心智
    activate: bool = True


class AIConfigUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    base_url: str | None = Field(None, min_length=1, max_length=500)
    api_key: str | None = Field(None, min_length=1, description="留空/缺省 = 不修改")
    model: str | None = Field(None, min_length=1, max_length=100)
    timeout_s: int | None = Field(None, ge=5, le=300)
    remark: str | None = Field(None, max_length=500)


class AIConfigRead(BaseModel):
    id: int
    scope: str
    project_id: int | None
    name: str
    base_url: str
    model: str
    timeout_s: int
    remark: str | None
    is_active: bool
    has_key: bool = True


class CurrentAIConfig(BaseModel):
    enabled: bool
    source: str = ""
    name: str = ""
    model: str = ""
    base_url: str = ""


class TemplateAssistRequest(BaseModel):
    intent: str = Field(..., min_length=1, description="自然语言需求描述")
    mode: str = Field("json", description="json | text")
    context: dict[str, Any] | None = None
    current_template: str | None = Field(None, max_length=20_000)
    sample_vars: dict[str, Any] | None = None
    max_attempts: int = Field(3, ge=1, le=5)


class TemplateAssistResult(BaseModel):
    template: str
    explain: str
    render_ok: bool
    sample_output: str | None = None
    error: str | None = None
    attempts: int


# ---- 权限辅助 ----


async def _can_manage(
    session: AsyncSession, user: User, cfg: AIConfig
) -> bool:
    """public 配置仅管理员可管理；project 配置 owner/成员可管理。"""
    if user.is_admin:
        return True
    if cfg.scope != "project" or cfg.project_id is None:
        return False
    owner = (
        await session.execute(
            select(Project.id).where(
                Project.id == cfg.project_id, Project.owner_id == user.id
            )
        )
    ).scalar_one_or_none()
    if owner is not None:
        return True
    member = (
        await session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == cfg.project_id,
                ProjectMember.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    return member is not None


async def _validate_project_scope(
    session: AsyncSession, scope: str, project_id: int | None
) -> None:
    """scope=project 时 project_id 必填且项目必须存在；public 时忽略 project_id。"""
    if scope == "project":
        if project_id is None:
            raise AppError(
                ErrorCode.BAD_REQUEST, "scope=project 时必须指定 project_id"
            )
        exists = (
            await session.execute(
                select(Project.id).where(Project.id == project_id)
            )
        ).scalar_one_or_none()
        if exists is None:
            raise AppError(ErrorCode.NOT_FOUND, f"项目 {project_id} 不存在")


def _read(cfg: AIConfig) -> AIConfigRead:
    return AIConfigRead(
        id=cfg.id,
        scope=cfg.scope,
        project_id=cfg.project_id,
        name=cfg.name,
        base_url=cfg.base_url,
        model=cfg.model,
        timeout_s=cfg.timeout_s,
        remark=cfg.remark,
        is_active=cfg.is_active,
        has_key=bool(cfg.api_key_enc),
    )


async def _activate(session: AsyncSession, cfg: AIConfig) -> None:
    """同 scope 维度内唯一激活。"""
    if cfg.scope == "project":
        await session.execute(
            update(AIConfig)
            .where(
                AIConfig.scope == "project",
                AIConfig.project_id == cfg.project_id,
            )
            .values(is_active=False)
        )
    else:
        await session.execute(
            update(AIConfig).where(AIConfig.scope == "public").values(is_active=False)
        )
    cfg.is_active = True


async def _get_cfg(session: AsyncSession, cfg_id: int) -> AIConfig:
    cfg = (
        await session.execute(select(AIConfig).where(AIConfig.id == cfg_id))
    ).scalar_one_or_none()
    if cfg is None:
        raise AppError(ErrorCode.NOT_FOUND, f"AI 配置 {cfg_id} 不存在")
    return cfg


# ---- 端点 ----


@router.get("/ai-configs", response_model=list[AIConfigRead])
async def list_ai_configs(session: SessionDep, _user: UserDep):
    """配置列表（key 不回显）；登录即可见——数据银行是共享货架。"""
    rows = (
        await session.execute(select(AIConfig).order_by(AIConfig.scope, AIConfig.id))
    ).scalars().all()
    return [_read(c) for c in rows]


@router.post("/ai-configs", response_model=AIConfigRead, status_code=201)
async def create_ai_config(
    session: SessionDep, user: UserDep, payload: AIConfigPayload
):
    """新增配置：public 需管理员；project 需该项目成员。"""
    await _validate_project_scope(session, payload.scope, payload.project_id)
    if payload.scope == "public" and not user.is_admin:
        raise AppError(ErrorCode.FORBIDDEN, "公共 AI 配置仅管理员可创建")
    if payload.scope == "project":
        is_owner = (
            await session.execute(
                select(Project.id).where(
                    Project.id == payload.project_id,
                    Project.owner_id == user.id,
                )
            )
        ).scalar_one_or_none()
        member = (
            await session.execute(
                select(ProjectMember).where(
                    ProjectMember.project_id == payload.project_id,
                    ProjectMember.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if is_owner is None and member is None:
            raise AppError(ErrorCode.FORBIDDEN, "仅项目成员可创建项目 AI 配置")

    cfg = AIConfig(
        scope=payload.scope,
        project_id=payload.project_id if payload.scope == "project" else None,
        name=payload.name,
        base_url=payload.base_url.strip(),
        api_key_enc=encrypt_secret(payload.api_key),
        model=payload.model,
        timeout_s=payload.timeout_s,
        remark=payload.remark,
    )
    session.add(cfg)
    await session.flush()
    if payload.activate:
        await _activate(session, cfg)
    await session.commit()
    await session.refresh(cfg)
    return _read(cfg)


@router.put("/ai-configs/{cfg_id}", response_model=AIConfigRead)
async def update_ai_config(
    session: SessionDep, user: UserDep, cfg_id: int, payload: AIConfigUpdate
):
    cfg = await _get_cfg(session, cfg_id)
    if not await _can_manage(session, user, cfg):
        raise AppError(ErrorCode.FORBIDDEN, "没有修改该 AI 配置的权限")
    data = payload.model_dump(exclude_unset=True)
    if "api_key" in data:
        key = data.pop("api_key")
        if key:
            cfg.api_key_enc = encrypt_secret(key)
    for key_, value in data.items():
        setattr(cfg, key_, value)
    await session.commit()
    await session.refresh(cfg)
    return _read(cfg)


@router.delete("/ai-configs/{cfg_id}", status_code=204)
async def delete_ai_config(session: SessionDep, user: UserDep, cfg_id: int):
    cfg = await _get_cfg(session, cfg_id)
    if not await _can_manage(session, user, cfg):
        raise AppError(ErrorCode.FORBIDDEN, "没有删除该 AI 配置的权限")
    await session.delete(cfg)
    await session.commit()


@router.post("/ai-configs/{cfg_id}/test-connectivity")
async def test_ai_config_connectivity(
    session: SessionDep, user: UserDep, cfg_id: int
) -> dict[str, Any]:
    """测试已保存配置的连通性：探测 /models 可用路径 + 返回模型列表（无损 GET）。"""
    from app.services.ai_assist import test_connectivity

    cfg = await _get_cfg(session, cfg_id)
    result = await test_connectivity(
        cfg.base_url, decrypt_secret(cfg.api_key_enc), cfg.model
    )
    return result


@router.post("/ai-configs/{cfg_id}/activate", response_model=AIConfigRead)
async def activate_ai_config(session: SessionDep, user: UserDep, cfg_id: int):
    cfg = await _get_cfg(session, cfg_id)
    if not await _can_manage(session, user, cfg):
        raise AppError(ErrorCode.FORBIDDEN, "没有切换该 AI 配置的权限")
    await _activate(session, cfg)
    await session.commit()
    await session.refresh(cfg)
    return _read(cfg)


@router.get("/ai-configs/current", response_model=CurrentAIConfig)
async def current_ai_config(
    session: SessionDep, user: UserDep, project_id: int | None = None
):
    """当前生效配置（masked）：数据银行解析结果；无任何配置则 enabled=false。"""
    settings = await resolve_ai_settings(session, project_id)
    if settings is None:
        return CurrentAIConfig(enabled=False, source="none")
    name = ""
    if settings.source in ("project_config", "public_config"):
        stmt = select(AIConfig).where(
            AIConfig.scope == settings.source.replace("_config", ""),
            AIConfig.is_active.is_(True),
        )
        if settings.source == "project_config" and project_id:
            stmt = stmt.where(AIConfig.project_id == project_id)
        row = (await session.execute(stmt)).scalar_one_or_none()
        name = row.name if row else ""
    return CurrentAIConfig(
        enabled=True,
        source=settings.source,
        name=name,
        model=settings.model,
        base_url=settings.base_url,
    )


# ---- AI 助手（保持项目级路径，改为从数据银行解析配置） ----

ProjectDep = Annotated[Project, Depends(require_member)]


@router.get("/projects/{project_id}/ai/status", response_model=CurrentAIConfig)
async def ai_status(session: SessionDep, project: ProjectDep) -> CurrentAIConfig:
    """当前项目视角的生效 AI 配置（masked）。"""
    settings = await resolve_ai_settings(session, project.id)
    if settings is None:
        return CurrentAIConfig(enabled=False, source="none")
    name = ""
    if settings.source in ("project_config", "public_config"):
        stmt = select(AIConfig).where(
            AIConfig.scope == settings.source.replace("_config", ""),
            AIConfig.is_active.is_(True),
        )
        if settings.source == "project_config":
            stmt = stmt.where(AIConfig.project_id == project.id)
        row = (await session.execute(stmt)).scalar_one_or_none()
        name = row.name if row else ""
    return CurrentAIConfig(
        enabled=True,
        source=settings.source,
        name=name,
        model=settings.model,
        base_url=settings.base_url,
    )


@router.post(
    "/projects/{project_id}/ai/template-assist", response_model=TemplateAssistResult
)
async def template_assist(
    session: SessionDep, project: ProjectDep, payload: TemplateAssistRequest
) -> TemplateAssistResult:
    result = await assist(
        session,
        project.id,
        intent=payload.intent,
        mode=payload.mode,
        context=payload.context,
        current_template=payload.current_template,
        sample_vars=payload.sample_vars,
        max_attempts=payload.max_attempts,
    )
    return TemplateAssistResult(**result)


class SqlAssistRequest(BaseModel):
    intent: str = Field(..., min_length=1, description="想查什么（自然语言）")
    datasource_id: int = Field(..., description="数据银行数据源（用于读表结构 + 本地试运行）")
    max_attempts: int = Field(3, ge=1, le=5)


class SqlAssistResult(BaseModel):
    sql: str
    explain: str
    capture_suggestions: list[dict[str, Any]]
    run_ok: bool
    sample_rows: list[dict[str, Any]] = []
    row_count: int = 0
    error: str | None = None
    attempts: int


@router.post(
    "/projects/{project_id}/ai/sql-assist", response_model=SqlAssistResult
)
async def sql_assist(
    session: SessionDep, project: ProjectDep, payload: SqlAssistRequest
) -> SqlAssistResult:
    """AI 生成只读 SQL：读数据源表结构 → 生成 → 在该数据源真实试运行（失败回喂）。"""
    from app.models.data_source import DataSource
    from app.services.ai_assist import generate_sql

    ds = (
        await session.execute(
            select(DataSource).where(
                DataSource.id == payload.datasource_id,
                DataSource.project_id == project.id,
            )
        )
    ).scalar_one_or_none()
    if ds is None:
        raise AppError(ErrorCode.NOT_FOUND, f"数据源 {payload.datasource_id} 不存在")
    return SqlAssistResult(
        **await generate_sql(session, ds, payload.intent, payload.max_attempts)
    )
