"""助手回合：路由 → 检索/查询 → LLM（mock）→ 落库 → 用量。"""
from __future__ import annotations

import asyncio
import time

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


async def test_manual_sections_run_off_the_event_loop(monkeypatch):
    """手册检索是 CPU 密集的同步函数，必须放进线程池。

    它跑在事件循环上的话，一条长消息就能让**所有用户**的接口一起卡住
    （修复前 8000 字英文实测 23s，且连本请求的响应头都发不出去）。

    验证方式是量调度：把一个「阻塞 0.3s」的函数顶替检索，同时跑一个每 5ms
    自增的协程。走线程池，协程在这 0.3s 里推进约 60 次；跑在事件循环上则
    一次都推不动。这里用 mock 是不得已——真实检索已经被优化到几毫秒，
    调度差异观察不到，而这条测试要钉的恰恰是「调度方式」本身。
    """
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    def blocking_search(query, locale, limit=3):
        time.sleep(0.3)
        return []

    monkeypatch.setattr(runner_mod, "search_manual", blocking_search)
    task = asyncio.create_task(ticker())
    await asyncio.sleep(0)  # 让 ticker 先拿到第一次调度
    try:
        await runner_mod._manual_sections("x", "zh-CN")
    finally:
        task.cancel()
    assert ticks >= 20, f"检索阻塞期间事件循环只推进了 {ticks} 次 —— 它没走线程池"
