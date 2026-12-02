"""AI 图片 TTL 清理与孤儿对象回收。

设计口径：

``cleanup_once(batch)`` 返回**成功删除的 AIImage 行数**，不是对象行数。
  它先按 ``expires_at <= now(UTC)`` 取一批图片行，逐行检查共享引用，只删
  可独占对象的字节；单条失败记日志继续，下轮重试。多 worker 用 MySQL
  ``GET_LOCK('ai_image_cleanup')`` 互斥（复用 log_retention 的同款连接级锁）。
``purge_image_rows(session, rows)`` 是删会话/删用户共用的级联原语，删图
  字节、图片行与已无引用的 StorageObject 行。零外键库不依赖 DB 级联。
文件删除与 DB 事务顺序：``delete_object`` 先删文件再 commit；若后续
  commit 失败会留下 DB 行指向已删字节。这里沿用仓库既有「先 commit 再
  lazy load」口径，采用逐行 commit 缩小不一致窗口，并在删字节前完整查询
  引用，成功路径由测试覆盖。跨存储后端的分布式事务补偿不在本任务范围。
  ``purge_image_rows`` 拥有自己的 commit，调用方不能整体回滚已删字节/行。
**已知限制**：没有 StorageObject 行的 local/s3 孤儿文件按行 GC 无法发现；
  上传回滚或外部写入产生的「无行字节」不会被删除。宽限期 GC 只回收
  db 后端 `content_b64 IS NULL` 的无引用行，不假装解决无行文件。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, engine
from app.models.ai_image import AIImage
from app.models.asset import Asset
from app.models.comment import CommentImage
from app.models.storage_object import StorageObject
from app.models.user import User
from app.services.db_lock_name import acquire_named_lock, derive_lock_name, release_named_lock
from app.services.storage import _DB_THUMB_PREFIX, delete_object

logger = logging.getLogger(__name__)

#: 多 worker 互斥锁名（MySQL GET_LOCK 是连接级锁，锁与清理共用专用连接）。
LOCK_NAME = "ai_image_cleanup"

#: 孤儿对象行 GC 宽限窗口：避免删掉上传事务尚未提交/刚写入的对象行。
ORPHAN_GRACE_H = 24


def _lock_name() -> str:
    """按当前 engine 的库名派生锁名（所有获取/释放点共用）。"""
    return derive_lock_name(LOCK_NAME)


async def _is_autocommit(session: AsyncSession) -> bool:
    """测试夹具用 AUTOCOMMIT 引擎；此时 SAVEPOINT 不可用，必须逐条提交。

    生产 SessionLocal 是普通事务，失败行可以用 SAVEPOINT 回滚而不影响其它
    已删字节/行；AUTOCOMMIT 会话用逐条 DELETE，单条失败记日志并继续。
    """
    conn = await session.connection()
    return bool((await conn.execute(text("SELECT @@autocommit"))).scalar())


async def _pick_orphan_ids(
    session: AsyncSession, cutoff: datetime, limit: int
) -> list[int]:
    """取可 GC 的孤儿对象行 id：超过宽限期且全表无任何业务/缩略图引用。

    覆盖 `db` / `local` / `s3` 三后端（含带字节但业务行已删的孤儿对象）：
    - 业务引用涵盖 AIImage（原图/缩略图）、Asset、CommentImage（原图/缩略图）
      与 User.avatar_object_id。
    - ``thumb_key='row:<id>'`` 仅在「其它」父对象引用该子行时保护子行自身，
      不再把所有带缩略图的父对象永久豁免（否则已删资源库图片永不回收），
      且排除自引用 ``parent_id == ref_id``。
    """
    ai_ref_ids = select(
        AIImage.object_id.label("ref_id")
    ).where(AIImage.object_id.is_not(None)).union(
        select(AIImage.thumb_object_id.label("ref_id")).where(
            AIImage.thumb_object_id.is_not(None)
        )
    ).cte("ai_image_ref_ids")

    referenced = (
        select(StorageObject.id.label("id"))
        .where(
            or_(
                StorageObject.id.in_(select(ai_ref_ids.c.ref_id)),
                StorageObject.id.in_(
                    select(Asset.object_id).where(Asset.object_id.is_not(None))
                ),
                StorageObject.id.in_(
                    select(CommentImage.object_id).where(
                        CommentImage.object_id.is_not(None)
                    )
                ),
                StorageObject.id.in_(
                    select(CommentImage.thumb_object_id).where(
                        CommentImage.thumb_object_id.is_not(None)
                    )
                ),
                StorageObject.id.in_(
                    select(User.avatar_object_id).where(
                        User.avatar_object_id.is_not(None)
                    )
                ),
            )
        )
    ).cte("referenced_objects")

    parent_ids = (
        select(
            StorageObject.id.label("parent_id"),
            func.cast(
                func.substring(
                    StorageObject.thumb_key, len(_DB_THUMB_PREFIX) + 1
                ),
                type_=StorageObject.id.type,
            ).label("ref_id"),
        ).where(StorageObject.thumb_key.like(f"{_DB_THUMB_PREFIX}%"))
    ).cte("db_thumb_parent_refs")

    stmt = (
        select(StorageObject.id)
        .outerjoin(referenced, referenced.c.id == StorageObject.id)
        .outerjoin(
            parent_ids,
            and_(
                parent_ids.c.ref_id == StorageObject.id,
                parent_ids.c.parent_id != StorageObject.id,
            ),
        )
        .where(
            StorageObject.created_at <= cutoff,
            referenced.c.id.is_(None),
            parent_ids.c.ref_id.is_(None),
        )
        .order_by(StorageObject.id)
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def _gc_single_object(
    session: AsyncSession,
    object_id: int,
    *,
    candidate_child_ids: set[int] | None = None,
) -> bool:
    """在当前事务/savepoint 内加锁校验并回收单条孤儿对象（先删字节再删行）。"""
    obj = (
        await session.execute(
            select(StorageObject)
            .where(StorageObject.id == object_id)
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()
    if obj is None:
        return False
    if await has_object_references(session, object_id):
        return False

    if (
        obj.source == "db"
        and obj.thumb_key
        and obj.thumb_key.startswith(_DB_THUMB_PREFIX)
    ):
        suffix = obj.thumb_key[len(_DB_THUMB_PREFIX):]
        if suffix.isdigit() and candidate_child_ids is not None:
            child_id = int(suffix)
            if child_id != object_id:
                candidate_child_ids.add(child_id)

    await delete_object_safely(session, obj)

    await session.execute(
        delete(StorageObject).where(StorageObject.id == object_id)
    )
    if obj in session:
        session.expunge(obj)
    return True


async def _orphan_gc(session: AsyncSession, batch: int) -> int:
    """按宽限窗口批量回收「全表无引用」的孤儿 StorageObject（含 db/local/s3 字节）。"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=ORPHAN_GRACE_H)
    ids = await _pick_orphan_ids(session, cutoff, batch)
    if not ids:
        return 0
    autocommit = await _is_autocommit(session)
    deleted = 0
    deleted_ids: set[int] = set()
    candidate_child_ids: set[int] = set()

    for object_id in ids:
        try:
            if autocommit:
                removed = await _gc_single_object(
                    session, object_id, candidate_child_ids=candidate_child_ids
                )
            else:
                async with session.begin_nested():
                    removed = await _gc_single_object(
                        session, object_id, candidate_child_ids=candidate_child_ids
                    )
                if removed:
                    await session.commit()
            if removed:
                deleted += 1
                deleted_ids.add(object_id)
        except Exception:  # noqa: BLE001 —— 单条失败保留该行，不中断其余回收
            logger.exception("孤儿存储对象回收失败：object_id=%s", object_id)

    for child_id in sorted(candidate_child_ids - deleted_ids):
        try:
            if autocommit:
                removed = await _gc_single_object(session, child_id)
            else:
                async with session.begin_nested():
                    removed = await _gc_single_object(session, child_id)
                if removed:
                    await session.commit()
            if removed:
                deleted += 1
        except Exception:  # noqa: BLE001 —— 子行回收失败下轮继续
            logger.exception("孤儿缩略图子行回收失败：object_id=%s", child_id)

    return deleted


