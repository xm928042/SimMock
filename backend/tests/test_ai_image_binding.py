"""图片绑定到消息（Task 12）。

跑法（需要 MySQL，session 来自 conftest）：

    pytest tests/test_ai_image_binding.py -q

覆盖 brief 的四项校验：跨 user / 重复绑定 / 过期 / 单会话配额，
以及成功路径写 conversation_id/message_id 与 ``meta.image_ids``。
"""

from __future__ import annotations

import base64
import hashlib
import itertools
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.errors import I18nValueError
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_image import AIImage
from app.models.storage_object import StorageObject
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.services.ai_image_binding import bind_images


_IMG_SEQ = itertools.count(1)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _user(session, username: str = "alice") -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _conversation(session, user: User, title: str = "c") -> AIConversation:
    conv = AIConversation(user_id=user.id, scope="global", kind="assistant",
                          title=title)
    session.add(conv)
    await session.flush()
    return conv


async def _message(session, conv: AIConversation, role: str = "user") -> AIMessage:
    msg = AIMessage(conversation_id=conv.id, role=role, content="hi")
    session.add(msg)
    await session.flush()
    return msg


async def _image(
    session,
    user: User,
    *,
    size_bytes: int = 64,
    expires_at: datetime | None = None,
    conversation_id: int | None = None,
    message_id: int | None = None,
) -> AIImage:
    """造一条可读图片行（db 后端，字节真实存在，方便后续历史回填读取）。"""
    raw = f"image-{user.id}-{size_bytes}-{conversation_id}-{next(_IMG_SEQ)}".encode()
    obj = StorageObject(
        source="db",
        mime="image/webp",
        size_bytes=size_bytes,
        thumb_size_bytes=0,
        sha256=hashlib.sha256(raw).hexdigest(),
        content_b64=base64.b64encode(raw).decode("ascii"),
    )
    session.add(obj)
    await session.flush()
    row = AIImage(
        user_id=user.id,
        conversation_id=conversation_id,
        message_id=message_id,
        object_id=obj.id,
        expires_at=expires_at,
    )
    session.add(row)
    await session.flush()
    return row


async def _set_setting(session, key: str, value: str) -> None:
    session.add(SystemSetting(key=key, value=value))
    await session.flush()


async def _fresh(session, row):
    """AUTOCOMMIT 会话下直接按 id 重新取，避免 identity-map 的陈旧对象。"""
    return await session.get(type(row), row.id)


async def test_bind_success_writes_ids_and_meta(session):
    user = await _user(session)
    conv = await _conversation(session, user)
    msg = await _message(session, conv)
    a = await _image(session, user)
    b = await _image(session, user)

    await bind_images(
        session,
        user_id=user.id,
        image_ids=[b.id, a.id],
        conversation_id=conv.id,
        message_row=msg,
        per_message_max=4,
    )

    a = await _fresh(session, a)
    b = await _fresh(session, b)
    msg = await _fresh(session, msg)
    assert a.conversation_id == conv.id and a.message_id == msg.id
    assert b.conversation_id == conv.id and b.message_id == msg.id
    # 写库按 id 排序，保证同一请求多次读取顺序稳定
    assert msg.meta == {"image_ids": sorted([a.id, b.id])}


async def test_bind_rejects_other_users_image_without_mutating_anything(session):
    alice = await _user(session, "alice")
    bob = await _user(session, "bob")
    conv = await _conversation(session, bob)
    msg = await _message(session, conv)
    mine = await _image(session, bob)
    stolen = await _image(session, alice)

    try:
        await bind_images(
            session, user_id=bob.id, image_ids=[mine.id, stolen.id],
            conversation_id=conv.id, message_row=msg, per_message_max=4,
        )
    except ValueError as exc:
        assert isinstance(exc, I18nValueError)
        assert exc.i18n_key == "errors.ai.imageInvalid"
    else:  # pragma: no cover - 没抛就是实现失守
        raise AssertionError("跨用户图片必须整批拒绝")

    mine = await _fresh(session, mine)
    stolen = await _fresh(session, stolen)
    msg = await _fresh(session, msg)
    assert mine.conversation_id is None and mine.message_id is None
    assert stolen.conversation_id is None and stolen.message_id is None
    assert msg.meta is None


async def test_bind_rejects_rebinding_same_batch(session):
    user = await _user(session)
    conv = await _conversation(session, user)
    msg = await _message(session, conv)
    img = await _image(session, user)

    await bind_images(
        session, user_id=user.id, image_ids=[img.id],
        conversation_id=conv.id, message_row=msg, per_message_max=4,
    )

    other_conv = await _conversation(session, user, title="other")
    other_msg = await _message(session, other_conv)
    try:
        await bind_images(
            session, user_id=user.id, image_ids=[img.id],
            conversation_id=other_conv.id, message_row=other_msg,
            per_message_max=4,
        )
    except ValueError as exc:
        assert isinstance(exc, I18nValueError)
        assert exc.i18n_key == "errors.ai.imageInvalid"
    else:  # pragma: no cover
        raise AssertionError("重复绑定必须整批拒绝")

    img = await _fresh(session, img)
    assert img.conversation_id == conv.id and img.message_id == msg.id


async def test_bind_rejects_expired_image(session):
    user = await _user(session)
    conv = await _conversation(session, user)
    msg = await _message(session, conv)
    expired = await _image(session, user, expires_at=_utcnow() - timedelta(seconds=1))

    try:
        await bind_images(
            session, user_id=user.id, image_ids=[expired.id],
            conversation_id=conv.id, message_row=msg, per_message_max=4,
        )
    except ValueError as exc:
        assert isinstance(exc, I18nValueError)
        assert exc.i18n_key == "errors.ai.imageExpired"
    else:  # pragma: no cover
        raise AssertionError("过期图片必须拒绝")

    expired = await _fresh(session, expired)
    assert expired.conversation_id is None and expired.message_id is None
    assert (await _fresh(session, msg)).meta is None


