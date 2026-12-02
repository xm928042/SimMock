"""AI 图片 TTL 清理、孤儿对象 GC 与会话/用户级联删图（Task 13）。

跑法（需要 MySQL 测试库，local 后端写入 tmp_path）：

    cd backend && pytest tests/test_ai_image_cleanup.py -q
"""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.config import get_settings
from app.db import engine
from app.models.ai_conversation import AIConversation
from app.models.ai_image import AIImage
from app.models.asset import Asset
from app.models.storage_object import StorageObject
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.services.ai_chain_cleanup import (
    purge_ai_conversations,
    purge_user_ai_chain,
)
from app.services.ai_image_cleanup import _lock_name, cleanup_once, purge_image_rows
from app.services.storage import _DB_THUMB_PREFIX, open_object, save_object


@pytest.fixture(autouse=True)
def local_dir(tmp_path, monkeypatch):
    """把 local 后端目录钉到 tmp_path，保证不碰开发目录。"""
    target = tmp_path / "objects"
    monkeypatch.setattr(get_settings(), "ai_image_local_dir", str(target))
    return target


async def _set_setting(session, key: str, value: str) -> None:
    session.add(SystemSetting(key=key, value=value))
    await session.flush()


async def _image(
    session,
    *,
    user_id: int,
    expires_at: datetime | None,
    payload: bytes,
    conversation_id: int | None = None,
    message_id: int | None = None,
    thumb: bytes | None = b"thumbnail-bytes",
    obj: StorageObject | None = None,
) -> AIImage:
    """造一条 AIImage；未传 obj 时写一个真实 local 原图 + 缩略图。"""
    if obj is None:
        obj = await save_object(
            session,
            data=payload,
            mime="image/webp",
            kind="ai_image",
            thumb=thumb,
            thumb_mime="image/webp",
            created_by=user_id,
        )
    row = AIImage(
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=message_id,
        object_id=obj.id,
        expires_at=expires_at,
    )
    session.add(row)
    await session.flush()
    return row


async def _read_query(session, obj: StorageObject, *, thumb: bool = False) -> bytes:
    """按 id 重新查对象，避免 AUTOCOMMIT 测试会话的 identity-map 陈旧读。"""
    session.expunge_all()
    fresh_obj = await session.get(StorageObject, obj.id)
    chunks = []
    async for chunk in open_object(session, fresh_obj, thumb=thumb):
        chunks.append(chunk)
    return b"".join(chunks)


async def _fresh(session, row):
    """绕过 AUTOCOMMIT 会话 identity-map 的陈旧对象，按主键复查。"""
    if row in session:
        session.expunge(row)
    return await session.get(type(row), row.id)


async def _fresh_object(session, obj: StorageObject) -> StorageObject | None:
    return await _fresh(session, obj)


async def _count(session, model) -> int:
    return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def test_cleanup_once_deletes_only_expired_rows_and_their_local_bytes(session, local_dir):
    """过期 3 行删除并返 3；未过期行及其字节保持可读。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    now = datetime.now(timezone.utc)
    rows = []
    for i in range(3):
        rows.append(await _image(
            session, user_id=10 + i, expires_at=now - timedelta(minutes=1),
            payload=f"expired-{i}".encode(),
        ))
    fresh = await _image(
        session, user_id=99, expires_at=now + timedelta(days=1),
        payload=b"not-expired",
    )
    objects = {
        row.id: await session.get(StorageObject, row.object_id)
        for row in [*rows, fresh]
    }
    await session.commit()

    assert await cleanup_once(100) == 3

    remaining = (await session.execute(select(AIImage))).scalars().all()
    assert [row.id for row in remaining] == [fresh.id]
    for row in rows:
        obj = objects[row.id]
        assert not (local_dir / obj.storage_key).exists()
        assert not (local_dir / obj.thumb_key).exists()
    fresh_obj = objects[fresh.id]
    assert (local_dir / fresh_obj.storage_key).read_bytes() == b"not-expired"
    assert await _read_query(session, fresh_obj) == b"not-expired"


async def test_cleanup_once_keeps_shared_object_bytes_when_only_one_image_expires(session, local_dir):
    """同一 StorageObject 被两张图片引用时，删一张不得毁掉另一张可读字节。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    shared = await save_object(
        session, data=b"shared-image", mime="image/webp", kind="ai_image",
        thumb=b"shared-thumb", thumb_mime="image/webp",
    )
    now = datetime.now(timezone.utc)
    expired = await _image(
        session, user_id=1, expires_at=now - timedelta(minutes=1),
        payload=b"unused", obj=shared,
    )
    survivor = await _image(
        session, user_id=2, expires_at=now + timedelta(days=1),
        payload=b"unused", obj=shared,
    )
    await session.commit()

    assert await cleanup_once(100) == 1

    assert (await _fresh(session, expired)) is None
    assert (await _fresh(session, survivor)) is not None
    stored = await _fresh_object(session, shared)
    assert stored is not None
    assert await _read_query(session, stored) == b"shared-image"
    assert (local_dir / stored.thumb_key).read_bytes() == b"shared-thumb"
    assert await _count(session, StorageObject) == 1