async def has_object_references(
    session: AsyncSession, object_id: int,
    excluded_ai_ids: list[int] | None = None,
    excluded_comment_ids: list[int] | None = None,
    excluded_thumb_parent_ids: list[int] | None = None,
) -> bool:
    """判断对象是否仍被本批之外（或其它业务）引用。

    除 AIImage 两列、CommentImage 两列、Asset.object_id 与 User.avatar_object_id
    外，其它父对象的 ``row:<id>`` 缩略图键也算引用（排除自引用），否则删到
    db 缩略图行时父图会静默失去缩略图字节。
    """
    other_image = select(AIImage.id).where(
        or_(
            AIImage.object_id == object_id,
            AIImage.thumb_object_id == object_id,
        ),
        AIImage.id.not_in(excluded_ai_ids) if excluded_ai_ids else True,
    )
    other_comment = select(CommentImage.id).where(
        or_(
            CommentImage.object_id == object_id,
            CommentImage.thumb_object_id == object_id,
        ),
        CommentImage.comment_id.not_in(excluded_comment_ids)
        if excluded_comment_ids else True,
    )
    asset = select(Asset.id).where(Asset.object_id == object_id)
    avatar = select(User.id).where(User.avatar_object_id == object_id)
    thumb_parent = select(StorageObject.id).where(
        StorageObject.id != object_id,
        StorageObject.id.not_in(excluded_thumb_parent_ids)
        if excluded_thumb_parent_ids else True,
        StorageObject.thumb_key == f"{_DB_THUMB_PREFIX}{object_id}",
    )
    union = other_image.union(asset, thumb_parent, other_comment, avatar)
    return (
        await session.execute(select(func.count()).select_from(union.subquery()))
    ).scalar_one() > 0


