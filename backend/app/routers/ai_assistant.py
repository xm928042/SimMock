"""全局 AI 助手路由（不挂项目）。

前缀 ``/ai/assistant``，由 main.py 以 ``/api/v1`` 挂载。
P1 只有会话管理；能力路由与 SSE 在后续任务加入本文件。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user
from app.models.ai_config import AIConfig
from app.models.user import User
from app.services.ai_assist import resolve_ai_settings
from app.services.ai_assistant import conversations as conv_service
from app.services.ai_assistant.runner import run_assistant_turn

router = APIRouter(prefix="/ai/assistant", tags=["ai-assistant"])


class ConversationCreate(BaseModel):
    title: str | None = None


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    created_at: datetime
    updated_at: datetime


class AssistantStreamRequest(BaseModel):
    conversation_id: int | None = None
    # 不设上限：用户粘一段长文提问是常态，而 runner 的 text[:MESSAGE_LIMIT]
    # 与提示词的 USER_CONTENT_LIMIT 已经接得住。在这里 422 只会让用户看到
    # 一条通用错误（FastAPI 的 detail 是数组，前端读不出文案），草稿还没了。
    message: str = Field(min_length=1)
    locale: str = "zh-CN"
    context: dict[str, Any] = Field(default_factory=dict)


class AssistantConfigRead(BaseModel):
    configured: bool
    name: str | None = None
    model: str | None = None
    source: str | None = None


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    meta: dict | None = None
    created_at: datetime


@router.post(
    "/conversations", status_code=status.HTTP_201_CREATED,
    response_model=ConversationRead,
)
async def create_conversation(
    payload: ConversationCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    return await conv_service.create_global_conversation(
        session, user_id=current_user.id, title=payload.title or "",
    )


@router.get("/conversations", response_model=list[ConversationRead])
async def list_conversations(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    return await conv_service.list_global_conversations(
        session, user_id=current_user.id,
    )


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageRead],
)
async def list_messages(
    conversation_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    return await conv_service.list_messages(
        session, conversation_id=conversation_id, user_id=current_user.id,
    )


@router.get("/config", response_model=AssistantConfigRead)
async def get_assistant_config(
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """当前用户做「无项目动作」时会用到的配置（面板顶部展示）。"""
    settings = await resolve_ai_settings(session, None, user=current_user)
    if settings is None:
        return AssistantConfigRead(configured=False)
    name = None
    if settings.ai_config_id is not None:
        row = await session.get(AIConfig, settings.ai_config_id)
        name = row.name if row is not None else None
    return AssistantConfigRead(
        configured=True, name=name, model=settings.model, source=settings.source,
    )


@router.post("/stream")
async def assistant_stream(
    payload: AssistantStreamRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> StreamingResponse:
    """SSE：上游整段返回，本端点按 80 字符分块下发（与模板助手同一口径）。"""
    turn = await run_assistant_turn(
        session, current_user,
        conversation_id=payload.conversation_id,
        message=payload.message,
        locale=payload.locale,
        context=payload.context,
    )

    async def gen():
        yield "event: open\ndata: {}\n\n"
        for i in range(0, len(turn.answer), 80):
            chunk = turn.answer[i:i + 80]
            yield (
                "event: delta\ndata: "
                + json.dumps({"delta": chunk}, ensure_ascii=False)
                + "\n\n"
            )
            await asyncio.sleep(0)
        done = {
            "conversation_id": turn.conversation_id,
            "answer": turn.answer,
            "citations": turn.citations,
            "navigate": turn.navigate,
            "ai_config_id": turn.ai_config_id,
            "model": turn.model,
            "error": turn.error,
        }
        yield "event: done\ndata: " + json.dumps(done, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.delete(
    "/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_conversation(
    conversation_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    await conv_service.delete_global_conversation(
        session, conversation_id=conversation_id, user_id=current_user.id,
    )
