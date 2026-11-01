"""项目 AI 队列 + 会话式生成（CC-switch 式多配置，三级设置体系）。

- GET    /ai-configs                  配置列表（key 不回显；登录即可见；过渡期保留）
- GET    /projects/{id}/ai-bindings  项目 AI 队列（排序/开关/故障转移）
- POST   /projects/{id}/ai-bindings  从预设实例化（Key 落库加密）
- POST   /ai-providers/...            系统预设管理（ai_providers.py，仅管理员）

生效优先级：调用覆盖 > 项目队列 > 环境变量（MOCKAPI_AI_*）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Annotated, Any, Literal, TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    get_current_user,
    require_member,
    require_member_only,
    require_member_strict,
)

if TYPE_CHECKING:  # 仅供注解；运行时各函数内按需局部导入（避循环导入）
    from app.models.ai_conversation import AIConversation
from app.errors import AppError, ErrorCode, app_error_from_value_error
from app.models.ai_config import AIConfig
from app.models.ai_usage import AIUsage
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.credentials import ApiKeyCipherFields
from app.services.ai_assist import (
    GenerationCancelled,
    normalize_ui_lang,
    validate_ai_base_url,
    assist,
    clear_progress,
    get_generation_status,
    get_last_model,
    get_last_usage,
    resolve_ai_settings,
)
from app.services.ai_chain_cleanup import purge_ai_conversations
from app.services.ai_usage import record_usage, resolve_config_for_model, usage_summary
from app.services.secret_box import encrypt_secret

router = APIRouter()

logger = logging.getLogger(__name__)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(get_current_user)]
ProjectDep = Annotated[Project, Depends(require_member)]
ProjectViewDep = Annotated[Project, Depends(require_member_only)]
# 写/花钱守卫：公开项目访客（viewer/匿名）不可创建配置、跑 AI、改会话
ProjectWriteDep = Annotated[Project, Depends(require_member_strict)]


class AIConfigRead(BaseModel):
    id: int
    scope: str
    project_id: int | None
    # 统一列表的行来源：system=被授系统配置（只读：可调启用与默认，不可改/删/测），
    # project=本项目配置（全功能）
    origin: Literal["system", "project"] = "project"
    name: str
    base_url: str
    model: str
    timeout_s: int
    probe_mode: str = "auto"
    api_format: str = "openai_chat"
    proxy_url: str | None = None
    # token 预算：None = 不限制（用户没填）。
    # ⚠️ 2026-10-13 起不再回显"生效值 4000"：不填就是不限制，没有隐含基准。
    #    回显成 4000 会让前端以为"配了 4000"，用户改这字段时看不到真实状态。
    max_tokens: int | None = None
    remark: str | None
    is_active: bool
    # 托管标记（有效 Key 计算，见 _effective_has_key）：
    # has_hosted_key 为统一字段；has_key 为过渡兼容（同值，待前端切流后移除）
    has_hosted_key: bool = False
    has_key: bool = True
    priority: int | None = None
    is_enabled: bool = True

    thinking_meta: dict[str, Any] | None = Field(None, description="思考模式探测结果")
    input_price_per_1m: float | None = None
    output_price_per_1m: float | None = None

class CurrentAIConfig(BaseModel):
    enabled: bool
    source: str = ""
    name: str = ""
    model: str = ""
    base_url: str = ""
    # 抽屉源切换器默认选中用（None=默认位非队列行）
    binding_id: int | None = None


class AISourceSelect(BaseModel):
    """助手源切换器选择：default=项目默认位（正常链路）；
    binding=指定队列行；env=环境变量（system 已删除，老客户端传 system 按正常链路解析）。"""

    kind: Literal["default", "binding", "system", "env"] = "default"
    binding_id: int | None = None


class TemplateAssistRequest(BaseModel):
    """模板助手请求：源切换走 source（default/binding/env；老客户端的 system 按正常链路解析）。

    用户调用级覆盖（binding_id/model/temperature/max_tokens）已删除：
    extra=ignore 静默丢弃 + warning 日志，老客户端不受影响。
    """

    model_config = ConfigDict(extra="ignore")

    intent: str = Field(..., min_length=1, max_length=4000, description="自然语言需求描述（或对上一轮的修复反馈）")
    mode: str = Field("json", description="json | text")
    context: dict[str, Any] | None = None
    current_template: str | None = Field(None, max_length=20_000)
    sample_vars: dict[str, Any] | None = None
    max_attempts: int = Field(3, ge=1, le=5)
    # 会话式：传入则装载历史并在本轮结束后追加消息（修复/调整场景）
    conversation_id: int | None = None
    ui_lang: str = Field('zh', description='界面语言 zh/en，AI 输出语言跟随')
    # 源切换器（Phase 4）：缺省 default
    source: AISourceSelect | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_overrides(cls, data: Any) -> Any:
        if isinstance(data, dict):
            dropped = [k for k in (
                "binding_id", "model", "temperature", "max_tokens",
            ) if k in data]
            if dropped:
                logger.warning(
                    "模板助手调用覆盖字段已被忽略（请改用 source 切换源）：%s",
                    dropped,
                )
        return data


class TemplateAssistResult(BaseModel):
    conversation_id: int
    template: str | None = None
    explain: str
    syntax_notes: list[str] = []
    render_ok: bool
    sample_output: str | None = None
    error: str | None = None
    # 2026-10-30 i18n：error 的翻译键。中文 error 原样保留（知识库按中文关键词
    # 匹配），前端有键则按键渲染、无键回落 error 原文。
    error_key: str | None = None
    attempts: int
    thinking_nodes: list[dict[str, Any]] = Field(default_factory=list, description="生成过程节点（每轮模板产物与错误）")
    warning: str | None = Field(None, description="源回落等非致命提示（可用性优先不抛错）")


# ---- 权限辅助 ----


async def _sql_source_override(
    session: AsyncSession, project_id: int,
    source: "AISourceSelect | None",
    user: Any | None = None,
) -> dict | None:
    """SQL 助手的 source → 内部临时代理：binding/env 统一经
    resolve_with_source 解析后锁入三件套（不可用则回落 None 走正常链路，
    不抛错）。这是 resolve 内部临时代理分支的内部管道（误删则源切换全断）。
    """
    if source is None:
        return None
    from app.services.ai_assist import resolve_with_source

    src = source.model_dump() if hasattr(source, "model_dump") else source
    if not src or src.get("kind") in (None, "default"):
        return None
    if src.get("kind") == "binding" and src.get("binding_id") is None:
        return None  # 空 binding 选择：走正常链路（与模板助手 missing 警告对齐）
    forced, _ = await resolve_with_source(session, project_id, src, user)
    if forced is None:
        return None
    return {
        "api_key": forced.api_key,
        "base_url": forced.base_url,
        "model": forced.model,
        "timeout_s": forced.timeout_s,
        "api_format": forced.api_format,
        "proxy_url": forced.proxy_url,
    }


async def _can_manage(
    session: AsyncSession, user: User, cfg: AIConfig
) -> bool:
    """system 配置仅管理员可管理；project 配置 owner/成员可管理。"""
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
                ProjectMember.role != "viewer",
            )
        )
    ).scalar_one_or_none()
    return member is not None


async def _effective_has_key(session: AsyncSession, cfg: AIConfig) -> bool:
    """行有效 Key 标记（G2）：本行密文解密非空；空标记/解密失败视为无。"""
    from app.services.ai_assist import _row_hosted

    return _row_hosted(cfg)


def _read(cfg: AIConfig, has_key: bool = True,
          origin: Literal["system", "project"] = "project") -> AIConfigRead:
    return AIConfigRead(
        id=cfg.id,
        scope=cfg.scope,
        project_id=cfg.project_id,
        origin=origin,
        name=cfg.name,
        base_url=cfg.base_url,
        model=cfg.model,
        timeout_s=cfg.timeout_s,
        # 回显**生效值**：NULL（没配）→ 4000（后端默认）。前端据此显示实际数字，
        # 也才能把"我没配"和"我配了 4000"区分开（改这个字段时才知道当前基准是什么）。
        # 不填 = None（表示"不限制"）。⚠️ 不能再 `or 4000` 回显成 4000 ——
        # 那会让前端以为"配了 4000"，用户改这个字段时看不到真实状态。
        max_tokens=getattr(cfg, "max_tokens", None),
        probe_mode=cfg.probe_mode or "auto",
        api_format=getattr(cfg, "api_format", None) or "openai_chat",
        proxy_url=getattr(cfg, "proxy_url", None),
        remark=cfg.remark,
        is_active=cfg.is_active,
        has_hosted_key=has_key,
        has_key=has_key,
        thinking_meta=cfg.thinking_meta,
        input_price_per_1m=float(cfg.input_price_per_1m) if cfg.input_price_per_1m is not None else None,
        output_price_per_1m=float(cfg.output_price_per_1m) if cfg.output_price_per_1m is not None else None,
        priority=getattr(cfg, "priority", None),
        is_enabled=getattr(cfg, "is_enabled", True),
    )


async def _get_cfg(session: AsyncSession, cfg_id: int) -> AIConfig:
    cfg = (
        await session.execute(select(AIConfig).where(AIConfig.id == cfg_id))
    ).scalar_one_or_none()
    if cfg is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"AI 配置 {cfg_id} 不存在",
            key="errors.ai.configMissing",
            params={"p1": str(cfg_id)},
        )
    return cfg


# ---- 端点 ----


@router.get("/ai-configs", response_model=list[AIConfigRead])
async def list_ai_configs(session: SessionDep, user: UserDep):
    """配置列表（key 不回显）。

    系统预设是共享货架，登录即可见；项目配置只回自己参与的项目，
    避免任意登录用户枚举别人项目的 base_url/model/备注。
    """
    from sqlalchemy import or_

    from app.models.project import Project, ProjectMember

    stmt = select(AIConfig)
    if not getattr(user, "is_admin", False):
        member_projects = select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id
        )
        owned_projects = select(Project.id).where(Project.owner_id == user.id)
        stmt = stmt.where(
            or_(
                AIConfig.scope == "system",
                AIConfig.project_id.in_(member_projects),
                AIConfig.project_id.in_(owned_projects),
            )
        )
    rows = (
        await session.execute(stmt.order_by(AIConfig.scope, AIConfig.id))
    ).scalars().all()
    return [_read(c, await _effective_has_key(session, c),
                  "system" if c.scope == "system" else "project") for c in rows]


# ---- 项目 AI 队列（三级体系 Phase 3） ----


class AIBindingPayload(ApiKeyCipherFields, BaseModel):
    """新建本项目配置：Key 必填（落库加密，永不回显）。

    拍平后无引用行：provider_id/follow_preset 已删除，误传直接 422
    （extra=forbid，不静默吞掉防"名自建实跟随"）。
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=100)
    base_url: str = Field(..., min_length=1, max_length=500)
    api_key: str | None = Field(None, description="仅写入；新建必填，任何接口不回显")
    model: str = Field(..., min_length=1, max_length=100)
    timeout_s: int = Field(180, ge=5, le=300)
    # token 预算上限：不传/NULL=后端默认 4000。上界 200000 覆盖带思考的长输出。
    max_tokens: int | None = Field(None, ge=256, le=200_000)
    proxy_url: str | None = Field(None, max_length=500)
    priority: int = 0
    is_enabled: bool = True
    remark: str | None = Field(None, max_length=500)
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] = "openai_chat"
    probe_mode: Literal["auto", "models", "chat"] = "auto"
    thinking_meta: dict[str, Any] | None = Field(None, description="思考模式探测/开关状态")
    input_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    output_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)


