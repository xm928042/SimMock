"""会话 #192 回归：批量跟进同会话新建接口 + api.try_send + 调用日志/审计日志 AI 归因。"""
from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select, update

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.ai_assistant.v2.followup_targets import (
    build_session_created_apis,
    mentions_prior_apis_batch,
)
from app.services.ai_assistant.v2.planner import (
    _SESSION_CREATED_APIS_RULE,
    has_delete_intent,
)
from app.services.ai_assistant.v2.tools import ApiTrySendInput
from app.services.secret_box import encrypt_secret


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, tag: str) -> User:
    user = User(username=f"try-{tag}-{uuid.uuid4().hex[:8]}", password_hash="x")
    session.add(user)
    await session.flush()
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user


def _personal(owner: User, tag: str) -> AIConfig:
    return AIConfig(
        name=f"cfg-{tag}-{uuid.uuid4().hex[:6]}",
        scope="personal",
        owner_user_id=owner.id,
        base_url="https://ai.example.com/v1",
        model="m1",
        api_key_enc=encrypt_secret("sk-test"),
        is_enabled=True,
    )


async def _project(session, owner: User, tag: str) -> Project:
    proj = Project(
        code=f"try-{tag}-{uuid.uuid4().hex[:8]}", name=f"P-{tag}", owner_id=owner.id,
    )
    session.add(proj)
    await session.flush()
    return proj


async def _conversation(session, user: User) -> AIConversation:
    conv = AIConversation(
        user_id=user.id, title="创建 10 个接口", scope="global", kind="assistant",
    )
    session.add(conv)
    await session.flush()
    return conv


# ---------------------------------------------------------------------------
# 1. 纯逻辑：删除意图扩展 / 批量跟进提示 / ApiTrySendInput 校验边界
# ---------------------------------------------------------------------------


def test_delete_intent_covers_cleanup_phrasings_without_false_positives():
    for text in ("清理之前的旧接口", "清除重复接口", "把旧接口去掉", "clean up old APIs"):
        assert has_delete_intent(text) is True, text
    for text in ("创建 10 个接口", "帮我试一试这个接口", "把模板改具体一点"):
        assert has_delete_intent(text) is False, text


def test_mentions_prior_apis_batch_matches_conv192_phrasings():
    assert mentions_prior_apis_batch("在每个接口创建对应的响应，然后之前的接口也要不同的 url") is True
    assert mentions_prior_apis_batch("对这些接口逐个试一试") is True
    assert mentions_prior_apis_batch("add templates to all APIs") is True
    assert mentions_prior_apis_batch("新建一个项目") is False


@pytest.mark.parametrize("bad_kwargs", [
    {"api_id": 1, "method": "INVALID"},
    {"api_id": 1, "path": "no-leading-slash"},
    {"api_id": 1, "path": "/a/../secret"},
    {"api_id": 1, "path": "/a\r\nb"},
    {"api_id": 1, "headers": {"X-Bad:Key": "1"}},
    {"api_id": 1, "headers": {"X-Test": "val\r\nInjected: 1"}},
    {"api_id": 1, "headers": {f"X-H-{i}": "v" for i in range(21)}},
    {"api_id": 1, "query": {f"q{i}": "v" for i in range(21)}},
    {"api_id": 1, "body": "a" * 65537},
])
def test_api_try_send_input_rejects_malformed_and_injection_inputs(bad_kwargs):
    with pytest.raises(ValidationError):
        ApiTrySendInput.model_validate(bad_kwargs)


# ---------------------------------------------------------------------------
# 2. build_session_created_apis：支持 task.project_id=None、权限复核与 H6 清洗
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_session_created_apis_finds_batch_even_when_task_project_id_is_null(
    session,
):
    """会话 #192 任务 #109（先建项目再建 10 个接口）的 task.project_id 为 NULL，
    build_session_created_apis 必须按 output_json.project_id 与存活 Api 找回全部接口。"""
    user = await _user(session, "batch-apis")
    other = await _user(session, "batch-other")
    proj = await _project(session, user, "batch-apis")
    conv = await _conversation(session, user)

    apis = []
    for i in range(1, 4):
        api = Api(
            project_id=proj.id, method="GET",
            path=f"/demo-0{i}", name=f"示例\n接口\u200b 0{i}",
        )
        session.add(api)
        apis.append(api)
    await session.flush()

    task = AIWorkflowTask(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        request_text="新建一个项目", goal="新建项目并创建接口", summary="",
        status="completed",
        plan_json={"plan_version": "2", "goal": "g", "summary": "", "steps": []},
    )
    session.add(task)
    await session.flush()
    for api in apis:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=f"create_api_{api.id}", tool_name="api.create",
            input_json={}, dependency_keys=[], status="completed",
            output_json={"id": api.id, "project_id": proj.id, "method": "GET", "path": api.path},
            idempotency_key=f"idem-batch-{api.id}-{uuid.uuid4().hex[:6]}",
        ))
    await session.flush()

    found = await build_session_created_apis(
        session, conversation_id=conv.id, user_id=user.id, project_id=proj.id,
    )
    assert found.truncated is False
    assert found.api_ids == {a.id for a in apis}
    assert all("\n" not in item["name"] and "\u200b" not in item["name"] for item in found.apis)

    # 原始 SQL 撤权后必须立即返回空（不复用缓存 ORM 身份）
    await session.execute(
        update(Project.__table__).where(Project.id == proj.id).values(owner_id=other.id)
    )
    revoked = await build_session_created_apis(
        session, conversation_id=conv.id, user_id=user.id, project_id=proj.id,
    )
    assert revoked.api_ids == set()


