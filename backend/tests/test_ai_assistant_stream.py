"""助手 SSE 端点与配置查询。"""
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.ai_assistant.runner as runner_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    async def fake_call(settings, messages):
        return "流式答案"
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)


async def _seed(session, username="alice", personal=True):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    if personal:
        session.add(AIConfig(name="sys", scope="system", base_url="http://ai.local/v1",
                             model="m1", api_key_enc=encrypt_secret("sk"),
                             default_all=True, ))
    await session.commit()
    await session.refresh(u)
    session.add(UserAIPermission(
        user_id=u.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    return u


async def test_stream_events(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        async with c.stream(
            "POST", "/api/v1/ai/assistant/stream",
            json={"message": "前置步骤怎么配", "locale": "zh-CN",
                  "context": {"route": "/projects"}},
            headers=_bearer("alice"),
        ) as r:
            body = (await r.aread()).decode()
    assert "event: open" in body
    assert "event: delta" in body
    assert "event: done" in body
    done = [line for line in body.splitlines()
            if line.startswith("data: ") and '"conversation_id"' in line][-1]
    payload = json.loads(done.removeprefix("data: "))
    assert payload["answer"] == "流式答案"
    assert payload["conversation_id"] > 0


@pytest.mark.pre_migration_v1("project")
async def test_stream_create_intent_carries_action(session):
    """创建意图 → done 帧带 action 卡（不调模型，answer 为空）。

    未授权 → kind=grant（授权卡在前，D9）；已授权 → kind=project 确认卡。
    """
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        # 未授权
        async with c.stream(
            "POST", "/api/v1/ai/assistant/stream",
            json={"message": "帮我创建一个项目，编码 t7s1，名称「流式项目」",
                  "locale": "zh-CN", "context": {"route": "/projects"}},
            headers=_bearer("alice"),
        ) as r:
            body = (await r.aread()).decode()
        done = [line for line in body.splitlines()
                if line.startswith("data: ") and '"action"' in line][-1]
        payload = json.loads(done.removeprefix("data: "))
        assert payload["action"] is not None
        assert payload["action"]["kind"] == "grant"
        assert payload["answer"] == ""

        # 授权后 → project 确认卡
        conv_id = payload["conversation_id"]
        from app.services.ai_assistant.authorize import authorize_grant

        await authorize_grant(
            session, user_id=1, conversation_id=conv_id,
            project_id=None, capability="project", action="create",
        )
        await session.commit()
        async with c.stream(
            "POST", "/api/v1/ai/assistant/stream",
            json={"conversation_id": conv_id,
                  "message": "帮我创建一个项目，编码 t7s2，名称「流式项目二」",
                  "locale": "zh-CN", "context": {"route": "/projects"}},
            headers=_bearer("alice"),
        ) as r:
            body = (await r.aread()).decode()
        done = [line for line in body.splitlines()
                if line.startswith("data: ") and '"action"' in line][-1]
        payload = json.loads(done.removeprefix("data: "))
        assert payload["action"]["kind"] == "project"
        assert payload["action"]["code"] == "t7s2"


async def test_config_reports_not_configured(session):
    await _seed(session, personal=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/ai/assistant/config", headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["configured"] is False


async def test_overlong_message_is_truncated_not_rejected(session):
    """超长消息要截断继续，不能 422。

    `runner` 本来就有 `text[:MESSAGE_LIMIT]`、提示词也有 `USER_CONTENT_LIMIT`，
    完全接得住长输入。原先路由上的 `max_length=8000` 把它变成 422，而
    FastAPI 的 422 `detail` 是数组，前端只认字符串 → 用户看到一条通用
    「AI 请求失败」，且草稿在发送前已被清空，正文直接没了。
    """
    await _seed(session)
    long_text = "前置步骤怎么配 " * 2000   # 16000 字，超原上限一倍
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        async with c.stream(
            "POST", "/api/v1/ai/assistant/stream",
            json={"message": long_text, "locale": "zh-CN", "context": {}},
            headers=_bearer("alice"),
        ) as r:
            assert r.status_code == 200, f"超长消息被拒：{r.status_code}"
            body = (await r.aread()).decode()
    assert "event: done" in body


async def test_empty_message_is_still_rejected(session):
    """去掉上限不等于放开空消息。"""
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/ai/assistant/stream",
            json={"message": "", "locale": "zh-CN", "context": {}},
            headers=_bearer("alice"),
        )
    assert r.status_code == 422