class AIBindingUpdate(ApiKeyCipherFields, BaseModel):
    """更新本项目配置：全字段可改；Key 不支持直接修改
    （传 Key 一律 400，轮换请复制新建，旧 Key 永不复制）。

    被授系统行只读（见 _is_system_row 守卫）：仅 is_enabled 可调
    （调的是本项目授权开关，不影响其它项目），其它字段一律 400。
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=100)
    base_url: str | None = Field(None, min_length=1, max_length=500)
    model: str | None = Field(None, min_length=1, max_length=100)
    timeout_s: int | None = Field(None, ge=5, le=300)
    # token 预算：不传=不动；显式 null=清空（回落到后端默认 4000）。
    # 与其它可空字段口径一致（"缺省不动、显式 null 清空"）。
    max_tokens: int | None = Field(None, ge=256, le=200_000)
    proxy_url: str | None = Field(None, max_length=500)
    priority: int | None = None
    is_enabled: bool | None = None
    input_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    output_price_per_1m: float | None = Field(None, ge=0, le=1_000_000)
    remark: str | None = Field(None, max_length=500)
    thinking_meta: dict[str, Any] | None = Field(None, description="思考模式探测/开关状态")
    api_key: str | None = Field(None, max_length=2000,
                                description="不支持直接修改；传则 400")
    # 协议/探测方式：创建时必填，更新时缺省不动（None=不变更）
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] | None = Field(
        None, description="协议类型；缺省不动")
    probe_mode: Literal["auto", "models", "chat"] | None = Field(
        None, description="连通探测方式；缺省不动")


def _read_binding(cfg: AIConfig, has_key: bool = True,
                  origin: Literal["system", "project"] = "project") -> AIConfigRead:
    return _read(cfg, has_key, origin)


async def _get_binding(session: AsyncSession, project_id: int, binding_id: int) -> AIConfig:
    """取统一列表中的行：本项目行须归属本项目；系统行须被授本项目。

    跨项目/未授权一律按 NOT_FOUND 处理（防 id 猜测越权）。
    """
    from app.models.preset_grant import AIConfigGrant

    cfg = (
        await session.execute(
            select(AIConfig).where(AIConfig.id == binding_id)
        )
    ).scalar_one_or_none()
    if cfg is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"项目 AI 配置 {binding_id} 不存在",
            key="errors.ai.projectConfigMissing",
            params={"p1": str(binding_id)},
        )
    if cfg.scope == "project":
        if cfg.project_id != project_id:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"项目 AI 配置 {binding_id} 不存在",
                key="errors.ai.projectConfigMissing",
                params={"p1": str(binding_id)},
            )
        return cfg
    if cfg.scope == "system":
        grant = (await session.execute(
            select(AIConfigGrant).where(
                AIConfigGrant.system_config_id == binding_id,
                AIConfigGrant.project_id == project_id,
            )
        )).scalar_one_or_none()
        if grant is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"项目 AI 配置 {binding_id} 不存在",
                key="errors.ai.projectConfigMissing",
                params={"p1": str(binding_id)},
            )
        return cfg
    raise AppError(
        ErrorCode.NOT_FOUND,
        f"项目 AI 配置 {binding_id} 不存在",
        key="errors.ai.projectConfigMissing",
        params={"p1": str(binding_id)},
    )


# 系统授权行只读（项目侧）：scope=system 的被授行；内容锁定，用量保留
FOLLOW_READONLY_MSG = "系统授权行只读，请联系管理员"


def _is_system_row(cfg: AIConfig) -> bool:
    return getattr(cfg, "scope", None) == "system"


@router.get("/projects/{project_id}/ai-bindings", response_model=list[AIConfigRead])
async def list_ai_bindings(session: SessionDep, project: ProjectViewDep):
    """项目 AI 统一列表：本项目配置（origin=project）+ 被授系统行（origin=system）。

    被授即列出（授权即用，无影子行，含暂停授权）；Key 不回显。
    系统行的 is_enabled 取本项目授权开关（项目视角）。
    """
    from app.services.ai_assist import _granted_system_rows, _project_grant_enabled

    rows = (await session.execute(
        select(AIConfig)
        .where(AIConfig.scope == "project", AIConfig.project_id == project.id)
        .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()
    out = [_read_binding(c, await _effective_has_key(session, c), "project")
           for c in rows]
    for c in await _granted_system_rows(session, project.id):
        r = _read_binding(c, await _effective_has_key(session, c), "system")
        grant_on = await _project_grant_enabled(session, c.id, project.id)
        r.is_enabled = grant_on if grant_on is not None else False
        out.append(r)
    return out


async def _assert_proxy_outbound(proxy: str | None) -> None:
    """出口代理同样走 SSRF 门：项目写权限者可填任意 URL，不能拿它当内网跳板。"""
    if not proxy:
        return
    from app.services.ai_assist import _check_outbound_url

    ok, reason = await _check_outbound_url(proxy)
    if not ok:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"出口代理不可用：{reason}",
            key="errors.ai.proxyUnavailable",
            params={"p1": str(reason)},
        )


@router.post("/projects/{project_id}/ai-bindings", response_model=AIConfigRead,
             status_code=201)
async def create_ai_binding(session: SessionDep, project: ProjectWriteDep,
                            payload: AIBindingPayload):
    """新建本项目配置：Key 必填落库加密；地址/模型必填（无继承间接层）。"""
    from app.services.system_settings import parse_proxy_url

    base_url = validate_ai_base_url(payload.base_url, "AI 服务地址")
    try:
        proxy = parse_proxy_url(payload.proxy_url, "出口代理", "Outbound proxy") or None
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    await _assert_proxy_outbound(proxy)
    api_key = (payload.api_key or "").strip()
    if not api_key:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "API Key 不能为空（新建本项目配置必填）",
            key="errors.ai.keyRequiredOnCreate",
        )
    if not (payload.model or "").strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "模型名不能为空",
            key="errors.ai.modelRequired",
        )
    cfg = AIConfig(
        scope="project", project_id=project.id,
        name=payload.name, base_url=base_url,
        api_key_enc=encrypt_secret(api_key),
        model=payload.model.strip(),
        timeout_s=payload.timeout_s,
        max_tokens=payload.max_tokens,
        api_format=payload.api_format,
        probe_mode=payload.probe_mode,
        proxy_url=proxy,
        priority=payload.priority, is_enabled=payload.is_enabled,
        remark=payload.remark,
        thinking_meta=payload.thinking_meta,
        input_price_per_1m=payload.input_price_per_1m,
        output_price_per_1m=payload.output_price_per_1m,
    )
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    return _read_binding(cfg, await _effective_has_key(session, cfg), "project")


@router.put("/projects/{project_id}/ai-bindings/{binding_id}",
            response_model=AIConfigRead)
async def update_ai_binding(session: SessionDep, project: ProjectWriteDep,
                            binding_id: int, payload: AIBindingUpdate):
    """更新本项目配置：全字段可改；Key 传则 400（轮换请复制新建）。

    被授系统行只读：仅允许 is_enabled（调本项目授权开关，项目侧暂停/
    恢复，不影响其它项目），其它字段出现一律 400。"""
    from app.models.preset_grant import AIConfigGrant

    cfg = await _get_binding(session, project.id, binding_id)
    data = payload.model_dump(exclude_unset=True)
    if _is_system_row(cfg):
        if any(k != "is_enabled" for k in data):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                FOLLOW_READONLY_MSG,
                key="errors.ai.systemGrantReadOnly",
            )
        # 显式 null 视为未传（缺省不动），与其它字段口径一致
        if "is_enabled" in data and data["is_enabled"] is None:
            data.pop("is_enabled")
        if "is_enabled" in data:
            grant = (await session.execute(
                select(AIConfigGrant).where(
                    AIConfigGrant.system_config_id == cfg.id,
                    AIConfigGrant.project_id == project.id,
                )
            )).scalar_one_or_none()
            if grant is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "该授权不存在",
                    key="errors.grant.notFound",
                )
            grant.is_enabled = bool(data["is_enabled"])
            await session.commit()
            await session.refresh(cfg)
        return _read_binding(cfg, await _effective_has_key(session, cfg), "system")
    # 协议/探测方式：显式 null 视为未传（缺省不动），否则 None 落库撞 NOT NULL → 500
    for _k in ("api_format", "probe_mode"):
        if _k in data and data[_k] is None:
            data.pop(_k)
    # Key 写口检测：明文或密文通道任一出现非空即视为尝试
    # （显式 null 视为未传，与系统配置"缺省不动"口径一致）
    _api_raw = data.get("api_key")
    _cipher_raw = data.get("api_key_cipher")
    has_key_input = (_api_raw is not None) or (
        _cipher_raw is not None and str(_cipher_raw).strip() != ""
    )
    if has_key_input:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "API Key 不支持直接修改，轮换请复制新建（旧 Key 永不复制）",
            key="errors.ai.keyImmutable",
        )
    # 丢弃密文通道残留，不落库
    data.pop("api_key", None)
    data.pop("api_key_cipher", None)
    data.pop("key_id", None)
    if "base_url" in data:
        data["base_url"] = validate_ai_base_url(data["base_url"], "AI 服务地址")
    if "proxy_url" in data:
        from app.services.system_settings import parse_proxy_url

        try:
            data["proxy_url"] = parse_proxy_url(data["proxy_url"], "出口代理", "Outbound proxy") or None
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
        await _assert_proxy_outbound(data["proxy_url"])
    for k, v in data.items():
        setattr(cfg, k, v)
    await session.commit()
    await session.refresh(cfg)
    return _read_binding(cfg, await _effective_has_key(session, cfg), "project")


@router.delete("/projects/{project_id}/ai-bindings/{binding_id}", status_code=204)
async def delete_ai_binding(session: SessionDep, project: ProjectWriteDep, binding_id: int):
    cfg = await _get_binding(session, project.id, binding_id)
    if _is_system_row(cfg):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            FOLLOW_READONLY_MSG,
            key="errors.ai.systemGrantReadOnly",
        )
    # 删默认指针指向它的项目默认（同表 FK SET NULL 兜底外再显式清，不只依赖 FK）
    from app.models.project import Project as _Project

    for proj in (await session.execute(
            select(_Project).where(_Project.default_ai_binding_id == cfg.id)
    )).scalars().all():
        proj.default_ai_binding_id = None
    # AI 用量行的 ai_config_id 是 ON DELETE SET NULL（见 models/ai_usage.py）：
    # 生产库零外键，DB 不兜底，必须显式置空，否则用量记录指向已删配置。
    await session.execute(
        update(AIUsage).where(AIUsage.ai_config_id == cfg.id).values(ai_config_id=None)
    )
    await session.delete(cfg)
    await session.commit()


@router.post("/projects/{project_id}/ai-bindings/{binding_id}/test")
async def test_ai_binding(session: SessionDep, project: ProjectWriteDep,
                          binding_id: int) -> dict[str, Any]:
    """测试本项目配置行的连通性（与旧 test-connectivity 同口径）。

    被授系统行直接 403：Key 归系统托管，不支持项目侧单独探测
    （防托管 Key 被探测行为旁路消耗/越权试探）。
    """
    from app.services.ai_assist import _effective_proxy_url, test_connectivity
    from app.services.secret_box import decrypt_secret as _dec

    cfg = await _get_binding(session, project.id, binding_id)
    if _is_system_row(cfg):
        raise AppError(
            ErrorCode.FORBIDDEN,
            f"配置「{cfg.name}」的 Key 由系统托管，项目侧不支持单独连通测试",
            key="errors.ai.systemKeyNoProbe",
            params={"p1": str(cfg.name)},
        )
    try:
        api_key = _dec(cfg.api_key_enc or "")
    except ValueError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 配置「{cfg.name}」密文无效（加密密钥已变更？），请复制新建并填写 Key",
            key="errors.ai.configCipherInvalid",
            params={"p1": str(cfg.name)},
        )
    if not api_key.strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 配置「{cfg.name}」无可用 Key，请复制新建并填写 Key",
            key="errors.ai.configNoKey",
            params={"p1": str(cfg.name)},
        )
    proxy = await _effective_proxy_url(session, getattr(cfg, "proxy_url", None))
    await _assert_proxy_outbound(proxy)
    return await test_connectivity(
        cfg.base_url, api_key, cfg.model, cfg.probe_mode or "auto",
        getattr(cfg, "api_format", None) or "openai_chat", proxy,
    )


@router.get(
    "/projects/{project_id}/ai/current-config", response_model=CurrentAIConfig
)
async def current_ai_config(
    session: SessionDep, project: ProjectDep, user: UserDep
):
    """当前生效配置（masked）：数据银行解析结果；无任何配置则 enabled=false。"""
    settings = await resolve_ai_settings(session, project.id, user=user)
    if settings is None:
        return CurrentAIConfig(enabled=False, source="none")
    name = ""
    if settings.ai_config_id is not None:
        row = (await session.execute(
            select(AIConfig).where(AIConfig.id == settings.ai_config_id)
        )).scalar_one_or_none()
        name = row.name if row else ""
    return CurrentAIConfig(
        enabled=True,
        source=settings.source,
        name=name,
        model=settings.model,
        base_url=settings.base_url,
        binding_id=settings.ai_config_id,
    )


# ---- AI 助手（保持项目级路径，改为从数据银行解析配置；支持会话历史） ----


async def _load_history(
    session: AsyncSession, conversation_id: int, project_id: int, kind: str
) -> tuple[AIConversation, list[dict[str, str]]]:
    """装载会话及其最近历史（≤20 条），校验会话归属项目。"""
    from app.models.ai_conversation import AIConversation, AIMessage

    conv = (
        await session.execute(
            select(AIConversation).where(
                AIConversation.id == conversation_id,
                AIConversation.project_id == project_id,
                AIConversation.kind == kind,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"AI 会话 {conversation_id} 不存在（或类型不匹配：模板/SQL 会话不通用）",
            key="errors.ai.conversationMissingOrWrongKind",
            params={"p1": str(conversation_id)},
        )
    msgs = (
        await session.execute(
            select(AIMessage)
            .where(AIMessage.conversation_id == conv.id)
            .order_by(AIMessage.id.desc())
            .limit(20)
        )
    ).scalars().all()
    history = [
        {"role": m.role, "content": m.content} for m in reversed(msgs)
    ]
    return conv, history


async def _append_user_message(session: AsyncSession, conv: AIConversation, user_content: str) -> None:
    """落库本轮用户消息并刷新会话时间戳（生成开始时即写，会话立即可打开）。

    2026-08-31 用户实测：原实现 user/assistant 一起在生成完成后落库，
    生成中的会话在下拉/历史里完全不可见，用户无法打开查看与停止。
    """
    from datetime import datetime, timezone

    from app.models.ai_conversation import AIMessage

    session.add(AIMessage(conversation_id=conv.id, role="user", content=user_content[:8000]))
    conv.updated_at = datetime.now(timezone.utc)
    await session.commit()


async def _append_messages(
    session: AsyncSession,
    conv: AIConversation,
    assistant_payload: dict[str, Any],
) -> None:
    """落库本轮 assistant 消息并刷新会话时间戳。

    user 消息由 _append_user_message 在生成开始时落库（2026-08-31 拆分，
    会话生成中即可见可打开）。
    """
    import json as _json

    from app.models.ai_conversation import AIMessage
    # 按会话类型序列化 assistant 回复：模板会话落 template 体系，
    # SQL 会话落 sql/capture_suggestions——修复"SQL 历史落模板空壳"
    if conv.kind == "sql":
        assistant_content = _json.dumps(
            {
                "sql": assistant_payload.get("sql") or "",
                "explain": assistant_payload.get("explain", ""),
                "capture_suggestions": assistant_payload.get("capture_suggestions", []),
                "run_ok": assistant_payload.get("run_ok"),
            },
            ensure_ascii=False,
        )
    else:
        assistant_content = _json.dumps(
            {
                "template": assistant_payload.get("template") or "",
                "explain": assistant_payload.get("explain", ""),
                "syntax_notes": assistant_payload.get("syntax_notes", []),
                "render_ok": assistant_payload.get("render_ok"),
                # 生成过程节点（每轮模板产物+错误）——前端"思考过程"折叠栏
                "thinking_nodes": assistant_payload.get("thinking_nodes") or [],
            },
            ensure_ascii=False,
        )
    session.add(
        AIMessage(
            conversation_id=conv.id,
            role="assistant",
            content=assistant_content,
            meta={
                "render_ok": assistant_payload.get("render_ok"),
                "error": assistant_payload.get("error"),
                "sample_output": assistant_payload.get("sample_output"),
                "attempts": assistant_payload.get("attempts"),
                "thinking_nodes": assistant_payload.get("thinking_nodes") or [],
            },
        )
    )
    conv.updated_at = _utcnow_now()
    await session.commit()


def _utcnow_now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


@router.get("/projects/{project_id}/ai/history")
async def list_ai_history(
    session: SessionDep, project: ProjectDep, limit: int = 50
):
    """发送历史：每次发送一条记录（倒序），配对其后最早的 AI 回复状态。

    用于"会话历史"面板——跨会话按时间看每一次生成。
    """
    from app.models.ai_conversation import AIMessage, AIConversation

    # 项目内全部会话 id（限定归属）
    conv_ids = (
        await session.execute(
            select(AIConversation.id).where(AIConversation.project_id == project.id)
        )
    ).scalars().all()
    if not conv_ids:
        return []
    # 每次发送 = 一条 user 消息（倒序 limit）
    users = (
        await session.execute(
            select(AIMessage)
            .where(AIMessage.conversation_id.in_(conv_ids), AIMessage.role == "user")
            .order_by(AIMessage.id.desc())
            .limit(max(1, min(limit, 200)))
        )
    ).scalars().all()
    if not users:
        return []
    min_id = min(u.id for u in users)
    assistants = (
        await session.execute(
            select(AIMessage).where(
                AIMessage.conversation_id.in_(conv_ids),
                AIMessage.role == "assistant",
                AIMessage.id > min_id,
            )
        )
    ).scalars().all()
    # 配对：每条 user 消息之后同会话内最早的 assistant（消息 id 单调递增）
    a_by_conv: dict[int, list] = {}
    for a in sorted(assistants, key=lambda x: x.id):
        a_by_conv.setdefault(a.conversation_id, []).append(a)
    out = []
    for u in users:  # 已按 id 倒序（每次发送一条记录，最新在前）
        a = next(
            (x for x in a_by_conv.get(u.conversation_id, []) if x.id > u.id), None
        )
        meta = (a.meta or {}) if a is not None and a.meta else {}
        out.append(
            {
                "id": u.id,
                "conversation_id": u.conversation_id,
                "created_at": str(u.created_at or ""),
                "intent": (u.content or "")[:200],
                "render_ok": meta.get("render_ok"),
                "attempts": meta.get("attempts"),
                "error": meta.get("error"),
            }
        )
    return out


@router.get("/projects/{project_id}/ai/conversations")
async def list_ai_conversations(
    session: SessionDep, project: ProjectDep, kind: str | None = None,
    op_id: int | None = None,
):
    """本项目的 AI 会话列表（历史记录，便于继续使用）。"""
    from app.models.ai_conversation import AIConversation

    stmt = select(AIConversation).where(AIConversation.project_id == project.id)
    if kind in ("template", "sql"):
        stmt = stmt.where(AIConversation.kind == kind)
    if op_id is not None:
        stmt = stmt.where(AIConversation.op_id == op_id)
    rows = (
        await session.execute(stmt.order_by(AIConversation.updated_at.desc()).limit(50))
    ).scalars().all()
    return [
        {
            "id": c.id,
            "kind": c.kind,
            "title": c.title,
            "op_id": c.op_id,
            "updated_at": str(c.updated_at or ""),
        }
        for c in rows
    ]


@router.get("/projects/{project_id}/ai/conversations/{conversation_id}/messages")
async def get_ai_conversation_messages(
    session: SessionDep, project: ProjectDep, conversation_id: int
):
    """会话消息流（user 意图 / assistant 模板+解释+校验结果）。

    项目级路径 + 归属校验：防止任何登录用户跨项目读取他人会话内容（IDOR）。
    """
    from app.models.ai_conversation import AIConversation, AIMessage

    conv = (
        await session.execute(
            select(AIConversation).where(
                AIConversation.id == conversation_id,
                AIConversation.project_id == project.id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "AI 会话不存在",
            key="errors.ai.conversationNotFound",
        )
    # 取最新 200 条再正序返回（升序 limit 会截走最新消息，AI 最新回复不可见）
    msgs = (
        await session.execute(
            select(AIMessage)
            .where(AIMessage.conversation_id == conv.id)
            .order_by(AIMessage.id.desc())
            .limit(200)
        )
    ).scalars().all()
    msgs = list(reversed(msgs))
    return {
        "id": conv.id,
        "kind": conv.kind,
        "title": conv.title,
        "messages": [
            {"id": m.id, "role": m.role, "content": m.content, "meta": m.meta}
            for m in msgs
        ],
    }


@router.delete(
    "/projects/{project_id}/ai/conversations/{conversation_id}", status_code=204
)
async def delete_ai_conversation(
    session: SessionDep, project: ProjectWriteDep, conversation_id: int
):
    """删除会话（项目级路径 + 归属校验，防跨项目越权删除）。

    消息（ai_messages）对 conversation_id 声明了 ON DELETE CASCADE，但生产库
    （mockapi_schema.sql 零外键）没有 DB 兜底 —— 必须显式先删消息，否则删会话
    后整段对话正文永久残留在库里（同一处理见 bank.py 删操作资产那段）。
    """
    from app.models.ai_conversation import AIConversation

    conv = (
        await session.execute(
            select(AIConversation).where(
                AIConversation.id == conversation_id,
                AIConversation.project_id == project.id,
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "AI 会话不存在",
            key="errors.ai.conversationNotFound",
        )
    # 消息/能力授权/动作归属一并清（生产库零外键，见 ai_chain_cleanup）
    await purge_ai_conversations(session, [conv.id])
    await session.commit()


class ConversationBind(BaseModel):
    """会话绑定到操作资产（新建操作保存后补写 op_id 用；None=不变更）。"""

    op_id: int | None = None


@router.patch("/projects/{project_id}/ai/conversations/{conversation_id}")
async def bind_ai_conversation(
    session: SessionDep, project: ProjectWriteDep, conversation_id: int,
    payload: ConversationBind,
) -> dict:
    """把会话绑定到操作资产（新建操作保存后补写 op_id）。

    双重归属校验（缺一不可）：
      1. 会话属于本项目 —— 防跨项目改别人会话
      2. op_id 属于本项目 —— 防把会话挂到别的项目的操作上。
         AIConversation 与 BankOperation 之间**没有 ORM relationship**，
         纯 FK 约束不会自动挡，必须显式查。
    """
    from app.models.ai_conversation import AIConversation
    from app.models.bank_operation import BankOperation

    conv = (await session.execute(
        select(AIConversation).where(
            AIConversation.id == conversation_id,
            AIConversation.project_id == project.id,
        ))).scalar_one_or_none()
    if conv is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "AI 会话不存在",
            key="errors.ai.conversationNotFound",
        )
    if payload.op_id is not None:
        op_row = (await session.execute(
            select(BankOperation).where(
                BankOperation.id == payload.op_id,
                BankOperation.project_id == project.id,
            ))).scalar_one_or_none()
        if op_row is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"操作 {payload.op_id} 不存在",
                key="errors.bankOp.notFound",
                params={"p1": str(payload.op_id)},
            )
        conv.op_id = payload.op_id
    await session.commit()
    return {"id": conv.id, "op_id": conv.op_id}


@router.post("/ai-configs/{cfg_id}/probe-thinking")
async def probe_thinking_endpoint(
    cfg_id: int,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """手动探测某配置的思考开关支持（首次使用时也会自动触发）。"""
    cfg = await session.get(AIConfig, cfg_id)
    if cfg is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "AI 配置不存在",
            key="errors.ai.configNotFound",
        )
    # 越权修复（2026-09-13）：此前任意登录用户可探测任意配置；现与连通测试同口径
    if not await _can_manage(session, user, cfg):
        raise AppError(
            ErrorCode.FORBIDDEN,
            "没有探测该 AI 配置的权限",
            key="errors.ai.probeForbidden",
        )
    from app.services.secret_box import decrypt_secret
    from app.services.thinking_probe import probe_thinking

    try:
        key = decrypt_secret(cfg.api_key_enc or "")
    except ValueError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "API Key 密文无效，请重新保存",
            key="errors.ai.keyCipherInvalid",
        )
    if not key.strip():
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "API Key 不能为空（或全空白）",
            key="errors.ai.emptyKey",
        )
    try:
        result = await probe_thinking(
            cfg.base_url, key, cfg.model, getattr(cfg, "api_format", None) or "openai_chat"
        )
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001 —— 探测永不影响主流程
        result = {"supported": False, "format": None, "probed_error": str(e)}
    # custom 格式：把 AI 兜底实测通过的参数对象存入 meta（生成时按 preferred 注入）
    if result.get("format") == "custom" and result.get("custom"):
        meta_out = {
            "supported": True, "format": "custom",
            "custom": result["custom"],
            "preferred": "off",  # 默认关闭思考（提速）
        }
        cfg.thinking_meta = meta_out
        await session.commit()
        return meta_out
    cfg.thinking_meta = result
    await session.commit()
    return result


@router.get("/projects/{project_id}/ai/progress")
async def get_generation_progress(
    project: ProjectDep, conversation_id: int
):
    """生成进度查询：前端轮询渲染阶段进度条与卡顿判断。"""
    from app.services.ai_assist import get_generation_status

    st = get_generation_status(f"{project.id}:{conversation_id}")
    if st is None:
        return {"active": False}
    st = dict(st)
    st["active"] = True
    st["elapsed_s"] = round(st.get("updated_at", 0) - st.get("started_at", 0), 1)
    return st


@router.get("/projects/{project_id}/ai/status", response_model=CurrentAIConfig)
async def ai_status(session: SessionDep, project: ProjectDep, user: UserDep) -> CurrentAIConfig:
    """当前项目视角的生效 AI 配置（masked）。"""
    settings = await resolve_ai_settings(session, project.id, user=user)
    if settings is None:
        return CurrentAIConfig(enabled=False, source="none")
    name = ""
    if settings.ai_config_id is not None:
        row = (await session.execute(
            select(AIConfig).where(AIConfig.id == settings.ai_config_id)
        )).scalar_one_or_none()
        name = row.name if row else ""
    return CurrentAIConfig(
        enabled=True,
        source=settings.source,
        name=name,
        model=settings.model,
        base_url=settings.base_url,
        binding_id=settings.ai_config_id,
    )


@router.get("/projects/{project_id}/ai/usage")
async def ai_usage(
    session: SessionDep, project: ProjectDep, days: int = 30
) -> dict[str, Any]:
    """项目 AI 用量（WP8）：按模型聚合 token 与成本，默认最近 30 天。"""
    days = max(1, min(int(days), 365))
    return await usage_summary(session, project.id, days=days)


@router.get("/projects/{project_id}/ai/sources")
async def ai_sources(session: SessionDep, project: ProjectDep, user: UserDep) -> dict[str, Any]:
    """助手源切换器数据：默认位 + 队列行 + env（各带可用性）。"""
    from app.services.ai_assist import list_ai_sources

    return await list_ai_sources(session, project.id, user)


@router.post(
    "/projects/{project_id}/ai/template-assist", response_model=TemplateAssistResult
)
async def template_assist(
    request: Request,
    session: SessionDep, project: ProjectWriteDep, user: UserDep, payload: TemplateAssistRequest
) -> TemplateAssistResult:
    """会话式模板生成：带 conversation_id 则装载历史（继续修复），否则新建会话。

    AI 源只走 source 切换器（default/binding/env）：非 default 经
    resolve_with_source 解析（含用户级授权校验）后锁入内部临时代理；
    不可用则回落自动解析 + warning。调用级覆盖已删除（残留字段忽略）。
    """
    from app.models.ai_conversation import AIConversation

    conv: AIConversation | None = None
    history: list[dict[str, str]] = []
    if payload.conversation_id:
        conv, history = await _load_history(
            session, payload.conversation_id, project.id, kind="template"
        )
    if conv is None:
        conv = AIConversation(
            project_id=project.id,
            kind="template",
            title=payload.intent[:50],
        )
        session.add(conv)
        await session.flush()
    # 用户消息生成开始即落库：会话在下拉/历史立即可见，可打开查看与停止
    # （2026-08-31 用户实测：生成中会话完全不可见）
    await _append_user_message(session, conv, payload.intent)
    status_key = f"{project.id}:{conv.id}"
    async def _disconnected() -> bool:
        # "停止生成"的后端协作式取消：客户端断开则中止生成循环
        return await request.is_disconnected()

    try:
        # Phase 4 源切换器：非 default 经 resolve_with_source 解析锁入
        # （binding 归一为内部临时代理，不再直取用户 binding 行）；
        # default 走正常链路。不可用回落 + warning，可用性优先不抛错。
        src = payload.source.model_dump() if payload.source else None
        override: dict | None = None
        src_warning = ""
        if src and src.get("kind") not in (None, "default"):
            if src.get("kind") == "binding" and src.get("binding_id") is None:
                src_warning = "所选 AI 源无效，已回落自动解析"
            else:
                from app.services.ai_assist import resolve_with_source

                forced, src_warning = await resolve_with_source(
                    session, project.id, src, user)
                if forced is not None:
                    # 强制层/指定行命中：把解析结果锁进内部临时代理
                    override = {
                        "api_key": forced.api_key,
                        "base_url": forced.base_url,
                        "model": forced.model,
                        "timeout_s": forced.timeout_s,
                        "api_format": forced.api_format,
                        "proxy_url": forced.proxy_url,
                    }
        result = await assist(
            session,
            project.id,
            intent=payload.intent,
            mode=payload.mode,
            context=payload.context,
            current_template=payload.current_template,
            sample_vars=payload.sample_vars,
            max_attempts=payload.max_attempts,
            history=history,
            is_disconnected=_disconnected,
            status_key=status_key,
            ui_lang=normalize_ui_lang(payload.ui_lang),
            override=override,
            user=user,
        )
        if src_warning:
            result["warning"] = (
                (result.get("warning") + "；" if result.get("warning") else "")
                + src_warning
            )
        # WP8：用量记账是旁路，失败不影响生成结果。
        try:
            model_used = get_last_model() or (override or {}).get("model") or ""
            cfg_used = await resolve_config_for_model(session, project.id, model_used)
            await record_usage(
                session,
                project_id=project.id,
                user_id=user.id,
                model=model_used,
                usage=get_last_usage(),
                cfg=cfg_used,
            )
        except Exception:
            logger.warning("AI 用量记账异常 project=%s", project.id, exc_info=True)
    except GenerationCancelled:
        # 用户点了停止：会话落"已停止"标记，不悬挂生成中状态；
        # 已产生的轮次节点随结果返回（思考过程折叠栏可见）
        key = f"{project.id}:{conv.id}"
        nodes = (get_generation_status(key) or {}).get("nodes", [])
        clear_progress(key)
        await _append_messages(
            session,
            conv,
            {"explain": "", "render_ok": False, "error": "已停止生成",
             "error_key": "aiAssist.stopped", "attempts": 0,
             "thinking_nodes": nodes},
        )
        await session.commit()
        return TemplateAssistResult(
            conversation_id=conv.id, template="", explain="",
            syntax_notes=[], render_ok=False, sample_output=None,
            error="已停止生成", error_key="aiAssist.stopped",
            attempts=0, thinking_nodes=nodes,
        )
    except GenerationCancelled:
        raise  # 已在上面单独捕获（此分支保底，防未来调整顺序）
    except Exception as e:
        # assist() 内部的一切失败（未启用/截断/上游 4xx/网络）都对话化：
        # 落库失败回复并正常返回——此时用户消息已落库，返回 400/502 只会让
        # 前端视图空白、会话悬挂"生成中"（2026-08-31 用户实测）。
        # 未启用的引导文案随 error 返回，前端显示在会话内的未通过卡里。
        # 源回落 warning 一并带上（否则回落信息在失败路径丢失）。
        msg = e.message if isinstance(e, AppError) else f"{type(e).__name__}: {e}"
        if "src_warning" in locals() and src_warning:
            msg = f"{src_warning}；{msg}"
        await _append_messages(
            session,
            conv,
            {"explain": "", "render_ok": False, "error": msg, "attempts": 0},
        )
        await session.commit()
        return TemplateAssistResult(
            conversation_id=conv.id, template="", explain="",
            syntax_notes=[], render_ok=False, sample_output=None,
            error=msg, attempts=0,
            thinking_nodes=(get_generation_status(f"{project.id}:{conv.id}") or {}).get("nodes", []),
        )
    await _append_messages(session, conv, result)
    return TemplateAssistResult(conversation_id=conv.id, **result)


class SqlAssistRequest(BaseModel):
    """SQL 助手请求：调用级覆盖已删除（与模板助手同口径）：
    extra=ignore 静默丢弃 + warning 日志，老客户端不受影响。"""

    model_config = ConfigDict(extra="ignore")

    intent: str = Field(..., min_length=1, max_length=4000, description="想查什么（自然语言）")
    datasource_id: int = Field(..., description="数据银行数据源（用于读表结构 + 本地试运行）")
    max_attempts: int = Field(3, ge=1, le=5)
    conversation_id: int | None = None
    # 2026-09-29：关联操作资产（AI 面板按操作查上一次执行记录用）
    op_id: int | None = None
    source: AISourceSelect | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_overrides(cls, data: Any) -> Any:
        if isinstance(data, dict):
            dropped = [k for k in (
                "binding_id", "model", "temperature", "max_tokens",
            ) if k in data]
            if dropped:
                logger.warning(
                    "SQL 助手调用覆盖字段已被忽略（请改用 source 切换源）：%s",
                    dropped,
                )
        return data


class SqlAssistResult(BaseModel):
    conversation_id: int
    sql: str | None = None
    explain: str
    capture_suggestions: list[dict[str, Any]]
    run_ok: bool
    sample_rows: list[dict[str, Any]] = []
    row_count: int = 0
    error: str | None = None
    attempts: int


@router.post("/projects/{project_id}/ai/template-assist/stream")
async def template_assist_stream(
    request: Request,
    session: SessionDep,
    project: ProjectWriteDep,
    user: UserDep,
    payload: TemplateAssistRequest,
) -> StreamingResponse:
    """SSE 版模板助手（WP8）。

    说明：上游协议仍是整段返回（不伪造 token 级流式）；本端点先建立 SSE 连接，
    生成完成后把模板/解释按 80 字符分块下发，最后发 usage/done 事件。
    前端可用 fetch + ReadableStream 渐进渲染，避免长时间白屏。
    """
    result = await template_assist(request, session, project, user, payload)

    async def gen():
        yield "event: open\ndata: {}\n\n"
        text = result.template or result.explain or ""
        for i in range(0, len(text), 80):
            chunk = text[i:i + 80]
            yield f"event: delta\ndata: {json.dumps({'delta': chunk}, ensure_ascii=False)}\n\n"
            await asyncio.sleep(0)
        yield (
            "event: done\ndata: "
            + json.dumps(result.model_dump(), ensure_ascii=False)
            + "\n\n"
        )

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post(
    "/projects/{project_id}/ai/sql-assist", response_model=SqlAssistResult
)
async def sql_assist(
    session: SessionDep, project: ProjectWriteDep, user: UserDep, payload: SqlAssistRequest
) -> SqlAssistResult:
    """AI 生成只读 SQL：读数据源表结构 → 生成 → 在该数据源真实试运行（失败回喂）。"""
    from app.models.ai_conversation import AIConversation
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
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"数据源 {payload.datasource_id} 不存在",
            key="errors.datasource.notFound",
            params={"p1": str(payload.datasource_id)},
        )
    # 2026-09-29 修复：op_id 落库前必须做与 PATCH 同口径的归属校验，
    # 否则跨项目 op_id 经此入口直接落库，PATCH 的双重校验被架空（IDOR）。
    # 前置到 LLM 调用之前：非法 op 直接 404，不浪费一次生成。
    if payload.op_id is not None:
        from app.models.bank_operation import BankOperation

        op_row = (await session.execute(
            select(BankOperation).where(
                BankOperation.id == payload.op_id,
                BankOperation.project_id == project.id,
            ))).scalar_one_or_none()
        if op_row is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"操作 {payload.op_id} 不存在",
                key="errors.bankOp.notFound",
                params={"p1": str(payload.op_id)},
            )
    # Redis 源没有 SQL 可生成（审计 2026-11-01）：放过去会让模型带着
    # 「没有表结构」的提示空转最多 3 轮，再被只读命令白名单拒绝。前置
    # 400 与 C8 选源排除同一口径——该错误重试不会好转，不值得烧模型。
    # 文案与 errors.step.unsupportedDatasourceType 模板逐字对齐
    # （错误契约守卫按调用点文案比对模板占位符；对 SQL 生成而言，
    # redis 就是不支持的类型）。
    if (getattr(ds, "db_type", "") or "").strip().lower() == "redis":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"不支持的数据源类型 {ds.db_type!r}，"
            f"可用类型：{', '.join(('mysql', 'postgres', 'sqlite'))}",
            key="errors.step.unsupportedDatasourceType",
            params={
                "p1": repr(ds.db_type),
                "p2": str(', '.join(('mysql', 'postgres', 'sqlite'))),
            },
        )
    conv: AIConversation | None = None
    history: list[dict[str, str]] = []
    if payload.conversation_id:
        conv, history = await _load_history(
            session, payload.conversation_id, project.id, kind="sql"
        )
    result = await generate_sql(
        session, ds, payload.intent, payload.max_attempts, history=history,
        override=await _sql_source_override(
            session, project.id, payload.source, user),
        user=user,
    )
    if conv is None:
        conv = AIConversation(project_id=project.id, kind="sql", title=payload.intent[:50],
                              op_id=payload.op_id)
        session.add(conv)
        await session.flush()
    await _append_messages(session, conv, result)
    return SqlAssistResult(conversation_id=conv.id, **result)
