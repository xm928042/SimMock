"""全局助手会话的读写。

隔离规则（设计 D2/M8）：全局会话每人一条，任何按 id 的读取都必须同时
命中 ``scope='global'`` 与 ``user_id=当前用户``；不命中一律 404，
不区分「不存在」与「不属于你」，避免泄露会话存在性。
"""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.ai_conversation import AIConversation, AIMessage
from app.services.ai_chain_cleanup import purge_ai_conversations

MAX_TITLE_LEN = 200

_CONV_NOT_FOUND = "AI 会话不存在"


async def create_global_conversation(
    session: AsyncSession, *, user_id: int, title: str = "",
    selected_config_id: int | None = None,
) -> AIConversation:
    conv = AIConversation(
        project_id=None,
        user_id=user_id,
        scope="global",
        kind="assistant",
        title=(title or "").strip()[:MAX_TITLE_LEN],
        selected_config_id=selected_config_id,
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


async def list_global_conversations(
    session: AsyncSession, *, user_id: int, query: str = "", limit: int = 100,
) -> list[AIConversation]:
    stmt = select(AIConversation).where(
        AIConversation.scope == "global",
        AIConversation.user_id == user_id,
    )
    needle = (query or "").strip()[:120]
    if needle:
        like = f"%{needle}%"
        message_matches = select(AIMessage.conversation_id).where(
            AIMessage.content.ilike(like),
        )
        stmt = stmt.where(or_(
            AIConversation.title.ilike(like),
            AIConversation.id.in_(message_matches),
        ))
    rows = (await session.execute(
        stmt.order_by(AIConversation.updated_at.desc(), AIConversation.id.desc())
        .limit(max(1, min(limit, 100)))
    )).scalars().all()
    return list(rows)


async def get_owned_conversation(
    session: AsyncSession, *, conversation_id: int, user_id: int,
) -> AIConversation:
    conv = (await session.execute(
        select(AIConversation).where(
            AIConversation.id == conversation_id,
            AIConversation.scope == "global",
            AIConversation.user_id == user_id,
        )
    )).scalar_one_or_none()
    if conv is None:
        # key 必须是字符串字面量：i18n 守卫按 AST 扫常量，变量形式的键会被判不合规
        raise AppError(
            ErrorCode.NOT_FOUND, _CONV_NOT_FOUND,
            key="errors.ai.conversationNotFound",
        )
    return conv


async def list_messages(
    session: AsyncSession, *, conversation_id: int, user_id: int,
) -> list[AIMessage]:
    await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    rows = (await session.execute(
        select(AIMessage)
        .where(AIMessage.conversation_id == conversation_id)
        .order_by(AIMessage.id)
    )).scalars().all()
    return list(rows)



async def rename_global_conversation(
    session: AsyncSession, *, conversation_id: int, user_id: int, title: str,
) -> AIConversation:
    conv = await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    conv.title = (title or "").strip()[:MAX_TITLE_LEN]
    await session.commit()
    await session.refresh(conv)
    return conv

async def set_global_conversation_model(
    session: AsyncSession, *, conversation_id: int, user_id: int,
    selected_config_id: int | None,
) -> AIConversation:
    conv = await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    conv.selected_config_id = selected_config_id
    await session.commit()
    await session.refresh(conv)
    return conv


async def delete_global_conversation(
    session: AsyncSession, *, conversation_id: int, user_id: int,
) -> None:
    conv = await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    # 生产库零外键：消息/能力授权/动作归属都要显式清（共用原语，见
    # ai_chain_cleanup）。漏授权与动作归属会让删会话后留下孤儿行。
    await purge_ai_conversations(session, [conv.id])
    await session.commit()