async def delete_object_safely(
    session: AsyncSession,
    obj: StorageObject,
    *,
    excluded_ai_ids: list[int] | None = None,
    excluded_comment_ids: list[int] | None = None,
) -> None:
    """删对象字节；若 db 缩略图子行仍被其它父对象或任意业务行直接引用，只清父字节。"""
    if (
        obj.source == "db"
        and obj.thumb_key
        and obj.thumb_key.startswith(_DB_THUMB_PREFIX)
    ):
        suffix = obj.thumb_key[len(_DB_THUMB_PREFIX):]
        if suffix.isdigit():
            child_id = int(suffix)
            if child_id != obj.id and await has_object_references(
                session,
                child_id,
                excluded_ai_ids=excluded_ai_ids,
                excluded_comment_ids=excluded_comment_ids,
                excluded_thumb_parent_ids=[obj.id],
            ):
                obj.content_b64 = None
                await session.flush()
                return
    await delete_object(session, obj)


async def _delete_referenced_object(
    session: AsyncSession, object_id: int, excluded_image_ids: list[int],
    child_ids: set[int] | None = None,
) -> None:
    """删独占对象字节，并记录 db 缩略图子行供级联回收。"""
    obj = await session.get(StorageObject, object_id)
    if obj is None or await has_object_references(session, object_id, excluded_ai_ids=excluded_image_ids):
        return
    child_refs = await _db_thumb_child_ids(session, {object_id}) if child_ids is not None else set()
    if child_ids is not None:
        child_ids |= child_refs
    await delete_object_safely(session, obj, excluded_ai_ids=excluded_image_ids)


async def _db_thumb_child_ids(
    session: AsyncSession, object_ids: set[int]
) -> set[int]:
    """把父对象 ``thumb_key='row:<id>'`` 指向的 db 子行纳入回收集合。

    共享子行仍由 ``has_object_references`` 兜住：另一个父对象持有同一个
    ``row:<id>`` 键时不会被误删。
    """
    if not object_ids:
        return set()
    rows = list((await session.execute(
        select(StorageObject.id, StorageObject.thumb_key).where(
            StorageObject.id.in_(object_ids),
            StorageObject.thumb_key.like(f"{_DB_THUMB_PREFIX}%"),
        )
    )).all())
    child_ids: set[int] = set()
    for _object_id, key in rows:
        suffix = key[len(_DB_THUMB_PREFIX):]
        if suffix.isdigit():
            child_ids.add(int(suffix))
    return child_ids