async def test_shared_object_bytes_are_preserved_when_entire_batch_is_deleted(session, local_dir):
    """整批过期且对象另有 AIImage 引用时，删完本批仍不得删字节。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    shared = await save_object(
        session, data=b"batch-shared", mime="image/webp", kind="ai_image",
        thumb=b"batch-thumb", thumb_mime="image/webp",
    )
    now = datetime.now(timezone.utc)
    first = await _image(
        session, user_id=1, expires_at=now - timedelta(minutes=1),
        payload=b"unused", obj=shared,
    )
    second = await _image(
        session, user_id=2, expires_at=now - timedelta(minutes=1),
        payload=b"unused", obj=shared,
    )
    other = await _image(
        session, user_id=3, expires_at=now + timedelta(days=1),
        payload=b"unused", obj=shared,
    )
    await session.commit()

    assert await cleanup_once(100) == 2

    assert (await _fresh(session, first)) is None
    assert (await _fresh(session, second)) is None
    assert (await _fresh(session, other)) is not None
    stored = await _fresh_object(session, shared)
    assert stored is not None
    assert await _read_query(session, stored) == b"batch-shared"
    assert (local_dir / stored.thumb_key).read_bytes() == b"batch-thumb"


async def test_purge_ai_conversation_cascades_db_thumb_child_rows(session):
    """级联删 db 父对象时，独立 row:<id> 子行回收，其它会话对象不受影响。"""
    user = User(username="owner", password_hash="x")
    session.add(user)
    await session.flush()
    target_conv = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="target",
    )
    other_conv = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="other",
    )
    session.add_all([target_conv, other_conv])
    await session.flush()

    thumb = StorageObject(
        source="db", mime="image/webp", size_bytes=5,
        sha256=hashlib.sha256(b"thumb").hexdigest(),
        content_b64=base64.b64encode(b"thumb").decode("ascii"),
    )
    session.add(thumb)
    await session.flush()
    parent = StorageObject(
        source="db", mime="image/webp", size_bytes=9,
        sha256=hashlib.sha256(b"parent").hexdigest(),
        content_b64=base64.b64encode(b"parent").decode("ascii"),
        thumb_key=f"{_DB_THUMB_PREFIX}{thumb.id}",
    )
    shared = StorageObject(
        source="db", mime="image/webp", size_bytes=9,
        sha256=hashlib.sha256(b"shared").hexdigest(),
        content_b64=base64.b64encode(b"shared").decode("ascii"),
    )
    session.add_all([parent, shared])
    await session.flush()

    target_image = AIImage(
        user_id=user.id, conversation_id=target_conv.id, message_id=101,
        object_id=parent.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    other_image = AIImage(
        user_id=user.id, conversation_id=other_conv.id, message_id=102,
        object_id=shared.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    session.add_all([target_image, other_image])
    await session.commit()

    await purge_ai_conversations(session, [target_conv.id])
    await session.commit()

    assert (await _fresh(session, target_image)) is None
    assert (await _fresh_object(session, parent)) is None
    assert (await _fresh_object(session, thumb)) is None
    assert (await _fresh(session, other_image)) is not None
    stored_shared = await _fresh_object(session, shared)
    assert stored_shared is not None
    assert await _read_query(session, stored_shared) == b"shared"


async def test_purge_ai_conversation_keeps_shared_db_thumb_child_row(session):
    """另一父对象仍引用 row:<id> 子行时，删一个会话不得回收该子行。"""
    user = User(username="owner", password_hash="x")
    session.add(user)
    await session.flush()
    target_conv = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="target",
    )
    other_conv = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="other",
    )
    session.add_all([target_conv, other_conv])
    await session.flush()

    thumb = StorageObject(
        source="db", mime="image/webp", size_bytes=5,
        sha256=hashlib.sha256(b"thumb").hexdigest(),
        content_b64=base64.b64encode(b"thumb").decode("ascii"),
    )
    session.add(thumb)
    await session.flush()
    parent = StorageObject(
        source="db", mime="image/webp", size_bytes=9,
        sha256=hashlib.sha256(b"parent").hexdigest(),
        content_b64=base64.b64encode(b"parent").decode("ascii"),
        thumb_key=f"{_DB_THUMB_PREFIX}{thumb.id}",
    )
    shared = StorageObject(
        source="db", mime="image/webp", size_bytes=9,
        sha256=hashlib.sha256(b"shared").hexdigest(),
        content_b64=base64.b64encode(b"shared").decode("ascii"),
        thumb_key=f"{_DB_THUMB_PREFIX}{thumb.id}",
    )
    session.add_all([parent, shared])
    await session.flush()

    target_image = AIImage(
        user_id=user.id, conversation_id=target_conv.id, message_id=101,
        object_id=parent.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    other_image = AIImage(
        user_id=user.id, conversation_id=other_conv.id, message_id=102,
        object_id=shared.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    session.add_all([target_image, other_image])
    await session.commit()

    await purge_ai_conversations(session, [target_conv.id])
    await session.commit()

    assert (await _fresh_object(session, thumb)) is not None
    assert (await _fresh(session, other_image)) is not None
    stored_shared = await _fresh_object(session, shared)
    assert stored_shared is not None
    assert await _read_query(session, stored_shared) == b"shared"
    assert await _read_query(session, stored_shared, thumb=True) == b"thumb"


async def test_read_ai_image_settings_uses_registered_setting_limits(session):
    """设置页允许 500h / 5000 条时，运行时不得悄悄压回日志清理的上限。"""
    from app.services import scheduler

    await _set_setting(session, "ai_image_cleanup_interval_h", "500")
    await _set_setting(session, "ai_image_cleanup_batch", "5000")
    await session.commit()

    assert await scheduler._read_ai_image_settings() == (500, 5000)


async def test_purge_ai_conversations_removes_images_objects_and_all_local_files(session, local_dir):
    """删会话前先删图片字节/行/对象行；local 目录不留文件。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    user = User(username="owner", password_hash="x")
    session.add(user)
    await session.flush()
    conv = AIConversation(user_id=user.id, scope="global", kind="assistant", title="c")
    session.add(conv)
    await session.flush()
    row = await _image(
        session, user_id=user.id, expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        payload=b"conv-image", conversation_id=conv.id, message_id=101,
    )
    await session.commit()

    await purge_ai_conversations(session, [conv.id])
    await session.commit()

    assert await _count(session, AIImage) == 0
    assert await _count(session, StorageObject) == 0
    assert list(local_dir.iterdir()) == []