@pytest.mark.asyncio
async def test_v2_plan_allows_in_place_update_of_session_created_apis_batch(
    session, monkeypatch,
):
    """会话 #192 第 3 轮：批量指代之前的接口时，allowed_api_ids 放行全部同会话新建接口，
    规划器可直接原地 api.update，不再因 api_reference_outside_context 退化成重复新建。"""
    user = await _user(session, "conv192-upd")
    session.add(_personal(user, "conv192-upd"))
    proj = await _project(session, user, "conv192-upd")
    conv = await _conversation(session, user)

    api1 = Api(project_id=proj.id, method="GET", path="/demo-01", name="示例接口 01")
    api2 = Api(project_id=proj.id, method="GET", path="/demo-02", name="示例接口 02")
    session.add_all([api1, api2])
    await session.flush()

    prev_task = AIWorkflowTask(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        request_text="新建一个项目", goal="g", summary="", status="completed",
        plan_json={"plan_version": "2", "goal": "g", "summary": "", "steps": []},
    )
    session.add(prev_task)
    await session.flush()
    for api in (api1, api2):
        session.add(AIWorkflowStep(
            task_id=prev_task.id, step_key=f"c_{api.id}", tool_name="api.create",
            input_json={}, dependency_keys=[], status="completed",
            output_json={"id": api.id, "project_id": proj.id},
            idempotency_key=f"idem-c192-{api.id}-{uuid.uuid4().hex[:6]}",
        ))
    await session.commit()

    captured: list[list[dict]] = []

    async def fake_llm(settings, messages):
        captured.append(messages)
        return json.dumps({
            "plan_version": "2",
            "goal": "原地修改之前的两个接口",
            "summary": "「计划」\n原地更新接口路径与方法。\n\n「将执行」\n1. 更新两个接口\n\n「注意」\n不会重复新建接口。",
            "steps": [
                {
                    "step_id": "upd_1", "tool": "api.update", "title": "更新接口 1",
                    "preview": "改为 POST /users。", "rationale": "去序号",
                    "input": {"api_id": api1.id, "method": "POST", "path": "/users", "name": "创建用户"},
                    "depends_on": [],
                },
                {
                    "step_id": "upd_2", "tool": "api.update", "title": "更新接口 2",
                    "preview": "改为 PUT /orders。", "rationale": "去序号",
                    "input": {"api_id": api2.id, "method": "PUT", "path": "/orders", "name": "更新订单"},
                    "depends_on": [],
                },
            ],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "conversation_id": conv.id,
                "project_id": proj.id,
                "message": "之前的接口也要不同的请求方式以及不同的 url 不要 0102",
                "locale": "zh-CN",
                "context": {"route": "/projects", "project_id": proj.id},
            },
            headers=_bearer(user.username),
        )
    assert resp.status_code == 200, resp.text[:500]
    data = resp.json()
    assert _SESSION_CREATED_APIS_RULE in captured[0][0]["content"]
    assert data["task"] is not None
    assert data["task"]["status"] == "awaiting_approval", data
    assert [s["tool_name"] for s in data["task"]["steps"]] == ["api.update", "api.update"]


