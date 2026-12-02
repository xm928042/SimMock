"""项目内 AI 状态与会话管理。

统一 AI 助手入口（``app/routers/ai_assistant.py`` 的 ``/ai/assistant/stream``）
接手了模板 / SQL 生成；本路由只保留配置解析、会话历史、用量与进度等周边接口。
两级化：项目级 AI 配置、项目默认指针、项目授权已删除。
配置解析见 app.services.ai_assist.resolve_ai_settings：
会话 pin > 个人默认/最新个人 > 系统默认/最新可用系统 > 未配置（无环境变量兜底）。
本路由保留项目路径，是因为会话仍归属项目；配置本身不再属于项目。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    get_current_user,
    require_member,
    require_member_strict,
)

from app.errors import AppError, ErrorCode
from app.log_safe import redacted_excerpt
from app.models.ai_config import AIConfig
from app.models.project import Project
from app.models.user import User
from app.services.ai_assist import resolve_ai_settings
from app.services.ai_chain_cleanup import purge_ai_conversations
from app.services.ai_usage import usage_summary

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(get_current_user)]
ProjectDep = Annotated[Project, Depends(require_member)]
# 写/花钱守卫：公开项目访客（viewer/匿名）不可创建配置、跑 AI、改会话
ProjectWriteDep = Annotated[Project, Depends(require_member_strict)]


class CurrentAIConfig(BaseModel):
    enabled: bool
    source: str = ""
    name: str = ""
    model: str = ""
    base_url: str = ""
    # 当前生效配置 id（抽屉下拉选中用；None=未配置）
    config_id: int | None = None
    # 兼容旧前端字段，值与 config_id 相同
    binding_id: int | None = None


def _current_config_payload(settings, name: str, user) -> CurrentAIConfig:
    """当前生效配置视图。

    系统配置的 base_url 可能是管理员自托管的内网地址：对非管理员隐藏，
    只回显名称/模型/whether enabled（系统配置详情本就仅管理员可见）。
    """
    base_url = settings.base_url
    if settings.source == "system" and not bool(getattr(user, "is_admin", False)):
        base_url = ""
    return CurrentAIConfig(
        enabled=True,
        source=settings.source,
        name=name,
        model=settings.model,
        base_url=base_url,
        config_id=settings.ai_config_id,
        binding_id=settings.ai_config_id,
    )


class AISourceSelect(BaseModel):
    """助手配置选择：default=自动解析；config=指定个人/可访问系统配置。

        两级化后不再接受旧 kind（binding/env/system）与 binding_id：
        它们指向的绑定模型已删除，静默兼容只会把「选择已失效」伪装成「解析正常」。
    """

    kind: Literal["default", "config"] = "default"
    config_id: int | None = None

    @model_validator(mode="after")
    def _config_requires_id(self):
        if self.kind == "config" and self.config_id is None:
            raise ValueError("kind=config 时必须提供 config_id")
        return self




# ---- 权限辅助 ----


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
    return _current_config_payload(settings, name, user)


# ---- AI 助手（保持项目级路径，改为从数据银行解析配置；支持会话历史） ----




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
                "render_state": meta.get("render_state"),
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
    （simmock_schema.sql 零外键）没有 DB 兜底 —— 必须显式先删消息，否则删会话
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
    # 0075：个人配置只有本人可探测；系统配置只有管理员可探测。
    allowed = (
        cfg.scope == "personal" and cfg.owner_user_id == user.id
    ) or (cfg.scope == "system" and bool(user.is_admin))
    if not allowed:
        # 统一 404（与「不存在」同一文案）：403 会泄露「这个 id 是别人的配置」
        raise AppError(
            ErrorCode.NOT_FOUND,
            "AI 配置不存在",
            key="errors.ai.configNotFound",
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
            cfg.base_url, key, cfg.model,
            getattr(cfg, "api_format", None) or "openai_chat",
            public_only=False,
        )
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001 —— 探测永不影响主流程
        result = {
            "supported": False,
            "format": None,
            "probed_error": redacted_excerpt(str(e), limit=300),
        }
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
    return _current_config_payload(settings, name, user)


@router.get("/projects/{project_id}/ai/usage")
async def ai_usage(
    session: SessionDep, project: ProjectDep, days: int = 30
) -> dict[str, Any]:
    """项目 AI 用量：按模型聚合 token 与成本，默认最近 30 天。"""
    days = max(1, min(int(days), 365))
    return await usage_summary(session, project.id, days=days)


@router.get("/projects/{project_id}/ai/sources")
async def ai_sources(session: SessionDep, project: ProjectDep, user: UserDep) -> dict[str, Any]:
    """助手配置选择器：本人个人配置 + 当前可用系统配置（只含可解析行）。"""
    from app.services.ai_assist import list_ai_sources

    return await list_ai_sources(session, project.id, user)
