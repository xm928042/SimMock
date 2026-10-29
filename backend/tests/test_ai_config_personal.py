"""无项目上下文的 AI 配置解析（个人可用系统配置）。"""
from __future__ import annotations

import pytest

from app.config import get_settings
from app.models.ai_config import AIConfig
from app.models.user import User
from app.services.ai_assist import resolve_ai_settings
from app.services.ai_usage import record_usage
from app.services.secret_box import encrypt_secret


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("MOCKAPI_AI_BASE_URL", raising=False)
    monkeypatch.delenv("MOCKAPI_AI_API_KEY", raising=False)
    monkeypatch.delenv("MOCKAPI_AI_MODEL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _user(session, username="alice", **kw):
    u = User(username=username, password_hash="x", **kw)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


def _cfg(name, model="m1", priority=None, allow=True, enabled=True):
    return AIConfig(
        name=name, scope="system", base_url="http://ai.local/v1", model=model,
        api_key_enc=encrypt_secret("sk-test"), priority=priority,
        allow_personal_use=allow, is_enabled=enabled,
    )


async def test_personal_config_used_without_project(session):
    u = await _user(session)
    session.add(_cfg("sys-personal", model="m1", priority=1))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None
    assert s.source == "personal"
    assert s.model == "m1"


async def test_user_default_wins(session):
    u = await _user(session)
    first = _cfg("first", model="m1", priority=1)
    second = _cfg("second", model="m2", priority=2)
    session.add_all([first, second])
    await session.commit()
    await session.refresh(second)
    u.default_ai_config_id = second.id
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m2"
    assert s.source == "personal"


async def test_default_not_personal_falls_back(session):
    u = await _user(session)
    normal = _cfg("normal", model="m-normal", priority=1, allow=False)
    personal = _cfg("personal", model="m-personal", priority=2, allow=True)
    session.add_all([normal, personal])
    await session.commit()
    await session.refresh(normal)
    u.default_ai_config_id = normal.id
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m-personal"


async def test_no_personal_config_falls_back_to_env(session, monkeypatch):
    u = await _user(session)
    session.add(_cfg("normal", allow=False))
    await session.commit()
    monkeypatch.setenv("MOCKAPI_AI_BASE_URL", "http://env.local/v1")
    monkeypatch.setenv("MOCKAPI_AI_API_KEY", "env-key")
    monkeypatch.setenv("MOCKAPI_AI_MODEL", "env-model")
    get_settings.cache_clear()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.source == "env"
    assert s.model == "env-model"


async def test_record_usage_allows_null_project(session):
    u = await _user(session)
    row = await record_usage(
        session, project_id=None, user_id=u.id, model="m1",
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    )
    assert row is not None
    assert row.project_id is None
