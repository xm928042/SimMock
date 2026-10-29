"""全局会话与个人配置字段的模型级测试（不依赖 HTTP）。

注意：测试库由 ``Base.metadata.create_all`` 建，带真实外键，因此
``user_id`` / ``ai_config_id`` 必须指向已 flush 的父行，不能写死数字。
"""
from __future__ import annotations

from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_usage import AIUsage
from app.models.user import User


async def _user(session, username: str = "alice") -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    return user


async def _config(session, name: str = "sys") -> AIConfig:
    cfg = AIConfig(name=name, scope="system", base_url="http://x", model="m")
    session.add(cfg)
    await session.flush()
    return cfg


async def test_global_conversation_allows_null_project(session):
    user = await _user(session)
    conv = AIConversation(
        project_id=None, user_id=user.id, scope="global",
        kind="assistant", title="hello",
    )
    session.add(conv)
    await session.flush()
    assert conv.id is not None
    assert conv.project_id is None
    assert conv.user_id == user.id
    assert conv.scope == "global"


async def test_message_carries_context_and_config(session):
    user = await _user(session)
    cfg = await _config(session)
    conv = AIConversation(project_id=None, user_id=user.id, scope="global",
                          kind="assistant", title="t")
    session.add(conv)
    await session.flush()
    msg = AIMessage(conversation_id=conv.id, role="user", content="hi",
                    context={"route": "/projects", "project_id": 3},
                    ai_config_id=cfg.id)
    session.add(msg)
    await session.flush()
    assert msg.context == {"route": "/projects", "project_id": 3}
    assert msg.ai_config_id == cfg.id


async def test_usage_allows_null_project(session):
    user = await _user(session)
    row = AIUsage(project_id=None, user_id=user.id, ai_config_id=None,
                  model="m", prompt_tokens=1, completion_tokens=1, total_tokens=2)
    session.add(row)
    await session.flush()
    assert row.id is not None
    assert row.project_id is None


async def test_user_default_config_and_flag(session):
    cfg = await _config(session)
    cfg.allow_personal_use = True
    user = User(username="bob", password_hash="x", default_ai_config_id=cfg.id)
    session.add(user)
    await session.flush()
    assert user.default_ai_config_id == cfg.id
    assert cfg.allow_personal_use is True
