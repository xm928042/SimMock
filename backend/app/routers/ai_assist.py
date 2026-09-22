"""项目 AI 队列 + 会话式生成（CC-switch 式多配置，三级设置体系）。

- GET    /ai-configs                  配置列表（key 不回显；登录即可见；过渡期保留）
- GET    /projects/{id}/ai-bindings  项目 AI 队列（排序/开关/故障转移）
- POST   /projects/{id}/ai-bindings  从预设实例化（Key 落库加密）
- POST   /ai-providers/...            系统预设管理（ai_providers.py，仅管理员）

生效优先级：调用覆盖 > 项目队列 > 系统默认 > 环境变量（MOCKAPI_AI_*）。
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user, require_member

if TYPE_CHECKING:  # 仅供注解；运行时各函数内按需局部导入（避循环导入）
    from app.models.ai_conversation import AIConversation
from app.errors import AppError, ErrorCode
from app.models.ai_config import AIConfig
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.credentials import ApiKeyCipherFields
from app.services.ai_assist import (
    GenerationCancelled,
    assist,
    clear_progress,
    get_generation_status,
    resolve_ai_settings,
)
from app.services.secret_box import decrypt_secret, encrypt_secret

router = APIRouter()

logger = logging.getLogger(__name__)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(get_current_user)]
ProjectDep = Annotated[Project, Depends(require_member)]


class AIConfigRead(BaseModel):
    id: int
    scope: str
    project_id: int | None
    name: str
    base_url: str
    model: str
    timeout_s: int
    probe_mode: str = "auto"
    api_format: str = "openai_chat"
    proxy_url: str | None = None
    remark: str | None
    is_active: bool
    # 托管标记（有效 Key 计算，见 _effective_has_key）：
    # has_hosted_key 为统一字段；has_key 为过渡兼容（同值，待前端切流后移除）
    has_hosted_key: bool = False
    has_key: bool = True
    # 三级体系队列字段（0026；旧行 NULL/默认）
    provider_id: int | None = None
    priority: int | None = None
    is_enabled: bool = True
    # 授权模型（0030；旧行 False=快照语义）
    follow_preset: bool = False

    thinking_meta: dict[str, Any] | None = Field(None, description="思考模式探测结果")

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
    binding=指定队列行；system=系统默认；env=环境变量。"""

    kind: Literal["default", "binding", "system", "env"] = "default"
    binding_id: int | None = None


class TemplateAssistRequest(BaseModel):
    """模板助手请求：源切换走 source（default/binding/system/env）。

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
    attempts: int
    thinking_nodes: list[dict[str, Any]] = Field(default_factory=list, description="生成过程节点（每轮模板产物与错误）")
    warning: str | None = Field(None, description="源回落等非致命提示（可用性优先不抛错）")


# ---- 权限辅助 ----


async def _sql_source_override(
    session: AsyncSession, project_id: int,
    source: "AISourceSelect | None",
    user: Any | None = None,
) -> dict | None:
    """SQL 助手的 source → 内部临时代理：binding/system/env 统一经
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


def _own_has_key(enc: str | None) -> bool:
    """本行密文是否解出有效 Key（空标记 encrypt("") 解出空串视为无）。"""
    if not enc or not str(enc).strip():
        return False
    try:
        return bool(decrypt_secret(str(enc).strip()).strip())
    except ValueError:
        return False


async def _effective_has_key(session: AsyncSession, cfg: AIConfig) -> bool:
    """队列行有效 Key 标记（G2）：活引用 + 预设托管 Key 解密非空 → True；
    否则看本行解密非空；空标记/解密失败视为无。"""
    if getattr(cfg, "follow_preset", False) and getattr(cfg, "provider_id", None):
        from app.models.ai_provider import AIProvider

        prov = (await session.execute(
            select(AIProvider).where(AIProvider.id == cfg.provider_id)
        )).scalar_one_or_none()
        if prov is not None:
            if _own_has_key(getattr(prov, "api_key_enc", None)):
                return True
            return _own_has_key(cfg.api_key_enc)
    return _own_has_key(cfg.api_key_enc)


