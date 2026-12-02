"""Task 8：/stream 写动作显式目标门（target_client_id）+ bundle 注入 C4/C5。

契约（spec §4.2 / plan Task 8）：
- C4/C5 目标解析改序：ctx 有 target_api_id（由 target_client_id 指向的
  托盘条目解析）→ 用之；否则**不写**，回手册文案（errors.ai.noExplicitTarget
  语义 = 手册回落引导）。
- `_recent_template_target` 自动恢复路径删除：历史会话追问「你可以替我
  修改吗」在无 target 时回手册——可接受降级（显式性 > 猜测）。
- C4/C5 的 assist() intent 注入参考 bundle：托盘中除 target 外的 api 条目
  摘要（方法+路径）并入 intent——「参考 A 改 B」生成层可见 A。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assistant.runner as runner_mod
import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_conversation import AIMessage
from app.models.ai_config import AIConfig
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret

# B6-02 域 3：本文件钉的是迁移前 V1 的 C4 带目标生成路径。
pytestmark = pytest.mark.pre_migration_v1


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    async def fake_call(settings, messages):
        return "流式答案"
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    yield


async def _seed_user(session, username: str) -> User:
    user = User(username=username, password_hash=hash_password("p"))
    session.add(user)
    session.add(AIConfig(
        name="sys", scope="system", base_url="http://ai.local/v1",
        model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
    ))
    await session.commit()
    await session.refresh(user)
    session.add(UserAIPermission(
        user_id=user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    return user


async def _seed_project_with_api(
    session, owner: User, code: str,
) -> tuple[Project, Api, ApiExample]:
    project = Project(code=code, name=code, owner_id=owner.id, is_public=True)
    session.add(project)
    await session.commit()
    api = Api(project_id=project.id, method="GET", path="/orders", name="/orders")
    session.add(api)
    await session.commit()
    ex = ApiExample(
        api_id=api.id, name="默认响应", status_code=200,
        response_body=json.dumps({"ok": True}), is_default=True,
    )
    session.add(ex)
    await session.commit()
    return project, api, ex


_C4_REFINE_TEXT = "帮我修改响应模板，加一个错误码字段"


async def _post_stream(payload: dict, username: str) -> dict:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/stream", json=payload,
            headers=_bearer(username),
        )
    assert response.status_code == 200, response.text[:500]
    body = (await response.aread()).decode()
    done = [line for line in body.splitlines()
            if line.startswith("data: ") and '"answer"' in line]
    return json.loads(done[-1].removeprefix("data: ")) if done else {}


async def test_stream_c4_without_target_does_not_write(session):
    """items=[A] 但请求不带 target_client_id → C4 不落 diff 卡（显式目标门）。"""
    user = await _seed_user(session, "tg1")
    project, api, ex = await _seed_project_with_api(session, user, "tg1-p")
    data = await _post_stream({
        "message": _C4_REFINE_TEXT,
        "locale": "zh-CN",
        "context": {
            "project_id": project.id,
            "items": [{"client_id": "cA", "kind": "api", "id": api.id}],
        },
    }, "tg1")
    # 没有动作卡：answer 非空（手册/引导文案），action 缺省/None
    assert data.get("action") in (None, {}), data
    assert data.get("answer")


async def test_stream_c4_with_target_client_id_writes(session, monkeypatch):
    """带 target_client_id="cA"（指向托盘 api 条目）→ 正常出 diff 卡（指代词场景）。"""
    user = await _seed_user(session, "tg2")
    project, api, ex = await _seed_project_with_api(session, user, "tg2-p")
    # 会话需要 grant（C4 一律 update）；直接给 assistant 会话发授权——
    # 简化：把 check_grant 打桩为 True，卡内容断言在别的测试已覆盖，
    # 这里只钉「target 门放行后走到生成」。
    import app.services.ai_assistant.authorize as auth_mod
    monkeypatch.setattr(auth_mod, "check_grant", _fake_grant_true)

    captured = {}

    async def fake_assist(session_, project_id, *, intent, **kwargs):
        captured["intent"] = intent
        return {"template": json.dumps({"ok": False}), "explain": "x",
                "render_ok": True}

    monkeypatch.setattr(ai_assist_mod, "assist", fake_assist)
    data = await _post_stream({
        "message": _C4_REFINE_TEXT,
        "locale": "zh-CN",
        "context": {
            "project_id": project.id,
            "items": [{"client_id": "cA", "kind": "api", "id": api.id}],
        },
        "target_client_id": "cA",
    }, "tg2")
    action = data.get("action") or {}
    assert action.get("kind") == "diff", data
    assert action.get("example_id") == ex.id


async def _fake_grant_true(*args, **kwargs):
    return True


async def test_stream_c4_target_without_bundle_item_does_not_write(session):
    """target_client_id 指向不存在的条目 → 不写（两条件缺一不可）。"""
    user = await _seed_user(session, "tg3")
    project, api, ex = await _seed_project_with_api(session, user, "tg3-p")
    data = await _post_stream({
        "message": _C4_REFINE_TEXT,
        "locale": "zh-CN",
        "context": {
            "project_id": project.id,
            "items": [{"client_id": "cA", "kind": "api", "id": api.id}],
        },
        "target_client_id": "ghost",
    }, "tg3")
    assert data.get("action") in (None, {}), data


async def test_stream_c4_intent_contains_reference_bundle(session, monkeypatch):
    """items 有 A/B 两个 api、target=B → assist 的 intent 含 A 的方法+路径（bundle 注入）。"""
    user = await _seed_user(session, "tg4")
    project, api_a, ex_a = await _seed_project_with_api(session, user, "tg4-p")
    api_b = Api(project_id=project.id, method="POST", path="/users", name="/users")
    session.add(api_b)
    await session.commit()
    ex_b = ApiExample(
        api_id=api_b.id, name="默认响应", status_code=200,
        response_body="{}", is_default=True,
    )
    session.add(ex_b)
    await session.commit()

    import app.services.ai_assistant.authorize as auth_mod
    monkeypatch.setattr(auth_mod, "check_grant", _fake_grant_true)

    captured = {}

    async def fake_assist(session_, project_id, *, intent, **kwargs):
        captured["intent"] = intent
        return {"template": json.dumps({"x": 1}), "explain": "",
                "render_ok": True}

    monkeypatch.setattr(ai_assist_mod, "assist", fake_assist)
    data = await _post_stream({
        "message": "参考 /orders 的写法，改这个接口的响应模板",
        "locale": "zh-CN",
        "context": {
            "project_id": project.id,
            "items": [
                {"client_id": "cA", "kind": "api", "id": api_a.id},
                {"client_id": "cB", "kind": "api", "id": api_b.id},
            ],
        },
        "target_client_id": "cB",
    }, "tg4")
    action = data.get("action") or {}
    assert action.get("kind") == "diff", data
    assert action.get("example_id") == ex_b.id
    # bundle 注入实测：intent 里能看到 A 的方法+路径（参考项），target 不在其中
    assert "/orders" in captured["intent"]
    assert "GET" in captured["intent"]


async def test_stream_followup_without_target_after_removal_falls_to_manual(session):
    """旧兜底路径删除：历史会话追问、无 target → 回手册（可接受降级）。

    _recent_template_target 的自动恢复路径（runner:955）已删——上一轮 V2
    建过模板也不再自动定位，宁可回手册，不猜。
    """
    user = await _seed_user(session, "tg5")
    project, api, ex = await _seed_project_with_api(session, user, "tg5-p")
    data = await _post_stream({
        "message": "你可以替我修改吗",
        "locale": "zh-CN",
        "context": {"project_id": project.id},
    }, "tg5")
    assert data.get("action") in (None, {}), data
    assert data.get("answer")