async def test_bind_rejects_session_quota_overflow(session):
    user = await _user(session)
    conv = await _conversation(session, user)
    msg = await _message(session, conv)
    # 配额 1MB；会话里已绑 700KB，新批 700KB → 超限
    await _set_setting(session, "ai_image_session_quota_mb", "1")
    old_msg = await _message(session, conv, role="user")
    await _image(
        session, user, size_bytes=700 * 1024,
        conversation_id=conv.id, message_id=old_msg.id,
    )
    incoming = await _image(session, user, size_bytes=700 * 1024)

    try:
        await bind_images(
            session, user_id=user.id, image_ids=[incoming.id],
            conversation_id=conv.id, message_row=msg, per_message_max=4,
        )
    except ValueError as exc:
        assert isinstance(exc, I18nValueError)
        assert exc.i18n_key == "errors.ai.imageQuotaExceeded"
        assert set(exc.i18n_params) == {"p1", "p2"}
    else:  # pragma: no cover
        raise AssertionError("超出单会话配额必须拒绝")

    incoming = await _fresh(session, incoming)
    assert incoming.conversation_id is None and incoming.message_id is None
    assert (await _fresh(session, msg)).meta is None


async def test_bind_succeeds_exactly_at_quota_boundary(session):
    """边界取「≤ 配额」：刚好等于配额必须放行（与上传侧同口径）。"""
    user = await _user(session)
    conv = await _conversation(session, user)
    msg = await _message(session, conv)
    await _set_setting(session, "ai_image_session_quota_mb", "1")
    img = await _image(session, user, size_bytes=1024 * 1024)

    await bind_images(
        session, user_id=user.id, image_ids=[img.id],
        conversation_id=conv.id, message_row=msg, per_message_max=4,
    )
    assert (await _fresh(session, img)).message_id == msg.id


async def test_bind_rejects_too_many_images(session):
    user = await _user(session)
    conv = await _conversation(session, user)
    msg = await _message(session, conv)
    a = await _image(session, user)
    b = await _image(session, user)

    try:
        await bind_images(
            session, user_id=user.id, image_ids=[a.id, b.id],
            conversation_id=conv.id, message_row=msg, per_message_max=1,
        )
    except ValueError as exc:
        assert isinstance(exc, I18nValueError)
        assert exc.i18n_key == "errors.ai.imageCountExceeded"
    else:  # pragma: no cover
        raise AssertionError("超过单条消息上限必须拒绝")

    assert (await _fresh(session, msg)).meta is None


async def test_bind_empty_is_noop(session):
    user = await _user(session)
    conv = await _conversation(session, user)
    msg = await _message(session, conv)

    await bind_images(
        session, user_id=user.id, image_ids=[],
        conversation_id=conv.id, message_row=msg, per_message_max=4,
    )
    assert (await _fresh(session, msg)).meta is None
    assert (await session.execute(select(AIImage))).scalars().all() == []


async def test_concurrent_bind_second_fails_after_first_commit(
    session, monkeypatch,
):
    """修复轮 E：两张不同 session 交错时，第二个条件 UPDATE 必须 rowcount=0。"""
    from sqlalchemy import select as _select, text as _text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.config import get_settings

    alice = await _user(session, "alice")
    conv = await _conversation(session, alice)
    img = await _image(session, alice)
    msg1 = await _message(session, conv)
    msg2 = await _message(session, conv)
    await session.commit()

    engine = create_async_engine(get_settings().db_url, isolation_level="AUTOCOMMIT")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    gate = __import__("asyncio").Event()
    both_read = __import__("asyncio").Event()
    reads = [0]
    real_execute = bind_images.__globals__["AsyncSession"].execute

    async def interleave(self, stmt, *args, **kwargs):
        compiled = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        is_bind_update = (
            compiled.lstrip().upper().startswith("UPDATE")
            and "simmock_ai_images" in compiled
        )
        if is_bind_update:
            reads[0] += 1
            if reads[0] == 1:
                gate.set()
                await both_read.wait()
            else:
                await gate.wait()
                both_read.set()
        return await real_execute(self, stmt, *args, **kwargs)

    monkeypatch.setattr(
        bind_images.__globals__["AsyncSession"], "execute", interleave,
    )
    try:
        async def one(sess, msg):
            # 每个并发 session 各自取自己的 ORM 行，避免跨 session 复用对象
            row = (await sess.execute(
                _select(AIMessage).where(AIMessage.id == msg.id),
            )).scalar_one()
            try:
                await bind_images(
                    sess,
                    user_id=alice.id,
                    image_ids=[img.id],
                    conversation_id=conv.id,
                    message_row=row,
                    per_message_max=4,
                )
                await sess.commit()
                return "ok"
            except I18nValueError as exc:
                await sess.rollback()
                return exc.i18n_key

        async with maker() as s1, maker() as s2:
            r1, r2 = await __import__("asyncio").gather(
                one(s1, msg1), one(s2, msg2),
            )
    finally:
        await engine.dispose()

    assert sorted([r1, r2]) == ["errors.ai.imageInvalid", "ok"], (r1, r2)
    # AUTOCOMMIT 下两次条件 UPDATE 只有一行生效；按 id 重新查最新状态
    raw = (await session.execute(
        _text("SELECT message_id, conversation_id FROM simmock_ai_images WHERE id=:i"),
        {"i": img.id},
    )).one()
    assert raw[0] in (msg1.id, msg2.id), raw
    assert raw[1] == conv.id, raw