async def _purge_object_rows(
    session: AsyncSession, object_ids: set[int], *, now: bool = False
) -> None:
    """删已确认无其它引用的对象行；``now=True`` 用于级联删图路径。

    常规 TTL 只删字节、保留对象行，避免让 sha256 去重链出现悬空 id；
    级联删图按 brief 要求删对象行。父对象及其 ``row:<id>`` 子行按「先父后子」
    两轮回收：父行仍在时子行算被引用；删掉父行后再判一次，共用子行保留。
    老 db 行的兜底统一交给宽限期 ``_orphan_gc``。
    """
    if not object_ids:
        return
    if now:
        # 先删父行：子行在父行仍持有 row:<id> 时会被 has_object_references
        # 判为被引用。删完父行后再判一次子行，另一个父对象仍引用它时保留。
        for _ in range(2):
            unreferenced = [
                object_id
                for object_id in sorted(object_ids)
                if not await has_object_references(session, object_id, excluded_ai_ids=[])
            ]
            if not unreferenced:
                break
            result = await session.execute(
                delete(StorageObject).where(
                    StorageObject.id.in_(unreferenced),
                    StorageObject.content_b64.is_(None),
                )
            )
            await session.commit()
            object_ids = set(object_ids) - set(unreferenced)
            if not int(result.rowcount or 0):
                break


async def purge_image_rows(
    session: AsyncSession, rows: list[AIImage], *, purge_object_rows: bool = False
) -> int:
    """删一批已物化 AIImage 行及其独占字节，返回成功删除行数。

    ``rows`` 必须由调用方按会话/用户维度查询并物化。共享对象只删图片行，
    字节与对象行保持可用；同一批多行引用同一对象时按整体排除，避免
    最后一行被当作「仍有引用」而永远不回收字节。
    ``purge_object_rows=True`` 供会话/用户级联删图使用：对象字节删完后，
    只删确认无其它引用的对象行及其 db 缩略图子行；TTL 清理交给宽限期 GC。
    **本函数拥有 commit**（删字节必须先落盘）；调用方不能把已完成的图片/
    字节删除整体回滚。单条失败只记日志并继续。
    """
    if not rows:
        return 0
    image_ids = [int(row.id) for row in rows]
    object_ids = {
        int(value)
        for row in rows
        for value in (row.object_id, row.thumb_object_id)
        if value is not None
    }
    autocommit = await _is_autocommit(session)
    deleted = 0
    for image_id in image_ids:
        try:
            if autocommit:
                row = await session.get(AIImage, image_id)
                if row is None:
                    continue
                for object_id in {
                    int(value)
                    for value in (row.object_id, row.thumb_object_id)
                    if value is not None
                }:
                    await _delete_referenced_object(
                        session, object_id, image_ids, object_ids
                    )
                await session.execute(delete(AIImage).where(AIImage.id == image_id))
                deleted += 1
            else:
                async with session.begin_nested():
                    row = await session.get(AIImage, image_id)
                    if row is None:
                        continue
                    for object_id in {
                        int(value)
                        for value in (row.object_id, row.thumb_object_id)
                        if value is not None
                    }:
                        await _delete_referenced_object(
                            session, object_id, image_ids, object_ids
                        )
                    await session.execute(delete(AIImage).where(AIImage.id == image_id))
                deleted += 1
        except Exception:  # noqa: BLE001 —— 单条失败不能中断整批
            logger.exception("清理 AI 图片行失败：image_id=%s", image_id)
    if purge_object_rows:
        try:
            await _purge_object_rows(session, object_ids, now=True)
        except Exception:  # noqa: BLE001 —— 对象行回收失败不影响已删图片行
            logger.exception("AI 图片级联清理的对象行回收失败")
    await session.commit()
    return deleted


async def queue_image_rows_for_purge(
    session: AsyncSession, rows: list[AIImage]
) -> int:
    """在调用方事务内删掉 AIImage 行并将关联存储对象入队到 post-commit GC。

    零内层 commit、零物理字节删除：外层回滚时完整回滚，外层 commit() 后
    由 SimMockAsyncSession.commit() 自动调用 drain_pending_image_purges 回收。
    """
    if not rows:
        return 0
    image_ids = [int(row.id) for row in rows]
    object_ids = {
        int(value)
        for row in rows
        for value in (row.object_id, row.thumb_object_id)
        if value is not None
    }
    await session.execute(delete(AIImage).where(AIImage.id.in_(image_ids)))
    if object_ids:
        pending = session.info.setdefault("_pending_purge_object_ids", set())
        pending.update(object_ids)
    return len(image_ids)


