"""AI 链路的「零外键」显式级联原语。

模型上的 ``ondelete=`` 只在**有外键**的库（alembic 迁移建的）生效；
``mockapi_schema.sql`` 建的生产库零外键，DB 不会替我们删/置空。删会话、
删用户、删项目、删操作资产五条路径共用这里的实现，避免各写一份后漂移
（第三轮审计 P1-1/P2-4：删会话与删用户两条路径都漏了授权与动作归属键）。

约定：``conv_ids`` 一律传**已物化**的 ``list[int]``。MySQL 不允许
``DELETE FROM t WHERE id IN (SELECT id FROM t ...)``（1093），调用方先查
id 列表再传进来。
"""
from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIConversation, AIMessage


async def purge_ai_conversations(
    session: AsyncSession, conv_ids: list[int]
) -> None:
    """清掉这批会话的全部从属行，最后删会话本身。

    顺序：消息 → 能力授权 → 动作归属置空 → 会话。
    ``AIAction.conversation_id`` 是 SET NULL 语义（审计行要比会话活得久），
    不能跟着删；其余两张是 CASCADE 语义。
    """
    if not conv_ids:
        return
    await session.execute(
        delete(AIMessage).where(AIMessage.conversation_id.in_(conv_ids))
    )
    await session.execute(
        delete(AICapabilityGrant).where(
            AICapabilityGrant.conversation_id.in_(conv_ids)
        )
    )
    await session.execute(
        update(AIAction)
        .where(AIAction.conversation_id.in_(conv_ids))
        .values(conversation_id=None)
    )
    await session.execute(
        delete(AIConversation).where(AIConversation.id.in_(conv_ids))
    )


async def purge_user_ai_chain(session: AsyncSession, user_id: int) -> None:
    """删用户：授权与动作按 ``user_id`` 删（模型 CASCADE），会话按用户清。

    动作行先删：它们对用户是 CASCADE，与有外键库的语义一致；留着会指向
    不存在的用户（审计行里的操作者必须可追溯，删号即删行）。
    """
    await session.execute(
        delete(AICapabilityGrant).where(AICapabilityGrant.user_id == user_id)
    )
    await session.execute(
        delete(AIAction).where(AIAction.user_id == user_id)
    )
    conv_ids = list((await session.execute(
        select(AIConversation.id).where(AIConversation.user_id == user_id)
    )).scalars().all())
    await purge_ai_conversations(session, conv_ids)


async def detach_ai_actions_for_projects(
    session: AsyncSession, project_ids: list[int]
) -> None:
    """把指向这些项目/其会话的 AI 审计行归属键置空。

    0071 的 SET NULL 只覆盖有外键的部署；零外键库（以及只建了部分外键的
    半失败库）必须显式 update。**必须在项目行被删之前调用**：有外键的库里
    删 Project 会立刻级联删掉会话，之后再按会话子查询就找不到 id 了
    （第三轮审计 P2-1）。
    """
    if not project_ids:
        return
    conv_ids = list((await session.execute(
        select(AIConversation.id).where(
            AIConversation.project_id.in_(project_ids)
        )
    )).scalars().all())
    await session.execute(
        update(AIAction)
        .where(AIAction.project_id.in_(project_ids))
        .values(project_id=None)
    )
    if conv_ids:
        await session.execute(
            update(AIAction)
            .where(AIAction.conversation_id.in_(conv_ids))
            .values(conversation_id=None)
        )