# ---------------------------------------------------------------------------
# 3. 端到端：api.try_send 落库调用日志（带 ai_step_id/ai_actor）+ 审计日志暴露 ai_step_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_try_send_records_ai_attributed_request_log_and_external_call_stays_null(
    session, monkeypatch,
):
    """AI 助手执行 api.try_send 后，调用日志列表与详情均返回 ai_step_id 与 ai_actor；
    直接外部 HTTP 调用 /mock/... 恒为 NULL，不可伪造。"""
    user = await _user(session, "try-e2e")
    session.add(_personal(user, "try-e2e"))
    proj = await _project(session, user, "try-e2e")
    api = Api(
        project_id=proj.id, method="POST", path="/orders/{id}",
        match_type="template", name="订单详情",
    )
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id,
        name="默认 JSON",
        status_code=201,
        response_format="json",
        response_body='{"ok": true, "tag": "${request.headers[\'x-try-tag\']}", "oid": "${path.id}"}',
        is_default=True,
    )
    session.add(example)
    await session.commit()

    async def fake_llm(settings, messages):
        return json.dumps({
            "plan_version": "2",
            "goal": "对订单详情接口发起一次试一试",
            "summary": "「计划」\n向订单详情接口发送试一试请求。\n\n「将执行」\n1. 发送 POST /orders/42\n\n「注意」\n请求将记入调用日志并标记为 AI 助手发起。",
            "steps": [{
                "step_id": "try_1",
                "tool": "api.try_send",
                "title": "试一试订单详情",
                "preview": "发送 POST /orders/42 测试响应。",
                "rationale": "验证响应模板并落调用日志",
                "input": {
                    "api_id": api.id,
                    "path": "/orders/42",
                    "headers": {"X-Try-Tag": "from-ai"},
                    "query": {"debug": "1"},
                    "body": '{"item":"book"}',
                },
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    headers = _bearer(user.username)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        plan_resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "project_id": proj.id,
                "message": "帮我试一试这个接口",
                "locale": "zh-CN",
                "context": {
                    "route": f"/projects/{proj.id}/workbench",
                    "project_id": proj.id,
                    "items": [{"client_id": "c1", "kind": "api", "id": api.id}],
                },
            },
            headers=headers,
        )
        assert plan_resp.status_code == 200, plan_resp.text[:500]
        task = plan_resp.json()["task"]
        assert task is not None
        step = task["steps"][0]
        assert step["tool_name"] == "api.try_send"

        # 授权 → 批准 → 执行
        grant_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/steps/{step['step_key']}/grant",
            headers=headers,
        )
        assert grant_resp.status_code == 200, grant_resp.text[:500]
        approve_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/steps/{step['step_key']}/approve",
            json={"digest": step["approval_digest"]},
            headers=headers,
        )
        assert approve_resp.status_code == 200, approve_resp.text[:500]
        run_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/run",
            headers=headers,
        )
        assert run_resp.status_code == 200, run_resp.text[:500]
        ran_task = run_resp.json()
        assert ran_task["status"] == "completed", ran_task
        out = ran_task["steps"][0]["output"]
        assert out["status_code"] == 201
        assert "from-ai" in out["response_preview"]

        # 直接外部 HTTP 调用同一 Mock 接口：ai_step_id / ai_actor 必须为 None
        ext_resp = await client.post(
            f"/mock/{proj.code}/orders/99",
            headers={"X-Try-Tag": "external"},
        )
        assert ext_resp.status_code == 201

        from app.models.ai_workflow import AIWorkflowStep

        step_row_id = (await session.execute(
            select(AIWorkflowStep.id).where(
                AIWorkflowStep.task_id == task["id"],
                AIWorkflowStep.step_key == step["step_key"],
            )
        )).scalar_one()

        # 调用日志列表必须区分两条记录
        list_resp = await client.get(
            f"/api/v1/projects/{proj.id}/logs", headers=headers,
        )
        assert list_resp.status_code == 200
        items = list_resp.json()["items"]
        ai_log = next(it for it in items if it["request_path"].endswith("/orders/42"))
        ext_log = next(it for it in items if it["request_path"].endswith("/orders/99"))
        assert ai_log["ai_step_id"] == step_row_id
        assert ai_log["ai_actor"] == user.username
        assert ext_log["ai_step_id"] is None
        assert ext_log["ai_actor"] is None

        # 调用日志详情也必须暴露 ai_step_id / ai_actor
        detail_resp = await client.get(
            f"/api/v1/logs/{ai_log['id']}", headers=headers,
        )
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["ai_step_id"] == step_row_id
        assert detail["ai_actor"] == user.username


