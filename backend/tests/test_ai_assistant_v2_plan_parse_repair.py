"""初始 /v2/plan 解析失败的一次有界修复轮。

只覆盖首次 ``parse_and_review_plan`` 抛 ``TaskPlanValidationError`` 的分支：
修复稿成功且过同一目标守卫才采纳；修复稿再失败/仍有 blocking error 时
退回原 400 与丢弃用户轮。provider/网络异常不得被吞进修复轮。
"""
from __future__ import annotations

import json

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_usage import AIUsage
from app.models.ai_workflow import AIWorkflowTask
from tests.test_ai_assistant_v2_plan_errors import (
    _bearer, _plan, _personal, _user,
)

SECRET_RAW = "SECRET_RAW_COMPLETION"


def _invalid_plan() -> str:
    """Contract-invalid but syntactically valid JSON; carries a sentinel."""
    payload = json.loads(_plan(html_with_upstream=False))
    payload["plan_version"] = 2  # strict contract expects the string "2"
    payload["summary"] = f"{SECRET_RAW} should never enter repair instructions"
    return json.dumps(payload, ensure_ascii=False)


def _out_of_scope_plan() -> str:
    """Valid plan shape whose literal target id is outside the guard set."""
    return json.dumps({
        "plan_version": "2",
        "goal": "Rename an API",
        "summary": "Rename one API.",
        "steps": [{
            "step_id": "rename_api",
            "tool": "api.update",
            "title": "Rename API",
            "input": {"api_id": 999999, "name": "Nope"},
            "depends_on": [],
        }],
        "clarifications": [],
    }, ensure_ascii=False)


def _patch_usage(monkeypatch) -> None:
    """Fake LLM bypasses _call_llm's contextvars; give record_usage a real usage."""
    monkeypatch.setattr(
        ai_assist_mod, "get_last_usage",
        lambda: {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )
    monkeypatch.setattr(ai_assist_mod, "get_last_model", lambda: "fake-model")


async def _post(username: str, message: str = "新建项目"):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        return await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": message, "locale": "zh-CN"},
            headers=_bearer(username),
        )


async def _planner_usage(session, user) -> int:
    return (await session.execute(
        select(func.count()).select_from(AIUsage).where(
            AIUsage.user_id == user.id, AIUsage.purpose == "planner",
        )
    )).scalar_one()


async def _user_messages(session, user):
    return (await session.execute(
        select(AIMessage)
        .join(AIConversation, AIConversation.id == AIMessage.conversation_id)
        .where(AIConversation.user_id == user.id)
    )).scalars().all()


async def _task_count(session, user) -> int:
    return (await session.execute(
        select(func.count()).select_from(AIWorkflowTask).where(
            AIWorkflowTask.user_id == user.id,
        )
    )).scalar_one()


