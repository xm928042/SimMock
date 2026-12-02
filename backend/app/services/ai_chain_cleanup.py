"""AI 链路的「零外键」显式级联原语。

模型上的 ``ondelete=`` 仅用于 ORM 层元数据声明与测试环境；
``simmock_schema.sql`` 建的生产库零外键，DB 不会替我们删/置空。删会话、
删用户、删项目、删操作资产五条路径共用这里的实现，避免各写一份后漂移

约定：``conv_ids`` 一律传**已物化**的 ``list[int]``。MySQL 不允许
``DELETE FROM t WHERE id IN (SELECT id FROM t ...)``（1093），调用方先查
id 列表再传进来。
"""
from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_config import AIConfig
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_config_user_pref import AIConfigUserPref
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_image import AIImage
from app.models.ai_usage import AIUsage
from app.models.user_ai_permissions import UserAIPermission
from app.services.ai_image_cleanup import purge_image_rows, queue_image_rows_for_purge


async def purge_ai_conversations(
    session: AsyncSession, conv_ids: list[int],
    *, defer_image_purge: bool = False,
) -> list[AIImage]:
    """清掉这批会话的全部从属行，最后删会话本身。

        顺序：图片（或 ``defer_image_purge=True`` 时先物化锁定并由调用方在关系删除
        完成后再清字节/提交）→ 消息 → 能力授权 → 动作归属置空 → 会话。
        ``AIAction.conversation_id`` 是 SET NULL 语义，
        不能跟着删；其余两张是 CASCADE 语义。图片清理走共用原语
        ``purge_image_rows``，避免会话与用户两条路径各写一份后漂移。
    """
    if not conv_ids:
        return []
    image_rows = list((await session.execute(
        select(AIImage)
        .where(AIImage.conversation_id.in_(conv_ids))
        # 当前读：项目删除方等 Project X 期间提交的图片行，旧快照会漏掉，
        # 随后删会话就把它变成零外键库里的孤儿。
        .order_by(AIImage.id.asc())
        .with_for_update()
    )).scalars().all())
    if not defer_image_purge:
        if getattr(session, "_supports_post_commit_purge", False):
            await queue_image_rows_for_purge(session, image_rows)
        else:
            await purge_image_rows(session, image_rows, purge_object_rows=True)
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
    return image_rows


async def purge_user_ai_chain(session: AsyncSession, user_id: int) -> None:
    """    两级化补充：
        删号即删个人配置；先把用量/会话里的配置引用置空。
        该用户授出的个人授权保留，``granted_by`` 置 NULL（删管理员不集体失权）。
        用户级 AI 操作权限行按 ``user_id`` 删（0084 用户资产，零外键库显式清）。
        动作行先删：它们对用户是 CASCADE，与有外键库的语义一致。
        图片先按 ``AIImage.user_id`` 物化并走共用原语清理，覆盖未绑定会话的
          图片；随后会话级联再处理绑定态图片（已被删的行不会重复处理）。
    """
    image_rows = list((await session.execute(
        select(AIImage)
        .where(AIImage.user_id == user_id)
        .order_by(AIImage.id.asc())
        .with_for_update()
    )).scalars().all())
    if getattr(session, "_supports_post_commit_purge", False):
        await queue_image_rows_for_purge(session, image_rows)
    else:
        await purge_image_rows(session, image_rows, purge_object_rows=True)
    await session.execute(
        delete(AICapabilityGrant).where(AICapabilityGrant.user_id == user_id)
    )
    await session.execute(
        delete(AIAction).where(AIAction.user_id == user_id)
    )
    # 用户级 AI 操作权限（0084）是用户资产：删号即删行；生产库零外键必须显式清。
    await session.execute(
        delete(UserAIPermission).where(UserAIPermission.user_id == user_id)
    )
    # 个人配置是用户资产：删号即删配置；先断开用量/会话的历史引用。
    personal_ids = list((await session.execute(
        select(AIConfig.id).where(
            AIConfig.scope == "personal",
            AIConfig.owner_user_id == user_id,
        )
    )).scalars().all())
    if personal_ids:
        await session.execute(
            update(AIUsage)
            .where(AIUsage.ai_config_id.in_(personal_ids))
            .values(ai_config_id=None)
        )
        # AIMessage.ai_config_id 是 SET NULL 语义（零外键库要手工置空）；
        # AIConversation.selected_config_id 是 pin，刻意保留失效态让用户重选。
        await session.execute(
            update(AIMessage)
            .where(AIMessage.ai_config_id.in_(personal_ids))
            .values(ai_config_id=None)
        )
        await session.execute(
            delete(AIConfig).where(AIConfig.id.in_(personal_ids))
        )
    # 该用户的系统配置个人启停偏好（0089）是用户资产：删号即删行。
    await session.execute(
        delete(AIConfigUserPref).where(AIConfigUserPref.user_id == user_id)
    )
    # 该用户作为被授权人的行删除；其授出的行保留，授权人置空。
    await session.execute(
        delete(AIConfigUserGrant).where(AIConfigUserGrant.user_id == user_id)
    )
    await session.execute(
        update(AIConfigUserGrant)
        .where(AIConfigUserGrant.granted_by == user_id)
        .values(granted_by=None)
    )
    conv_ids = list((await session.execute(
        select(AIConversation.id).where(AIConversation.user_id == user_id)
    )).scalars().all())
    await purge_ai_conversations(session, conv_ids)


async def detach_ai_actions_for_projects(
    session: AsyncSession, project_ids: list[int]
) -> None:
    """把指向这些项目/其会话的 AI 行归属键置空。

        0071 的 SET NULL 只覆盖有外键的部署；零外键库（以及只建了部分外键的
        半失败库）必须显式 update。**必须在项目行被删之前调用**：有外键的库里
        删 Project 会立刻级联删掉会话，之后再按会话子查询就找不到 id 了
    """
    if not project_ids:
        return
    conv_ids = list((await session.execute(
        select(AIConversation.id).where(
            AIConversation.project_id.in_(project_ids)
        )
        # 当前读：与下面的 UPDATE/DELETE 同口径，漏掉晚到会话会让动作行
        # 留下悬空 conversation_id。
        .with_for_update()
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