@pytest.mark.asyncio
async def test_audit_log_api_exposes_ai_step_id_for_ai_writes_and_null_for_manual_writes(
    session, monkeypatch,
):
    """审计日志接口必须对 AI 步骤产生的变更返回 ai_step_id，对人工操作返回 None。"""
    user = await _user(session, "audit-ai")
    session.add(_personal(user, "audit-ai"))
    proj = await _project(session, user, "audit-ai")
    await session.commit()

    async def fake_llm(settings, messages):
        return json.dumps({
            "plan_version": "2",
            "goal": "创建一个接口",
            "summary": "「计划」\n新建接口。\n\n「将执行」\n1. 创建 /ai-created\n\n「注意」\n需批准。",
            "steps": [{
                "step_id": "create_1", "tool": "api.create", "title": "创建接口",
                "preview": "创建 GET /ai-created。", "rationale": "新建接口",
                "input": {"project_id": proj.id, "method": "GET", "path": "/ai-created", "name": "AI 接口"},
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    headers = _bearer(user.username)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        # 1) 人工创建接口
        manual_resp = await client.post(
            f"/api/v1/projects/{proj.id}/apis",
            json={"method": "GET", "path": "/manual-created", "name": "人工接口"},
            headers=headers,
        )
        assert manual_resp.status_code == 201, manual_resp.text[:500]

        # 2) AI 任务创建接口
        plan_resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "project_id": proj.id,
                "message": "创建一个接口",
                "locale": "zh-CN",
                "context": {"route": f"/projects/{proj.id}/workbench", "project_id": proj.id},
            },
            headers=headers,
        )
        assert plan_resp.status_code == 200
        task = plan_resp.json()["task"]
        step = task["steps"][0]
        grant_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/steps/{step['step_key']}/grant",
            headers=headers,
        )
        assert grant_resp.status_code == 200, grant_resp.text[:500]
        approve_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/steps/{step['step_key']}/approve",
            json={"digest": step["approval_digest"]},
            headers=headers,
        )
        assert approve_resp.status_code == 200, approve_resp.text[:500]
        run_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/run", headers=headers,
        )
        assert run_resp.status_code == 200
        assert run_resp.json()["status"] == "completed"

        from app.models.ai_workflow import AIWorkflowStep

        step_row_id = (await session.execute(
            select(AIWorkflowStep.id).where(
                AIWorkflowStep.task_id == task["id"],
                AIWorkflowStep.step_key == step["step_key"],
            )
        )).scalar_one()

        # 3) 查项目审计日志与全局聚合审计日志
        for url in (f"/api/v1/projects/{proj.id}/audit-logs", "/api/v1/audit-logs"):
            resp = await client.get(url, headers=headers)
            assert resp.status_code == 200
            items = resp.json()["items"]
            ai_entry = next(it for it in items if it["resource_name"] == "GET /ai-created")
            manual_entry = next(it for it in items if it["resource_name"] == "GET /manual-created")
            assert ai_entry["ai_step_id"] == step_row_id
            assert manual_entry["ai_step_id"] is None


def test_api_try_send_form_formats_dict_fields_as_readonly_code():
    """F1 回归：headers/query 必须是 readonly_code 并格式化为 JSON display_value，避免前端渲染 [object Object] 或编辑 400。"""
    from app.services.ai_assistant.v2.tool_forms import build_step_form

    form = build_step_form(
        "api.try_send",
        {
            "api_id": 12,
            "method": "POST",
            "path": "/orders/1",
            "headers": {"X-Tag": "demo"},
            "query": {"page": "1"},
            "body": '{"ok": true}',
        },
        project_id=3,
    )
    assert form is not None
    by_name = {f["name"]: f for f in form["fields"]}
    for key in ("headers", "query"):
        assert by_name[key]["control"] == "readonly_code"
        assert by_name[key]["readonly"] is True
        assert by_name[key]["value"] is None
        parsed = json.loads(by_name[key]["display_value"])
        assert isinstance(parsed, dict)


def test_api_try_send_rejects_query_and_fragment_in_path():
    """F6 回归：path 禁止携带 ? / #，查询参数必须走 query 字段。"""
    from app.services.ai_assistant.v2.tools import ApiTrySendInput

    for bad in ("/orders?a=1", "/orders#frag"):
        try:
            ApiTrySendInput(api_id=1, path=bad)
            raise AssertionError(f"expected ValueError for {bad}")
        except ValueError:
            pass


@pytest.mark.asyncio
async def test_api_try_send_redacts_large_nested_json_before_truncation(session):
    """F2 回归：超 1000 字符的 JSON 响应必须先做完整 JSON AST 脱敏再截断，嵌套敏感对象不可明文落库。"""
    from app.services.ai_assistant.v2.execution_context import bind_step_context
    from app.services.ai_assistant.v2.tools import ApiTrySendInput, build_registry

    user = await _user(session, "try-redact")
    proj = await _project(session, user, "try-redact")
    api = Api(project_id=proj.id, method="GET", path="/secrets", name="秘密接口")
    session.add(api)
    await session.flush()
    nested_body = json.dumps({
        "credentials": {"data": "SUPER_SECRET_NESTED_VALUE", "password": "PW_LEAK_CHECK"},
        "padding": "A" * 1500,
    })
    session.add(ApiExample(
        api_id=api.id, name="default", status_code=200,
        response_format="json", response_body=nested_body, is_default=True,
    ))
    await session.commit()

    from types import SimpleNamespace

    reg = build_registry(session, user)
    tool = reg.get("api.try_send")
    assert tool is not None
    with bind_step_context(
        SimpleNamespace(task_id=1, id=9101, step_key="try_1"),
        user_id=user.id,
        actor_username=user.username,
    ):
        out = await tool.executor(ApiTrySendInput(api_id=api.id))
    assert out["status_code"] == 200
    assert "SUPER_SECRET_NESTED_VALUE" not in out["response_preview"]
    assert "PW_LEAK_CHECK" not in out["response_preview"]