async def test_invalid_then_valid_is_repaired_once(session, monkeypatch):
    user = await _user(session, "pprok")
    session.add(_personal(user, "pprok-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _invalid_plan()
        # 修复指令（最后一条 user）不得复制 raw completion 的哨兵。
        assert SECRET_RAW not in messages[-1]["content"]
        assert "server-side" in messages[-1]["content"]
        return _plan(html_with_upstream=False)

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)

    assert response.status_code == 200, response.text[:500]
    assert len(calls) == 2
    assert await _planner_usage(session, user) == 2
    body = response.json()
    assert body["task"]["status"] == "awaiting_approval"


async def test_invalid_then_invalid_returns_400_and_discards_turn(
    session, monkeypatch,
):
    user = await _user(session, "pprbad")
    session.add(_personal(user, "pprbad-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        return _invalid_plan()

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)

    assert response.status_code == 400, response.text[:500]
    assert response.json()["message_key"] == "errors.ai.workflowPlanningFailed"
    assert len(calls) == 2
    assert await _planner_usage(session, user) == 2
    assert await _user_messages(session, user) == []
    assert await _task_count(session, user) == 0


async def test_valid_plan_still_uses_one_call(session, monkeypatch):
    user = await _user(session, "pprvalid")
    session.add(_personal(user, "pprvalid-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        return _plan(html_with_upstream=False)

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)

    assert response.status_code == 200, response.text[:500]
    assert len(calls) == 1
    assert await _planner_usage(session, user) == 1


async def test_provider_error_is_not_retried(session, monkeypatch):
    user = await _user(session, "pprprov")
    session.add(_personal(user, "pprprov-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        raise RuntimeError("provider down")

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)

    assert response.status_code == 400, response.text[:500]
    assert response.json()["message_key"] == "errors.ai.workflowPlanningFailed"
    assert len(calls) == 1
    assert await _planner_usage(session, user) == 0
    assert await _user_messages(session, user) == []


async def test_repair_with_out_of_scope_target_falls_back_to_400(
    session, monkeypatch,
):
    user = await _user(session, "pprguard")
    session.add(_personal(user, "pprguard-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _invalid_plan()
        return _out_of_scope_plan()

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)

    assert response.status_code == 400, response.text[:500]
    assert response.json()["message_key"] == "errors.ai.workflowPlanningFailed"
    assert len(calls) == 2
    assert await _planner_usage(session, user) == 2
    assert await _task_count(session, user) == 0


async def test_parse_repair_includes_sanitized_field_diagnostics_without_raw_values(
    session, monkeypatch,
):
    """解析失败修复轮必须带脱敏字段路径与错误类型，同时严禁泄露原始值/未知键名/非法 depends_on。"""
    from app.services.ai_assistant.v2.contracts import (
        TaskPlanValidationError, parse_task_plan,
    )

    # F1 & F2 单元守卫：分别校验 extra_forbidden 未知键名与非法 depends_on 值绝不泄露
    try:
        parse_task_plan(json.dumps({
            "plan_version": "2", "goal": "g", "summary": "s",
            f"EXTRA_{SECRET_RAW}": 1,
            "steps": [{
                "step_id": "s1", "tool": "project.create", "title": "t",
                f"STEP_{SECRET_RAW}": 2,
                "depends_on": [],
            }],
        }))
        raise AssertionError("expected TaskPlanValidationError")
    except TaskPlanValidationError as exc:
        joined = "; ".join(exc.diagnostics)
        assert SECRET_RAW not in joined, f"敏感键名泄露：{joined}"
        assert "<extra_field>: extra_forbidden" in joined

    try:
        parse_task_plan(json.dumps({
            "plan_version": "2", "goal": "g", "summary": "s",
            "steps": [{
                "step_id": "s1", "tool": "project.create", "title": "t",
                "depends_on": [f"BAD_{SECRET_RAW}"],
            }],
        }))
        raise AssertionError("expected TaskPlanValidationError")
    except TaskPlanValidationError as exc:
        joined = "; ".join(exc.diagnostics)
        assert SECRET_RAW not in joined, f"非法 depends_on 值泄露：{joined}"
        assert "invalid dependency step id" in joined

    user = await _user(session, "pprdiag")
    session.add(_personal(user, "pprdiag-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _invalid_plan()
        repair_instruction = messages[-1]["content"]
        assert SECRET_RAW not in repair_instruction
        assert "plan_version: literal_error" in repair_instruction
        return _plan(html_with_upstream=False)

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)
    assert response.status_code == 200, response.text[:500]
    assert len(calls) == 2


async def test_parse_repair_compound_project_request_opens_schemas_and_creates_task(
    session, monkeypatch,
):
    """复合建项目请求：放开全量工具 input_schema（非 index_only），且显式首句建项目允许正常建任务卡。"""
    user = await _user(session, "pprcomp")
    session.add(_personal(user, "pprcomp-cfg"))
    await session.commit()
    calls: list[list[dict]] = []
    compound_prompt = (
        "创建一个新项目，并在项目里创建一个 delete 接口，调用前置步骤，"
        "然后配置数据源 本地当前数据库，然后查询 user 表最近一次登录的用户，"
        "当前置步骤的接口级变量，再mock 一个响应模板，对这个模板是个 json，"
        "json 里有一个 html，html 里面回显这个用户名"
    )

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            # F5：直接解析用户侧 JSON payload 的 available_tools，校验真实注册表名含完整 input_schema
            raw_user = messages[-1]["content"]
            payload_json = json.loads(raw_user[raw_user.index("{"):])
            tools_by_name = {
                t["name"]: t for t in payload_json.get("available_tools") or []
            }
            for tool in (
                "project.create", "api.create", "api_example.create",
                "api_steps.update", "bank_operation.create",
            ):
                assert tool in tools_by_name, f"缺少工具 {tool}"
                assert isinstance(tools_by_name[tool].get("input_schema"), dict), (
                    f"{tool} 不应被单域裁剪为 index_only：{tools_by_name[tool]}"
                )
                assert not tools_by_name[tool].get("index_only")
            return _invalid_plan()
        return _plan(html_with_upstream=False)

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username, message=compound_prompt)

    assert response.status_code == 200, response.text[:500]
    assert len(calls) == 2
    body = response.json()
    assert body["task"] is not None
    assert body["task"]["status"] == "awaiting_approval"


async def test_parse_repair_invented_project_create_returns_boundary_not_400(
    session, monkeypatch,
):
    """未请求建项目时模型擅自塞入 project.create：修复后落入 project.selection 返回 200 追问（不误报 400）。"""
    user = await _user(session, "pprinv")
    session.add(_personal(user, "pprinv-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _invalid_plan()
        return _plan(html_with_upstream=False)

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username, message="创建 10 个接口")

    assert response.status_code == 200, response.text[:500]
    assert len(calls) == 2
    body = response.json()
    assert body["task"] is None
    assert body["boundary"]
    assert "新建项目" in body["boundary"]


async def test_parse_repair_bare_empty_plan_still_returns_400(
    session, monkeypatch,
):
    """F3：修复稿若返回无澄清/无缺实体/无权限拒绝的裸空计划，必须退回 400（不得静默转闲聊）。"""
    user = await _user(session, "pprbare")
    session.add(_personal(user, "pprbare-cfg"))
    await session.commit()
    calls: list[list[dict]] = []
    bare_empty = json.dumps({
        "plan_version": "2",
        "goal": "新建项目",
        "summary": "无可做步骤",
        "steps": [],
        "clarifications": [],
    }, ensure_ascii=False)

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _invalid_plan()
        return bare_empty

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)
    assert response.status_code == 400, response.text[:500]
    assert response.json()["message_key"] == "errors.ai.workflowPlanningFailed"
    assert len(calls) == 2


async def test_parse_repair_with_permission_denial_does_not_trigger_third_llm_call(
    session, monkeypatch,
):
    """F4：parse-repair 后若权限裁剪出 empty_plan + missing，严格最多 2 次 LLM 调用（绝不触发第 3 轮）。"""
    from app.models.user_ai_permissions import UserAIPermission

    user = await _user(session, "pprperm")
    session.add(_personal(user, "pprperm-cfg"))
    # 关闭 create 权限，迫使修复稿的 project.create 被裁空并产出 missing=["create"]
    await session.execute(
        UserAIPermission.__table__.update()
        .where(UserAIPermission.user_id == user.id)
        .values(allow_create=False)
    )
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _invalid_plan()
        return _plan(html_with_upstream=False)

    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    response = await _post(user.username)
    assert response.status_code == 200, response.text[:500]
    assert len(calls) == 2, f"单次有界修复最多 2 次 LLM 调用，实际 {len(calls)}"
    body = response.json()
    assert body["task"] is None
    assert "create" in body["permission_denied"]


def test_cross_domain_helper_preserves_single_domain_and_opens_compound():
    from app.routers.ai_assistant import _message_crosses_planner_domain

    assert _message_crosses_planner_domain("project", "新建项目") is False
    assert _message_crosses_planner_domain("project", "创建一个新项目") is False
    assert _message_crosses_planner_domain("project", "新建项目 simmock") is False
    assert _message_crosses_planner_domain("project", "创建一个新项目，并在项目里创建一个 delete 接口") is True
    assert _message_crosses_planner_domain("api", "修改这个接口的路径") is False
    assert _message_crosses_planner_domain("api", "给接口配前置步骤查询数据源") is True
    assert _message_crosses_planner_domain("bank", "新建一个查询用户的 SQL 操作") is False
    assert _message_crosses_planner_domain("bank", "查库后 mock 一个响应模板") is True
