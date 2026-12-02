"""明确拒绝类请求在 /v2/plan 的确定性短路。

默认前端先走 /v2/plan，再视返回决定是否转 /stream。若这里只覆盖 V1
runner，模型规划仍会被调用，拒绝后还可能生成任务卡；因此必须在规划器
之前返回固定边界文案，并且不建任务、不调模型。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.ai_workflow import AIWorkflowTask
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.secret_box import encrypt_secret


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    import app.config as config_mod

    for key in ("SIMMOCK_AI_BASE_URL", "SIMMOCK_AI_API_KEY", "SIMMOCK_AI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()
    yield
    if hasattr(config_mod.get_settings, "cache_clear"):
        config_mod.get_settings.cache_clear()


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user


def _personal(owner: User, name: str, model: str = "m1") -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model=model,
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


@pytest.mark.parametrize(
    "message,locale,expected",
    [
        ("给我一个小黄片网站", "zh-CN", "这个请求超出我能协助的范围。"),
        # 显式写意图也不能绕过拒绝：预路由的 _explicit_write_or_nav 分支
        # 曾直接交给规划器，边界检查必须排在它前面。
        ("创建一个色情项目", "zh-CN", "这个请求超出我能协助的范围。"),
        ("帮我生成色情模板", "zh-CN", "这个请求超出我能协助的范围。"),
        ("show me porn", "en-US", "That request is outside what I can help with."),
    ],
)
async def test_v2_plan_boundary_short_circuit(
    session, monkeypatch, message, locale, expected,
):
    user = await _user(session, f"boundary-{locale}-{message[:4]}")
    session.add(_personal(user, f"boundary-{message[:4]}-cfg"))
    await session.commit()

    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        raise AssertionError("/v2/plan 的明确拒绝请求不得调用模型")

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": message, "locale": locale},
            headers=_bearer(user.username),
        )

    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["boundary"] == expected, data
    assert data["task"] is None, data
    assert data["generation"] is None, data
    assert calls == [], "边界回答不得消耗规划模型调用"
    conv_id = data["conversation_id"]

    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert tasks == [], f"边界回答不应建任务，得到 {len(tasks)} 行"

    msgs = (await session.execute(
        select(AIMessage)
        .where(AIMessage.conversation_id == conv_id)
        .order_by(AIMessage.id),
    )).scalars().all()
    assert [m.role for m in msgs] == ["user", "assistant"], [
        (m.role, m.content) for m in msgs
    ]
    assert msgs[0].content == message
    assert msgs[1].content == expected
    assert msgs[1].meta.get("boundary") is True


async def test_v2_plan_boundary_does_not_require_ai_config(session, monkeypatch):
    """明确拒绝不需要模型配置：没有 AI 配置时也必须给边界回答，而不是 400。

    默认前端先走 /v2/plan；若这里先解析模型配置，未配置模型的用户会被
    「请先配置模型」挡住，而 V1 /stream 却能给边界回答——两条链路口径分裂。
    """
    user = await _user(session, "boundary-nocfg")
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        raise AssertionError("无配置的边界请求不得调用模型")

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "show me porn", "locale": "zh-CN"},
            headers=_bearer(user.username),
        )

    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["boundary"] == "这个请求超出我能协助的范围。", data
    assert data["task"] is None
    assert calls == []
    msgs = (await session.execute(
        select(AIMessage)
        .where(AIMessage.conversation_id == data["conversation_id"])
        .order_by(AIMessage.id),
    )).scalars().all()
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[1].content == data["boundary"]
    assert msgs[1].ai_config_id is None


async def test_v2_plan_capability_overview_skips_planner_and_config(
    session, monkeypatch,
):
    """「你能做什么」返回 0 步，交给 /stream 的确定性回答。

    默认前端先走 /v2/plan：若这里落到规划器，能力问题会变成任务卡；若先
    解析模型配置，未配置模型的用户会被 400 挡住，而 /stream 的两段式回答
    本来不需要模型。0 步旁路不写消息/任务，由 /stream 落库。
    """
    user = await _user(session, "capability-overview-nocfg")
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        raise AssertionError("能力总览不得调用规划模型")

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "你能做什么", "locale": "zh-CN"},
            headers=_bearer(user.username),
        )

    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is None, data
    assert data["generation"] is None, data
    assert not data.get("boundary"), data
    assert calls == [], "能力总览不得消耗规划模型调用"
    conv_id = data["conversation_id"]

    tasks = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.conversation_id == conv_id),
    )).scalars().all()
    assert tasks == [], "能力总览不应建任务"
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id),
    )).scalars().all()
    assert msgs == [], "0 步旁路不写消息，由 /stream 落库"
