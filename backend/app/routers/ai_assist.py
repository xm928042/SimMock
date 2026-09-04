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

from typing import Annotated, Any, Literal, TYPE_CHECKING

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, update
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

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(get_current_user)]
ProjectDep = Annotated[Project, Depends(require_member)]


class AIConfigPayload(ApiKeyCipherFields, BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    scope: Literal["public", "project"] = "public"
    project_id: int | None = None
    base_url: str = Field(..., min_length=1, max_length=500)
    api_key: str = Field(..., min_length=1, description="仅写入；任何接口不回显；也接受 api_key_cipher 密文")
    model: str = Field(..., min_length=1, max_length=100)
    timeout_s: int = Field(60, ge=5, le=300)
    remark: str | None = Field(None, max_length=500)
    # 创建后立即激活（同维度内唯一）；默认 True 符合 CC-switch 心智
    activate: bool = True


class AIConfigUpdate(ApiKeyCipherFields, BaseModel):
    thinking_meta: dict[str, Any] | None = Field(None, description="思考模式探测/开关状态")
    name: str | None = Field(None, min_length=1, max_length=100)
    base_url: str | None = Field(None, min_length=1, max_length=500)
    api_key: str | None = Field(None, min_length=1, description="留空/缺省 = 不修改；也接受 api_key_cipher 密文")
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

    thinking_meta: dict[str, Any] | None = Field(None, description="思考模式探测结果")

class CurrentAIConfig(BaseModel):
    enabled: bool
    source: str = ""
    name: str = ""
    model: str = ""
    base_url: str = ""


class TemplateAssistRequest(BaseModel):
    intent: str = Field(..., min_length=1, max_length=4000, description="自然语言需求描述（或对上一轮的修复反馈）")
    mode: str = Field("json", description="json | text")
    context: dict[str, Any] | None = None
    current_template: str | None = Field(None, max_length=20_000)
    sample_vars: dict[str, Any] | None = None
    max_attempts: int = Field(3, ge=1, le=5)
    # 会话式：传入则装载历史并在本轮结束后追加消息（修复/调整场景）
    conversation_id: int | None = None
    ui_lang: str = Field('zh', description='界面语言 zh/en，AI 输出语言跟随')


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
        thinking_meta=cfg.thinking_meta,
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

    stripped_url = payload.base_url.strip()
    if not stripped_url:
        raise AppError(ErrorCode.BAD_REQUEST, "AI 服务地址不能为空（或全空白）")
    cfg = AIConfig(
        scope=payload.scope,
        project_id=payload.project_id if payload.scope == "project" else None,
        name=payload.name,
        base_url=stripped_url,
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
    if "base_url" in data and (
        data["base_url"] is None or not str(data["base_url"]).strip()
    ):
        # 显式 None 也拦截：str(None)=='None' 非空会绕过 strip 校验，
        # 落库 None 撞 nullable=False 列 → IntegrityError → 500
        raise AppError(ErrorCode.BAD_REQUEST, "AI 服务地址不能为空（或全空白）")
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
    if not await _can_manage(session, user, cfg):
        raise AppError(ErrorCode.FORBIDDEN, "没有测试该 AI 配置连通性的权限")
    try:
        api_key = decrypt_secret(cfg.api_key_enc)
    except ValueError:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"AI 配置「{cfg.name}」密文无效（加密密钥已变更？），请重新保存 API Key",
        )
    result = await test_connectivity(cfg.base_url, api_key, cfg.model)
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


@router.get(
    "/projects/{project_id}/ai/current-config", response_model=CurrentAIConfig
)
async def current_ai_config(
    session: SessionDep, project: ProjectDep
):
    """当前生效配置（masked）：数据银行解析结果；无任何配置则 enabled=false。"""
    settings = await resolve_ai_settings(session, project.id)
    if settings is None:
        return CurrentAIConfig(enabled=False, source="none")
    name = ""
    if settings.source in ("project_config", "public_config"):
        stmt = (
            select(AIConfig)
            .where(
                AIConfig.scope == settings.source.replace("_config", ""),
                AIConfig.is_active.is_(True),
            )
            .order_by(AIConfig.id)
            .limit(1)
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
    _user: UserDep,
) -> dict[str, Any]:
    """手动探测某配置的思考开关支持（首次使用时也会自动触发）。"""
    cfg = await session.get(AIConfig, cfg_id)
    if cfg is None:
        raise AppError(ErrorCode.NOT_FOUND, "AI 配置不存在")
    from app.services.secret_box import decrypt_secret
    from app.services.thinking_probe import probe_thinking

    try:
        key = decrypt_secret(cfg.api_key_enc)
    except ValueError:
        raise AppError(ErrorCode.BAD_REQUEST, "API Key 密文无效，请重新保存")
    try:
        result = await probe_thinking(cfg.base_url, key, cfg.model)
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
async def ai_status(session: SessionDep, project: ProjectDep) -> CurrentAIConfig:
    """当前项目视角的生效 AI 配置（masked）。"""
    settings = await resolve_ai_settings(session, project.id)
    if settings is None:
        return CurrentAIConfig(enabled=False, source="none")
    name = ""
    if settings.source in ("project_config", "public_config"):
        stmt = (
            select(AIConfig)
            .where(
                AIConfig.scope == settings.source.replace("_config", ""),
                AIConfig.is_active.is_(True),
            )
            .order_by(AIConfig.id)
            .limit(1)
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
    request: Request,
    session: SessionDep, project: ProjectDep, payload: TemplateAssistRequest
) -> TemplateAssistResult:
    """会话式模板生成：带 conversation_id 则装载历史（继续修复），否则新建会话。"""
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
        msg = e.message if isinstance(e, AppError) else f"{type(e).__name__}: {e}"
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
    intent: str = Field(..., min_length=1, max_length=4000, description="想查什么（自然语言）")
    datasource_id: int = Field(..., description="数据银行数据源（用于读表结构 + 本地试运行）")
    max_attempts: int = Field(3, ge=1, le=5)
    conversation_id: int | None = None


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
    session: SessionDep, project: ProjectDep, payload: SqlAssistRequest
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
        session, ds, payload.intent, payload.max_attempts, history=history
    )
    if conv is None:
        conv = AIConversation(project_id=project.id, kind="sql", title=payload.intent[:50])
        session.add(conv)
        await session.flush()
    await _append_messages(session, conv, result)
    return SqlAssistResult(conversation_id=conv.id, **result)
