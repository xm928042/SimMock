"""助手 SSE 端点与配置查询。"""
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.ai_assistant.runner as runner_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.user import User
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
                             allow_personal_use=True, priority=1))
    await session.commit()
    await session.refresh(u)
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


async def test_config_reports_not_configured(session):
    await _seed(session, personal=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/ai/assistant/config", headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["configured"] is False