async def test_purge_user_ai_chain_removes_only_target_user_images(session, local_dir):
    """用户级联只清目标用户的图片与字节，另一用户图片仍可读。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    alice = User(username="alice", password_hash="x")
    bob = User(username="bob", password_hash="x")
    session.add_all([alice, bob])
    await session.flush()
    target = await _image(
        session, user_id=alice.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        payload=b"alice-image",
    )
    other = await _image(
        session, user_id=bob.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        payload=b"bob-image",
    )
    target_obj = await _fresh_object(session, await session.get(StorageObject, target.object_id))
    other_obj = await _fresh_object(session, await session.get(StorageObject, other.object_id))
    await session.commit()

    await purge_user_ai_chain(session, alice.id)
    await session.commit()

    assert (await _fresh(session, target)) is None
    assert not (local_dir / target_obj.storage_key).exists()
    assert not (local_dir / target_obj.thumb_key).exists()
    assert (await _fresh(session, other)) is not None
    assert await _read_query(session, other_obj) == b"bob-image"
    assert (local_dir / other_obj.thumb_key).exists()


async def test_cleanup_once_continues_after_single_delete_failure(session, monkeypatch):
    """某行 delete_object 抛 OSError 时保留该行，其余两行仍删、返回 2。"""
    import app.services.ai_image_cleanup as mod

    await _set_setting(session, "ai_image_storage_backend", "local")
    now = datetime.now(timezone.utc)
    rows = [
        await _image(session, user_id=1, expires_at=now - timedelta(minutes=1), payload=b"first"),
        await _image(session, user_id=2, expires_at=now - timedelta(minutes=1), payload=b"second"),
        await _image(session, user_id=3, expires_at=now - timedelta(minutes=1), payload=b"third"),
    ]
    await session.commit()
    failing_id = rows[1].id
    real_delete = mod.delete_object

    async def flaky_delete(session, obj):
        if obj.id == rows[1].object_id:
            raise OSError("模拟磁盘故障")
        return await real_delete(session, obj)

    monkeypatch.setattr(mod, "delete_object", flaky_delete)

    assert await cleanup_once(100) == 2
    remaining = (await session.execute(select(AIImage))).scalars().all()
    assert [row.id for row in remaining] == [failing_id]


async def test_orphan_gc_keeps_db_thumb_row_referenced_by_parent(session):
    """父对象 thumb_key='row:<id>' 的 db 缩略图行不是孤儿，不得 GC。"""
    parent = StorageObject(
        source="db", mime="image/webp", size_bytes=9,
        sha256=hashlib.sha256(b"parent").hexdigest(),
        content_b64=base64.b64encode(b"parent").decode("ascii"),
    )
    session.add(parent)
    await session.flush()
    thumb_row = StorageObject(
        source="db", mime="image/webp", size_bytes=5,
        sha256=hashlib.sha256(b"thumb").hexdigest(),
        content_b64=None,
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    session.add(thumb_row)
    await session.flush()
    parent.thumb_key = f"{_DB_THUMB_PREFIX}{thumb_row.id}"
    await session.flush()
    await session.commit()

    assert await cleanup_once(100) == 0

    assert (await _fresh(session, thumb_row)) is not None


async def test_orphan_gc_keeps_referenced_or_within_grace_local_objects(session, local_dir):
    """有业务引用或仍在 24h 宽限期内的 local 对象不会被 GC 回收。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    referenced = await save_object(
        session, data=b"live-local", mime="image/webp", kind="ai_image",
        thumb=b"live-thumb", thumb_mime="image/webp",
    )
    referenced.created_at = datetime.now(timezone.utc) - timedelta(hours=48)
    await session.flush()
    session.add(Asset(
        project_id=1, name="kept", mime="image/webp", filename="kept.webp",
        object_id=referenced.id,
    ))

    within_grace = await save_object(
        session, data=b"recent-local", mime="image/webp", kind="ai_image",
        thumb=b"recent-thumb", thumb_mime="image/webp",
    )
    within_grace.created_at = datetime.now(timezone.utc) - timedelta(hours=12)
    await session.commit()

    assert await cleanup_once(100) == 0

    for obj, raw, thumb_raw in (
        (referenced, b"live-local", b"live-thumb"),
        (within_grace, b"recent-local", b"recent-thumb"),
    ):
        assert (await _fresh_object(session, obj)) is not None
        assert (local_dir / obj.storage_key).read_bytes() == raw
        assert (local_dir / obj.thumb_key).read_bytes() == thumb_raw


