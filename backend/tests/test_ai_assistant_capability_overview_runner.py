"""能力总览的 runner 集成测试（真实 DB fixture）。

与 ``test_ai_assistant_capability_overview.py`` 的分工：那个文件是纯逻辑
（路由正则、回答构造、源码形状），本文件验证 ``run_assistant_turn`` 的
真实落库路径——不调模型、不写 citations、权限快照进入回答。
"""
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assistant.runner as runner_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import (
    UserAIPermissions, set_permissions,
)
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.secret_box import encrypt_secret

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


async def _seed(session, username="capability-overview"):
    u = User(username=username, password_hash="x")
    session.add(u)
    session.add(AIConfig(
        name="sys", scope="system", base_url="http://ai.local/v1",
        model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
    ))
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


async def test_capability_overview_is_deterministic_and_uncited(
    session, _mock_llm,
):
    """「你能做什么」：两段式确定性回答，不调模型、不带引用。"""
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="你能做什么",
        locale="zh-CN", context={},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.answer.startswith("### 我可以帮你做这些事")
    assert "#### 查与解释" in turn.answer
    assert "#### 执行写操作" in turn.answer
    assert "已开启" in turn.answer
    # 用户不想要「依据 23.1」和无关小节的参考手册 chip。
    assert "23.1" not in turn.answer
    assert turn.citations == []
    assert _mock_llm.messages == [], "能力总览不得调用模型"
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == turn.conversation_id)
        .order_by(AIMessage.id),
    )).scalars().all()
    assert msgs[-1].content == turn.answer
    assert msgs[-1].meta.get("capability_overview") is True


async def test_capability_overview_reflects_closed_permissions(
    session, _mock_llm,
):
    """权限全关时不能承诺「确认后执行」；只给人工步骤。"""
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="你能做什么",
        locale="zh-CN", context={},
        permissions=UserAIPermissions(False, False, False, False),
    )
    assert "所有写操作权限均未开启" in turn.answer
    assert "确认后才执行" not in turn.answer
    assert "开启方式" in turn.answer
    assert turn.citations == []
    assert _mock_llm.messages == [], "能力总览不得调用模型"


async def test_stream_capability_overview_without_ai_config(
    session, _mock_llm,
):
    """没有 AIConfig 也必须能从真实 /stream 拿到两段式回答。

    审计 P2-5：此前只测了 /v2/plan 无配置，runner 测试的 _seed 总是种
    AIConfig。真实链路是 /v2/plan 返回 0 步 → 前端转 /stream；如果 /stream
    在能力分支之前解析模型配置，就会变成 400。
    """
    u = User(username="capability-overview-nocfg", password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    await set_permissions(
        session, u.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        async with client.stream(
            "POST", "/api/v1/ai/assistant/stream",
            json={"message": "你能做什么", "locale": "zh-CN", "context": {}},
            headers={
                "Authorization": f"Bearer {create_access_token(u.username)}",
            },
        ) as response:
            body = (await response.aread()).decode()

    assert "event: done" in body
    done = [
        line for line in body.splitlines()
        if line.startswith("data: ") and '"conversation_id"' in line
    ][-1]
    payload = json.loads(done.removeprefix("data: "))
    assert payload["answer"].startswith("### 我可以帮你做这些事")
    assert "已开启" in payload["answer"]
    assert payload["citations"] == []
    assert payload["error"] is None
    assert payload["ai_config_id"] is None
    assert _mock_llm.messages == [], "能力总览不得调用模型"