def _read(cfg: AIConfig, has_key: bool = True) -> AIConfigRead:
    return AIConfigRead(
        id=cfg.id,
        scope=cfg.scope,
        project_id=cfg.project_id,
        name=cfg.name,
        base_url=cfg.base_url,
        model=cfg.model,
        timeout_s=cfg.timeout_s,
        probe_mode=cfg.probe_mode or "auto",
        api_format=getattr(cfg, "api_format", None) or "openai_chat",
        proxy_url=getattr(cfg, "proxy_url", None),
        remark=cfg.remark,
        is_active=cfg.is_active,
        has_hosted_key=has_key,
        has_key=has_key,
        thinking_meta=cfg.thinking_meta,
        provider_id=getattr(cfg, "provider_id", None),
        priority=getattr(cfg, "priority", None),
        is_enabled=getattr(cfg, "is_enabled", True),
    )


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
    return [_read(c, await _effective_has_key(session, c)) for c in rows]


# ---- 项目 AI 队列（三级体系 Phase 3） ----


class AIBindingPayload(ApiKeyCipherFields, BaseModel):
    """从系统预设实例化队列行：provider_id 必填，Key 缺省必填（落库加密）。

    托管预设（预设 api_key_enc 非空）+ 活引用时 Key 可免填（跟随系统 Key）。
    """
    provider_id: int | None = Field(None, description="引用的系统预设；NULL=独立配置")
    name: str = Field(..., min_length=1, max_length=100)
    base_url: str | None = Field(None, max_length=500, description="缺省继承预设")
    api_key: str | None = Field(None, description="仅写入；任何接口不回显；托管活引用可免填")
    model: str | None = Field(None, max_length=100, description="缺省继承预设")
    timeout_s: int | None = Field(None, ge=5, le=300, description="缺省继承预设")
    proxy_url: str | None = Field(None, max_length=500)
    priority: int = 0
    is_enabled: bool = True
    remark: str | None = Field(None, max_length=500)
    # Q2 默认跟随：None=有预设引用即跟随；显式传 False 建快照行
    follow_preset: bool | None = Field(None, description="活引用开关；缺省按 Q2 自动")
    # 独立配置（无 provider）时的协议/探测方式；有 provider 则继承预设
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] = "openai_chat"
    probe_mode: Literal["auto", "models", "chat"] = "auto"