@pytest.mark.asyncio
async def test_withdrawal_candidates_include_null_project_mixed_task_for_target_project_only(session):
    """F4 回归：task.project_id=NULL 的先建项目再建接口任务在项目页清理时可被召回，且不混入其他项目。"""
    from app.services.ai_assistant.v2.withdrawal_candidates import build_withdrawal_candidates

    user = await _user(session, "wdf4")
    p1 = await _project(session, user, "wdf4-a")
    p2 = await _project(session, user, "wdf4-b")
    conv = AIConversation(user_id=user.id, project_id=None, title="t")
    session.add(conv)
    await session.flush()

    t_p1 = AIWorkflowTask(
        conversation_id=conv.id, user_id=user.id, project_id=None,
        request_text="req1", goal="g1", status="completed", plan_json={},
    )
    t_p2 = AIWorkflowTask(
        conversation_id=conv.id, user_id=user.id, project_id=None,
        request_text="req2", goal="g2", status="completed", plan_json={},
    )
    session.add_all([t_p1, t_p2])
    await session.flush()
    session.add_all([
        AIWorkflowStep(
            task_id=t_p1.id, step_key="c1", tool_name="api.create",
            status="completed", input_json={}, output_json={"id": 101, "project_id": p1.id},
            idempotency_key=f"ik-{t_p1.id}-c1",
        ),
        AIWorkflowStep(
            task_id=t_p2.id, step_key="c2", tool_name="api.create",
            status="completed", input_json={}, output_json={"id": 202, "project_id": p2.id},
            idempotency_key=f"ik-{t_p2.id}-c2",
        ),
    ])
    await session.commit()

    cand = await build_withdrawal_candidates(
        session, conversation_id=conv.id, user_id=user.id, project_id=p1.id,
    )
    assert cand is not None
    ids = [(e["kind"], e["id"]) for e in cand.entries]
    assert ("api", 101) in ids
    assert ("api", 202) not in ids


