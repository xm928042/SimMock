"""消息生命周期：动作卡正文非空、删除转墓碑、resume 幂等。

对应 spec §5.3「助手消息有正文、墓碑、resume 三种形态」与验收 66 的
前置条件。三条判据都用**生产路径**验证，而不是为测试另写一份实现：

1. 动作卡消息必须由 ``runner.persist_action_card`` 落库（与真实动作卡同一
   个函数），``content.strip()`` 非空且含目标名——否则历史恢复后就是一条
   空气泡（2026-11-18 用户投诉的根因之一）。
2. 删除动作卡走 ``DELETE /conversations/{id}/messages/{mid}``：消息**不删行**，
   ``kind`` 变为 tombstone，``workflow_task_id``（task_id）与终态保留。
3. ``POST .../resume`` 返回 ``{status, message_id}``；连续两次不得新增用户
   消息，也不得触发任何跨引擎重发（本测试只数行数，行数变化即失败）。
"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.main import app
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assistant import conversations as conv_service
from app.services.ai_assistant import runner as runner_mod

API = "/api/v1/ai/assistant"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str) -> User:
    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _seed_conversation(session, user: User) -> AIConversation:
    conv = AIConversation(
        project_id=None, user_id=user.id, scope="global",
        kind="assistant", title="lifecycle",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


async def _count(session, model, *where) -> int:
    stmt = select(func.count()).select_from(model)
    for clause in where:
        stmt = stmt.where(clause)
    return int((await session.execute(stmt)).scalar_one())


async def test_action_card_message_answer_is_non_empty_and_names_target(session):
    """① 动作卡消息 content 非空且含目标名；历史读取返回 kind=action_card。"""
    user = await _seed(session, "alice")
    conv = await _seed_conversation(session, user)
    action = {
        "kind": "delete",
        "capability": "delete",
        "action": "delete",
        "target_type": "api",
        "targets": [{"id": 7, "type": "api", "name": "订单查询接口"}],
        "project_id": 1,
    }

    message = await runner_mod.persist_action_card(
        session, conv, action, locale="zh-CN",
    )

    assert message.content.strip() != "", "动作卡消息不得以空 answer 占位"
    assert "订单查询接口" in message.content, "完成态文案必须含目标名"
    assert message.meta["kind"] == "action_card"
    assert message.meta["action"] == action

    rows = await conv_service.list_messages(
        session, conversation_id=conv.id, user_id=user.id,
    )
    assert [row["kind"] for row in rows] == ["action_card"]
    assert rows[0]["content"] == message.content


async def test_deleted_action_card_becomes_tombstone_and_keeps_task_id(session):
    """② 删除动作卡 → 消息变 tombstone，行不删，task_id 与终态保留。"""
    user = await _seed(session, "alice")
    conv = await _seed_conversation(session, user)
    action = {
        "kind": "grant", "capability": "project", "action": "create",
        "code": "demo", "name": "订单中心",
    }
    message = await runner_mod.persist_action_card(
        session, conv, action, locale="zh-CN",
    )
    message.meta = {
        **message.meta,
        "workflow_task_id": 4242,
    }
    await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        response = await c.delete(
            f"{API}/conversations/{conv.id}/messages/{message.id}",
            params={"status": "cancelled"},
            headers=_bearer("alice"),
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "tombstone"
    assert body["meta"]["workflow_task_id"] == 4242, "墓碑必须保留 task_id"
    assert body["meta"]["tombstone_status"] == "cancelled"
    assert body["meta"]["action"] == action, "载荷保留，resume 才能恢复卡片"

    # 行没有被物理删除；历史读取的 kind 也是 tombstone。
    assert await _count(session, AIMessage, AIMessage.id == message.id) == 1
    # 测试 session 是 AUTOCOMMIT 但 identity map 仍缓存着删除前的 meta；
    # 过期后重读，才是在验证 HTTP 请求真正提交的结果。主键先取局部量：
    # expire_all 后访问 ORM 属性会在同步属性读取里触发 IO（MissingGreenlet）。
    conversation_id, owner_id = conv.id, user.id
    session.expire_all()
    rows = await conv_service.list_messages(
        session, conversation_id=conversation_id, user_id=owner_id,
    )
    assert rows[0]["kind"] == "tombstone"


async def test_resume_is_idempotent_and_never_appends_user_message(session):
    """③ resume 两次：返回同一 message_id，用户消息数与总消息数都不变。"""
    user = await _seed(session, "alice")
    conv = await _seed_conversation(session, user)
    session.add(AIMessage(
        conversation_id=conv.id, role="user", content="帮我建个项目",
    ))
    action = {
        "kind": "project", "capability": "project", "action": "create",
        "code": "demo", "name": "订单中心",
    }
    message = await runner_mod.persist_action_card(
        session, conv, action, locale="zh-CN",
    )
    await session.commit()
    user_count_before = await _count(
        session, AIMessage,
        AIMessage.conversation_id == conv.id, AIMessage.role == "user",
    )
    total_before = await _count(
        session, AIMessage, AIMessage.conversation_id == conv.id,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        # 先转墓碑，再 resume：幂等判据是「副作用不重复」，不是状态字符串相等。
        removed = await c.delete(
            f"{API}/conversations/{conv.id}/messages/{message.id}",
            params={"status": "cancelled"},
            headers=_bearer("alice"),
        )
        assert removed.status_code == 200, removed.text

        first = await c.post(
            f"{API}/conversations/{conv.id}/messages/{message.id}/resume",
            headers=_bearer("alice"),
        )
        assert first.status_code == 200, first.text
        assert first.json()["message_id"] == message.id
        assert isinstance(first.json()["status"], str)

        second = await c.post(
            f"{API}/conversations/{conv.id}/messages/{message.id}/resume",
            headers=_bearer("alice"),
        )
        assert second.status_code == 200, second.text
        assert second.json()["message_id"] == message.id, "resume 不得换消息"

    assert await _count(
        session, AIMessage,
        AIMessage.conversation_id == conv.id, AIMessage.role == "user",
    ) == user_count_before, "resume 不得新增用户消息（禁止跨引擎重发）"
    assert await _count(
        session, AIMessage, AIMessage.conversation_id == conv.id,
    ) == total_before, "resume 不得新增任何消息"
