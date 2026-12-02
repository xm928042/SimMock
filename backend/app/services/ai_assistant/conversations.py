"""全局助手会话的读写。

隔离规则（设计 D2/M8）：全局会话每人一条，任何按 id 的读取都必须同时
命中 ``scope='global'`` 与 ``user_id=当前用户``；不命中一律 404，
不区分「不存在」与「不属于你」，避免泄露会话存在性。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_image import AIImage
from app.models.storage_object import StorageObject
from app.services.ai_chain_cleanup import purge_ai_conversations

MAX_TITLE_LEN = 200

# 消息生命周期：正文 / 动作卡 / 墓碑三态。kind 是**派生**值，
# 不新增数据库列——AIMessage 的 meta 是唯一真源，旧行（无 kind 键）按
# action 载荷与 role 回落，历史数据不需要迁移。
MESSAGE_KINDS = ("text", "action_card", "tombstone")
TOMBSTONE_STATUSES = ("completed", "cancelled")
# 墓碑行若本身没有正文（旧动作卡 answer=""），补一句终态文案，避免前端
# 渲染出一条无法辨认的空行。前端仍以 i18n 的 v2Status.* 为准。
_TOMBSTONE_FALLBACK_TEXT = {"completed": "已完成", "cancelled": "已取消"}

_CONV_NOT_FOUND = "AI 会话不存在"


def message_kind(meta: dict | None) -> str:
    """从 meta 派生消息三态。

    优先级：显式墓碑 > 动作卡（显式 kind 或 action 载荷）> 正文。
    墓碑必须压过残留的 action：删除动作卡时载荷刻意保留（resume 要恢复
    卡片），若先看 action 会把墓碑重新渲染成一张可点的旧卡。
    """
    if not isinstance(meta, dict):
        return "text"
    if meta.get("tombstone"):
        return "tombstone"
    if meta.get("kind") == "action_card":
        return "action_card"
    if isinstance(meta.get("action"), dict):
        return "action_card"
    return "text"


def _message_payload(row: AIMessage, images: list[dict] | None = None) -> dict:
    return {
        "id": row.id,
        "role": row.role,
        "content": row.content,
        "meta": row.meta,
        "kind": message_kind(row.meta),
        "created_at": row.created_at,
        "images": images or [],
    }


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
) -> list[dict]:
    """会话消息 + 用户消息附带的图片元数据。

        图片用**一次** ``IN`` 查询批量取（AIImage JOIN StorageObject），不做
        N+1；只给用户消息挂 ``images``，助手消息恒为 ``[]``。
    """
    await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    rows = (await session.execute(
        select(AIMessage)
        .where(AIMessage.conversation_id == conversation_id)
        .order_by(AIMessage.id)
    )).scalars().all()

    user_message_ids = [row.id for row in rows if row.role == "user"]
    images_by_message: dict[int, list[dict]] = {}
    if user_message_ids:
        now = datetime.now(timezone.utc)
        image_rows = (await session.execute(
            select(AIImage, StorageObject)
            .join(StorageObject, StorageObject.id == AIImage.object_id)
            .where(AIImage.message_id.in_(user_message_ids))
            .order_by(AIImage.id)
        )).all()
        for img, obj in image_rows:
            expires_at = img.expires_at
            if expires_at is not None and expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            images_by_message.setdefault(img.message_id, []).append({
                "id": img.id,
                "width": obj.width,
                "height": obj.height,
                "expired": bool(expires_at is not None and expires_at <= now),
            })

    return [
        _message_payload(row, images_by_message.get(row.id, []))
        for row in rows
    ]


async def _owned_message(
    session: AsyncSession, *, conversation_id: int, message_id: int,
) -> AIMessage:
    """按 id 取消息，且必须属于该会话（会话归属已由调用方校验）。"""
    row = (await session.execute(
        select(AIMessage).where(
            AIMessage.id == message_id,
            AIMessage.conversation_id == conversation_id,
        )
    )).scalar_one_or_none()
    if row is None:
        # 不区分「消息不存在」与「不属于该会话」：后者已经过了会话归属
        # 校验，这里按不存在处理也不会泄露跨会话消息的存在性。
        raise AppError(
            ErrorCode.NOT_FOUND, _CONV_NOT_FOUND,
            key="errors.ai.conversationNotFound",
        )
    return row


async def tombstone_message(
    session: AsyncSession, *, conversation_id: int, message_id: int,
    user_id: int, status: str = "cancelled",
) -> dict:
    """删除动作卡 = 转墓碑，而不是物理删消息。

        meta 里的 action 载荷**刻意保留**：resume 要把卡片恢复出来；同时
        workflow_task_id（task_id）与其它字段原样保留，前端据此仍能
        定位任务。墓碑只额外写入终态与 kind。
    """
    conv = await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    if status not in TOMBSTONE_STATUSES:
        status = "cancelled"
    row = await _owned_message(
        session, conversation_id=conversation_id, message_id=message_id,
    )
    meta = dict(row.meta) if isinstance(row.meta, dict) else {}
    meta["kind"] = "tombstone"
    meta["tombstone"] = True
    meta["tombstone_status"] = status
    row.meta = meta
    if not (row.content or "").strip():
        row.content = _TOMBSTONE_FALLBACK_TEXT[status]
    conv.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(row)
    return _message_payload(row)


async def resume_message(
    session: AsyncSession, *, conversation_id: int, message_id: int,
    user_id: int,
) -> dict:
    """从墓碑恢复消息；返回 ``{status, message_id}``，幂等且绝不重发。

        可恢复（cancelled）：摘掉墓碑标记，卡片载荷仍在，消息重新按 action_card
        呈现。已完成是终态，不恢复，只回报状态。
        关联了工作流任务时 status 取服务端任务状态（前端据此刷新卡片），这条
        路径只读任务表——不会调用任何回答/生成引擎，也就不会产生第二条用户
        消息。
    """
    conv = await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    row = await _owned_message(
        session, conversation_id=conversation_id, message_id=message_id,
    )
    meta = dict(row.meta) if isinstance(row.meta, dict) else {}
    if meta.get("tombstone"):
        if meta.get("tombstone_status") == "completed":
            status = "completed"
        else:
            meta.pop("tombstone", None)
            meta.pop("tombstone_status", None)
            meta["kind"] = "action_card"
            row.meta = meta
            conv.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            status = "resumed"
    else:
        status = message_kind(meta)

    task_id = meta.get("workflow_task_id")
    if type(task_id) is int:
        from app.models.ai_workflow import AIWorkflowTask

        task = await session.get(AIWorkflowTask, task_id)
        if task is not None:
            status = task.status
    return {"status": status, "message_id": row.id}


async def rename_global_conversation(
    session: AsyncSession, *, conversation_id: int, user_id: int, title: str,
) -> AIConversation:
    conv = await get_owned_conversation(
        session, conversation_id=conversation_id, user_id=user_id,
    )
    # 请求模型只保证 len>=1；全空白标题 strip 后为空，列表里会变成一行
    # 没有名字的会话，用户再也无法从历史里辨认它。
    clean = (title or "").strip()[:MAX_TITLE_LEN]
    if not clean:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "会话标题不能为空",
            key="errors.ai.conversationTitleRequired",
        )
    conv.title = clean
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
