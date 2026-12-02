"""`/stream` 接收 page_state / generation_hint，派生上下文不落库（Task 3）。

契约（统一入口 spec）：
- 请求模型收下 ``page_state`` 与 ``generation_hint``；page_state 经 Task 1
  的 ``parse_page_state`` 解析后以 ``model_dump()`` 传给 runner；hint 截到
  4000 字符；非法 page_state 归 None（仍正常回答）。
- runner 把它们放进 ``ctx["_page_state"]`` / ``ctx["_generation_hint"]``，
  合并页面路由 hints 后再判定；这两把键只供动作分支消费，**绝不进入**
  ``AIMessage.context``。
"""

from __future__ import annotations

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.routers.ai_assistant as ai_assistant_mod
import app.services.ai_assistant.runner as runner_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import ActionOutcome, AssistantTurn
from app.services.secret_box import encrypt_secret

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as c:
        yield c


async def _seed_user(session, username: str = "task3") -> User:
    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    # 通用问答路径要真的走到模型调用（_call_llm 在用例里打桩），先有一条
    # 可用的系统配置；与 test_ai_assistant_stream.py 的种子同口径。
    session.add(AIConfig(
        name="sys", scope="system", base_url="http://ai.local/v1",
        model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
    ))
    await session.commit()
    await session.refresh(user)
    return user


async def test_stream_passes_parsed_page_state_and_truncated_hint(
    client, session, monkeypatch,
):
    """路由层：page_state 解析成模型 dump，hint 截到 4000 后交给 runner。"""
    await _seed_user(session)
    captured: dict = {}

    async def fake_turn(session_, user, **kwargs):
        captured.update(kwargs)
        return AssistantTurn(conversation_id=1, answer="ok")

    monkeypatch.setattr(ai_assistant_mod, "run_assistant_turn", fake_turn)
    res = await client.post(
        "/api/v1/ai/assistant/stream",
        headers=_bearer("task3"),
        json={
            "message": "生成模板",
            "generation_hint": "h" * 4001,
            "page_state": {
                "kind": "example_editor", "project_id": 1,
                "api_id": 2, "current_body": "{}",
            },
        },
    )
    assert res.status_code == 200
    assert captured["page_state"]["kind"] == "example_editor"
    assert captured["page_state"]["api_id"] == 2
    assert len(captured["generation_hint"]) == 4000


async def test_invalid_page_state_falls_back_to_none(client, session, monkeypatch):
    """非法 page_state 不能把 /stream 打成 422/500：传 None，照常回答。"""
    await _seed_user(session, "task3invalid")
    captured: dict = {}

    async def fake_turn(session_, user, **kwargs):
        captured.update(kwargs)
        return AssistantTurn(conversation_id=1, answer="ok")

    monkeypatch.setattr(ai_assistant_mod, "run_assistant_turn", fake_turn)
    res = await client.post(
        "/api/v1/ai/assistant/stream",
        headers=_bearer("task3invalid"),
        json={
            "message": "生成模板",
            "page_state": {"kind": "example_editor", "project_id": "not-int"},
        },
    )
    assert res.status_code == 200
    assert captured["page_state"] is None


async def test_page_state_and_hint_are_not_persisted(session, monkeypatch):
    """runner 真实执行：派生上下文只进动作分支，不进 AIMessage.context。"""
    user = await _seed_user(session, "task3persist")
    captured: dict = {}

    async def fake_template(
        session_, user_, conv, plan, text, ctx, locale="zh-CN", history=None,
    ):
        captured.update(ctx)
        captured["plan_capability"] = plan.capability
        return ActionOutcome({
            "kind": "diff",
            "capability": "response_template",
            "action": "update",
            "project_id": 1,
            "example_id": 2,
        })

    monkeypatch.setattr(runner_mod, "_template_action", fake_template)
    turn = await runner_mod.run_assistant_turn(
        session, user,
        conversation_id=None,
        message="生成模板",
        locale="zh-CN",
        context={"route": "/projects"},
        page_state={
            "kind": "example_editor", "project_id": 1,
            "api_id": 2, "current_body": "{}",
        },
        generation_hint="请补充错误码字段",
        permissions=_ALL_PERMISSIONS,
    )

    assert turn.action is not None
    assert captured["plan_capability"] == "generate_template"
    # 页面 hints 与派生键都进了动作层上下文（供 C4/C8 消费）。
    assert captured["page_kind"] == "example_editor"
    assert captured["project_id"] == 1
    assert captured["_page_state"]["kind"] == "example_editor"
    assert captured["_generation_hint"] == "请补充错误码字段"

    row = (await session.execute(
        select(AIMessage).where(AIMessage.role == "user")
    )).scalars().one()
    persisted = row.context or {}
    assert persisted.get("route") == "/projects"
    assert "_page_state" not in persisted
    assert "_generation_hint" not in persisted
    assert "generation_hint" not in str(persisted)


async def test_generation_hint_not_sent_to_manual_answer_prompt(
    session, monkeypatch,
):
    """通用问答的模型提示词不得带 hint 原文 / 页面正文（评审 Important）。

    page_state 只是意图先验；计划落到 manual_answer（或显式写/导航降级）时，
    hint 与 current_body 都不属于本轮生成分支，不能出现在任何 message 里。
    """
    user = await _seed_user(session, "task3prompt")
    captured: dict = {}

    async def fake_call(settings, messages):
        captured["messages"] = messages
        return "手册答案"

    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    turn = await runner_mod.run_assistant_turn(
        session, user,
        conversation_id=None,
        message="这个接口怎么配置",
        locale="zh-CN",
        context={"route": "/projects"},
        page_state={
            "kind": "example_editor", "project_id": 1, "api_id": 2,
            "current_body": "SECRET_BODY_XYZ",
        },
        generation_hint="SECRET_HINT_XYZ",
        permissions=_ALL_PERMISSIONS,
    )

    assert turn.answer == "手册答案"
    messages = captured["messages"]
    for item in messages:
        content = item.get("content") or ""
        assert "SECRET_HINT_XYZ" not in content
        assert "SECRET_BODY_XYZ" not in content
    # 公开上下文仍照常进入 PAGE CONTEXT（剥离只针对派生键）。
    assert '"route": "/projects"' in messages[-1]["content"]


async def test_c8_action_still_receives_hint_and_page_state(session, monkeypatch):
    """C8 从 routing_ctx 拿派生上下文，不受通用问答剥离影响。"""
    user = await _seed_user(session, "task3c8")
    captured: dict = {}

    async def fake_sql(session_, user_, conv, plan, text, ctx):
        captured.update(ctx)
        captured["plan_capability"] = plan.capability
        return ActionOutcome({
            "kind": "diff",
            "capability": "sql",
            "payload_kind": "sql",
            "action": "create",
            "project_id": 1,
        })

    monkeypatch.setattr(runner_mod, "_sql_action", fake_sql)
    turn = await runner_mod.run_assistant_turn(
        session, user,
        conversation_id=None,
        message="生成 SQL 查询订单",
        locale="zh-CN",
        context={},
        page_state={"kind": "bank_op", "project_id": 1, "operation_id": None},
        generation_hint="只查近七天",
        permissions=_ALL_PERMISSIONS,
    )

    assert turn.action is not None
    assert captured["plan_capability"] == "generate_sql"
    assert captured["_generation_hint"] == "只查近七天"
    assert captured["page_kind"] == "bank_op"
    assert captured["_page_state"]["kind"] == "bank_op"