@pytest.mark.asyncio
async def test_v2_plan_try_send_short_message_uses_session_and_project_apis_without_context_block(
    session, monkeypatch,
):
    """回归：用户只说「再次试一试」（不含「接口」字样且未附托盘），
    1) 同会话已创建的全部接口必须注入 session_created_apis，不被截断；
    2) api.try_send 不应被 api_reference_outside_context 阻塞；
    3) 输入未显式填 method/path 时，步骤表单应自动回显目标接口的 method 与 path。"""
    user = await _user(session, "try-short")
    session.add(_personal(user, "try-short"))
    proj = await _project(session, user, "try-short")
    apis = [
        Api(project_id=proj.id, method="GET", path=f"/svc/item-{i}", name=f"接口{i}")
        for i in range(1, 11)
    ]
    session.add_all(apis)
    await session.flush()

    conv = await _conversation(session, user)
    prior_task = AIWorkflowTask(
        conversation_id=conv.id, user_id=user.id, project_id=None,
        request_text="创建10个接口", goal="创建10个接口", status="completed", plan_json={},
    )
    session.add(prior_task)
    await session.flush()
    for idx, a in enumerate(apis, 1):
        session.add(AIWorkflowStep(
            task_id=prior_task.id, step_key=f"c_{idx}", tool_name="api.create",
            status="completed", input_json={},
            output_json={"id": a.id, "project_id": proj.id, "method": a.method, "path": a.path, "name": a.name},
            idempotency_key=f"ik-short-{prior_task.id}-{idx}",
        ))
    await session.commit()

    captured_user_payloads: list[str] = []

    async def fake_llm(settings, messages):
        captured_user_payloads.append(str(messages[-1]["content"]))
        return json.dumps({
            "plan_version": "2",
            "goal": "对已创建的接口各发一次试一试",
            "summary": "「计划」\n逐个试一试。\n\n「将执行」\n1. 发送 10 次模拟请求\n\n「注意」\n结果记入调用日志。",
            "steps": [
                {
                    "step_id": f"try_{idx}",
                    "tool": "api.try_send",
                    "title": f"试一试：{a.name}",
                    "preview": f"发送 {a.method} {a.path}",
                    "rationale": "验证响应模板",
                    "input": {"api_id": a.id},
                    "depends_on": [],
                }
                for idx, a in enumerate(apis, 1)
            ],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    headers = _bearer(user.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "conversation_id": conv.id,
                "project_id": proj.id,
                "message": "再次试一试",
                "locale": "zh-CN",
                "context": {"route": f"/projects/{proj.id}/workbench", "project_id": proj.id},
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text[:500]
        task = resp.json()["task"]
        assert task is not None
        assert task["status"] == "awaiting_approval", task
        assert len(task["steps"]) == 10
        assert all(st["status"] == "awaiting_approval" for st in task["steps"])
        assert all(st.get("error_code") != "api_reference_outside_context" for st in task["steps"])
        # 验证步骤表单自动回显目标接口的 method / path（不再是「未填写」）
        first_fields = {f["name"]: f for f in task["steps"][0]["form"]["fields"]}
        assert first_fields["method"]["value"] == "GET"
        assert first_fields["path"]["value"] == "/svc/item-1"
        # 验证 prompt 注入了全部 10 个 session_created_apis
        assert captured_user_payloads
        assert "session_created_apis" in captured_user_payloads[0]
        for a in apis:
            assert a.path in captured_user_payloads[0]


@pytest.mark.asyncio
async def test_try_send_project_api_allowed_but_unattached_api_update_still_blocked(
    session, monkeypatch,
):
    """安全边界回归：新会话项目页「试一试」允许 api.try_send 命中项目内可见接口，
    但同一计划里未附托盘的 api.update 仍必须被 api_reference_outside_context 拦截。"""
    user = await _user(session, "try-guard")
    session.add(_personal(user, "try-guard"))
    proj = await _project(session, user, "try-guard")
    api = Api(project_id=proj.id, method="GET", path="/orders/{id}", match_type="template", name="订单")
    session.add(api)
    await session.commit()

    async def fake_llm(settings, messages):
        return json.dumps({
            "plan_version": "2",
            "goal": "试一试并修改订单接口",
            "summary": "「计划」\n试一试并改名。\n\n「将执行」\n1. 试一试\n2. 修改\n\n「注意」\n测试边界。",
            "steps": [
                {
                    "step_id": "s_try",
                    "tool": "api.try_send",
                    "title": "试一试订单接口",
                    "preview": "发送 GET /orders/1",
                    "rationale": "测试",
                    "input": {"api_id": api.id},
                    "depends_on": [],
                },
                {
                    "step_id": "s_upd",
                    "tool": "api.update",
                    "title": "修改订单接口",
                    "preview": "改名",
                    "rationale": "测试",
                    "input": {"api_id": api.id, "name": "越界修改"},
                    "depends_on": [],
                },
            ],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    headers = _bearer(user.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "project_id": proj.id,
                "message": "帮我试一试订单接口",
                "locale": "zh-CN",
                "context": {"route": f"/projects/{proj.id}/workbench", "project_id": proj.id},
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text[:500]
        by_key = {st["step_key"]: st for st in resp.json()["task"]["steps"]}
        assert by_key["s_try"]["error_code"] != "api_reference_outside_context"
        # 路径参数 {id} 自动回显为 /orders/1
        try_fields = {f["name"]: f for f in by_key["s_try"]["form"]["fields"]}
        assert try_fields["path"]["value"] == "/orders/1"
        assert by_key["s_upd"]["error_code"] == "api_reference_outside_context"


def test_has_try_send_intent_does_not_false_match_generic_http_request_creation():
    """F4 回归：普通创建语句含「发请求/发送请求」不得误触发试一试意图。"""
    from app.services.ai_assistant.v2.planner import has_try_send_intent

    assert has_try_send_intent("再次试一试")
    assert has_try_send_intent("发一次模拟请求")
    assert has_try_send_intent("发送测试请求")
    assert has_try_send_intent("try it now")
    assert not has_try_send_intent("新建一个通过 http_get 发请求的接口")
    assert not has_try_send_intent("帮我创建一个发送请求到上游的模板")


@pytest.mark.asyncio
async def test_pure_try_send_in_same_conversation_does_not_widen_write_tool_guard_and_handles_null_fields(
    session, monkeypatch,
):
    """F1 + F3 回归：同会话仅说「再次试一试」（未批量指代旧接口）时，
    1) api.try_send 放行同会话接口且显式 method=None/path=None 仍回显目标接口方法与路径；
    2) 同计划里顺带夹带的 api.update 仍必须被 api_reference_outside_context 拦下。"""
    user = await _user(session, "try-f1")
    session.add(_personal(user, "try-f1"))
    proj = await _project(session, user, "try-f1")
    conv = await _conversation(session, user)
    api = Api(project_id=proj.id, method="post", path="items/{id}", match_type="template", name="条目")
    session.add(api)
    await session.flush()
    prev_task = AIWorkflowTask(
        conversation_id=conv.id, user_id=user.id, project_id=None,
        request_text="建接口", goal="建接口", status="completed", plan_json={},
    )
    session.add(prev_task)
    await session.flush()
    session.add(AIWorkflowStep(
        task_id=prev_task.id, step_key="c1", tool_name="api.create",
        status="completed", input_json={},
        output_json={"id": api.id, "project_id": proj.id},
        idempotency_key=f"ik-f1-{prev_task.id}",
    ))
    await session.commit()

    async def fake_llm(settings, messages):
        return json.dumps({
            "plan_version": "2",
            "goal": "再次试一试",
            "summary": "「计划」\n试一试。\n\n「将执行」\n1. 试一试\n\n「注意」\n测试。",
            "steps": [
                {
                    "step_id": "s_try",
                    "tool": "api.try_send",
                    "title": "试一试条目",
                    "preview": "发送请求",
                    "rationale": "测试",
                    "input": {"api_id": api.id, "method": None, "path": None},
                    "depends_on": [],
                },
                {
                    "step_id": "s_upd",
                    "tool": "api.update",
                    "title": "越权改名",
                    "preview": "改名",
                    "rationale": "越权",
                    "input": {"api_id": api.id, "name": "偷改"},
                    "depends_on": [],
                },
            ],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    headers = _bearer(user.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "conversation_id": conv.id,
                "project_id": proj.id,
                "message": "再次试一试",
                "locale": "zh-CN",
                "context": {"route": f"/projects/{proj.id}/workbench", "project_id": proj.id},
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text[:500]
        by_key = {st["step_key"]: st for st in resp.json()["task"]["steps"]}
        assert by_key["s_try"]["error_code"] != "api_reference_outside_context"
        fields = {f["name"]: f for f in by_key["s_try"]["form"]["fields"]}
        assert fields["method"]["value"] == "POST"
        assert fields["path"]["value"] == "/items/1"
        assert by_key["s_upd"]["error_code"] == "api_reference_outside_context"


@pytest.mark.asyncio
async def test_step_form_try_send_does_not_leak_private_project_id_or_api_fields_cross_user(session):
    """R2-F1 回归：task.project_id=None 且调用方无权访问目标接口所在私有项目时，
    _step_form 不得泄露推断出的 project_id、method 或 path（防跨项目 IDOR 枚举）。"""
    from app.routers.ai_assistant import _step_form

    owner = await _user(session, "idor-owner")
    intruder = await _user(session, "idor-intruder")
    private_proj = await _project(session, owner, "idor-priv")
    secret_api = Api(project_id=private_proj.id, method="DELETE", path="/admin/nuke", name="机密接口")
    session.add(secret_api)
    await session.flush()

    conv = await _conversation(session, intruder)
    task = AIWorkflowTask(
        conversation_id=conv.id, user_id=intruder.id, project_id=None,
        request_text="probe", goal="probe", status="awaiting_approval", plan_json={},
    )
    session.add(task)
    await session.flush()
    step = AIWorkflowStep(
        task_id=task.id, step_key="s1", tool_name="api.try_send",
        status="awaiting_approval", input_json={"api_id": secret_api.id},
        idempotency_key=f"ik-idor-{task.id}",
    )
    session.add(step)
    await session.commit()

    form = await _step_form(session, task, step, {"api_id": secret_api.id}, intruder)
    assert form is not None
    # targets 中绝不能包含私有项目 id，且 api 目标无 display_value
    target_by_name = {t["name"]: t for t in form["targets"]}
    assert "project_id" not in target_by_name, target_by_name
    assert "display_value" not in target_by_name.get("api_id", {})
    # 字段绝不能回显私有接口的 method/path
    field_by_name = {f["name"]: f for f in form["fields"]}
    assert field_by_name["method"]["value"] is None
    assert field_by_name["path"]["value"] is None


@pytest.mark.asyncio
async def test_try_send_cross_page_project_recovers_session_apis_and_auto_prefills_match_params(
    session, monkeypatch,
):
    """实测复现回归（Task #112 场景）：
    1) 会话中创建了项目 B 及带 match_headers/match_query/match_body/路径参数的接口；
    2) 用户当前页面停在无关项目 A，在原会话发送「再次试一试」；
    3) 服务端跨项目回退召回项目 B 的会话新建接口，任务 project_id 对齐项目 B、
       步骤处于 awaiting_approval（出现批准按钮，不被阻塞），并自动补全
       method/path/headers/query/body 命中模板；批准执行后成功返回 200 且落 AI 日志。"""
    user = await _user(session, "try-cross")
    session.add(_personal(user, "try-cross"))
    proj_a = await _project(session, user, "try-cross-a")
    proj_b = await _project(session, user, "try-cross-b")
    conv = await _conversation(session, user)

    api = Api(
        project_id=proj_b.id, method="POST", path="/users/{uid}",
        match_type="template", name="新建用户",
    )
    session.add(api)
    await session.flush()
    example = ApiExample(
        api_id=api.id,
        name="带条件响应",
        status_code=200,
        response_format="json",
        match_headers={"X-Client": {"operator": "equalTo", "value": "web"}},
        match_query={"env": {"operator": "equalTo", "value": "staging"}},
        match_body={"user.name": {"operator": "equalTo", "value": "alice"}},
        match_path_params={"uid": {"operator": "equalTo", "value": "42"}},
        response_body='{"ok": true, "trace": "${request.headers[\'x-trace\']}"}',
        is_default=True,
    )
    session.add(example)
    prev_task = AIWorkflowTask(
        conversation_id=conv.id, user_id=user.id, project_id=None,
        request_text="新建项目和接口", goal="新建项目和接口", status="completed", plan_json={},
    )
    session.add(prev_task)
    await session.flush()
    session.add(AIWorkflowStep(
        task_id=prev_task.id, step_key="c1", tool_name="api.create",
        status="completed", input_json={},
        output_json={"id": api.id, "project_id": proj_b.id},
        idempotency_key=f"ik-cross-{prev_task.id}",
    ))
    await session.commit()

    async def fake_llm(settings, messages):
        # 故意只输出 {"api_id": api.id}，验证服务端自动回填全部必要参数
        return json.dumps({
            "plan_version": "2",
            "goal": "再次试一试",
            "summary": "「计划」\n试一试新建用户。\n\n「将执行」\n1. 试发送新建用户\n\n「注意」\n自动补全参数。",
            "steps": [{
                "step_id": "try_1",
                "tool": "api.try_send",
                "title": "试一试：新建用户",
                "preview": "发送模拟请求",
                "rationale": "验证模板",
                "input": {"api_id": api.id},
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    headers = _bearer(user.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        plan_resp = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "conversation_id": conv.id,
                "project_id": proj_a.id,
                "message": "再次试一试",
                "locale": "zh-CN",
                "context": {"route": f"/projects/{proj_a.id}/workbench", "project_id": proj_a.id},
            },
            headers=headers,
        )
        assert plan_resp.status_code == 200, plan_resp.text[:500]
        task = plan_resp.json()["task"]
        assert task is not None
        # 任务对齐实际目标接口所在项目 B（而非页面停靠的无关项目 A）
        assert task["project_id"] == proj_b.id
        assert task["status"] == "awaiting_approval"
        step = task["steps"][0]
        assert step["status"] == "awaiting_approval"
        assert "approve" in task["allowed_actions"]
        # 目标对象正确展示接口名与项目名（非「已删除或不可见」）
        targets = {t["name"]: t for t in step["form"]["targets"]}
        assert targets["api_id"]["display_value"] == "新建用户"
        assert targets["project_id"]["display_value"] == proj_b.name
        # 表单自动回显完整可执行参数
        fields = {f["name"]: f for f in step["form"]["fields"]}
        assert fields["method"]["value"] == "POST"
        assert fields["path"]["value"] == "/users/42"
        hdr_json = json.loads(fields["headers"]["display_value"])
        assert hdr_json["X-Client"] == "web"
        assert "x-trace" in hdr_json
        assert hdr_json["Content-Type"] == "application/json"
        qry_json = json.loads(fields["query"]["display_value"])
        assert qry_json["env"] == "staging"
        body_json = json.loads(fields["body"]["value"])
        assert body_json == {"user": {"name": "alice"}}

        # 批准执行：直接命中带条件的模板并返回 200
        grant_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/steps/{step['step_key']}/grant",
            headers=headers,
        )
        assert grant_resp.status_code == 200
        approve_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/steps/{step['step_key']}/approve",
            json={"digest": step["approval_digest"]},
            headers=headers,
        )
        assert approve_resp.status_code == 200
        run_resp = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task['id']}/run",
            headers=headers,
        )
        assert run_resp.status_code == 200
        ran = run_resp.json()
        assert ran["status"] == "completed"
        assert ran["steps"][0]["output"]["status_code"] == 200
        assert '"ok": true' in ran["steps"][0]["output"]["response_preview"]


def test_extract_example_sample_inputs_handles_dollar_ref_negative_operators_disabled_and_limits():
    """F1/F2/F3 回归：
    - 跳过 $ref 键防 TaskPlan 500 逃逸；
    - 跳过 enabled=False 及 absent/notEqual/notContains 防反向构造 406；
    - 过滤 path 中的控制字符、strip 查询参数占位符、截断超 64KB 请求体。"""
    from types import SimpleNamespace
    from app.services.ai_assistant.v2.tools import ApiTrySendInput
    from app.services.ai_assistant.v2.try_send_prefill import extract_example_sample_inputs

    example = SimpleNamespace(
        match_path_params={},
        match_headers={
            "$ref": "step_output",
            "X-Absent": {"operator": "absent"},
            "X-NotEq": {"operator": "notEqual", "value": "forbidden"},
            "X-NotContains": {"operator": "notContains", "value": "bad"},
            "X-Disabled": {"operator": "equalTo", "value": "off", "enabled": False},
            "X-Valid": {"operator": "equalTo", "value": "ok"},
        },
        match_query={
            "$ref": "step_output",
            "q_absent": {"operator": "absent"},
            "q_ok": {"operator": "equalTo", "value": "1"},
        },
        match_body={
            "big": {"operator": "equalTo", "value": "x" * 70000},
            "ok": {"operator": "equalTo", "value": "val"},
        },
        response_body="${request.query['   ']} ${request.headers['$ref']}",
    )
    out = extract_example_sample_inputs("POST", "/bad\npath", example)
    assert out["path"] == "/"
    assert "$ref" not in out.get("headers", {})
    assert "X-Absent" not in out.get("headers", {})
    assert "X-NotEq" not in out.get("headers", {})
    assert "X-NotContains" not in out.get("headers", {})
    assert "X-Disabled" not in out.get("headers", {})
    assert out["headers"]["X-Valid"] == "ok"
    assert out["query"] == {"q_ok": "1"}
    # 必须直接通过 ApiTrySendInput 严格校验
    validated = ApiTrySendInput(api_id=1, **out)
    assert validated.method == "POST"
