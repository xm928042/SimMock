"""把已上传的 AI 图片绑定到一条会话消息。

为什么必须只有一个入口：V1 ``/stream`` 与 V2 ``/v2/plan`` 各自持久化用户
消息，如果两处各写一份校验，迟早出现「一边能绑别人的图 / 一边能重复绑」
的漂移。本模块是唯一实现，调用方只负责传 ``message_row``（已 add 进
session、尚未 commit）。

校验全部在**改任何行之前**完成，任一失败整批拒绝（``I18nValueError``，
路由层转 400）：

1. 每个 id 都属于 ``user_id``，且 ``conversation_id`` / ``message_id`` 均为
   NULL（幂等拒绝重复绑定）；
2. 未过期（``expires_at is None or > now(UTC)``）；
3. 本批不超过单条消息上限 ``per_message_max``；
4. 会话配额：已绑图片的 ``SUM(StorageObject.size_bytes)`` + 本批字节
   ≤ ``ai_image_session_quota_mb``。

成功时写图片行的 ``conversation_id`` / ``message_id``，并把
``meta.image_ids = sorted(ids)`` 写进消息行（先 flush 拿 message id）。
函数只 flush，不 commit——事务边界留给调用方。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import I18nValueError
from app.models.ai_image import AIImage
from app.models.storage_object import StorageObject
from app.services.system_settings import get_int_setting


def _invalid() -> I18nValueError:
    return I18nValueError("errors.ai.imageInvalid", "图片不存在或不可用")


def _expired() -> I18nValueError:
    return I18nValueError("errors.ai.imageExpired", "图片已过期，请重新上传")


def _is_expired(expires_at: datetime | None, now: datetime) -> bool:
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:  # 防御脏数据：约定 naive 即 UTC
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= now


async def bind_images(
    session: AsyncSession,
    *,
    user_id: int,
    image_ids: list[int],
    conversation_id: int,
    message_row: Any,
    per_message_max: int,
) -> None:
    """把 ``image_ids`` 绑定到 ``message_row``（同事务，整批成功或整批拒绝）。"""
    ids = sorted({int(i) for i in image_ids})
    if not ids:
        return
    if len(ids) > max(1, int(per_message_max)):
        raise I18nValueError(
            "errors.ai.imageCountExceeded",
            f"一次最多上传 {per_message_max} 张图片（本次 {len(ids)} 张）",
            p1=str(per_message_max),
            p2=str(len(ids)),
        )

    rows = (await session.execute(
        select(AIImage, StorageObject)
        .join(StorageObject, StorageObject.id == AIImage.object_id)
        .where(AIImage.id.in_(ids))
    )).all()
    by_id: dict[int, tuple[AIImage, StorageObject]] = {
        img.id: (img, obj) for img, obj in rows
    }
    if set(by_id) != set(ids):
        raise _invalid()

    now = datetime.now(timezone.utc)
    # ① 归属 + 未绑定：两类都按「不存在或不可用」拒绝，不泄漏别人的图是否存在
    for image_id in ids:
        img, _obj = by_id[image_id]
        if (
            img.user_id != user_id
            or img.conversation_id is not None
            or img.message_id is not None
        ):
            raise _invalid()
    # ② 未过期
    for image_id in ids:
        img, _obj = by_id[image_id]
        if _is_expired(img.expires_at, now):
            raise _expired()

    # ③ 单会话配额（已绑 + 本批）。字节以 StorageObject 为准
    quota_mb = await get_int_setting(session, "ai_image_session_quota_mb", 100)
    used_bytes = int((await session.execute(
        select(func.coalesce(func.sum(StorageObject.size_bytes), 0))
        .select_from(AIImage)
        .join(StorageObject, StorageObject.id == AIImage.object_id)
        .where(AIImage.conversation_id == conversation_id)
    )).scalar_one() or 0)
    incoming_bytes = sum(int(obj.size_bytes or 0) for _img, obj in by_id.values())
    quota_bytes = max(1, int(quota_mb)) * 1024 * 1024
    if used_bytes + incoming_bytes > quota_bytes:
        used_mb = f"{used_bytes / 1024 / 1024:.1f}"
        raise I18nValueError(
            "errors.ai.imageQuotaExceeded",
            f"图片存储已用 {used_mb}MB，本次上传后将超过个人配额 {quota_mb}MB",
            p1=used_mb,
            p2=str(quota_mb),
        )

    # ④ 条件 UPDATE 原子占行（修复轮 E）。两个并发请求即便都在上面的 SELECT
    # 读到「未绑定」，也只有第一个能把 rowcount 凑满；第二个 0 行 → 整批拒绝。
    # 纯 SQL 条件，不用 MySQL 方言的 FOR UPDATE / SQLite 不支持的锁语法。
    await session.flush()  # message_row 由调用方 add，flush 后才有 id
    message_id = message_row.id
    result = await session.execute(
        update(AIImage)
        .where(
            AIImage.id.in_(ids),
            AIImage.user_id == user_id,
            AIImage.conversation_id.is_(None),
            AIImage.message_id.is_(None),
            or_(AIImage.expires_at.is_(None), AIImage.expires_at > now),
        )
        .values(conversation_id=conversation_id, message_id=message_id)
    )
    if result.rowcount != len(ids):
        raise _invalid()
    meta = dict(message_row.meta or {})
    meta["image_ids"] = ids
    message_row.meta = meta
    await session.flush()