async def test_orphan_gc_reclaims_old_unreferenced_local_object_and_files(session, local_dir):
    """超过 24h 宽限期且全表无引用的 local 孤儿对象会连同磁盘字节与对象行一并回收。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    orphan = await save_object(
        session, data=b"orphan-local", mime="image/webp", kind="ai_image",
        thumb=b"orphan-thumb", thumb_mime="image/webp",
    )
    orphan.created_at = datetime.now(timezone.utc) - timedelta(hours=25)
    key = orphan.storage_key
    thumb_key = orphan.thumb_key
    await session.commit()

    assert await cleanup_once(100) == 0

    assert (await _fresh_object(session, orphan)) is None
    assert not (local_dir / key).exists()
    assert not (local_dir / thumb_key).exists()


async def test_orphan_gc_removes_old_db_object_rows_with_deleted_bytes(session):
    """db 后端 content_b64=NULL 且无引用的孤儿行，宽限期后可回收该行。"""
    orphan = StorageObject(
        source="db", mime="image/webp", size_bytes=0,
        sha256=hashlib.sha256(b"db-orphan").hexdigest(),
        content_b64=None,
        created_at=datetime.now(timezone.utc) - timedelta(hours=25),
    )
    session.add(orphan)
    await session.commit()

    assert await cleanup_once(100) == 0

    assert (await _fresh(session, orphan)) is None


async def test_orphan_gc_removes_old_unreferenced_db_objects_and_keeps_referenced(session):
    """无引用的旧 db 对象（含未清字节的）会被回收；仍被业务引用的 db 对象不动。"""
    orphan = StorageObject(
        source="db", storage_key="orphan-key", mime="image/webp", size_bytes=6,
        sha256=hashlib.sha256(b"orphan").hexdigest(),
        content_b64=base64.b64encode(b"orphan").decode("ascii"),
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    live = StorageObject(
        source="db", mime="image/webp", size_bytes=4,
        sha256=hashlib.sha256(b"live").hexdigest(),
        content_b64=base64.b64encode(b"live").decode("ascii"),
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    session.add_all([orphan, live])
    await session.flush()
    session.add(Asset(
        project_id=1, name="live-asset", mime="image/webp", filename="live.webp",
        object_id=live.id,
    ))
    live_id = live.id
    await session.commit()

    assert await cleanup_once(100) == 0

    assert (await _fresh(session, orphan)) is None
    kept = await session.get(StorageObject, live_id)
    assert kept is not None
    assert await _read_query(session, kept) == b"live"


async def test_orphan_gc_protects_user_avatar_and_reclaims_replaced_avatar(session):
    """User.avatar_object_id 引用保护对象不被 GC，更换头像后旧头像才进入 GC。"""
    old_avatar = await save_object(
        session, data=b"old-avatar", mime="image/png", kind="avatar",
    )
    new_avatar = await save_object(
        session, data=b"new-avatar", mime="image/png", kind="avatar",
    )
    old_avatar.created_at = datetime.now(timezone.utc) - timedelta(hours=48)
    new_avatar.created_at = datetime.now(timezone.utc) - timedelta(hours=48)
    user = User(username="avatar_owner", password_hash="x", avatar_object_id=old_avatar.id)
    session.add(user)
    await session.commit()

    assert await cleanup_once(100) == 0
    assert (await _fresh_object(session, old_avatar)) is not None
    assert (await _fresh_object(session, new_avatar)) is None  # 未被任何用户引用

    user.avatar_object_id = new_avatar.id  # 更换头像：但演示旧头像失去引用
    await session.commit()
    assert await cleanup_once(100) == 0
    assert (await _fresh_object(session, old_avatar)) is None


async def test_orphan_gc_reclaims_db_parent_and_thumb_child_when_unreferenced(session):
    """无引用的 db 父对象连带独占 row:<id> 缩略图子行一并回收；共享子行保留。"""
    shared_thumb = StorageObject(
        source="db", mime="image/png", size_bytes=5,
        sha256=hashlib.sha256(b"shared-t").hexdigest(),
        content_b64=base64.b64encode(b"thumb").decode("ascii"),
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    exclusive_thumb = StorageObject(
        source="db", mime="image/png", size_bytes=5,
        sha256=hashlib.sha256(b"excl-t").hexdigest(),
        content_b64=base64.b64encode(b"exclt").decode("ascii"),
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    session.add_all([shared_thumb, exclusive_thumb])
    await session.flush()

    orphan_shared_parent = StorageObject(
        source="db", mime="image/png", size_bytes=6,
        sha256=hashlib.sha256(b"p1").hexdigest(),
        content_b64=base64.b64encode(b"parent1").decode("ascii"),
        thumb_key=f"{_DB_THUMB_PREFIX}{shared_thumb.id}",
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    live_shared_parent = StorageObject(
        source="db", mime="image/png", size_bytes=6,
        sha256=hashlib.sha256(b"p2").hexdigest(),
        content_b64=base64.b64encode(b"parent2").decode("ascii"),
        thumb_key=f"{_DB_THUMB_PREFIX}{shared_thumb.id}",
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    orphan_excl_parent = StorageObject(
        source="db", mime="image/png", size_bytes=6,
        sha256=hashlib.sha256(b"p3").hexdigest(),
        content_b64=base64.b64encode(b"parent3").decode("ascii"),
        thumb_key=f"{_DB_THUMB_PREFIX}{exclusive_thumb.id}",
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    session.add_all([orphan_shared_parent, live_shared_parent, orphan_excl_parent])
    await session.flush()
    session.add(Asset(
        project_id=1, name="keep-p2", mime="image/png", filename="p2.png",
        object_id=live_shared_parent.id,
    ))
    await session.commit()

    assert await cleanup_once(100) == 0
    assert (await _fresh_object(session, orphan_shared_parent)) is None
    assert (await _fresh_object(session, orphan_excl_parent)) is None
    assert (await _fresh_object(session, exclusive_thumb)) is None
    assert (await _fresh_object(session, live_shared_parent)) is not None
    kept_thumb = await _fresh_object(session, shared_thumb)
    assert kept_thumb is not None
    assert await _read_query(session, kept_thumb) == b"thumb"


async def test_orphan_gc_reclaims_self_referencing_db_thumb_and_keeps_row_on_delete_error(
    session, local_dir, monkeypatch
):
    """自引用 row:<self> 不阻断 GC；且 delete_object 抛异常时绝不先删 DB 行。"""
    import app.services.ai_image_cleanup as mod

    self_ref = StorageObject(
        source="db", mime="image/png", size_bytes=4,
        sha256=hashlib.sha256(b"self").hexdigest(),
        content_b64=base64.b64encode(b"self").decode("ascii"),
        created_at=datetime.now(timezone.utc) - timedelta(hours=48),
    )
    session.add(self_ref)
    await session.flush()
    self_ref.thumb_key = f"{_DB_THUMB_PREFIX}{self_ref.id}"

    await _set_setting(session, "ai_image_storage_backend", "local")
    failing_local = await save_object(
        session, data=b"fail-delete", mime="image/png", kind="ai_image",
    )
    failing_local.created_at = datetime.now(timezone.utc) - timedelta(hours=48)
    await session.commit()

    real_delete = mod.delete_object

    async def fail_for_local(sess, obj):
        if obj.id == failing_local.id:
            raise OSError("disk error")
        return await real_delete(sess, obj)

    monkeypatch.setattr(mod, "delete_object", fail_for_local)

    assert await cleanup_once(100) == 0
    assert (await _fresh_object(session, self_ref)) is None
    assert (await _fresh_object(session, failing_local)) is not None


async def test_orphan_gc_preserves_db_thumb_child_directly_referenced_by_asset(session):
    """回归 F1：db 缩略图子行同时被 Asset 直接引用时，GC 删父对象不得清掉子行字节。"""
    thumb_bytes = b"shared-child-as-asset"
    asset_obj = await save_object(
        session, data=thumb_bytes, mime="image/png", kind="asset",
    )
    parent_obj = await save_object(
        session, data=b"parent-with-shared-thumb", mime="image/png", kind="asset",
        thumb=thumb_bytes, thumb_mime="image/png",
    )
    assert parent_obj.thumb_key == f"{_DB_THUMB_PREFIX}{asset_obj.id}"
    parent_obj.created_at = datetime.now(timezone.utc) - timedelta(hours=48)
    asset_obj.created_at = datetime.now(timezone.utc) - timedelta(hours=48)
    session.add(Asset(
        project_id=1, name="direct-thumb-asset", mime="image/png",
        filename="t.png", object_id=asset_obj.id,
    ))
    await session.commit()

    assert await cleanup_once(100) == 0
    assert (await _fresh_object(session, parent_obj)) is None
    kept = await _fresh_object(session, asset_obj)
    assert kept is not None
    assert await _read_query(session, kept) == thumb_bytes


async def test_cleanup_lock_contention_skips_deletion(session):
    """其他 worker 持锁时不删任何过期行；释放锁后按正常语义清掉。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    await _image(
        session, user_id=1,
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        payload=b"locked-image",
    )
    await session.flush()

    async with engine.connect() as conn:
        got = (await conn.execute(
            text("SELECT GET_LOCK(:name, 0)"), {"name": _lock_name()}
        )).scalar()
        assert got == 1
        try:
            assert await cleanup_once(100) == 0
            assert await _count(session, AIImage) == 1
        finally:
            await conn.execute(
                text("SELECT RELEASE_LOCK(:name)"),
                {"name": _lock_name()},
            )
            await conn.commit()

    assert await cleanup_once(100) == 1