class AIBindingUpdate(ApiKeyCipherFields, BaseModel):
    """更新队列行：Key 仅断开转独立时可写（一次 update 同时翻
    follow_preset=false 并写入本行 Key，RSA 密文或明文均可，落库前加密）；
    非断开场景传 Key 一律 400；快照行轮换走"复制"新建（旧 Key 永不复制）。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=100)
    base_url: str | None = Field(None, min_length=1, max_length=500)
    model: str | None = Field(None, min_length=1, max_length=100)
    timeout_s: int | None = Field(None, ge=5, le=300)
    proxy_url: str | None = Field(None, max_length=500)
    priority: int | None = None
    is_enabled: bool | None = None
    remark: str | None = Field(None, max_length=500)
    thinking_meta: dict[str, Any] | None = Field(None, description="思考模式探测/开关状态")
    follow_preset: bool | None = Field(None, description="活引用开关；切 False 脱离跟随转快照")
    api_key: str | None = Field(None, max_length=2000,
                                description="仅断开转独立时写入；其它场景传则 400")
    # 协议/探测方式：创建时必填，更新时缺省不动（None=不变更）
    api_format: Literal["openai_chat", "anthropic", "openai_responses"] | None = Field(
        None, description="协议类型；缺省不动")
    probe_mode: Literal["auto", "models", "chat"] | None = Field(
        None, description="连通探测方式；缺省不动")


def _read_binding(cfg: AIConfig, has_key: bool = True) -> AIConfigRead:
    r = _read(cfg, has_key)
    r.provider_id = getattr(cfg, "provider_id", None)
    r.priority = getattr(cfg, "priority", None)
    r.is_enabled = getattr(cfg, "is_enabled", True)
    r.follow_preset = getattr(cfg, "follow_preset", False)
    return r


async def _get_binding(session: AsyncSession, project_id: int, binding_id: int) -> AIConfig:
    """取本项目的队列行；跨项目按 NOT_FOUND 处理（防 project_id 篡改越权）。"""
    cfg = (
        await session.execute(
            select(AIConfig).where(
                AIConfig.id == binding_id,
                AIConfig.scope == "project",
                AIConfig.project_id == project_id,
            )
        )
    ).scalar_one_or_none()
    if cfg is None:
        raise AppError(ErrorCode.NOT_FOUND, f"项目 AI 配置 {binding_id} 不存在")
    return cfg


# 系统跟随行只读（项目侧）：provider 非空且跟随为真；内容锁定，用量保留
FOLLOW_READONLY_MSG = "系统跟随行只读，请联系管理员"


def _is_follow_row(cfg: AIConfig) -> bool:
    return getattr(cfg, "provider_id", None) is not None and bool(
        getattr(cfg, "follow_preset", False)
    )


@router.get("/projects/{project_id}/ai-bindings", response_model=list[AIConfigRead])
async def list_ai_bindings(session: SessionDep, project: ProjectDep):
    """项目 AI 队列（按 priority 排序，Key 不回显）。"""
    rows = (await session.execute(
        select(AIConfig)
        .where(AIConfig.scope == "project", AIConfig.project_id == project.id)
        .order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()
    return [_read_binding(c, await _effective_has_key(session, c)) for c in rows]


@router.post("/projects/{project_id}/ai-bindings", response_model=AIConfigRead,
             status_code=201)
async def create_ai_binding(session: SessionDep, project: ProjectDep,
                            payload: AIBindingPayload):
    """从预设实例化（或独立新建）：Key 落库加密；未填字段继承预设。

    授权模型（Q1）：provider_id 非空时必须有有效授权（启用且授权启用），
    否则 403。新建默认跟随预设（Q2，follow_preset=True）。
    托管预设（预设存 Key）+ 活引用时 Key 可免填（跟随系统 Key）；
    纯模板预设与独立配置仍须填写 Key。
    """
    from app.models.ai_provider import AIProvider
    from app.models.preset_grant import AIProviderGrant
    from app.services.system_settings import parse_proxy_url

    prov = None
    if payload.provider_id is not None:
        prov = (await session.execute(
            select(AIProvider).where(AIProvider.id == payload.provider_id)
        )).scalar_one_or_none()
        if prov is None:
            raise AppError(ErrorCode.NOT_FOUND,
                           f"AI 供应商预设 {payload.provider_id} 不存在")
        grant = (await session.execute(
            select(AIProviderGrant).where(
                AIProviderGrant.provider_id == prov.id,
                AIProviderGrant.project_id == project.id,
                AIProviderGrant.is_enabled.is_(True),
            )
        )).scalar_one_or_none()
        if grant is None or not prov.is_enabled:
            raise AppError(
                ErrorCode.FORBIDDEN,
                f"项目未被授权使用预设「{prov.name}」（或预设已禁用），"
                "请联系管理员授权",
            )
    base_url = (payload.base_url or "").strip() or (prov.base_url if prov else "")
    if not base_url:
        raise AppError(ErrorCode.BAD_REQUEST, "AI 服务地址不能为空（或全空白）")
    try:
        proxy = parse_proxy_url(payload.proxy_url, "出口代理") or None
    except ValueError as e:
        raise AppError(ErrorCode.BAD_REQUEST, str(e))
    api_key = (payload.api_key or "").strip()
    prov_hosted = bool(
        prov is not None and _own_has_key(getattr(prov, "api_key_enc", None))
    )
    follow = (payload.follow_preset
              if payload.follow_preset is not None
              else prov is not None)
    if not api_key and not (prov_hosted and follow):
        raise AppError(ErrorCode.BAD_REQUEST, "API Key 不能为空（托管预设活引用可免填）")
    cfg = AIConfig(
        scope="project", project_id=project.id,
        provider_id=prov.id if prov else None,
        name=payload.name, base_url=base_url,
        # 托管免填行存空标记（解密从不走本行，_effective_row_key 只认预设 Key；
        # 若日后切快照须重新填写 Key）
        api_key_enc=encrypt_secret(api_key) if api_key else encrypt_secret(""),
        model=payload.model or (prov.model if prov else ""),
        timeout_s=payload.timeout_s or (prov.default_timeout_s if prov else 60),
        api_format=prov.api_format if prov else payload.api_format,
        probe_mode=payload.probe_mode,
        proxy_url=proxy or (prov.default_proxy_url if prov else None),
        priority=payload.priority, is_enabled=payload.is_enabled,
        # Q2 默认跟随：有预设引用即活引用（用户可手动切快照）
        follow_preset=follow,
        remark=payload.remark,
    )
    if not cfg.model:
        raise AppError(ErrorCode.BAD_REQUEST, "模型名不能为空（预设未带模型时须填写）")
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    return _read_binding(cfg, await _effective_has_key(session, cfg))


@router.put("/projects/{project_id}/ai-bindings/{binding_id}",
            response_model=AIConfigRead)
async def update_ai_binding(session: SessionDep, project: ProjectDep,
                            binding_id: int, payload: AIBindingUpdate):
    """更新队列行：Key 仅断开转独立时可写（同请求须带 follow_preset=false，
    落库加密；空 Key 400）；非断开场景传 Key 一律 400；快照轮换走复制新建。

    系统跟随行（provider 非空且跟随为真）项目侧只读：仅允许 is_enabled，
    其它字段出现一律 400（用量保留：启用与默认可在项目侧调整）。"""
    cfg = await _get_binding(session, project.id, binding_id)
    data = payload.model_dump(exclude_unset=True)
    if _is_follow_row(cfg):
        if any(k != "is_enabled" for k in data):
            raise AppError(ErrorCode.BAD_REQUEST, FOLLOW_READONLY_MSG)
    # 协议/探测方式：显式 null 视为未传（缺省不动），否则 None 落库撞 NOT NULL → 500
    for _k in ("api_format", "probe_mode"):
        if _k in data and data[_k] is None:
            data.pop(_k)
    # Key 写口检测：明文或密文通道任一出现非空即视为尝试
    # （显式 null 视为未传，与预设更新"缺省不动"口径一致）
    _api_raw = data.get("api_key")
    _cipher_raw = data.get("api_key_cipher")
    has_key_input = (_api_raw is not None) or (
        _cipher_raw is not None and str(_cipher_raw).strip() != ""
    )
    if has_key_input:
        # 非断开场景一律 400：同请求必须显式翻 follow_preset=false
        if data.get("follow_preset") is not False:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "API Key 仅支持断开转独立时写入（须同时传 follow_preset=false）；"
                "独立配置轮换请复制新建",
            )
        # 仅允许活引用行断开（翻转语义）：快照行/独立行再传 Key 视为轮换，走复制
        if not getattr(cfg, "follow_preset", False):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "该行已是独立配置：API Key 仅支持断开转独立时写入一次，"
                "轮换请复制新建",
            )
        raw = str(_api_raw or "").strip()
        if not raw:
            raise AppError(ErrorCode.BAD_REQUEST, "API Key 不能为空（或全空白）")
        cfg.api_key_enc = encrypt_secret(raw)
        data.pop("api_key", None)
        data.pop("api_key_cipher", None)
        data.pop("key_id", None)
    else:
        # 显式 null/缺省：丢弃密文通道残留，不落库
        data.pop("api_key", None)
        data.pop("api_key_cipher", None)
        data.pop("key_id", None)
        # 断开翻转守卫：托管免填行（本行空标记）切快照必须带 Key，否则成坏行
        if data.get("follow_preset") is False and getattr(cfg, "follow_preset", False):
            if not _own_has_key(cfg.api_key_enc):
                from app.models.ai_provider import AIProvider

                prov = None
                if getattr(cfg, "provider_id", None):
                    prov = (await session.execute(
                        select(AIProvider).where(
                            AIProvider.id == cfg.provider_id)
                    )).scalar_one_or_none()
                if prov is not None and _own_has_key(
                        getattr(prov, "api_key_enc", None)):
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        "断开转独立需提供本行自用 Key（托管行本行无 Key）",
                    )
    if "base_url" in data and (
        data["base_url"] is None or not str(data["base_url"]).strip()
    ):
        raise AppError(ErrorCode.BAD_REQUEST, "AI 服务地址不能为空（或全空白）")
    if "proxy_url" in data:
        from app.services.system_settings import parse_proxy_url

        try:
            data["proxy_url"] = parse_proxy_url(data["proxy_url"], "出口代理") or None
        except ValueError as e:
            raise AppError(ErrorCode.BAD_REQUEST, str(e))
    for k, v in data.items():
        setattr(cfg, k, v)
    await session.commit()
    await session.refresh(cfg)
    return _read_binding(cfg, await _effective_has_key(session, cfg))


@router.delete("/projects/{project_id}/ai-bindings/{binding_id}", status_code=204)
async def delete_ai_binding(session: SessionDep, project: ProjectDep, binding_id: int):
    cfg = await _get_binding(session, project.id, binding_id)
    if _is_follow_row(cfg):
        raise AppError(ErrorCode.BAD_REQUEST, FOLLOW_READONLY_MSG)
    await session.delete(cfg)
    await session.commit()


@router.post("/projects/{project_id}/ai-bindings/{binding_id}/test")
async def test_ai_binding(session: SessionDep, project: ProjectDep,
                          binding_id: int) -> dict[str, Any]:
    """测试队列行的连通性（与旧 test-connectivity 同口径）。

    托管活引用行（follow + 预设托管 Key 非空）直接 403：Key 归系统托管，
    不支持按行单独探测（防托管 Key 被探测行为旁路消耗/越权试探）。
    """
    from app.services.ai_assist import (
        _effective_proxy_url, _provider_hosted, test_connectivity,
    )
    from app.services.secret_box import decrypt_secret as _dec

    cfg = await _get_binding(session, project.id, binding_id)
    if getattr(cfg, "follow_preset", False) and getattr(cfg, "provider_id", None):
        from app.models.ai_provider import AIProvider

        prov = (await session.execute(
            select(AIProvider).where(AIProvider.id == cfg.provider_id)
        )).scalar_one_or_none()
        if prov is not None and _provider_hosted(prov):
            raise AppError(
                ErrorCode.FORBIDDEN,
                f"配置「{cfg.name}」跟随系统预设的托管 Key，不支持单独连通测试",
            )
    try:
        api_key = _dec(cfg.api_key_enc)
    except ValueError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 配置「{cfg.name}」密文无效（加密密钥已变更？），请重新保存 API Key",
        )
    proxy = await _effective_proxy_url(session, getattr(cfg, "proxy_url", None))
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
    session: SessionDep, project: ProjectDep, kind: str | None = None
):
    """本项目的 AI 会话列表（历史记录，便于继续使用）。"""
    from app.models.ai_conversation import AIConversation

    stmt = select(AIConversation).where(AIConversation.project_id == project.id)
    if kind in ("template", "sql"):
        stmt = stmt.where(AIConversation.kind == kind)
    rows = (
        await session.execute(stmt.order_by(AIConversation.updated_at.desc()).limit(50))
    ).scalars().all()
    return [
        {
            "id": c.id,
            "kind": c.kind,
            "title": c.title,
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
        raise AppError(ErrorCode.NOT_FOUND, "AI 会话不存在")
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
    session: SessionDep, project: ProjectDep, conversation_id: int
):
    """删除会话（项目级路径 + 归属校验，防跨项目越权删除）。"""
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
        raise AppError(ErrorCode.NOT_FOUND, "AI 会话不存在")
    await session.delete(conv)
    await session.commit()


@router.post("/ai-configs/{cfg_id}/probe-thinking")
async def probe_thinking_endpoint(
    cfg_id: int,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """手动探测某配置的思考开关支持（首次使用时也会自动触发）。"""
    cfg = await session.get(AIConfig, cfg_id)
    if cfg is None:
        raise AppError(ErrorCode.NOT_FOUND, "AI 配置不存在")
    # 越权修复（2026-09-13）：此前任意登录用户可探测任意配置；现与连通测试同口径
    if not await _can_manage(session, user, cfg):
        raise AppError(ErrorCode.FORBIDDEN, "没有探测该 AI 配置的权限")
    from app.services.secret_box import decrypt_secret
    from app.services.thinking_probe import probe_thinking

    try:
        key = decrypt_secret(cfg.api_key_enc)
    except ValueError:
        raise AppError(ErrorCode.BAD_REQUEST, "API Key 密文无效，请重新保存")
    if not key.strip():
        raise AppError(ErrorCode.BAD_REQUEST, "API Key 不能为空（或全空白）")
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


@router.get("/projects/{project_id}/ai/sources")
async def ai_sources(session: SessionDep, project: ProjectDep, user: UserDep) -> dict[str, Any]:
    """助手源切换器数据：默认位 + 队列行 + 系统默认 + env（各带可用性）。"""
    from app.services.ai_assist import list_ai_sources

    return await list_ai_sources(session, project.id, user)


@router.post(
    "/projects/{project_id}/ai/template-assist", response_model=TemplateAssistResult
)
async def template_assist(
    request: Request,
    session: SessionDep, project: ProjectDep, user: UserDep, payload: TemplateAssistRequest
) -> TemplateAssistResult:
    """会话式模板生成：带 conversation_id 则装载历史（继续修复），否则新建会话。

    AI 源只走 source 切换器（default/binding/system/env）：非 default 经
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
            ui_lang=payload.ui_lang,
            override=override,
            user=user,
        )
        if src_warning:
            result["warning"] = (
                (result.get("warning") + "；" if result.get("warning") else "")
                + src_warning
            )
    except GenerationCancelled:
        # 用户点了停止：会话落"已停止"标记，不悬挂生成中状态；
        # 已产生的轮次节点随结果返回（思考过程折叠栏可见）
        key = f"{project.id}:{conv.id}"
        nodes = (get_generation_status(key) or {}).get("nodes", [])
        clear_progress(key)
        await _append_messages(
            session,
            conv,
            {"explain": "", "render_ok": False, "error": "已停止生成", "attempts": 0,
             "thinking_nodes": nodes},
        )
        await session.commit()
        return TemplateAssistResult(
            conversation_id=conv.id, template="", explain="",
            syntax_notes=[], render_ok=False, sample_output=None,
            error="已停止生成", attempts=0, thinking_nodes=nodes,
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


@router.post(
    "/projects/{project_id}/ai/sql-assist", response_model=SqlAssistResult
)
async def sql_assist(
    session: SessionDep, project: ProjectDep, user: UserDep, payload: SqlAssistRequest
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
        raise AppError(ErrorCode.NOT_FOUND, f"数据源 {payload.datasource_id} 不存在")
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
        conv = AIConversation(project_id=project.id, kind="sql", title=payload.intent[:50])
        session.add(conv)
        await session.flush()
    await _append_messages(session, conv, result)
    return SqlAssistResult(conversation_id=conv.id, **result)
