"""全局 AI 助手路由（不挂项目）。

前缀 ``/ai/assistant``，由 main.py 以 ``/api/v1`` 挂载。
P1 只有会话管理；能力路由与 SSE 在后续任务加入本文件。
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user
from app.models.user import User
from app.services.ai_assistant import conversations as conv_service

router = APIRouter(prefix="/ai/assistant", tags=["ai-assistant"])


class ConversationCreate(BaseModel):
    title: str | None = None


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    created_at: datetime
    updated_at: datetime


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