async def test_orphan_gc_rejects_bad_batch_size(session):
    """batch 非正整数必须拒绝，避免构造 LIMIT 0 或负数的静默空跑。"""
    with pytest.raises(ValueError):
        await cleanup_once(0)


async def test_scheduler_manages_two_independent_cleanup_tasks():
    """后台调度器统一管理上游快照、日志与图片清理 3 个独立 task；start 幂等，stop 全部取消。"""
    from app.services import scheduler

    await scheduler.start()
    try:
        log_task, image_task, upstream_task = scheduler._tasks
        assert len({log_task, image_task, upstream_task}) == 3
        assert scheduler._task is log_task
        assert scheduler._upstream_task is upstream_task
        assert not log_task.done() and not image_task.done() and not upstream_task.done()
        await scheduler.start()
        assert scheduler._tasks == [log_task, image_task, upstream_task]
    finally:
        await scheduler.stop()
    assert log_task.cancelled() or log_task.done()
    assert image_task.cancelled() or image_task.done()
    assert upstream_task.cancelled() or upstream_task.done()
    assert scheduler._tasks == []
    assert scheduler._task is None
    assert scheduler._upstream_task is None


async def test_purge_image_rows_keeps_asset_referenced_object_bytes(session, local_dir):
    """Asset 也引用同一对象时，删图只删业务行，不动对象字节/对象行。"""
    await _set_setting(session, "ai_image_storage_backend", "local")
    obj = await save_object(
        session, data=b"asset-and-image", mime="image/webp", kind="ai_image",
        thumb=b"thumb", thumb_mime="image/webp",
    )
    row = await _image(
        session, user_id=1,
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        payload=b"unused", obj=obj,
    )
    asset = Asset(
        project_id=1, name="a", mime="image/webp", filename="a.webp",
        object_id=obj.id,
    )
    session.add(asset)
    await session.flush()
    await session.commit()

    assert await purge_image_rows(session, [row]) == 1

    assert (await _fresh(session, row)) is None
    stored = await _fresh_object(session, obj)
    assert stored is not None
    assert await _read_query(session, stored) == b"asset-and-image"
    assert (local_dir / obj.thumb_key).read_bytes() == b"thumb"
