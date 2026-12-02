"""评论图片的级联清理。

图片字节走共享的 ``simmock_storage_objects``；评论删除 / 接口、模板、项目
级联删除时必须先删图片行与对象字节，否则会留下永久孤儿（生产库无外键）。
只删字节不删对象行：sha256 去重可能让多个业务行共享同一对象，对象行由
孤儿 GC 统一回收（与 AI 图片同一口径）。
"""

from __future__ import annotations

import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.comment import CommentImage
from app.models.storage_object import StorageObject
from app.services.ai_image_cleanup import delete_object_safely, has_object_references

logger = logging.getLogger(__name__)


async def purge_comment_images(
    session: AsyncSession, comment_ids: list[int],
) -> None:
    """删除一组评论的图片行与独占字节；单条失败只记日志，不中断级联。"""
    if not comment_ids:
        return
    rows = list((await session.execute(
        select(CommentImage).where(CommentImage.comment_id.in_(comment_ids))
    )).scalars().all())
    if not rows:
        return
    object_ids = {
        int(value)
        for row in rows
        for value in (row.object_id, row.thumb_object_id)
        if value is not None
    }
    if object_ids:
        objects = list((await session.execute(
            select(StorageObject).where(StorageObject.id.in_(object_ids))
        )).scalars().all())
        for obj in objects:
            try:
                # 与 AI 图片/资源库共享 sha256 去重时只删评论行，保留字节；
                # 引用检查走 ai_image_cleanup 的单一真源。
                if await has_object_references(
                    session, obj.id, excluded_comment_ids=comment_ids,
                ):
                    continue
                await delete_object_safely(
                    session, obj, excluded_comment_ids=comment_ids,
                )
            except Exception:  # noqa: BLE001 —— 单条字节删除失败不阻断级联
                logger.exception(
                    "评论图片字节删除失败：object_id=%s", obj.id
                )
    await session.execute(
        delete(CommentImage).where(CommentImage.comment_id.in_(comment_ids))
    )
