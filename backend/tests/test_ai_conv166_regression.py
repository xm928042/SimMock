"""会话 166 上下文失配的独立回归测试（T4，verification owner D）。

只读 + 新测试文件：不改生产代码、既有测试与前端。

回放来源：docs/superpowers/plans/2026-11-19-ai-context-grounding-fixes.md
§1（时间线）与 §3 T4。夹具按 §1 的最小事实构造：
- 无 project_id 的「批量创建 100 个接口」却规划出 project.create（msg 404 → 任务 92）。
- 项目内已有 API，但资源清单缺 apis（任务 93 重复建 8 个）。
- 任务 92 已 completed，msg 410 仍回答「从未创建」。

三类断言：
1. 无 project_id 的批量创建计划不得包含 project.create，应转澄清（P0-1 / T1）。
2. 项目已有 API 时，项目资源清单与规划上下文必须可见这些 method/path，
   且不得跨项目泄漏（P0-2 / T1）。
3. 已存在 completed 任务（创建了 N 个接口）时，「撤回之前所有操作」的
   上下文必须含任务事实与真实资源，不得出现「从未创建」的否认口径
   （P0-3 / P1-1 / T2）。

红绿记录（2026-11-19 实测，独立库 simmock_test_d4）：
- 测试 1–3：T1 改动已在工作区落地（apis 清单 + project.create 闸门 +
  规划 prompt 可见性），三条当前 PASS；已按纪律移除 xfail。
  若 T1 回滚，它们会红——这同样是有意义的信号。
- 测试 4：T1 的 planner 预算接入已修（事实行移入不可裁的
  ``executed_task_facts``，普通历史仍按旧策略裁剪），2026-11-19
  XPASS(strict) 后按纪律移除 xfail 标记；不得改断言方向或放宽判据。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.secret_box import encrypt_secret


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    """与 test_ai_assistant_v2_plan_router_gate 同口径：避免 shell 环境串。

    AI 配置走库内 personal 行，环境变量仅作旧断言兜底；清掉可确保
    resolve_ai_settings 只读我们种的配置。
    """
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


def _personal(owner: User, name: str) -> AIConfig:
    return AIConfig(
        name=name, scope="personal", owner_user_id=owner.id,
        base_url="https://ai.example.com/v1", model="m1",
        api_key_enc=encrypt_secret("sk-test"), is_enabled=True,
    )


async def _plan(
    client, message: str, headers: dict, *, project_id: int | None = None,
    conversation_id: int | None = None, context: dict | None = None,
):
    payload: dict = {"message": message, "locale": "zh-CN"}
    if project_id is not None:
        payload["project_id"] = project_id
    if conversation_id is not None:
        payload["conversation_id"] = conversation_id
    if context is not None:
        payload["context"] = context
    return await client.post(
        "/api/v1/ai/assistant/v2/plan", json=payload, headers=headers,
    )


def _capture_llm(monkeypatch, plan_text: str) -> dict:
    """把规划器调用替换成固定输出，并捕获每次 messages（供上下文断言）。"""
    captured: dict = {"messages": []}

    async def fake_llm(settings, messages):
        captured["messages"].append(messages)
        return plan_text

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    return captured


def _blob(captured: dict) -> str:
    return json.dumps(captured["messages"], ensure_ascii=False)


# 会话 166 的任务 92 形态：首步 project.create，随后批量 api.create。
# 这里压成 1 个建项目 + 2 个建接口，保留「无 project_id 也能规划出新项目」
# 这个决定性形状。
BULK_PLAN = json.dumps({
    "plan_version": "2",
    "goal": "批量创建 100 个接口",
    "summary": "先创建项目，再批量创建接口",
    "steps": [
        {
            "step_id": "make_project", "tool": "project.create",
            "title": "创建随机 Mock 接口集项目",
            "input": {"code": "conv166-random", "name": "随机 Mock 接口集"},
            "depends_on": [],
        },
        {
            "step_id": "make_api_1", "tool": "api.create", "title": "创建接口 1",
            "input": {
                "project_id": {"$ref": "step_output", "step_id": "make_project",
                               "path": "/id"},
                "method": "GET", "path": "/random/1", "name": "随机接口01",
            },
            "depends_on": ["make_project"],
        },
        {
            "step_id": "make_api_2", "tool": "api.create", "title": "创建接口 2",
            "input": {
                "project_id": {"$ref": "step_output", "step_id": "make_project",
                               "path": "/id"},
                "method": "POST", "path": "/random/2", "name": "随机接口02",
            },
            "depends_on": ["make_project"],
        },
    ],
    "clarifications": [],
}, ensure_ascii=False)

# TaskPlan.summary 有 min_length=1：零步桩必须给出非空摘要，否则 400。
ZERO_PLAN = json.dumps({
    "plan_version": "2",
    "goal": "只读/问答（测试桩）",
    "summary": "无需写操作。",
    "steps": [],
    "clarifications": [],
}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 断言 1：无 project_id 的批量创建不得新建项目（P0-1 / T1）
# ---------------------------------------------------------------------------
async def test_bulk_create_without_project_context_does_not_create_project(
    session, monkeypatch,
):
    """msg 404 回放：context 只有 route=/audit，却规划出 project.create。

    期望（T1）：请求文本无显式新建项目意图且无 project_id 时，计划中的
    project.create 被拒绝并转澄清；不得把 project.create 当普通可用工具。
    """
    user = await _user(session, "conv166a")
    session.add(_personal(user, "conv166a-cfg"))
    await session.commit()

    captured = _capture_llm(monkeypatch, BULK_PLAN)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(
            client,
            "帮我创建个 100 个接口 mock，接口路径随机一些",
            _bearer("conv166a"),
            context={"route": "/audit"},  # 关键：无 project_id
        )
    assert response.status_code == 200, response.text[:800]
    assert captured["messages"], "写意图必须进规划器（否则断言无意义）"

    data = response.json()
    plan = data.get("plan") or {}
    tools = [step.get("tool") for step in (plan.get("steps") or [])]
    assert "project.create" not in tools, (
        f"无 project_id 的批量创建计划不得包含 project.create，实际 steps={tools}"
    )
    clarifications = plan.get("clarifications") or []
    issues = data.get("issues") or []
    assert clarifications or issues, (
        "拒绝 project.create 后必须转为澄清/问题，不能给 0 步静默通过"
    )


# ---------------------------------------------------------------------------
# 断言 2：项目资源清单/规划上下文可见既有 API（P0-2 / T1）
# ---------------------------------------------------------------------------
async def test_project_resources_include_existing_apis(session):
    """清单必须含 apis（id/method/path/name），按 project_id 隔离。

    tools.py 告诉模型从 page_context.project_resources.apis 取 api_id；
    清单缺 apis 时，任务 93 看不到 02–10，于是重复创建。
    """
    user = await _user(session, "conv166b")
    project = Project(code="conv166-res", name="资源清单项目", owner_id=user.id)
    other = Project(code="conv166-other", name="别的项目", owner_id=user.id)
    session.add_all([project, other])
    await session.flush()
    session.add_all([
        Api(project_id=project.id, method="GET", path="/random/1", name="随机接口01"),
        Api(project_id=project.id, method="POST", path="/random/2", name="随机接口02"),
        Api(project_id=other.id, method="GET", path="/leak/999", name="外部接口"),
    ])
    await session.commit()

    from app.routers.ai_assistant import _v2_project_resources

    resources = await _v2_project_resources(session, project.id)
    assert resources is not None
    apis = resources.get("apis")
    assert apis is not None, (
        "P0-2：项目资源清单缺 apis，而 tools.py 指引模型从 "
        "project_resources.apis 取 api_id"
    )
    pairs = {(item["method"], item["path"]) for item in apis}
    assert ("GET", "/random/1") in pairs, f"既有接口不可见：{pairs}"
    assert ("POST", "/random/2") in pairs, f"既有接口不可见：{pairs}"
    assert ("GET", "/leak/999") not in pairs, "清单不得跨项目泄漏"


async def test_planner_prompt_sees_existing_api_pairs(session, monkeypatch):
    """端到端：/v2/plan 发给规划器的上下文必须含既有 method/path。

    「不得重复创建同 method+path」的可确定性前提是模型看得见这些键；
    这条测试钉住的是上下文可见性，不代替模型行为。
    """
    user = await _user(session, "conv166c")
    session.add(_personal(user, "conv166c-cfg"))
    project = Project(code="conv166-prompt", name="提示词项目", owner_id=user.id)
    session.add(project)
    await session.flush()
    session.add(Api(
        project_id=project.id, method="GET", path="/random/already-01",
        name="随机接口01",
    ))
    await session.commit()

    captured = _capture_llm(monkeypatch, ZERO_PLAN)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(
            client, "再帮我创建两个接口，路径随机一些", _bearer("conv166c"),
            project_id=project.id,
        )
    assert response.status_code == 200, response.text[:800]
    assert captured["messages"], "写意图必须进规划器"
    blob = _blob(captured)
    assert "/random/already-01" in blob, (
        "规划上下文必须可见既有接口 path，否则模型只能重复创建"
    )
    assert "GET" in blob, "规划上下文必须可见既有接口 method"


# ---------------------------------------------------------------------------
# 断言 3：撤回请求必须基于 completed 任务事实（P0-3 / P1-1 / T2）
# ---------------------------------------------------------------------------
async def test_withdraw_uses_completed_task_facts(session, monkeypatch):
    """msg 409/410 回放：任务 92 已 completed，撤回回答不得否认创建。

    当前 T2 已在工作区把 task_facts 接入 runner._recent_history，
    planner 与问答共用同一份 history；本测试断言规划上下文里能看到
    任务事实与真实资源。若 T2 回滚，它会红。
    """
    user = await _user(session, "conv166d")
    session.add(_personal(user, "conv166d-cfg"))
    conv = AIConversation(
        user_id=user.id, scope="global", kind="assistant", title="123",
    )
    project = Project(code="conv166-wh", name="随机 Mock 接口集", owner_id=user.id)
    session.add_all([conv, project])
    await session.flush()

    apis = []
    for idx in (1, 2):
        api = Api(
            project_id=project.id, method="GET", path=f"/random/{idx}",
            name=f"随机接口{idx:02d}",
        )
        session.add(api)
        apis.append(api)
    await session.flush()

    task = AIWorkflowTask(
        user_id=user.id,
        conversation_id=conv.id,
        project_id=project.id,
        request_text="帮我创建个 100 个接口 mock，接口路径随机一些",
        goal="批量创建接口",
        summary="创建了 2 个接口",
        plan_json={
            "plan_version": "2", "goal": "批量创建接口",
            "summary": "创建了 2 个接口", "steps": [], "clarifications": [],
        },
        status="completed",
    )
    session.add(task)
    await session.flush()
    for idx, api in enumerate(apis, start=1):
        session.add(AIWorkflowStep(
            task_id=task.id,
            step_key=f"make_api_{idx}",
            tool_name="api.create",
            input_json={
                "project_id": project.id, "method": api.method, "path": api.path,
            },
            dependency_keys=[],
            status="completed",
            output_json={
                "id": api.id, "name": api.name, "method": api.method,
                "path": api.path, "project_id": project.id,
            },
            idempotency_key=f"conv166-step-{idx}",
        ))
    await session.commit()

    captured = _capture_llm(monkeypatch, ZERO_PLAN)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await _plan(
            client, "我想撤回之前的所有操作", _bearer("conv166d"),
            conversation_id=conv.id, context={"project_id": project.id},
        )
    assert response.status_code == 200, response.text[:800]
    assert captured["messages"], "撤回请求必须进入规划/问答上下文"

    blob = _blob(captured)
    assert f"任务#{task.id}" in blob, (
        "P0-3：本会话已完成任务的事实必须注入上下文（任务 id/status/资源）"
    )
    assert "/random/1" in blob and "/random/2" in blob, (
        "任务事实必须带真实资源识别键（method/path），否则回答只能否认"
    )
    assert "不得声称从未创建" in blob, (
        "撤回类请求必须携带「基于事实、不得否认」的服务端规则"
    )