async def _gc_object_in_drain(
    gc_session: AsyncSession,
    oid: int,
    *,
    autocommit: bool,
    candidate_child_ids: set[int] | None,
    error_message: str,
) -> bool:
    """在独立事务/ReadView 内尝试回收单个存储对象，失败或未删时必须结束事务避免快照陈旧。"""
    try:
        if autocommit:
            return await _gc_single_object(
                gc_session, oid, candidate_child_ids=candidate_child_ids
            )
        async with gc_session.begin_nested():
            removed = await _gc_single_object(
                gc_session, oid, candidate_child_ids=candidate_child_ids
            )
        if removed:
            await gc_session.commit()
        else:
            # 未删除也必须结束当前事务/READ VIEW，防止后续 oid 复用同一陈旧快照
            # 漏看并发 sha256 去重上传提交的新引用而误删有效对象。
            await gc_session.rollback()
        return removed
    except Exception:  # noqa: BLE001 — 单条失败交由 _orphan_gc 兜底
        logger.exception(error_message, oid)
        if not autocommit:
            try:
                await gc_session.rollback()
            except Exception:  # noqa: BLE001
                logger.exception("post-commit GC 回滚失败：object_id=%s", oid)
        return False


async def drain_pending_image_purges(
    object_ids: set[int], *, bind: Any = None
) -> int:
    """外层事务已提交后，在独立短会话中逐个安全回收无引用对象及 db 缩略图子行。"""
    if not object_ids:
        return 0
    target_bind = bind if bind is not None else engine
    deleted = 0
    deleted_ids: set[int] = set()
    candidate_child_ids: set[int] = set()

    async with AsyncSession(target_bind, expire_on_commit=False) as gc_session:
        autocommit = await _is_autocommit(gc_session)
        for oid in sorted({int(x) for x in object_ids}):
            if await _gc_object_in_drain(
                gc_session,
                oid,
                autocommit=autocommit,
                candidate_child_ids=candidate_child_ids,
                error_message="post-commit 清理图片对象失败：object_id=%s",
            ):
                deleted += 1
                deleted_ids.add(oid)

        for child_id in sorted(candidate_child_ids - deleted_ids):
            if await _gc_object_in_drain(
                gc_session,
                child_id,
                autocommit=autocommit,
                candidate_child_ids=None,
                error_message="post-commit 清理图片缩略图子行失败：object_id=%s",
            ):
                deleted += 1
    return deleted


async def cleanup_once(batch: int) -> int:
    """执行一轮 TTL 清理与孤儿行 GC，返回成功删除的 AIImage 行数。

    ``batch`` 必须是正整数。未拿到 MySQL 互斥锁（另一个 worker 正在跑）
    时返回 0，不重复删除。单条图片清理失败会记日志并继续处理其余行。
    """
    if batch < 1:
        raise ValueError("batch 必须 >= 1")
    async with engine.connect() as conn:
        got = await acquire_named_lock(conn, _lock_name())
        if got != 1:
            return 0
        try:
            async with SessionLocal() as session:
                rows = list((await session.execute(
                    select(AIImage)
                    .where(AIImage.expires_at <= datetime.now(timezone.utc))
                    .order_by(AIImage.id)
                    .limit(batch)
                )).scalars().all())
                deleted = await purge_image_rows(session, rows)
                try:
                    await _orphan_gc(session, batch)
                except Exception:  # noqa: BLE001 —— 孤儿行回收失败下轮重试
                    logger.exception("AI 图片孤儿对象行 GC 失败，下轮重试")
            return deleted
        finally:
            try:
                await release_named_lock(conn, _lock_name())
                await conn.commit()
            except Exception:  # noqa: BLE001 —— 连接已断时锁会随连接释放
                logger.warning("释放 AI 图片清理锁失败（连接可能已断）", exc_info=True)
