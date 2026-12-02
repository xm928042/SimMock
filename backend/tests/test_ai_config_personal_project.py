"""项目上下文下的个人 AI 配置（2026-11-03 两级化）。

项目级配置已删除，project_id 只用于用量归属与成员校验；解析器在项目
上下文里仍然使用个人链。这里钉住两个用户可见语义：
- 带项目 id 的 /config 与真实请求同口径（不会因为项目没有 AI 行而「未配置」）；
- 会话选中的个人配置在 V1/V2/C4/C5/C8 各入口都沿用，不悄悄换回默认。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import app
from app.models.ai_config import AIConfig
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.secret_box import encrypt_secret


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    for key in ("SIMMOCK_AI_BASE_URL", "SIMMOCK_AI_API_KEY", "SIMMOCK_AI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _project(session, owner: User, code: str) -> Project:
    project = Project(code=code, name=code, owner_id=owner.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


def _personal(owner: User, name: str, model: str = "m1") -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model=model,
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


async def test_config_endpoint_reports_personal_in_project_context(session):
    """带项目 id 的 /config 不能因为项目没有 AI 行而说「未配置」。"""
    user = await _user(session, "pp6")
    project = await _project(session, user, "pp6")
    session.add(_personal(user, "panel-personal", model="panel-model"))
    await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.get(
            "/api/v1/ai/assistant/config",
            params={"project_id": project.id},
            headers=_bearer("pp6"),
        )
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert body["configured"] is True, body
    assert body["model"] == "panel-model"
    assert body["name"] == "panel-personal"


async def test_v2_plan_uses_selected_personal_config(session, monkeypatch):
    """用户显式选中的个人配置必须优先于个人默认/最新，不被项目上下文丢掉。"""
    import app.services.ai_assist as ai_mod

    user = await _user(session, "pp7")
    project = await _project(session, user, "pp7")
    default = _personal(user, "default-personal", model="default-model")
    session.add(default)
    await session.commit()
    await session.refresh(default)
    user.default_ai_config_id = default.id
    selected = _personal(user, "selected-personal", model="planner-model")
    session.add(selected)
    await session.commit()
    await session.refresh(selected)

    seen: dict[str, str] = {}

    async def fake_llm(settings, messages):
        seen["model"] = settings.model
        return """{
          "plan_version": "2",
          "goal": "Create a follow-up API",
          "summary": "Create one API after the project exists.",
          "steps": [{
            "step_id": "make_api", "tool": "api.create", "title": "Create API",
            "input": {"project_id": 1, "method": "GET", "path": "/probe"},
            "depends_on": []
          }],
          "clarifications": []
        }"""

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "在这个项目里再加一个接口",
                "project_id": project.id,
                "selected_config_id": selected.id,
                "locale": "zh-CN",
            },
            headers=_bearer("pp7"),
        )
    assert response.status_code == 200, response.text[:500]
    assert seen.get("model") == "planner-model"


async def test_generation_services_forward_selected_personal_config(
    session, monkeypatch,
):
    """C4/C5/C8 三个生成入口都把会话选中的个人配置传给解析器。"""
    from types import SimpleNamespace

    import app.services.ai_assist as ai_mod

    user = await _user(session, "pp10")
    project = await _project(session, user, "pp10")
    default = _personal(user, "default-personal", model="default-model")
    session.add(default)
    await session.commit()
    await session.refresh(default)
    user.default_ai_config_id = default.id
    selected = _personal(user, "selected-personal", model="selected-model")
    session.add(selected)
    await session.commit()
    await session.refresh(selected)

    seen: list[str] = []

    async def fake_llm(settings, messages):
        seen.append(settings.model)
        return "not-json"

    monkeypatch.setattr(ai_mod, "_call_llm", fake_llm)
    await ai_mod.assist(
        session, project.id, "生成一个响应模板", user=user,
        preferred_config_id=selected.id,
    )
    assert seen and set(seen) == {"selected-model"}, seen

    seen.clear()
    await ai_mod.generate_pre_steps(
        session, project.id, "给接口加前置步骤",
        allowed_ids={1}, catalog="- op_id=1｜查订单｜db_query｜SELECT 1",
        user=user, preferred_config_id=selected.id,
    )
    assert seen and set(seen) == {"selected-model"}, seen

    seen.clear()

    async def fake_digest(*_a, **_k):
        return "{}"

    monkeypatch.setattr(ai_mod, "_fetch_schema_digest", fake_digest)
    ds = SimpleNamespace(
        id=1, project_id=project.id, name="ds", db_type="sqlite",
    )
    await ai_mod.generate_sql(
        session, ds, "查订单", user=user,
        preferred_config_id=selected.id,
    )
    assert seen and set(seen) == {"selected-model"}, seen


async def test_config_endpoint_honors_conversation_selection(session):
    """面板 /config 必须与真实请求同口径；pinned 失效时 fail-closed。"""
    from app.services.ai_assistant.conversations import create_global_conversation

    user = await _user(session, "pp11")
    project = await _project(session, user, "pp11")
    default = _personal(user, "default-personal", model="default-model")
    session.add(default)
    await session.commit()
    await session.refresh(default)
    user.default_ai_config_id = default.id
    picked = _personal(user, "picked-personal", model="picked-model")
    session.add(picked)
    await session.commit()
    await session.refresh(picked)
    conv = await create_global_conversation(
        session, user_id=user.id, title="t", selected_config_id=picked.id,
    )

    params = {"project_id": project.id, "conversation_id": conv.id}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.get(
            "/api/v1/ai/assistant/config", params=params,
            headers=_bearer("pp11"),
        )
        assert response.status_code == 200, response.text[:300]
        body = response.json()
        assert body["configured"] is True, body
        assert body["model"] == "picked-model", body
        assert body["name"] == "picked-personal", body

        picked.is_enabled = False
        await session.commit()
        response = await client.get(
            "/api/v1/ai/assistant/config", params=params,
            headers=_bearer("pp11"),
        )
        assert response.status_code == 200, response.text[:300]
        assert response.json()["configured"] is False, response.json()
        assert response.json()["selected_config_invalid"] is True
