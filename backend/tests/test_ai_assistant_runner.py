"""助手回合：路由 → 检索/查询 → LLM（mock）→ 落库 → 用量。"""
from __future__ import annotations

import pytest
from sqlalchemy import select

import app.services.ai_assistant.runner as runner_mod
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.user import User
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.secret_box import encrypt_secret


async def _seed(session, username="alice"):
    u = User(username=username, password_hash="x")
    session.add(u)
    session.add(AIConfig(name="sys", scope="system", base_url="http://ai.local/v1",
                         model="m1", api_key_enc=encrypt_secret("sk"),
                         allow_personal_use=True, priority=1))
    await session.commit()
    await session.refresh(u)
    return u


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    async def fake_call(settings, messages):
        fake_call.messages = messages
        return "这是答案"
    fake_call.messages = []
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    yield fake_call


async def test_manual_turn_persists_and_cites(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="前置步骤怎么配",
        locale="zh-CN", context={"route": "/projects"},
    )
    assert turn.answer == "这是答案"
    assert turn.citations
    conv = (await session.execute(
        select(AIConversation).where(AIConversation.id == turn.conversation_id)
    )).scalar_one()
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv.id)
    )).scalars().all()
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[0].context == {"route": "/projects"}


async def test_navigate_turn_returns_route(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="打开项目列表",
        locale="zh-CN", context={},
    )
    assert turn.navigate == {"route": "projects"}


async def test_long_message_is_truncated(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="问" * 5000,
        locale="zh-CN", context={},
    )
    assert turn.error is None
    assert len(_mock_llm.messages[-1]["content"]) <= 4000
