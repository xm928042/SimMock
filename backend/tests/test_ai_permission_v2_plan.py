"""Task 4：/v2/plan 混合请求、权限拒绝与消息持久化（真 HTTP + 真 DB）。

前端 Dock 三分支与 ``store.send`` 守卫归 Task 8；本文件只钉后端响应契约、
真实消息/图片绑定，以及路由把服务端权限快照接进六个写计划路径。
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
import app.services.ai_assistant.v2.replan as replan_service
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIMessage
from app.models.ai_image import AIImage
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.storage_object import StorageObject
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import (
    ACTION_LABELS,
    UserAIPermissions,
    set_permissions,
)
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import create_task
from app.services.secret_box import encrypt_secret

_PLAN_URL = "/api/v1/ai/assistant/v2/plan"
_ALL_OPEN = dict(
    allow_create=True, allow_update=True,
    allow_delete=True, allow_datasource_query=True,
)
_ALL_CLOSED = dict(
    allow_create=False, allow_update=False,
    allow_delete=False, allow_datasource_query=False,
)


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    """不依赖 shell 里的 SIMMOCK_AI_*；配置一律走用例种下的个人配置行。"""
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


def _personal(owner: User) -> AIConfig:
    return AIConfig(
        name=f"{owner.username}-cfg", scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model="m1",
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
        supports_vision=True,
    )


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x", is_admin=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    session.add(_personal(user))
    await session.commit()
    return user


async def messages(session, conversation_id: int) -> list[AIMessage]:
    return (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conversation_id)
    )).scalars().all()


async def _plan(client, username: str, **extra):
    return await client.post(
        _PLAN_URL,
        json={"message": "创建一个项目", "locale": "zh-CN",
              "context": {"permissions": "all-on"}, **extra},
        headers=_bearer(username),
    )


def _raw_plan(steps: list[dict], *, denied_actions: list[str] | None = None,
              summary: str = "建项目") -> str:
    return json.dumps({
        "plan_version": "2", "goal": "建项目", "summary": summary,
        "steps": steps, "clarifications": [],
        "denied_actions": denied_actions or [],
    })


ONE_CREATE_STEP = _raw_plan([{
    "step_id": "a", "tool": "project.create", "title": "建项目",
    "input": {"code": "probe", "name": "probe"}, "depends_on": [],
}])

ZERO_STEP = _raw_plan([])

MIXED_STEPS = [
    {
        "step_id": "a", "tool": "project.create", "title": "建项目",
        "input": {"code": "probe", "name": "probe"}, "depends_on": [],
    },
    {
        "step_id": "b", "tool": "project.update", "title": "改项目",
        "input": {"project_id": 1, "name": "probe2"}, "depends_on": [],
    },
]
MIXED_PLAN = _raw_plan(MIXED_STEPS, summary="先建再改")


async def _image(session, user: User) -> AIImage:
    raw = f"perm-t4-image-{user.id}".encode()
    obj = StorageObject(
        source="db", mime="image/webp", size_bytes=len(raw),
        thumb_size_bytes=0, sha256=hashlib.sha256(raw).hexdigest(),
        content_b64=base64.b64encode(raw).decode("ascii"),
    )
    session.add(obj)
    await session.flush()
    image = AIImage(user_id=user.id, object_id=obj.id)
    session.add(image)
    await session.commit()
    await session.refresh(image)
    return image


async def _fresh(session, row):
    return await session.get(type(row), row.id)


async def _task_payload(session, user: User, *, tool: str = "project.create",
                        input: dict | None = None, status: str | None = None,
                        clarifications: list[dict] | None = None) -> tuple[TaskPlan, AIWorkflowTask]:
    plan = TaskPlan.model_validate({
        "plan_version": "2", "goal": "g", "summary": "s",
        "steps": [{
            "step_id": "a", "tool": tool, "title": "t",
            "input": input if input is not None else {"code": "abc", "name": "ABC"},
            "depends_on": [],
        }],
        "clarifications": clarifications or [],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan, request_text="q",
    )
    if status is not None:
        task.status = status
        await session.commit()
        await session.refresh(task)
    return plan, task


async def test_plan_create_denied_keeps_one_user_message(session, monkeypatch):
    """全违规：用户消息恰好一条、图片只绑定一次、assistant meta 可恢复。"""
    user = await _user(session, "perm-plan-denied")
    image = await _image(session, user)
    captured = {}

    async def fake_llm(settings, msgs):
        captured["msgs"] = msgs
        return ONE_CREATE_STEP

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username, image_ids=[image.id])
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert body["task"] is None and body["permission_denied"] == ["create"]
    assert body["plan"] == {}
    assert body["generation"] is None and body["permission_denied"]
    rows = await messages(session, body["conversation_id"])
    assert len([m for m in rows if m.role == "user"]) == 1
    assert rows[-1].role == "assistant"
    assert rows[-1].meta == {
        "permission_denied": ["create"], "permission_notice": True,
    }
    assert ACTION_LABELS["create"] in rows[-1].content
    message = body["permission_message"]
    assert message.startswith("新增数据可以这样手动操作：")
    assert "我无法直接给你创建" in message
    assert rows[-1].content == message
    assert "创建一个项目" not in rows[-1].content
    assert (await session.execute(
        select(AIWorkflowTask).where(
            AIWorkflowTask.conversation_id == body["conversation_id"]))).scalars().all() == []
    bound = await _fresh(session, image)
    assert bound.conversation_id is None and bound.message_id is None
    bound_count = (await session.execute(
        select(AIImage).where(
            AIImage.id == image.id,
            AIImage.user_id == user.id,
        ))).scalars().all()
    assert len(bound_count) == 1
    history = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == body["conversation_id"])
    )).scalars().all()
    assert history[-1].meta["permission_denied"] == ["create"]
    prompt = json.loads(captured["msgs"][-1]["content"].split("\n", 1)[1])
    assert prompt["permissions"]["source"] == "server"
    assert prompt["permissions"]["actions"]["create"]["enabled"] is False
    assert "permissions" not in prompt["page_context"]


@pytest.mark.pre_migration_v1("workbench")
async def test_generation_preroute_keeps_empty_permission_branch(session, monkeypatch):
    """generation 早返回：两字段判据不混淆，无消息/图片绑定，仍由 Dock 发 /stream。"""
    user = await _user(session, "perm-plan-generation")
    image = await _image(session, user)

    def boom(*args, **kwargs):
        raise AssertionError("generation preroute must not call planner LLM")

    monkeypatch.setattr(ai_assist_mod, "_call_llm", boom)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post(_PLAN_URL, headers=_bearer(user.username), json={
            "message": "帮我生成响应模板",
            "page_state": {
                "kind": "example_editor", "page_token": "t", "project_id": 1,
                "api_id": 10, "example_id": 20, "response_format": "json",
                "current_body": "{}", "readonly": False,
            },
            "image_ids": [image.id],
        })
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert body["task"] is None and body["permission_denied"] == []
    assert body["generation"]["capability"] == "generate_template"
    assert (await session.execute(select(AIMessage))).scalars().all() == []
    assert (await _fresh(session, image)).message_id is None
    assert (await _fresh(session, image)).conversation_id is None
    dock = (_REPO_ROOT / "frontend/src/components/assistant/AiAssistantDock.vue").read_text(encoding="utf-8")
    assert "result.generation?.capability" in dock
    assert "await store.send(text, selectedModelId.value, {" in dock
    assert "pageState: pageStateRecord(bridge.currentState())" in dock
    assert "generationHint" in dock


async def test_existing_zero_step_bypass_still_discards_turn(session, monkeypatch):
    """原 0 步：两字段都空，按原 helper 删消息、解绑图片、允许 dropLocal。"""
    user = await _user(session, "perm-plan-zero")
    image = await _image(session, user)

    async def fake_llm(settings, msgs):
        return ZERO_STEP

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username, image_ids=[image.id])
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert body["task"] is None and body["permission_denied"] == []
    assert body["generation"] is None
    assert await messages(session, body["conversation_id"]) == []
    assert (await _fresh(session, image)).message_id is None
    dock = (_REPO_ROOT / "frontend/src/components/assistant/AiAssistantDock.vue").read_text(encoding="utf-8")
    assert "dropLocal()" in dock


async def test_permission_pruned_to_zero_steps_keeps_user_message(session, monkeypatch):
    """权限裁剪到 0 步：与全违规同分支，不用会删 user message 的原 helper。"""
    user = await _user(session, "perm-plan-pruned-zero")
    image = await _image(session, user)

    async def fake_llm(settings, msgs):
        return ONE_CREATE_STEP

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username, image_ids=[image.id])
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert body["task"] is None and body["permission_denied"] == ["create"]
    assert body["plan"] == {}
    rows = await messages(session, body["conversation_id"])
    assert [m.role for m in rows] == ["user", "assistant"]
    assert rows[-1].meta["permission_denied"] == ["create"]
    assert body["permission_message"] == rows[-1].content
    assert (await _fresh(session, image)).message_id is None
    assert (await _fresh(session, image)).conversation_id is None
    assert (await session.execute(select(AIWorkflowTask))).scalars().all() == []


async def test_mixed_plan_keeps_allowed_step_and_removes_dependents(session, monkeypatch):
    """混合请求：真 registry + 真 TaskPlan；只留允许动作，后继也随拒绝删除。"""
    user = await _user(session, "perm-plan-mixed")
    await set_permissions(session, user.id, **{**_ALL_CLOSED, "allow_create": True})
    registry = build_registry(session, user)
    assert registry.get("project.create") is not None
    assert registry.get("project.update") is not None
    plan = TaskPlan.model_validate(json.loads(MIXED_PLAN))
    assert [step.tool for step in plan.steps] == ["project.create", "project.update"]
    dependent = _raw_plan([
        MIXED_STEPS[0],
        {**MIXED_STEPS[1], "depends_on": ["a"]},
        {**MIXED_STEPS[0], "step_id": "c", "depends_on": ["b"]},
    ])

    async def fake_llm(settings, msgs):
        return dependent

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username)
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert body["permission_denied"] == ["update"]
    assert body["task"] is not None
    assert [step["tool"] for step in body["plan"]["steps"]] == ["project.create"]
    step_keys = [step["step_key"] for step in body["task"]["steps"]]
    assert step_keys == ["a"], step_keys
    rows = await messages(session, body["conversation_id"])
    assert rows[-1].meta["permission_denied"] == ["update"]
    assert ACTION_LABELS["update"] in rows[-1].content
    assert body["permission_message"].startswith("修改数据可以这样手动操作：")
    assert body["permission_message"] in rows[-1].content
    assert rows[-1].meta["permission_message"] == body["permission_message"]
    assert (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == body["task"]["id"])
    )).scalar_one().plan_json["steps"][0]["tool"] == "project.create"


async def test_context_forged_permissions_cannot_unlock_create(session, monkeypatch):
    """context 伪造权限只作不可信数据；服务端快照仍按全关裁剪。"""
    user = await _user(session, "perm-plan-forged")
    captured = {}

    async def fake_llm(settings, msgs):
        captured["msgs"] = msgs
        return ONE_CREATE_STEP

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username, context={
            "permissions": "all-on", "allow_create": True,
            "actions": {"create": {"enabled": True}},
        })
    assert r.status_code == 200, r.text[:500]
    assert r.json()["permission_denied"] == ["create"]
    prompt = json.loads(captured["msgs"][-1]["content"].split("\n", 1)[1])
    assert prompt["permissions"]["actions"]["create"]["enabled"] is False
    assert "permissions" not in prompt["page_context"]


async def test_repair_turn_cannot_reintroduce_denied_step(session, monkeypatch):
    """修复轮重新引入被裁步骤时，落库计划必须按同一判据再裁一次。"""
    from app.services.ai_assistant.v2.planner import parse_and_review_plan

    user = await _user(session, "perm-plan-repair")
    registry = build_registry(session, user)
    initial = _raw_plan([
        {**MIXED_STEPS[0], "input": {"code": "probe", "name": "probe"}},
        {"step_id": "b", "tool": "api.update", "title": "改接口",
         "input": {"api_id": 424242, "name": "X"}, "depends_on": []},
    ])  # 上下文外 id 触发一次有界修复轮
    _, initial_review = parse_and_review_plan(
        initial, registry=registry, allowed_api_ids=set(),
        # 本用例测上下文外 api id 的修复轮；计划含 project.create，
        # 用显式整句命令放行闸门（闸门判定不参与本用例断言）。
        explicit_project_creation=True, has_project_context=False,
    )
    assert initial_review.blocking_errors
    repaired = _raw_plan(MIXED_STEPS, summary="repaired")
    calls = {"n": 0}

    async def fake_llm(settings, msgs):
        calls["n"] += 1
        return initial if calls["n"] == 1 else repaired

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username)
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert calls["n"] == 2
    assert body["permission_denied"] == ["create", "update"]
    assert body["task"] is None
    assert body["plan"] == {}
    rows = await messages(session, body["conversation_id"])
    assert rows[-1].meta["permission_denied"] == ["create", "update"]


async def test_run_replan_router_passes_server_permissions_before_write(session, monkeypatch):
    """router 接线：run_replan 显式收到登录用户的服务端快照。"""
    from app.services.ai_assistant.v2.replan import reject_step

    user = await _user(session, "perm-router-run")
    await set_permissions(session, user.id, **_ALL_OPEN)
    plan, task = await _task_payload(session, user)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="a", feedback="换个名字",
    )
    monkeypatch.setattr(
        replan_service, "_call_llm",
        lambda settings, msgs: _async_value(plan.model_dump_json(by_alias=True)),
    )
    captured = {}
    real_run = replan_service.run_replan

    async def watched_run(*args, **kwargs):
        captured["permissions"] = kwargs.get("permissions")
        return await real_run(*args, **kwargs)

    monkeypatch.setattr(replan_service, "run_replan", watched_run)
    await set_permissions(session, user.id, **_ALL_CLOSED)
    before = await _fresh(session, task)
    live, revision = dict(before.plan_json), before.revision
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers=_bearer(user.username),
        )
    assert r.status_code == 403, r.text[:500]
    assert r.json()["message_key"] == "errors.aiAssistant.permissionDenied"
    assert r.json()["params"]["p1"] == ACTION_LABELS["create"]
    assert captured["permissions"].as_dict() == _ALL_CLOSED
    after = await _fresh(session, task)
    assert after.plan_json == live and after.revision == revision
    assert after.proposed_plan_json is None


async def _async_value(value):
    return value


async def test_confirm_replan_router_passes_server_permissions(session, monkeypatch):
    """router 接线：confirm 显式快照，生成后关开关仍保持 live plan/revision。"""
    user = await _user(session, "perm-router-confirm")
    await set_permissions(session, user.id, **_ALL_OPEN)
    plan, task = await _task_payload(session, user)
    task.proposed_plan_json = plan.model_dump(mode="json", by_alias=True)
    task.proposed_revision = task.revision or 1
    task.status = "awaiting_plan_confirmation"
    await session.commit()
    await session.refresh(task)
    live, revision = dict(task.plan_json), task.revision
    await set_permissions(session, user.id, **_ALL_CLOSED)
    captured = {}
    real_confirm = replan_service.confirm_replan

    async def watched_confirm(*args, **kwargs):
        captured["permissions"] = kwargs.get("permissions")
        return await real_confirm(*args, **kwargs)

    monkeypatch.setattr(replan_service, "confirm_replan", watched_confirm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/confirm",
            headers=_bearer(user.username), json={"revision": revision},
        )
    assert r.status_code == 403, r.text[:500]
    assert r.json()["message_key"] == "errors.aiAssistant.permissionDenied"
    assert r.json()["params"]["p1"] == ACTION_LABELS["create"]
    assert isinstance(captured["permissions"], UserAIPermissions)
    assert captured["permissions"].as_dict() == _ALL_CLOSED
    after = await _fresh(session, task)
    assert after.plan_json == live and after.revision == revision
    assert after.status == "awaiting_plan_confirmation"


async def test_apply_single_denied_action_stays_closed(session, monkeypatch):
    """Task 3 的 _apply_single 真写路径在 Task 4 接线后仍保持 fail closed。"""
    from app.services.ai_assistant.v2.replan import _apply_single, reject_step

    user = await _user(session, "perm-single-wired")
    plan, task = await _task_payload(session, user)
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="a", feedback="换个名字",
    )
    before = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task.id, AIWorkflowStep.step_key == "a",
        ))).scalar_one()
    input_before = dict(before.input_json)
    live, revision = dict(task.plan_json), task.revision
    registry = build_registry(session, user)
    monkeypatch.setattr(replan_service, "load_permissions", forbidden_load)
    with pytest.raises(Exception) as exc:
        await _apply_single(
            session, task=task, plan=plan, step_key="a", registry=registry,
            allowed_api_ids=None, example_to_api=None,
            permissions=UserAIPermissions(False, False, False, False),
        )
    assert exc.value.status == 403
    assert exc.value.key == "errors.aiAssistant.permissionDenied"
    after = await _fresh(session, task)
    assert after.plan_json == live and after.revision == revision
    assert (await _fresh(session, before)).input_json == input_before


async def forbidden_load(*args, **kwargs):
    raise AssertionError("explicit snapshot must not trigger DB lookup")


async def test_put_plan_denies_before_replace_with_p1(session):
    """PUT plan：被拒动作在 replace_plan 前 403，plan/revision 不变。"""
    user = await _user(session, "perm-put-plan")
    plan, task = await _task_payload(session, user)
    live, revision = dict(task.plan_json), task.revision
    payload = plan.model_dump(mode="json", by_alias=True)
    payload["summary"] = "hacked"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.put(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/plan",
            headers=_bearer(user.username),
            # 合同变更（2026-11-21）：PUT /plan 要求 revision If-Match；
            # 补版本后才能走到端点内的权限门，403 断言不变。
            json={"plan": payload, "revision": task.revision},
        )
    assert r.status_code == 403, r.text[:500]
    assert r.json()["message_key"] == "errors.aiAssistant.permissionDenied"
    assert r.json()["params"]["p1"] == ACTION_LABELS["create"]
    after = await _fresh(session, task)
    assert after.plan_json == live and after.revision == revision


async def test_clarifications_denies_before_saving_answers(session):
    """clarifications：保存答案前检查 live plan 的工具动作，不写 revision。"""
    user = await _user(session, "perm-clarifications")
    clarification = {
        "key": "name", "prompt": "项目叫什么？", "required": True,
        "step_id": "a", "field_path": "input.name", "reason": "missing",
    }
    plan, task = await _task_payload(
        session, user, clarifications=[clarification],
        status="needs_clarification",
    )
    live, revision = dict(task.plan_json), task.revision
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers=_bearer(user.username), json={"answers": {"name": "renamed"}},
        )
    assert r.status_code == 403, r.text[:500]
    assert r.json()["message_key"] == "errors.aiAssistant.permissionDenied"
    assert r.json()["params"]["p1"] == ACTION_LABELS["create"]
    after = await _fresh(session, task)
    assert after.plan_json == live and after.revision == revision
    assert after.status == "needs_clarification"


async def test_dirty_denied_actions_do_not_turn_into_http_500(session):
    """F3 defer：Pydantic 后原地塞不可哈希脏值，HTTP 面不得 TypeError/500。"""
    from app.services.ai_assistant.v2.planner import plan_permission_violations

    user = await _user(session, "perm-dirty-actions")
    plan = TaskPlan.model_validate(json.loads(ONE_CREATE_STEP))
    object.__setattr__(plan, "denied_actions", [{"nested": ["dirty"]}])
    registry = build_registry(session, user)
    missing, pruned = plan_permission_violations(
        plan, registry, UserAIPermissions(False, False, False, False),
    )
    assert missing == ["create"] and pruned.steps == []


def _plan_with_clarification() -> str:
    return json.dumps({
        "plan_version": "2", "goal": "建项目", "summary": "建项目",
        "steps": [{"step_id": "a", "tool": "project.create", "title": "建项目",
                   "input": {"code": "probe", "name": "probe"}, "depends_on": []}],
        "clarifications": [
            {"key": "extra", "prompt": "补充什么？", "required": True},
        ],
        "denied_actions": [],
    })


async def test_put_invalid_plan_is_400_not_500(session):
    """R4：非法 PUT plan 必须走既有 400，不能让 ValidationError 逃逸成 500。"""
    user = await _user(session, "perm-b1-invalid-put")
    plan, task = await _task_payload(session, user)
    payload = plan.model_dump(mode="json", by_alias=True)
    payload["permission_denied"] = ["create"]  # TaskPlan extra=forbid
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await client.put(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/plan",
            headers=_bearer(user.username),
            # 合同变更（2026-11-21）：PUT /plan 要求 revision If-Match；
            # 非法 plan 仍走既有 400，断言不变。
            json={"plan": payload, "revision": task.revision},
        )
    assert r.status_code == 400, r.text[:500]
    assert r.json()["message_key"] == "errors.ai.workflowPlanInvalid"


async def test_planner_zero_step_is_not_reclassified_by_repair(session, monkeypatch):
    """普通 0 步计划不得因修复轮草稿的 denied 动作变成权限拒绝。"""
    user = await _user(session, "perm-b2-zero-repair")
    image = await _image(session, user)
    zero = json.dumps({
        "plan_version": "2", "goal": "解释", "summary": "无需操作",
        "steps": [], "clarifications": [], "denied_actions": [],
    })
    calls = {"n": 0}

    async def fake_llm(settings, msgs):
        calls["n"] += 1
        return zero if calls["n"] == 1 else ONE_CREATE_STEP

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username, image_ids=[image.id])
    body = r.json()
    assert r.status_code == 200, r.text[:500]
    assert calls["n"] == 1
    assert body["permission_denied"] == [] and body["task"] is None


async def test_pruned_zero_with_standalone_required_clarification_returns_task_none(
    session, monkeypatch,
):
    """权限裁剪到 0 步但保留必填澄清时，仍应走 task=None 权限分支。"""
    user = await _user(session, "perm-b3-pruned-zero")

    async def fake_llm(settings, msgs):
        return _plan_with_clarification()

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username)
    body = r.json()
    assert r.status_code == 200, r.text[:500]
    assert body["task"] is None and body["plan"] == {}
    assert body["permission_denied"] == ["create"]


async def test_rejected_repair_does_not_add_permission_denied(session, monkeypatch):
    """修复轮未采纳时，不得把该轮草稿的 denied 动作写进响应/历史。"""
    user = await _user(session, "perm-b4-rejected-repair")
    await set_permissions(session, user.id, **{**_ALL_CLOSED, "allow_create": True})
    initial = json.dumps({
        "plan_version": "2", "goal": "建项目", "summary": "建项目",
        "steps": [{"step_id": "a", "tool": "project.create", "title": "建项目",
                   "input": {"code": "bad code", "name": "probe"}, "depends_on": []}],
        "clarifications": [], "denied_actions": [],
    })
    repaired = json.dumps({
        "plan_version": "2", "goal": "建项目", "summary": "建项目",
        "steps": [
            {"step_id": "a", "tool": "project.create", "title": "建项目",
             "input": {"code": "bad code", "name": "probe"}, "depends_on": []},
            {"step_id": "b", "tool": "project.update", "title": "改项目",
             "input": {"project_id": 1, "name": "X"}, "depends_on": []},
        ],
        "clarifications": [], "denied_actions": [],
    })
    calls = {"n": 0}

    async def fake_llm(settings, msgs):
        calls["n"] += 1
        return initial if calls["n"] == 1 else repaired

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username)
    body = r.json()
    assert r.status_code == 200, r.text[:500]
    assert calls["n"] == 2
    assert body["permission_denied"] == []
    assert (body["task"] or {}).get("status") == "blocked"


async def test_adopted_repair_reports_its_own_denied_actions(session, monkeypatch):
    """修复稿被采纳时，其被裁掉的 denied 动作必须进入响应/历史。

    反向守卫：删掉采纳分支里的 missing 并集，本用例必须失败；把并集移出
    采纳分支，test_rejected_repair_does_not_add_permission_denied 必须失败。
    """
    user = await _user(session, "perm-b5-adopted-repair")
    await set_permissions(session, user.id, **{**_ALL_CLOSED, "allow_create": True})
    initial = json.dumps({
        "plan_version": "2", "goal": "建项目", "summary": "建项目",
        "steps": [{"step_id": "a", "tool": "project.create", "title": "建项目",
                   "input": {"code": "bad code", "name": "probe"}, "depends_on": []}],
        "clarifications": [], "denied_actions": [],
    })
    repaired = json.dumps({
        "plan_version": "2", "goal": "建项目", "summary": "建项目",
        "steps": [
            {"step_id": "a", "tool": "project.create", "title": "建项目",
             "input": {"code": "probe", "name": "probe"}, "depends_on": []},
            {"step_id": "b", "tool": "project.update", "title": "改项目",
             "input": {"project_id": 1, "name": "X"}, "depends_on": []},
        ],
        "clarifications": [], "denied_actions": [],
    })
    calls = {"n": 0}

    async def fake_llm(settings, msgs):
        calls["n"] += 1
        return initial if calls["n"] == 1 else repaired

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        r = await _plan(client, user.username)
    body = r.json()
    assert r.status_code == 200, r.text[:500]
    assert calls["n"] == 2
    assert body["permission_denied"] == ["update"]
    assert body["task"] is not None
    assert [step["tool"] for step in body["plan"]["steps"]] == ["project.create"]
    rows = await messages(session, body["conversation_id"])
    assert rows[-1].meta["permission_denied"] == ["update"]
