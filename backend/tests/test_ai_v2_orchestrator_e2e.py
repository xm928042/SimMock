"""End-to-end & adversarial tests for the 4-stage V2 AI Assistant orchestrator.

Covers Phases 1 + 2 + 3:
- Phase 1: 32k planner budget, full tool schemas, deterministic JSON/template/SQL
  verification (`plan_verifier.py`), independent AI semantic Critic, 3-round
  bounded self-healing (with regression & fail-open protection), non-silent
  write-intent boundary, and SSE `/v2/plan/stream` progress events.
- Phase 2: RBAC-scoped, secret-free read-only discovery (`discovery.py`) and
  Stage 2 smart outline confirmation gate (`awaiting_outline`, `/outline/revise`,
  `/outline/confirm`, If-Match revision conflict 409).
- Phase 3: Hybrid human-in-the-loop `workflow.manual_checkpoint` pause,
  datasource existence guard before continuing, dynamic continuation preserving
  completed/skipped steps verbatim, skippable vs non-skippable checkpoints, and
  cross-user 404 isolation.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.discovery import (
    DiscoverySnapshot,
    execute_discovery_queries,
)
from app.services.ai_assistant.v2.orchestrator import (
    PlanOutline,
    should_confirm_outline,
)
from app.services.ai_assistant.v2.plan_verifier import verify_compiled_plan
from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS
from app.services.secret_box import encrypt_secret
from tests.test_ai_assistant_v2_plan_errors import _bearer, _personal, _user


def _patch_usage(monkeypatch) -> None:
    monkeypatch.setattr(
        ai_assist_mod, "get_last_usage",
        lambda: {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    )
    monkeypatch.setattr(ai_assist_mod, "get_last_model", lambda: "fake-orchestrator-model")


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    event_name = "message"
    data_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip("\r")
        if line == "":
            if data_lines:
                payload = "\n".join(data_lines)
                try:
                    events.append((event_name, json.loads(payload)))
                except json.JSONDecodeError:
                    events.append((event_name, {"raw": payload}))
            event_name = "message"
            data_lines = []
        elif line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    return events


# ---------------------------------------------------------------------------
# Phase 1: Deterministic template & SQL verification (equivalence & boundary)
# ---------------------------------------------------------------------------


def test_plan_verifier_accepts_valid_json_html_with_interface_var():
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "JSON 嵌 HTML 回显接口级用户名",
        "summary": "计划\n生成 JSON 嵌 HTML 响应模板。",
        "steps": [{
            "step_id": "tpl",
            "tool": "api_example.create",
            "title": "创建响应模板",
            "input": {
                "api_id": 1,
                "name": "删除成功响应",
                "status_code": 200,
                "response_format": "json",
                "response_body": json.dumps(
                    {"ok": True, "html": "<div>最近登录用户：${vars.interface.latest_user}</div>"},
                    ensure_ascii=False,
                ),
            },
            "depends_on": [],
        }],
    })
    assert verify_compiled_plan(plan) == []


def test_plan_verifier_rejects_broken_json_html_quotes():
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "畸形 JSON 模板",
        "summary": "计划\n测试非法 JSON 拦截。",
        "steps": [{
            "step_id": "tpl_bad",
            "tool": "api_example.create",
            "title": "创建响应模板",
            "input": {
                "api_id": 1,
                "name": "坏模板",
                "status_code": 200,
                "response_format": "json",
                # HTML 属性双引号未转义，破坏 JSON 合法性
                "response_body": '{"html": "<div class="user">${vars.interface.latest_user}</div>"}',
            },
            "depends_on": [],
        }],
    })
    issues = verify_compiled_plan(plan)
    assert len(issues) == 1
    assert issues[0].code == "template_invalid_json"
    assert issues[0].step_id == "tpl_bad"


def test_plan_verifier_rejects_unknown_template_function():
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "未知模板函数",
        "summary": "计划\n测试未知表达式拦截。",
        "steps": [{
            "step_id": "tpl_fn",
            "tool": "api_example.create",
            "title": "创建响应模板",
            "input": {
                "api_id": 1,
                "name": "未知函数模板",
                "status_code": 200,
                "response_format": "json",
                "response_body": '{"user": "${totally_nonexistent_fn()}"}',
            },
            "depends_on": [],
        }],
    })
    issues = verify_compiled_plan(plan)
    assert len(issues) == 1
    assert issues[0].code == "template_invalid"


def test_plan_verifier_allows_upstream_step_output_placeholder():
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "上游引用 HTML 模板",
        "summary": "计划\n上游响应引用模板。",
        "steps": [{
            "step_id": "create_a",
            "tool": "api.create",
            "title": "新建接口 A",
            "input": {"project_id": 1, "method": "GET", "path": "/a", "name": "A"},
            "depends_on": [],
        }, {
            "step_id": "tpl_b",
            "tool": "api_example.create",
            "title": "新建模板 B",
            "input": {
                "api_id": 2,
                "name": "B 模板",
                "status_code": 200,
                "response_format": "html",
                "response_body": "<p>${default(upstream.api[__step_output__:create_a:/id].body.username, '访客')}</p>",
                "upstream_api_id": {"$ref": "step_output", "step_id": "create_a", "path": "/id"},
                "upstream_response_field": "username",
                "output_field": "username",
            },
            "depends_on": ["create_a"],
        }],
    })
    assert verify_compiled_plan(plan) == []


def test_plan_verifier_sql_readonly_and_string_literal_boundary():
    safe_plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "查询 DELETE 动作日志",
        "summary": "计划\n只读 SQL 含字符串字面量 DELETE 必须放行。",
        "steps": [{
            "step_id": "op_safe",
            "tool": "bank_operation.create",
            "title": "查询最近用户",
            "input": {
                "project_id": 1,
                "name": "查用户",
                "datasource_id": 1,
                "sql_text": "SELECT username FROM user WHERE action = 'DELETE' ORDER BY last_login_at DESC LIMIT 1;",
            },
            "depends_on": [],
        }],
    })
    assert verify_compiled_plan(safe_plan) == []

    bad_plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "非法写 SQL",
        "summary": "计划\n多语句/DML 必须拦截。",
        "steps": [{
            "step_id": "op_bad",
            "tool": "bank_operation.create",
            "title": "非法操作",
            "input": {
                "project_id": 1,
                "name": "非法",
                "datasource_id": 1,
                "sql_text": "SELECT 1; DROP TABLE user",
            },
            "depends_on": [],
        }],
    })
    issues = verify_compiled_plan(bad_plan)
    assert len(issues) == 1
    assert issues[0].code == "sql_invalid"


# ---------------------------------------------------------------------------
# Phase 2: Outline trigger rules & RBAC-scoped secret-free discovery
# ---------------------------------------------------------------------------


def test_should_confirm_outline_rules():
    simple = PlanOutline(
        goal="改一个接口超时",
        summary="修改超时",
        can_auto_steps=[{"title": "更新接口"}],
        domains=["api"],
        needs_confirmation=False,
    )
    assert should_confirm_outline(simple) is False

    with_checkpoint = PlanOutline(
        goal="建项目配数据源和模板",
        summary="含人工接力",
        can_auto_steps=[{"title": "建项目"}],
        manual_checkpoints=[{"title": "配数据源", "instruction": "去数据银行配"}],
        domains=["project"],
    )
    assert should_confirm_outline(with_checkpoint) is True

    cross_domain = PlanOutline(
        goal="建项目并建接口",
        summary="跨域任务",
        can_auto_steps=[{"title": "建项目"}, {"title": "建接口"}],
        domains=["project", "api"],
    )
    assert should_confirm_outline(cross_domain) is True

    batch = PlanOutline(
        goal="批量建 6 个接口",
        summary="批量",
        can_auto_steps=[{"title": f"建接口 {i}"} for i in range(6)],
        domains=["api"],
    )
    assert should_confirm_outline(batch) is True


async def test_discovery_enforces_rbac_and_strips_all_secrets(session):
    owner = await _user(session, f"disc_own_{uuid.uuid4().hex[:6]}")
    stranger = await _user(session, f"disc_str_{uuid.uuid4().hex[:6]}")
    proj = Project(
        code=f"disc-{uuid.uuid4().hex[:6]}",
        name="私密项目",
        owner_id=owner.id,
        is_public=False,
    )
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="DELETE", path="/users/del", name="删除用户")
    session.add(api)
    ds = DataSource(
        project_id=proj.id,
        name="本地库",
        db_type="mysql",
        host="10.0.0.99",
        port=13306,
        database_name="secret_db",
        username="secret_root",
        password_enc=encrypt_secret("TOP_SECRET_PASSWORD_999"),
        is_enabled=True,
    )
    session.add(ds)
    var = BankVariable(
        project_id=proj.id,
        name="api_token",
        value="SECRET_TOKEN_VALUE_888",
        scope="global",
    )
    session.add(var)
    await session.commit()

    # 1. 所有者查询：返回非敏感元数据，绝不泄露 host/username/password/value
    snap_owner = DiscoverySnapshot()
    res_owner = await execute_discovery_queries(
        session, owner,
        [
            {"tool": "list_project_datasources", "args": {"project_id": proj.id}},
            {"tool": "list_project_variables", "args": {"project_id": proj.id}},
            {"tool": "list_project_apis", "args": {"project_id": proj.id}},
        ],
        snap_owner,
    )
    dumped = json.dumps(res_owner, ensure_ascii=False)
    assert "TOP_SECRET_PASSWORD_999" not in dumped
    assert "SECRET_TOKEN_VALUE_888" not in dumped
    assert "10.0.0.99" not in dumped
    assert "secret_root" not in dumped
    assert "本地库" in dumped
    assert "api_token" in dumped
    assert api.id in snap_owner.writable_api_ids

    # 2. 陌生人跨租户查询：不泄露存在性，也不返回任何实体
    snap_stranger = DiscoverySnapshot()
    res_stranger = await execute_discovery_queries(
        session, stranger,
        [
            {"tool": "list_project_datasources", "args": {"project_id": proj.id}},
            {"tool": "list_project_apis", "args": {"project_id": proj.id}},
            {"tool": "get_api_detail", "args": {"api_id": api.id}},
        ],
        snap_stranger,
    )
    assert all(r["result"].get("not_found") is True for r in res_stranger)
    assert snap_stranger.writable_api_ids == set()


# ---------------------------------------------------------------------------
# Phase 1 + 2 + 3 Full E2E: SSE stream → Outline → Confirm (with template
# auto-repair + Critic) → Execute → Checkpoint Pause → Datasource Guard →
# Dynamic Continuation + Cross-User Isolation
# ---------------------------------------------------------------------------


async def test_full_three_phase_orchestrator_e2e_with_checkpoint_continuation(
    session, monkeypatch,
):
    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"orch_{tag}")
    other = await _user(session, f"other_{tag}")
    session.add(_personal(user, f"orch-cfg-{tag}"))
    await session.commit()
    _patch_usage(monkeypatch)

    proj_code = f"user-mock-{tag}"
    call_log: list[str] = []

    async def fake_llm(settings, messages):
        sys_text = messages[0]["content"]
        last_user = messages[-1]["content"]
        call_log.append(sys_text[:60])

        # Stage 1: Discovery + Outline
        if "Stage-1 discovery" in sys_text:
            return json.dumps({
                "action": "ready",
                "intent": "write",
                "needs_outline_confirmation": True,
                "outline": {
                    "goal": "新建项目、DELETE 接口、数据源检查点与 JSON 嵌 HTML 响应模板",
                    "summary": "计划\n先创建项目与 DELETE 接口，暂停等待你配置本地数据源后，再自动续编查询 user 表的前置步骤与 JSON 嵌 HTML 响应模板。",
                    "can_auto_steps": [
                        {"title": "新建项目", "description": f"创建项目 {proj_code}", "tool_hint": "project.create"},
                        {"title": "新建 DELETE 接口", "description": "创建 DELETE /users/latest 接口", "tool_hint": "api.create"},
                    ],
                    "manual_checkpoints": [{
                        "after_step_index": 2,
                        "title": "配置本地数据库数据源",
                        "instruction": "请前往项目数据银行配置本地当前数据库数据源并启用，完成后点击「我已完成，继续」。",
                        "action_kind": "configure_datasource",
                        "resume_goal": "查询 user 表最近一次登录的用户，捕获为接口级变量 latest_user，并创建 JSON 内嵌 HTML 回显该用户名的响应模板",
                        "skippable": True,
                    }],
                    "assumptions": ["接口级变量名默认 latest_user"],
                    "questions": [],
                    "explicit_project_creation": True,
                    "domains": ["project", "api", "bank", "workflow"],
                },
            }, ensure_ascii=False)

        # Stage 2: Outline revise
        if "refine an execution outline" in sys_text:
            return json.dumps({
                "outline": {
                    "goal": "新建项目、DELETE 接口、数据源检查点与 JSON 嵌 HTML 响应模板（已按意见调整）",
                    "summary": "计划\n已按意见将接口路径调整为 /api/users/latest。",
                    "can_auto_steps": [
                        {"title": "新建项目", "description": f"创建项目 {proj_code}", "tool_hint": "project.create"},
                        {"title": "新建 DELETE 接口", "description": "创建 DELETE /api/users/latest 接口", "tool_hint": "api.create"},
                    ],
                    "manual_checkpoints": [{
                        "after_step_index": 2,
                        "title": "配置本地数据库数据源",
                        "instruction": "请前往数据银行配置本地数据库数据源并启用。",
                        "action_kind": "configure_datasource",
                        "resume_goal": "查询 user 表最近一次登录的用户作为接口级变量 latest_user，并创建 JSON 嵌 HTML 响应模板",
                        "skippable": True,
                    }],
                    "assumptions": ["接口路径 /api/users/latest", "接口级变量名 latest_user"],
                    "questions": [],
                    "explicit_project_creation": True,
                    "domains": ["project", "api", "bank", "workflow"],
                },
            }, ensure_ascii=False)

        # Stage 3: Independent AI Critic
        if "independent QA Critic" in sys_text:
            # First time compiling outline: catch wrong GET method; continuation: pass!
            if '"method":"GET"' in last_user or '"method": "GET"' in last_user:
                return json.dumps({
                    "verdict": "revise",
                    "issues": [{
                        "step_id": "create_api",
                        "severity": "error",
                        "message": "用户要求创建 DELETE 接口，但编译成了 GET。",
                    }],
                }, ensure_ascii=False)
            return json.dumps({"verdict": "pass", "issues": []}, ensure_ascii=False)

        # Stage 4: Dynamic Continuation after checkpoint completed
        all_user_text = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
        if "已完成人工检查点" in all_user_text:
            # Extract real project_id, api_id, datasource_id from discovered_facts in initial user prompt!
            first_user = next(
                str(m.get("content") or "") for m in messages
                if m.get("role") == "user" and "已完成人工检查点" in str(m.get("content") or "")
            )
            marker = "Return JSON only.\n"
            prompt_payload = json.loads(first_user[first_user.index(marker) + len(marker):])
            facts = prompt_payload["discovered_facts"]
            comp = facts["completed_steps"]
            pid = next(s["output"]["id"] for s in comp if s["tool"] == "project.create")
            aid = next(s["output"]["id"] for s in comp if s["tool"] == "api.create")
            ds_list = facts["datasources_by_project"][str(pid)]
            ds_id = ds_list[0]["id"]

            # Deliberately return BROKEN JSON-in-HTML on first continuation call to prove auto-repair!
            if "rejected by server-side validation" not in last_user and not hasattr(fake_llm, "_cont_broken"):
                fake_llm._cont_broken = True  # type: ignore[attr-defined]
                return json.dumps({
                    "plan_version": "2",
                    "goal": "补齐前置步骤与 JSON 嵌 HTML 响应模板",
                    "summary": "计划\n创建查 user 表操作并挂载前置步骤，再创建 JSON 嵌 HTML 模板。",
                    "steps": [
                        {
                            "step_id": "create_op",
                            "tool": "bank_operation.create",
                            "title": "新建查询 user 表操作",
                            "preview": "创建只读 SQL 操作查询最近登录用户并捕获为 latest_user。",
                            "input": {
                                "project_id": pid,
                                "name": "查询最近登录用户",
                                "datasource_id": ds_id,
                                "sql_text": "SELECT username FROM user ORDER BY last_login_at DESC LIMIT 1",
                                "capture_rules": [{"var": "latest_user", "path": "$[0].username", "scope": "interface"}],
                            },
                            "depends_on": [],
                        },
                        {
                            "step_id": "create_tpl",
                            "tool": "api_example.create",
                            "title": "新建 JSON 嵌 HTML 响应模板",
                            "preview": "生成 JSON 内嵌 HTML 回显最近登录用户名。",
                            "input": {
                                "api_id": aid,
                                "name": "删除响应",
                                "status_code": 200,
                                "response_format": "json",
                                # Unescaped quotes → caught by verify_compiled_plan!
                                "response_body": '{"html": "<p class="u">${vars.interface.latest_user}</p>"}',
                            },
                            "depends_on": ["create_op"],
                        },
                    ],
                    "clarifications": [],
                }, ensure_ascii=False)

            return json.dumps({
                "plan_version": "2",
                "goal": "补齐前置步骤与 JSON 嵌 HTML 响应模板",
                "summary": "计划\n创建查 user 表操作、挂载前置步骤并生成合法 JSON 嵌 HTML 模板。",
                "steps": [
                    {
                        "step_id": "create_op",
                        "tool": "bank_operation.create",
                        "title": "新建查询 user 表操作",
                        "preview": "创建只读 SQL 操作查询最近登录用户并捕获为 latest_user。",
                        "input": {
                            "project_id": pid,
                            "name": "查询最近登录用户",
                            "datasource_id": ds_id,
                            "sql_text": "SELECT username FROM user ORDER BY last_login_at DESC LIMIT 1",
                            "capture_rules": [{"var": "latest_user", "path": "$[0].username", "scope": "interface"}],
                        },
                        "depends_on": [],
                    },
                    {
                        "step_id": "mount_pre",
                        "tool": "api_steps.update",
                        "title": "挂载前置步骤",
                        "preview": "把查询最近登录用户操作挂载到 DELETE 接口前置步骤。",
                        "input": {
                            "project_id": pid,
                            "target": "api_pre",
                            "api_id": aid,
                            "mode": "append",
                            "op_ids": [{"$ref": "step_output", "step_id": "create_op", "path": "/id"}],
                        },
                        "depends_on": ["create_op"],
                    },
                    {
                        "step_id": "create_tpl",
                        "tool": "api_example.create",
                        "title": "新建 JSON 嵌 HTML 响应模板",
                        "preview": "生成合法 JSON，内嵌 HTML 回显接口级变量 latest_user。",
                        "input": {
                            "api_id": aid,
                            "name": "删除响应",
                            "status_code": 200,
                            "response_format": "json",
                            "response_body": json.dumps(
                                {"ok": True, "html": '<p class="u">${vars.interface.latest_user}</p>'},
                                ensure_ascii=False,
                            ),
                        },
                        "depends_on": ["mount_pre"],
                    },
                ],
                "clarifications": [],
            }, ensure_ascii=False)

        # Stage 3: Compile confirmed outline
        # First attempt intentionally puts method=GET so Critic catches it & repairs to DELETE!
        if "rejected by server-side validation" not in last_user and not hasattr(fake_llm, "_outline_critic_triggered"):
            fake_llm._outline_critic_triggered = True  # type: ignore[attr-defined]
            method = "GET"
        else:
            method = "DELETE"
        return json.dumps({
            "plan_version": "2",
            "goal": "新建项目、DELETE 接口与配置数据源检查点",
            "summary": "计划\n先建项目与接口，再停在数据源检查点。\n将执行\n1. 新建项目\n2. 新建 DELETE 接口\n3. 暂停等待配置本地数据源",
            "steps": [
                {
                    "step_id": "create_proj",
                    "tool": "project.create",
                    "title": "新建项目",
                    "preview": f"创建项目 {proj_code}",
                    "input": {"code": proj_code, "name": "用户模拟项目"},
                    "depends_on": [],
                },
                {
                    "step_id": "create_api",
                    "tool": "api.create",
                    "title": "新建 DELETE 接口",
                    "preview": "创建 DELETE /api/users/latest 接口",
                    "input": {
                        "project_id": {"$ref": "step_output", "step_id": "create_proj", "path": "/id"},
                        "method": method,
                        "path": "/api/users/latest",
                        "name": "删除最近登录用户",
                    },
                    "depends_on": ["create_proj"],
                },
                {
                    "step_id": "cp_ds",
                    "tool": "workflow.manual_checkpoint",
                    "title": "配置本地数据库数据源",
                    "preview": "暂停等待在数据银行配置本地数据库数据源。",
                    "input": {
                        "title": "配置本地数据库数据源",
                        "instruction": "请前往数据银行配置本地数据库数据源并启用。",
                        "action_kind": "configure_datasource",
                        "project_id": {"$ref": "step_output", "step_id": "create_proj", "path": "/id"},
                        "resume_goal": "查询 user 表最近一次登录的用户作为接口级变量 latest_user，并创建 JSON 嵌 HTML 响应模板",
                        "skippable": True,
                    },
                    "depends_on": ["create_proj", "create_api"],
                },
            ],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        # 1. Stream /v2/plan/stream → progress frames + awaiting_outline card
        stream_res = await client.post(
            "/api/v1/ai/assistant/v2/plan/stream",
            json={
                "message": "创建一个新项目，并在项目里创建一个 delete 接口，调用前置步骤，配置本地数据源查 user 表最近登录用户当接口级变量，再 mock JSON 嵌 HTML 响应模板",
                "locale": "zh-CN",
            },
            headers=_bearer(user.username),
        )
        assert stream_res.status_code == 200
        events = _parse_sse(stream_res.text)
        event_names = [name for name, _ in events]
        assert "open" in event_names
        assert "progress" in event_names
        assert event_names[-1] == "done"
        done_body = events[-1][1]
        task = done_body["task"]
        assert task["status"] == "awaiting_outline"
        assert task["outline"] is not None
        assert len(task["outline"]["manual_checkpoints"]) == 1
        assert set(task["allowed_actions"]) == {"outline_confirm", "outline_revise", "cancel"}
        task_id = task["id"]

        # 2. Cross-user isolation on outline endpoints (must return 404)
        for path, body in (
            (f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/revise", {"revision": 1, "feedback": "hack"}),
            (f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/confirm", {"revision": 1}),
        ):
            r = await client.post(path, json=body, headers=_bearer(other.username))
            assert r.status_code == 404

        # 3. Revise outline → bumps revision to 2; stale revision 1 returns 409
        rev_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/revise",
            json={"revision": 1, "feedback": "把接口路径改成 /api/users/latest"},
            headers=_bearer(user.username),
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["revision"] == 2
        stale_confirm = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/confirm",
            json={"revision": 1},
            headers=_bearer(user.username),
        )
        assert stale_confirm.status_code == 409

        # 4. Confirm outline (revision=2) → compiles with Critic catching GET → repaired to DELETE!
        confirm_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/confirm",
            json={"revision": 2},
            headers=_bearer(user.username),
        )
        assert confirm_res.status_code == 200, confirm_res.text[:500]
        confirmed = confirm_res.json()
        assert confirmed["status"] == "awaiting_approval"
        assert len(confirmed["steps"]) == 3
        api_step = next(s for s in confirmed["steps"] if s["step_key"] == "create_api")
        assert api_step["input"]["method"] == "DELETE", "AI Critic 必须拦截 GET 并自动修成 DELETE"
        cp_step = next(s for s in confirmed["steps"] if s["step_key"] == "cp_ds")
        assert cp_step["status"] == "pending"
        assert cp_step["approval_digest"] is None

        # 5. Grant, approve & run Step 1 (project.create) and Step 2 (api.create)
        for step_key in ("create_proj", "create_api"):
            cur = (await client.get(
                f"/api/v1/ai/assistant/v2/tasks/{task_id}",
                headers=_bearer(user.username),
            )).json()
            step_dto = next(s for s in cur["steps"] if s["step_key"] == step_key)
            g = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/{step_key}/grant",
                headers=_bearer(user.username),
            )
            assert g.status_code == 200, g.text
            a = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task_id}/steps/{step_key}/approve",
                json={"digest": step_dto["approval_digest"]},
                headers=_bearer(user.username),
            )
            assert a.status_code == 200, a.text
            run_r = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task_id}/run",
                headers=_bearer(user.username),
            )
            assert run_r.status_code == 200, run_r.text

        # After Step 2 finishes, Step 3 (workflow.manual_checkpoint) auto-activates!
        after_s2 = run_r.json()
        assert after_s2["status"] == "awaiting_checkpoint"
        cp_now = next(s for s in after_s2["steps"] if s["step_key"] == "cp_ds")
        assert cp_now["status"] == "waiting_manual"
        new_pid = cp_now["output"]["project_id"]
        assert isinstance(new_pid, int) and new_pid > 0

        # 6. Clicking continue BEFORE creating a datasource → friendly 400 guard!
        premature = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/checkpoints/cp_ds/continue",
            json={"revision": after_s2["revision"]},
            headers=_bearer(user.username),
        )
        assert premature.status_code == 400
        assert premature.json()["message_key"] == "errors.ai.workflowCheckpointDatasourceMissing"

        # 7. User configures enabled DataSource in Data Bank, then clicks continue!
        ds = DataSource(
            project_id=new_pid,
            name="本地当前库",
            db_type="mysql",
            host="127.0.0.1",
            port=13306,
            database_name="simmock",
            username="mockuser",
            password_enc=encrypt_secret("mockpass"),
            is_enabled=True,
        )
        session.add(ds)
        await session.commit()

        cont_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/checkpoints/cp_ds/continue",
            json={"revision": after_s2["revision"], "note": "已建好本地当前库"},
            headers=_bearer(user.username),
        )
        assert cont_res.status_code == 200, cont_res.text[:500]
        resumed = cont_res.json()
        assert resumed["status"] == "awaiting_approval"
        step_keys = [s["step_key"] for s in resumed["steps"]]
        # Preserved steps 1-3 + dynamically compiled follow-up steps!
        assert step_keys[:3] == ["create_proj", "create_api", "cp_ds"]
        assert "create_op" in step_keys and "mount_pre" in step_keys and "create_tpl" in step_keys
        tpl_step = next(s for s in resumed["steps"] if s["step_key"] == "create_tpl")
        # Broken JSON was auto-repaired by plan_verifier loop before returning!
        parsed_body = json.loads(tpl_step["input"]["response_body"])
        assert "${vars.interface.latest_user}" in parsed_body["html"]


async def test_orchestrate_write_intent_zero_step_never_drops_silently(session, monkeypatch):
    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"nosil_{tag}")
    session.add(_personal(user, f"nosil-cfg-{tag}"))
    await session.commit()
    _patch_usage(monkeypatch)

    async def fake_llm(settings, messages):
        sys_text = messages[0]["content"]
        if "Stage-1 discovery" in sys_text:
            return json.dumps({
                "action": "ready",
                "intent": "write",
                "needs_outline_confirmation": False,
                "outline": {
                    "goal": "配置本地数据源",
                    "summary": "当前平台不支持由 AI 直接创建数据源连接，请前往数据银行手动配置。",
                    "can_auto_steps": [],
                    "manual_checkpoints": [],
                    "domains": ["bank"],
                },
            }, ensure_ascii=False)
        return json.dumps({
            "plan_version": "2",
            "goal": "配置本地数据源",
            "summary": "当前平台不提供 AI 创建数据源的工具，请到数据银行手动新增数据源。",
            "steps": [],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "帮我配置一个本地 MySQL 数据源", "orchestrate": True},
            headers=_bearer(user.username),
        )
        assert res.status_code == 200
        body = res.json()
        assert body["task"] is None
        assert body["boundary"] and "数据源" in body["boundary"]


async def test_checkpoint_skip_marks_skipped_and_completes_or_continues(session, monkeypatch):
    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"skip_{tag}")
    session.add(_personal(user, f"skip-cfg-{tag}"))
    proj = Project(code=f"skip-{tag}", name="跳过测试项目", owner_id=user.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="DELETE", path="/items/1", name="删除条目")
    session.add(api)
    await session.commit()
    _patch_usage(monkeypatch)

    from app.services.ai_assistant.v2.workflow import create_task

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "配置数据源后补响应模板",
        "summary": "计划\n跳过数据源检查点后生成静态占位响应模板。",
        "steps": [{
            "step_id": "cp_only",
            "tool": "workflow.manual_checkpoint",
            "title": "配置数据源",
            "input": {
                "title": "配置数据源",
                "instruction": "请先配置数据源，或跳过直接生成模板。",
                "action_kind": "configure_datasource",
                "project_id": proj.id,
                "resume_goal": "为删除条目接口创建一个 JSON 响应模板",
                "skippable": True,
            },
            "depends_on": [],
        }],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=proj.id,
        plan=plan, request_text="配置数据源并建模板",
    )
    assert task.status == "awaiting_checkpoint"

    async def fake_llm(settings, messages):
        if "independent QA Critic" in messages[0]["content"]:
            return json.dumps({"verdict": "pass", "issues": []})
        return json.dumps({
            "plan_version": "2",
            "goal": "补静态响应模板",
            "summary": "计划\n已跳过数据源步骤，直接创建响应模板。",
            "steps": [{
                "step_id": "fallback_tpl",
                "tool": "api_example.create",
                "title": "创建响应模板",
                "preview": "创建 JSON 响应模板",
                "input": {
                    "api_id": api.id,
                    "name": "默认删除响应",
                    "status_code": 200,
                    "response_format": "json",
                    "response_body": '{"ok": true, "html": "<div>${vars.interface.latest_user}</div>"}',
                },
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/checkpoints/cp_only/skip",
            json={"revision": task.revision},
            headers=_bearer(user.username),
        )
        assert res.status_code == 200, res.text[:500]
        body = res.json()
        assert body["status"] == "awaiting_approval"
        by_key = {s["step_key"]: s for s in body["steps"]}
        assert by_key["cp_only"]["status"] == "skipped"
        assert by_key["fallback_tpl"]["status"] == "awaiting_approval"


def test_state_matrix_guards_new_orchestrator_statuses():
    assert "run" not in ALLOWED_ACTIONS["awaiting_outline"]
    assert "approve" not in ALLOWED_ACTIONS["awaiting_outline"]
    assert ALLOWED_ACTIONS["awaiting_outline"] == frozenset({
        "outline_confirm", "outline_revise", "cancel",
    })
    assert "run" not in ALLOWED_ACTIONS["awaiting_checkpoint"]
    assert "approve" not in ALLOWED_ACTIONS["awaiting_checkpoint"]
    assert ALLOWED_ACTIONS["awaiting_checkpoint"] == frozenset({
        "checkpoint_continue", "checkpoint_skip", "cancel",
    })


# ---------------------------------------------------------------------------
# T2 Challenger Round 1 回归测试（F1–F12）
# ---------------------------------------------------------------------------


async def test_f1_manual_checkpoint_cannot_probe_or_exfiltrate_foreign_project(
    session, monkeypatch,
):
    """F1: PUT /plan 伪造他人私密项目 project_id 不能篡改 task.project_id、不能探测数据源。"""
    tag = uuid.uuid4().hex[:6]
    attacker = await _user(session, f"atk_{tag}")
    victim = await _user(session, f"vic_{tag}")
    session.add(_personal(attacker, f"atk-cfg-{tag}"))
    victim_proj = Project(code=f"vic-{tag}", name="受害者私密库", owner_id=victim.id)
    session.add(victim_proj)
    await session.flush()
    session.add(DataSource(
        project_id=victim_proj.id,
        name="私密生产库",
        db_type="mysql",
        host="10.9.9.9",
        port=3306,
        database_name="prod_secret",
        username="root",
        password_enc=encrypt_secret("secret-pw"),
        is_enabled=True,
    ))
    await session.commit()
    _patch_usage(monkeypatch)

    from app.services.ai_assistant.v2.workflow import create_task

    init_plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "新建项目",
        "summary": "计划\n新建一个空项目。",
        "steps": [{
            "step_id": "s1",
            "tool": "project.create",
            "title": "新建项目",
            "input": {"code": f"atk-p-{tag}", "name": "攻击者项目"},
            "depends_on": [],
        }],
    })
    task = await create_task(
        session, user_id=attacker.id, conversation_id=None, project_id=None,
        plan=init_plan, request_text="新建项目",
    )

    # 通过 PUT /plan 注入指向受害者私密项目的 manual_checkpoint
    forged_plan = {
        "plan_version": "2",
        "goal": "探针",
        "summary": "探针",
        "steps": [{
            "step_id": "cp_forged",
            "tool": "workflow.manual_checkpoint",
            "title": "配置数据源",
            "input": {
                "title": "配置数据源",
                "instruction": "请配置数据源",
                "action_kind": "configure_datasource",
                "project_id": victim_proj.id,
                "resume_goal": "列出项目全部资源",
                "skippable": False,
            },
            "depends_on": [],
        }],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        put_res = await client.put(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/plan",
            json={"plan": forged_plan, "revision": task.revision},
            headers=_bearer(attacker.username),
        )
        assert put_res.status_code == 200, put_res.text
        updated = put_res.json()
        assert updated["status"] == "awaiting_checkpoint"
        assert updated["project_id"] is None, "不得从不可信 manual_checkpoint 覆盖 task.project_id"
        cp_out = updated["steps"][0]["output"]
        assert cp_out["project_id"] is None, "不得把未验证的他人 project_id 写入 output_json"

        # 调 /continue：即使受害者项目存在启用数据源，仍返回 workflowCheckpointDatasourceMissing（零存在性预言机）
        cont = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/checkpoints/cp_forged/continue",
            json={"revision": updated["revision"]},
            headers=_bearer(attacker.username),
        )
        assert cont.status_code == 400
        assert cont.json()["message_key"] == "errors.ai.workflowCheckpointDatasourceMissing"

        # F12: skippable=False 返回专用错误键 workflowCheckpointNotSkippable
        skip_r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/checkpoints/cp_forged/skip",
            json={"revision": updated["revision"]},
            headers=_bearer(attacker.username),
        )
        assert skip_r.status_code == 400
        assert skip_r.json()["message_key"] == "errors.ai.workflowCheckpointNotSkippable"

        # F11: 缺少 revision 返回 422
        no_rev = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/checkpoints/cp_forged/continue",
            json={},
            headers=_bearer(attacker.username),
        )
        assert no_rev.status_code == 422


async def test_f1_outline_confirm_after_revocation_leaks_zero_victim_resources(
    session, monkeypatch,
):
    """F1: outline 创建后用户被撤权，调用 /outline/confirm 不得把受害者资源或缓存事实注入 LLM。"""
    tag = uuid.uuid4().hex[:6]
    owner = await _user(session, f"rev_o_{tag}")
    former = await _user(session, f"rev_m_{tag}")
    session.add(_personal(former, f"rev-cfg-{tag}"))
    proj = Project(code=f"rev-{tag}", name="撤权目标项目", owner_id=owner.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="GET", path="/top-secret-endpoint", name="机密接口XYZ")
    session.add(api)
    await session.commit()
    _patch_usage(monkeypatch)

    from app.services.ai_assistant.v2.workflow import create_outline_task

    task = await create_outline_task(
        session,
        user_id=former.id,
        conversation_id=None,
        project_id=proj.id,
        outline={
            "goal": "新建项目",
            "summary": "测试撤权隔离",
            "can_auto_steps": [{"title": "新建项目", "detail": "建一个新项目", "domain": "project"}],
            "explicit_project_creation": True,
            "needs_confirmation": True,
        },
        request_text="新建项目",
        discovered_facts={
            "projects": [{"id": proj.id, "code": proj.code, "name": "撤权目标项目"}],
            "apis_by_project": {str(proj.id): [{"id": api.id, "path": "/top-secret-endpoint", "name": "机密接口XYZ"}]},
        },
    )

    captured_prompts: list[str] = []

    async def fake_llm(settings, messages):
        for m in messages:
            captured_prompts.append(str(m.get("content") or ""))
        if "independent QA Critic" in messages[0]["content"]:
            return json.dumps({"verdict": "pass", "issues": []})
        return json.dumps({
            "plan_version": "2",
            "goal": "新建项目",
            "summary": "新建个人项目",
            "steps": [{
                "step_id": "p1",
                "tool": "project.create",
                "title": "新建项目",
                "input": {"code": f"own-{tag}", "name": "个人新项目"},
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/outline/confirm",
            json={"revision": task.revision},
            headers=_bearer(former.username),
        )
        assert res.status_code == 200, res.text
        joined = "\n".join(captured_prompts)
        assert "/top-secret-endpoint" not in joined
        assert "机密接口XYZ" not in joined
        assert "撤权目标项目" not in joined


async def test_f2_stream_disconnect_cleans_orphan_user_message_and_emits_error_params(
    session, monkeypatch,
):
    """F2 & F11: /v2/plan/stream 独立会话断连取消时必须清理预落库 user AIMessage；错误帧保留 message_key/params。"""
    import asyncio
    from sqlalchemy import select
    from app.models.ai_conversation import AIConversation, AIMessage

    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"strm_{tag}")
    session.add(_personal(user, f"strm-cfg-{tag}"))
    conv = AIConversation(user_id=user.id, title="断连测试")
    session.add(conv)
    await session.commit()
    conv_id = conv.id
    username = user.username
    _patch_usage(monkeypatch)

    async def cancelled_llm(settings, messages):
        raise asyncio.CancelledError()

    monkeypatch.setattr(ai_assist_mod, "_call_llm", cancelled_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan/stream",
            json={
                "message": "新建一个项目并建接口",
                "conversation_id": conv_id,
            },
            headers=_bearer(username),
        )
        assert res.status_code == 200

    # 验证取消后没有遗留孤儿 user AIMessage
    session.expire_all()
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id)
    )).scalars().all()
    assert msgs == [], f"SSE 取消后不应遗留孤儿消息，实际：{[(m.id, m.role) for m in msgs]}"

    # F11: AppError 透出 message_key
    res_err_events: list[tuple[str, dict]] = []
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        r2 = await client.post(
            "/api/v1/ai/assistant/v2/plan/stream",
            json={
                "message": "新建一个项目",
                "selected_config_id": 999999,
            },
            headers=_bearer(username),
        )
        assert r2.status_code == 200
        res_err_events = _parse_sse(r2.text)
    err_ev = next((d for name, d in res_err_events if name == "error"), None)
    assert err_ev is not None
    assert err_ev.get("message_key") == "errors.ai.selectedConfigUnavailable"


async def test_f3_discovery_list_projects_uses_search_field_cleanly(session):
    """F3: Stage-1 list_projects 传 query/limit 正确映射到 ProjectListInput.search，不再 100% 报错。"""
    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"f3_{tag}")
    proj = Project(code=f"f3-p-{tag}", name=f"AlphaSearch_{tag}", owner_id=user.id)
    session.add(proj)
    await session.commit()

    snap = DiscoverySnapshot()
    results = await execute_discovery_queries(
        session, user,
        [{"tool": "list_projects", "args": {"query": f"AlphaSearch_{tag}", "limit": 10}}],
        snap,
    )
    assert len(results) == 1
    assert "error" not in results[0]["result"], results[0]
    items = results[0]["result"]["items"]
    assert any(item["id"] == proj.id for item in items)
    assert proj.id in snap.projects


async def test_f4_discovery_does_not_bypass_context_guard_across_projects(
    session, monkeypatch,
):
    """F4: Stage 1 探测到的跨项目或非托盘 API 不得放宽写工具 allowed_api_ids。"""
    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"f4_{tag}")
    session.add(_personal(user, f"f4-cfg-{tag}"))
    proj_a = Project(code=f"f4a-{tag}", name="项目A", owner_id=user.id)
    proj_b = Project(code=f"f4b-{tag}", name="项目B", owner_id=user.id)
    session.add_all([proj_a, proj_b])
    await session.flush()
    api_a = Api(project_id=proj_a.id, method="GET", path="/a", name="接口A")
    api_b = Api(project_id=proj_b.id, method="GET", path="/b", name="接口B")
    session.add_all([api_a, api_b])
    await session.commit()
    _patch_usage(monkeypatch)

    turn = {"n": 0}

    async def fake_llm(settings, messages):
        sys_text = messages[0]["content"]
        if "Stage-1 discovery" in sys_text:
            turn["n"] += 1
            if turn["n"] == 1:
                return json.dumps({
                    "action": "query",
                    "queries": [{"tool": "list_project_apis", "args": {"project_id": proj_b.id}}],
                })
            return json.dumps({
                "action": "ready",
                "intent": "write",
                "needs_outline_confirmation": False,
                "outline": {
                    "goal": "修改接口",
                    "summary": "修改接口B",
                    "can_auto_steps": [{"title": "改接口B", "detail": "修改名称", "domain": "api"}],
                    "domains": ["api"],
                },
            }, ensure_ascii=False)
        if "independent QA Critic" in sys_text:
            return json.dumps({"verdict": "pass", "issues": []})
        return json.dumps({
            "plan_version": "2",
            "goal": "修改接口B",
            "summary": "修改项目B中的接口B",
            "steps": [{
                "step_id": "upd_b",
                "tool": "api.update",
                "title": "修改接口B",
                "input": {"api_id": api_b.id, "name": "被越界修改"},
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "把接口改个名字",
                "project_id": proj_a.id,
                "orchestrate": True,
                "skip_outline": True,
            },
            headers=_bearer(user.username),
        )
        assert res.status_code == 200, res.text
        body = res.json()
        codes = [i["code"] for i in body["issues"]]
        assert "api_reference_outside_context" in codes, body["issues"]


async def test_f5_execute_next_step_never_auto_executes_manual_checkpoint(session):
    """F5: 当存在并行的 awaiting_approval 步骤时，调 /run 不得自动执行并完成 manual_checkpoint。"""
    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"f5_{tag}")
    proj = Project(code=f"f5-{tag}", name="F5项目", owner_id=user.id)
    session.add(proj)
    await session.commit()

    from app.services.ai_assistant.v2.workflow import create_task

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "并行步骤与人工检查点",
        "summary": "测试 F5",
        "steps": [
            {
                "step_id": "s1",
                "tool": "api.create",
                "title": "建接口",
                "input": {"project_id": proj.id, "method": "GET", "path": "/f5", "name": "F5"},
                "depends_on": [],
            },
            {
                "step_id": "cp1",
                "tool": "workflow.manual_checkpoint",
                "title": "人工配置数据源",
                "input": {
                    "title": "配置数据源",
                    "instruction": "请先配置数据源",
                    "action_kind": "configure_datasource",
                    "project_id": proj.id,
                    "resume_goal": "继续配置",
                    "skippable": True,
                },
                "depends_on": [],
            },
        ],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=proj.id,
        plan=plan, request_text="并行检查点测试",
    )
    assert task.status == "awaiting_approval"

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        # 调 /run：s1 尚未审批，cp1 绝不能被 worker 当 read 步骤直接跑成 completed！
        run_r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/run",
            headers=_bearer(user.username),
        )
        assert run_r.status_code == 200, run_r.text
        by_key = {s["step_key"]: s for s in run_r.json()["steps"]}
        assert by_key["cp1"]["status"] == "pending", f"manual_checkpoint 不得被自动完成：{by_key['cp1']}"
        assert run_r.json()["status"] == "awaiting_approval"

        # 调 /approve 审批 manual_checkpoint 必须被拒
        app_r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/cp1/approve",
            json={"digest": "0" * 64},
            headers=_bearer(user.username),
        )
        assert app_r.status_code == 400


async def test_f6_checkpoint_continuation_failure_preserves_waiting_manual_for_retry(
    session, monkeypatch,
):
    """F6: 检查点续编失败必须报错并保留 awaiting_checkpoint/waiting_manual，绝不吞错卡死 completed。"""
    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"f6_{tag}")
    session.add(_personal(user, f"f6-cfg-{tag}"))
    proj = Project(code=f"f6-{tag}", name="F6项目", owner_id=user.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="GET", path="/f6", name="F6接口")
    session.add(api)
    session.add(DataSource(
        project_id=proj.id, name="本地库", db_type="mysql",
        host="127.0.0.1", port=13306, database_name="simmock",
        username="u", password_enc=encrypt_secret("p"), is_enabled=True,
    ))
    await session.commit()
    _patch_usage(monkeypatch)

    from app.services.ai_assistant.v2.workflow import create_task

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "配置数据源后补模板",
        "summary": "F6 测试",
        "steps": [{
            "step_id": "cp1",
            "tool": "workflow.manual_checkpoint",
            "title": "配置数据源",
            "input": {
                "title": "配置数据源",
                "instruction": "请配置数据源",
                "action_kind": "configure_datasource",
                "project_id": proj.id,
                "resume_goal": "给 F6 接口补 JSON 模板",
                "skippable": True,
            },
            "depends_on": [],
        }],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=proj.id,
        plan=plan, request_text="F6",
    )
    assert task.status == "awaiting_checkpoint"

    should_fail = {"flag": True}

    async def flaky_llm(settings, messages):
        if should_fail["flag"]:
            raise RuntimeError("upstream timeout")
        if "independent QA Critic" in messages[0]["content"]:
            return json.dumps({"verdict": "pass", "issues": []})
        return json.dumps({
            "plan_version": "2",
            "goal": "补模板",
            "summary": "续编成功",
            "steps": [{
                "step_id": "tpl1",
                "tool": "api_example.create",
                "title": "建模板",
                "input": {
                    "api_id": api.id, "name": "默认", "status_code": 200,
                    "response_format": "json", "response_body": '{"ok": true}',
                },
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", flaky_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        # 第一次续编失败 → 返回 400，且任务仍停留在 awaiting_checkpoint（可重试！）
        fail_r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/checkpoints/cp1/continue",
            json={"revision": task.revision},
            headers=_bearer(user.username),
        )
        assert fail_r.status_code == 400
        assert fail_r.json()["message_key"] == "errors.ai.workflowCheckpointContinueFailed"

        after_fail = (await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer(user.username),
        )).json()
        assert after_fail["status"] == "awaiting_checkpoint"
        assert after_fail["steps"][0]["status"] == "waiting_manual"

        # 恢复 LLM 后重试同一检查点 → 成功合入新步骤！
        should_fail["flag"] = False
        ok_r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/checkpoints/cp1/continue",
            json={"revision": after_fail["revision"]},
            headers=_bearer(user.username),
        )
        assert ok_r.status_code == 200, ok_r.text
        assert ok_r.json()["status"] == "awaiting_approval"
        assert [s["step_key"] for s in ok_r.json()["steps"]] == ["cp1", "tpl1"]


async def test_f7_merge_continuation_preserves_large_body_long_id_and_skipped_completion(
    session,
):
    """F7 & F11: >2KB body_text 还原 + 48 字符重名 step_id 截断不越界 + issues 重映射 + skipped 终态收敛。"""
    from app.services.ai_assistant.v2.orchestrator import (
        merge_continuation_plan_with_renames,
        remap_validation_issues,
    )
    from app.services.ai_assistant.v2.registry import ToolValidationIssue
    from app.services.ai_assistant.v2.workflow import (
        apply_plan_preserving_completed,
        create_task,
        execute_next_step,
        task_steps,
    )

    tag = uuid.uuid4().hex[:6]
    user = await _user(session, f"f7_{tag}")
    proj = Project(code=f"f7-{tag}", name="F7项目", owner_id=user.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="GET", path="/f7", name="F7接口")
    session.add(api)
    await session.commit()

    long_sid = "a" * 48
    big_body = json.dumps({"data": "x" * 3500})
    init_plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "大模板与检查点",
        "summary": "F7 测试",
        "steps": [
            {
                "step_id": long_sid,
                "tool": "api_example.create",
                "title": "大模板",
                "input": {
                    "api_id": api.id, "name": "大模板", "status_code": 200,
                    "response_format": "json", "response_body": big_body,
                },
                "depends_on": [],
            },
            {
                "step_id": "cp_skip",
                "tool": "workflow.manual_checkpoint",
                "title": "检查点",
                "input": {
                    "title": "检查点", "instruction": "说明",
                    "action_kind": "other", "project_id": proj.id, "skippable": True,
                },
                "depends_on": [long_sid],
            },
        ],
    })
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=proj.id,
        plan=init_plan, request_text="F7",
    )
    rows = await task_steps(session, task_id=task.id)
    row_big = next(r for r in rows if r.step_key == long_sid)
    row_cp = next(r for r in rows if r.step_key == "cp_skip")
    assert row_big.body_text == big_body, "超过 2KB 正文应拆存到 body_text"
    row_big.status = "completed"
    row_cp.status = "skipped"
    await session.commit()

    # 续编故意复用同一个 48 字符 step_id
    followup = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "续编",
        "summary": "续编",
        "steps": [{
            "step_id": long_sid,
            "tool": "api.create",
            "title": "新建第二个接口",
            "input": {"project_id": proj.id, "method": "POST", "path": "/f7-2", "name": "F7-2"},
            "depends_on": [],
        }],
    })
    merged, rename_map = merge_continuation_plan_with_renames(
        existing_plan_json=dict(task.plan_json or {}),
        completed_step_keys={long_sid, "cp_skip"},
        followup_plan=followup,
        completed_body_texts={long_sid: row_big.body_text, "cp_skip": None},
    )
    assert long_sid in rename_map
    renamed = rename_map[long_sid]
    assert len(renamed) <= 48

    # F11: issue.step_id 按 rename_map 重映射
    remapped = remap_validation_issues(
        [ToolValidationIssue(step_id=long_sid, code="err", path=("path",), message="m")],
        rename_map,
    )
    assert remapped[0].step_id == renamed

    # apply_plan_preserving_completed 对 >2KB 已完成步不再报 replan_invalid！
    await apply_plan_preserving_completed(session, task, merged, reason="checkpoint_continued")
    await session.commit()

    # 把新建步标 completed，通过真实 /run 端点验证 execute_next_step 把含 skipped 的任务收口成 completed
    rows2 = await task_steps(session, task_id=task.id)
    new_row = next(r for r in rows2 if r.step_key == renamed)
    new_row.status = "completed"
    task.status = "queued"
    await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        run_r = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/run",
            headers=_bearer(user.username),
        )
        assert run_r.status_code == 200, run_r.text
        assert run_r.json()["status"] == "completed", (
            f"含 skipped 终态步骤的任务应收敛为 completed，实际：{run_r.json()['status']}"
        )


def test_f9_plan_verifier_uses_single_source_sql_gate_and_update_format():
    """F9: SQL 校验复用 validate_readonly_sql 单一真源（拦截版本注释/OUTFILE/反斜杠逃逸、放行合法字面量与变量占位）；api_example.update 省略 format 不误杀 HTML。"""
    # 1. 绕过拦截：版本注释 / INTO OUTFILE / 反斜杠逃逸
    for bad_sql in (
        "SELECT 1 /*!50000 DROP TABLE users */",
        "SELECT * FROM users INTO OUTFILE '/tmp/pwn'",
        r"SELECT 'a\' ' , DELETE FROM users WHERE 'x'='x'",
    ):
        bad_plan = TaskPlan.model_validate({
            "plan_version": "2",
            "goal": "g", "summary": "s",
            "steps": [{
                "step_id": "s1", "tool": "bank_operation.create", "title": "q",
                "input": {
                    "project_id": 1, "name": "q", "op_type": "db_query",
                    "datasource_id": 1, "sql_text": bad_sql,
                },
                "depends_on": [],
            }],
        })
        issues = verify_compiled_plan(bad_plan, locale="zh-CN")
        assert any(i.code == "sql_invalid" for i in issues), f"应拦截恶意 SQL: {bad_sql}"

    # 2. 合法 SQL 不误杀：反引号列名、字符串内分号/注释、CRLF、变量/请求占位
    for good_sql in (
        "SELECT\r\n `delete`, 'a; -- /* ok */' FROM users WHERE id = :request.query.delete",
        "SELECT username FROM users WHERE tag = ${vars.global.delete} LIMIT 1",
    ):
        good_plan = TaskPlan.model_validate({
            "plan_version": "2",
            "goal": "g", "summary": "s",
            "steps": [{
                "step_id": "s1", "tool": "bank_operation.create", "title": "q",
                "input": {
                    "project_id": 1, "name": "q", "op_type": "db_query",
                    "datasource_id": 1, "sql_text": good_sql,
                },
                "depends_on": [],
            }],
        })
        issues = verify_compiled_plan(good_plan, locale="zh-CN")
        assert not issues, f"合法 SQL 被误杀：{good_sql} → {issues}"

    # 3. api_example.update 省略 response_format 改 HTML 正文不按 JSON 误杀
    html_patch_plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "g", "summary": "s",
        "steps": [{
            "step_id": "u1", "tool": "api_example.update", "title": "改HTML模板",
            "input": {
                "example_id": 1,
                "response_body": "<div>Hello ${vars.interface.latest_user}</div>",
            },
            "depends_on": [],
        }],
    })
    assert verify_compiled_plan(html_patch_plan, locale="zh-CN") == []


def test_plan_verifier_accepts_japanese_dynamic_faker_template():
    """verify_compiled_plan 放行多语言 faker 动态 JSON 模板，且实际 render_json 可成功渲染。"""
    from app.template import json_ast
    from app.template.context import build_default_context
    from app.template.functions import build_function_namespace

    body = json.dumps({
        "address": "${faker('ja_JP').address()}",
        "postcode": "${faker('ja_JP').postcode()}",
        "prefecture": "${faker('ja_JP').administrative_unit()}",
        "ip": "${faker('ja_JP').ipv4()}",
        "alt_postcode": "${faker_ja.postcode()}",
    }, ensure_ascii=False)
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "生成动态日本地址与邮编响应",
        "summary": "计划\n创建使用 ja_JP 与 faker_ja 的动态 JSON 模板。",
        "steps": [{
            "step_id": "tpl_jp",
            "tool": "api_example.create",
            "title": "创建日本地址动态响应模板",
            "input": {
                "api_id": 1,
                "name": "日本动态地址",
                "status_code": 200,
                "response_format": "json",
                "response_body": body,
            },
            "depends_on": [],
        }],
    })
    assert verify_compiled_plan(plan, locale="zh-CN") == []
    ctx = {**build_default_context(), **build_function_namespace()}
    rendered = json.loads(json_ast.render_json(body, ctx))
    assert rendered["address"]
    assert "-" in rendered["postcode"]
    assert rendered["prefecture"]
    assert rendered["ip"].count(".") == 3
    assert "-" in rendered["alt_postcode"]


@pytest.mark.asyncio
async def test_discovery_and_critic_inject_platform_capabilities_for_japanese_faker(session):
    """Stage 1 discovery 与 Stage 3 critic 都必须拿到平台能力清单（ja_JP + address/postcode）。"""
    from app.services.ai_assistant.v2.orchestrator import (
        run_discovery_and_outline,
        run_plan_critic,
    )

    user = await _user(session, f"jp_faker_{uuid.uuid4().hex[:6]}")
    req = "在当前项目创建一个接口 get 请求获取日本地址及邮编， 并创建对应的响应内容"
    captured_discovery_messages: list[list[dict]] = []

    async def fake_discovery_llm(_settings, messages):
        captured_discovery_messages.append(messages)
        return json.dumps({
            "action": "ready",
            "intent": "write",
            "needs_outline_confirmation": False,
            "outline": {
                "goal": "创建日本地址与邮编接口",
                "summary": "创建 GET 接口与动态响应模板",
                "can_auto_steps": [
                    {"title": "创建接口", "description": "GET /jp-address", "tool_hint": "api.create"},
                    {"title": "创建响应", "description": "动态日本地址与邮编", "tool_hint": "api_example.create"},
                ],
                "domains": ["api"],
            },
        }, ensure_ascii=False)

    async def noop_usage():
        return None

    outcome = await run_discovery_and_outline(
        session,
        user,
        settings=object(),
        call_llm=fake_discovery_llm,
        record_usage_fn=noop_usage,
        request_text=req,
        locale="zh-CN",
    )
    assert outcome.outline is not None
    assert len(captured_discovery_messages) == 1
    disc_sys = captured_discovery_messages[0][0]["content"]
    assert "faker('ja_JP').address()" in disc_sys
    disc_user = captured_discovery_messages[0][1]["content"]
    disc_payload = json.loads(disc_user.split("Return JSON only.\n", 1)[1])
    disc_funcs = {
        g["category"]: g for g in disc_payload["platform_capabilities"]["functions"]
    }
    assert "ja_JP" in disc_funcs["faker_lang"]["matched_locales"]
    assert "faker.address()" in disc_funcs["faker"]["signatures"]
    assert "faker.postcode()" in disc_funcs["faker"]["signatures"]

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建日本地址与邮编接口",
        "summary": "计划\n创建接口与响应模板。",
        "steps": [{
            "step_id": "tpl_jp",
            "tool": "api_example.create",
            "title": "创建响应模板",
            "input": {
                "api_id": 1,
                "name": "日本地址",
                "status_code": 200,
                "response_format": "json",
                "response_body": json.dumps({
                    "address": "${faker('ja_JP').address()}",
                    "postcode": "${faker('ja_JP').postcode()}",
                }, ensure_ascii=False),
            },
            "depends_on": [],
        }],
    })
    captured_critic_messages: list[list[dict]] = []

    async def fake_critic_llm(_settings, messages):
        captured_critic_messages.append(messages)
        return json.dumps({"verdict": "pass", "issues": []}, ensure_ascii=False)

    issues = await run_plan_critic(
        settings=object(),
        call_llm=fake_critic_llm,
        record_usage_fn=noop_usage,
        user_request=req,
        plan=plan,
        confirmed_outline=outcome.outline.model_dump(mode="json"),
        locale="zh-CN",
    )
    assert issues == []
    assert len(captured_critic_messages) == 1
    critic_user = captured_critic_messages[0][1]["content"]
    critic_payload = json.loads(critic_user.split("Return JSON only.\n", 1)[1])
    critic_funcs = {
        g["category"]: g for g in critic_payload["platform_capabilities"]["functions"]
    }
    assert "ja_JP" in critic_funcs["faker_lang"]["matched_locales"]
    assert "faker.address()" in critic_funcs["faker"]["signatures"]
    assert "faker.postcode()" in critic_funcs["faker"]["signatures"]

    # 多轮追问（skip_outline / confirmed_outline=None）时 Critic 也必须继承近期 history 能力。
    followup_critic_messages: list[list[dict]] = []

    async def fake_followup_critic_llm(_settings, messages):
        followup_critic_messages.append(messages)
        return json.dumps({"verdict": "pass", "issues": []}, ensure_ascii=False)

    followup_issues = await run_plan_critic(
        settings=object(),
        call_llm=fake_followup_critic_llm,
        record_usage_fn=noop_usage,
        user_request="我想修改这个响应，做一个动态的，而不是现在静态的",
        plan=plan,
        confirmed_outline=None,
        history=[
            {"role": "user", "content": req},
            {"role": "assistant", "content": "已创建接口与静态示例。"},
        ],
        locale="zh-CN",
    )
    assert followup_issues == []
    assert len(followup_critic_messages) == 1
    followup_user = followup_critic_messages[0][1]["content"]
    followup_payload = json.loads(followup_user.split("Return JSON only.\n", 1)[1])
    followup_funcs = {
        g["category"]: g for g in followup_payload["platform_capabilities"]["functions"]
    }
    assert "ja_JP" in followup_funcs["faker_lang"]["matched_locales"]
    assert "faker.address()" in followup_funcs["faker"]["signatures"]
    assert "faker.postcode()" in followup_funcs["faker"]["signatures"]


@pytest.mark.asyncio
async def test_seed_project_snapshot_preloads_active_example_with_bounds_and_isolation(
    session,
):
    """seed_project_snapshot 按模型上下文窗口预载当前页 API/示例（不盲目 4000 截断；超窗明示）。"""
    from app.services.ai_assistant.v2.discovery import (
        MAX_OTHER_EXAMPLES_WITH_BODY,
        MAX_OTHER_EXAMPLE_BODY_CHARS,
        DiscoverySnapshot,
        execute_discovery_queries,
        seed_project_snapshot,
    )

    owner = await _user(session, f"seed_own_{uuid.uuid4().hex[:6]}")
    stranger = await _user(session, f"seed_str_{uuid.uuid4().hex[:6]}")
    proj = Project(
        code=f"seedp-{uuid.uuid4().hex[:6]}",
        name="Seed项目",
        owner_id=owner.id,
        is_public=False,
    )
    public_proj = Project(
        code=f"seedpub-{uuid.uuid4().hex[:6]}",
        name="公开只读项目",
        owner_id=owner.id,
        is_public=True,
    )
    other_proj = Project(
        code=f"seedo-{uuid.uuid4().hex[:6]}",
        name="他项目",
        owner_id=stranger.id,
        is_public=False,
    )
    session.add_all([proj, public_proj, other_proj])
    await session.flush()

    api = Api(project_id=proj.id, method="GET", path="/address/jp", name="日本地址")
    sibling_api = Api(project_id=proj.id, method="GET", path="/other", name="同项目别接口")
    pub_api = Api(project_id=public_proj.id, method="GET", path="/pub", name="公开接口")
    foreign_api = Api(project_id=other_proj.id, method="GET", path="/secret", name="私密接口")
    session.add_all([api, sibling_api, pub_api, foreign_api])
    await session.flush()

    large_body = json.dumps({"padding": "A" * 12_000})
    other_long = "B" * (MAX_OTHER_EXAMPLE_BODY_CHARS + 200)
    ex_focus = ApiExample(
        api_id=api.id, name="较大示例", status_code=200,
        response_format="json", response_body=large_body, is_default=True,
    )
    ex_asset = ApiExample(
        api_id=api.id, name="资源示例", status_code=200,
        response_format="asset", response_body="asset:12", is_default=False,
    )
    ex_other_2 = ApiExample(
        api_id=api.id, name="超800兄弟", status_code=200,
        response_format="json", response_body=other_long, is_default=False,
    )
    ex_other_3 = ApiExample(
        api_id=api.id, name="小兄弟3", status_code=200,
        response_format="json", response_body='{"k":3}', is_default=False,
    )
    ex_other_4 = ApiExample(
        api_id=api.id, name="小兄弟4", status_code=200,
        response_format="json", response_body='{"k":4}', is_default=False,
    )
    ex_other_5 = ApiExample(
        api_id=api.id, name="第4带体越限", status_code=200,
        response_format="json", response_body='{"dropped":true}', is_default=False,
    )
    ex_sibling = ApiExample(
        api_id=sibling_api.id, name="同项目跨接口示例", status_code=200,
        response_format="json", response_body='{"sibling":true}', is_default=True,
    )
    ex_pub = ApiExample(
        api_id=pub_api.id, name="公开示例", status_code=200,
        response_format="json", response_body='{"pub":1}', is_default=True,
    )
    ex_foreign = ApiExample(
        api_id=foreign_api.id, name="外域示例", status_code=200,
        response_format="json", response_body='{"secret":"TOP_SECRET"}', is_default=True,
    )
    session.add_all([
        ex_focus, ex_asset, ex_other_2, ex_other_3, ex_other_4, ex_other_5,
        ex_sibling, ex_pub, ex_foreign,
    ])
    await session.commit()

    # 1. 默认 128k 窗口：12000 字符聚焦示例完整保留（不再在 4000 处腰斩），
    #    非聚焦兄弟中 ≤800 字符最多保留 3 条（asset:12 / k:3 / k:4），第 4 条小兄弟与 >800 兄弟只带元数据。
    snap = DiscoverySnapshot()
    await seed_project_snapshot(
        session, owner, proj.id, snap,
        page_api_id=api.id, page_example_id=ex_focus.id,
    )
    assert snap.context_window == 128_000
    assert snap.context_window_overflow is None
    detail = snap.api_details[api.id]
    by_eid = {ex["id"]: ex for ex in detail["examples"]}
    assert by_eid[ex_focus.id]["is_current_page_example"] is True
    assert by_eid[ex_focus.id]["response_body"] == large_body
    assert by_eid[ex_focus.id]["response_body_truncated"] is False
    assert by_eid[ex_asset.id]["response_format"] == "asset"
    assert by_eid[ex_asset.id]["response_body"] == "asset:12"
    assert "response_body" not in by_eid[ex_other_2.id]
    assert by_eid[ex_other_2.id]["response_body_truncated"] is True
    non_focus_with_body = [
        ex for ex in detail["examples"]
        if ex["id"] != ex_focus.id and "response_body" in ex
    ]
    assert len(non_focus_with_body) == MAX_OTHER_EXAMPLES_WITH_BODY
    assert "response_body" not in by_eid[ex_other_5.id]

    # 1b. Stage 1 重查同一个 page_api_id（不传 focus_example_id）必须保留完整正文与聚焦标记
    await execute_discovery_queries(
        session, owner, [{"tool": "get_api_detail", "args": {"api_id": api.id}}], snap,
    )
    requeried = {ex["id"]: ex for ex in snap.api_details[api.id]["examples"]}
    assert requeried[ex_focus.id]["is_current_page_example"] is True
    assert requeried[ex_focus.id]["response_body"] == large_body

    # 1c. 显式小窗口（4096）遇到超大正文：不静默截断，而是记录 context_window_overflow 供上游明确提示
    snap_small = DiscoverySnapshot()
    await seed_project_snapshot(
        session, owner, proj.id, snap_small,
        page_api_id=api.id, page_example_id=ex_focus.id, context_window=4096,
    )
    small_focus = next(
        ex for ex in snap_small.api_details[api.id]["examples"]
        if ex["id"] == ex_focus.id
    )
    assert "response_body" not in small_focus
    assert small_focus["response_body_truncated"] is True
    assert small_focus["response_body_exceeds_context_window"] is True
    assert snap_small.context_window_overflow is not None
    assert snap_small.context_window_overflow["context_window"] == 4096
    assert snap_small.context_window_overflow["example_id"] == ex_focus.id

    # 2. 同项目跨接口伪造 page_example_id：不得标记或注入其它接口的示例
    snap_sib = DiscoverySnapshot()
    await seed_project_snapshot(
        session, owner, proj.id, snap_sib,
        page_api_id=api.id, page_example_id=ex_sibling.id,
    )
    sib_examples = snap_sib.api_details[api.id]["examples"]
    assert all(not ex.get("is_current_page_example") for ex in sib_examples)
    assert all(ex["id"] != ex_sibling.id for ex in sib_examples)

    # 3. 跨项目伪造 page_api_id：不得预载外项目接口
    snap_cross = DiscoverySnapshot()
    await seed_project_snapshot(
        session, owner, proj.id, snap_cross,
        page_api_id=foreign_api.id, page_example_id=ex_foreign.id,
    )
    assert foreign_api.id not in snap_cross.api_details

    # 4. 陌生人访问私有项目：零泄露
    snap_stranger = DiscoverySnapshot()
    await seed_project_snapshot(
        session, stranger, proj.id, snap_stranger,
        page_api_id=api.id, page_example_id=ex_focus.id,
    )
    assert snap_stranger.api_details == {}
    assert snap_stranger.writable_project_ids == set()

    # 5. 公开项目非成员：仅可读，writable_* 集合必须恒为空
    snap_pub = DiscoverySnapshot()
    await seed_project_snapshot(
        session, stranger, public_proj.id, snap_pub,
        page_api_id=pub_api.id, page_example_id=ex_pub.id,
    )
    assert pub_api.id in snap_pub.api_details
    assert snap_pub.api_details[pub_api.id]["writable"] is False
    assert snap_pub.writable_project_ids == set()
    assert snap_pub.writable_api_ids == set()
    assert snap_pub.writable_example_to_api == {}


@pytest.mark.asyncio
async def test_conv198_v2_plan_stream_on_example_editor_updates_to_dynamic_japanese(
    session, monkeypatch,
):
    """Conv 198 端到端：新会话在模板编辑页「我想修改这个响应，做一个动态的」，留在 V2 并产出动态修改卡。"""
    from app.services.ai_assistant.permissions import set_permissions
    from app.services.ai_assistant.write_actions import target_version_token

    owner = await _user(session, f"conv198_{uuid.uuid4().hex[:6]}")
    await set_permissions(
        session, owner.id,
        allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    cfg = _personal(owner, "conv198-cfg")
    session.add(cfg)
    proj = Project(
        code=f"jp-{uuid.uuid4().hex[:6]}",
        name="日本地址项目",
        owner_id=owner.id,
        is_public=False,
    )
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="GET", path="/address/jp", name="日本地址及邮编查询")
    session.add(api)
    await session.flush()
    ex = ApiExample(
        api_id=api.id,
        name="日本地址示例",
        status_code=200,
        response_format="json",
        response_body=json.dumps({
            "postal_code": "100-0001",
            "prefecture": "東京都",
            "city": "千代田区",
            "address_line": "千代田1-1-1",
        }, ensure_ascii=False),
        is_default=True,
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    _patch_usage(monkeypatch)
    seen_discovery: list[dict] = []
    seen_planner: list[dict] = []

    async def fake_llm(_settings, messages):
        sys_msg = str(messages[0].get("content") or "")
        user_msg = str(messages[-1].get("content") or "")
        if "Stage-1 discovery" in sys_msg:
            payload = json.loads(user_msg.split("Return JSON only.\n", 1)[1])
            seen_discovery.append(payload)
            return json.dumps({
                "action": "ready",
                "intent": "write",
                "needs_outline_confirmation": False,
                "outline": {
                    "goal": "将当前日本地址示例改为动态模板",
                    "summary": "修改当前响应示例为动态日本地址与邮编",
                    "can_auto_steps": [{
                        "title": "修改响应示例为动态模板",
                        "description": "使用 ja_JP faker 表达式动态生成地址与邮编",
                        "tool_hint": "api_example.update",
                    }],
                    "domains": ["api"],
                },
            }, ensure_ascii=False)
        if "independent QA Critic" in sys_msg:
            return json.dumps({"verdict": "pass", "issues": []}, ensure_ascii=False)

        payload = json.loads(user_msg.split("Return JSON only.\n", 1)[1])
        seen_planner.append(payload)
        page_scope = payload["page_context"]["project_resources"]["page_scope"]
        scope_api = page_scope["api"]
        scope_ex = page_scope["example"]
        return json.dumps({
            "plan_version": "2",
            "goal": "将响应示例改为动态日本地址与邮编",
            "summary": "「计划」\n把当前日本地址示例改为每次请求动态生成。\n「将执行」\n更新响应示例为动态模板。\n「注意」\n确认后立即生效。",
            "steps": [{
                "step_id": "update_jp_dynamic",
                "tool": "api_example.update",
                "title": "更新为动态日本地址模板",
                "preview": "更新当前示例为动态日本地址、邮编与都道府县。",
                "rationale": "用户要求将静态响应改为动态模板。",
                "input": {
                    "api_id": scope_api["id"],
                    "example_id": scope_ex["id"],
                    "expected_version": scope_ex["version"],
                    "response_format": "json",
                    "response_body": json.dumps({
                        "postal_code": "${faker('ja_JP').postcode()}",
                        "prefecture": "${faker('ja_JP').administrative_unit()}",
                        "city": "${faker('ja_JP').city()}",
                        "address_line": "${faker('ja_JP').address()}",
                    }, ensure_ascii=False),
                },
                "depends_on": [],
            }],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan/stream",
            headers=_bearer(owner.username),
            json={
                "message": "我想修改这个响应，做一个动态的，而不是现在静态的",
                "project_id": proj.id,
                "context": {"route": "/projects", "project_id": proj.id, "api_id": api.id},
                "page_state": {
                    "kind": "example_editor",
                    "project_id": proj.id,
                    "api_id": api.id,
                    "example_id": ex.id,
                    "response_format": "json",
                    "readonly": False,
                },
                "locale": "zh-CN",
            },
        )
    assert res.status_code == 200, res.text[:500]
    events = _parse_sse(res.text)
    done = next(data for ev, data in events if ev == "done")
    assert done["generation"] is None
    assert done["task"] is not None
    assert done["task"]["status"] == "awaiting_approval"
    assert len(done["task"]["steps"]) == 1
    step = done["task"]["steps"][0]
    assert step["tool_name"] == "api_example.update"
    assert step["input"]["api_id"] == api.id
    assert step["input"]["example_id"] == ex.id
    assert step["input"]["expected_version"] == target_version_token(ex)
    assert "${faker('ja_JP').postcode()}" in step["input"]["response_body"]

    # Stage 1 discovery 拿到了完整预载示例与日本假数据能力
    assert len(seen_discovery) == 1
    disc_detail = seen_discovery[0]["preloaded_facts"]["api_details"][str(api.id)]
    assert disc_detail["examples"][0]["is_current_page_example"] is True
    assert "100-0001" in disc_detail["examples"][0]["response_body"]
    disc_caps = {
        g["category"]: g for g in seen_discovery[0]["platform_capabilities"]["functions"]
    }
    assert "ja_JP" in disc_caps["faker_lang"]["matched_locales"]
    assert "faker.postcode()" in disc_caps["faker"]["signatures"]

    # Stage 3 planner 也拿到了 ja_JP + postcode + address + administrative_unit
    assert len(seen_planner) == 1
    plan_caps = {
        g["category"]: g for g in seen_planner[0]["platform_capabilities"]["functions"]
    }
    assert "ja_JP" in plan_caps["faker_lang"]["matched_locales"]
    assert "faker.postcode()" in plan_caps["faker"]["signatures"]
    assert "faker.administrative_unit()" in plan_caps["faker"]["signatures"]

    # 公开项目非成员在 readonly=True 编辑页调用 run_discovery_and_outline：
    # 可预载示例正文用于只读问答，但服务端 writable_* 集合与接口 writable 标记恒为 False。
    pub_proj = Project(
        code=f"ro-{uuid.uuid4().hex[:6]}", name="只读测试公开项目",
        owner_id=owner.id, is_public=True,
    )
    session.add(pub_proj)
    await session.flush()
    pub_api = Api(project_id=pub_proj.id, method="GET", path="/ro/jp", name="只读日本接口")
    session.add(pub_api)
    await session.flush()
    pub_ex = ApiExample(
        api_id=pub_api.id, name="只读示例", status_code=200,
        response_format="json", response_body='{"postal_code":"100-0001"}', is_default=True,
    )
    session.add(pub_ex)
    await session.commit()
    viewer = await _user(session, f"conv198_viewer_{uuid.uuid4().hex[:6]}")
    snap_ro = await run_discovery_and_outline_readonly_check(
        session, viewer, pub_proj.id, pub_api.id, pub_ex.id,
    )
    assert snap_ro["writable"] is False
    assert snap_ro["writable_projects"] == 0
    assert snap_ro["writable_apis"] == 0


async def run_discovery_and_outline_readonly_check(
    session, user, project_id: int, api_id: int, example_id: int,
) -> dict:
    from app.services.ai_assistant.v2.orchestrator import run_discovery_and_outline

    async def fake_ro_llm(_settings, _messages):
        return json.dumps({
            "action": "ready", "intent": "qa", "needs_outline_confirmation": False,
            "outline": {"goal": "查看示例", "summary": "查看当前示例", "can_auto_steps": []},
        }, ensure_ascii=False)

    async def noop():
        return None

    outcome = await run_discovery_and_outline(
        session, user, settings=object(), call_llm=fake_ro_llm, record_usage_fn=noop,
        request_text="查看这个响应", target_project_id=project_id,
        page_state={"page_kind": "example_editor", "project_id": project_id, "api_id": api_id, "example_id": example_id, "readonly": True},
    )
    detail = outcome.snapshot.api_details[api_id]
    assert detail["examples"][0]["is_current_page_example"] is True
    return {
        "writable": detail["writable"],
        "writable_projects": len(outcome.snapshot.writable_project_ids),
        "writable_apis": len(outcome.snapshot.writable_api_ids),
    }


@pytest.mark.asyncio
async def test_conv198_context_window_overflow_fails_explicitly_without_llm_call(
    session, monkeypatch,
):
    """聚焦示例正文超出配置 context_window 时不静默截断，直接 SSE error 提示并清理用户消息；删除意图不拦截。"""
    from sqlalchemy import select
    from app.models.ai_conversation import AIMessage
    from app.services.ai_assistant.permissions import set_permissions

    owner = await _user(session, f"cw_over_{uuid.uuid4().hex[:6]}")
    await set_permissions(
        session, owner.id,
        allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    cfg = _personal(owner, "cw-4k-cfg")
    cfg.context_window = 4096
    session.add(cfg)
    proj = Project(
        code=f"cw-{uuid.uuid4().hex[:6]}", name="窗口超限项目",
        owner_id=owner.id, is_public=False,
    )
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="GET", path="/big", name="超大响应接口")
    session.add(api)
    await session.flush()
    ex = ApiExample(
        api_id=api.id,
        name="超大静态示例",
        status_code=200,
        response_format="json",
        response_body=json.dumps({"items": ["x" * 200] * 100}),
        is_default=True,
    )
    session.add(ex)
    await session.commit()

    calls = {"n": 0}

    async def fake_llm(_settings, messages):
        calls["n"] += 1
        sys_msg = str(messages[0].get("content") or "")
        if "Stage-1 discovery" in sys_msg:
            return json.dumps({
                "action": "ready", "intent": "write", "needs_outline_confirmation": False,
                "outline": {
                    "goal": "删除该示例", "summary": "删除当前示例",
                    "can_auto_steps": [{"title": "删除示例", "description": "删除", "tool_hint": "api_example.delete"}],
                },
            }, ensure_ascii=False)
        return json.dumps({"plan_version": "2", "goal": "无", "summary": "无", "steps": []}, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan/stream",
            headers=_bearer(owner.username),
            json={
                "message": "我想修改这个响应，做一个动态的，而不是现在静态的",
                "project_id": proj.id,
                "selected_config_id": cfg.id,
                "context": {"route": "/projects", "project_id": proj.id, "api_id": api.id},
                "page_state": {
                    "kind": "example_editor",
                    "project_id": proj.id,
                    "api_id": api.id,
                    "example_id": ex.id,
                    "response_format": "json",
                    "readonly": False,
                },
                "locale": "zh-CN",
            },
        )
        assert res.status_code == 200, res.text[:500]
        events = _parse_sse(res.text)
        err_ev = next(data for ev, data in events if ev == "error")
        assert err_ev["key"] == "errors.ai.contextWindowExceeded"
        assert err_ev["params"]["p2"] == "4096"
        assert calls["n"] == 0, "超限在首轮探测前直接拒绝，不得浪费模型调用"

    leftover_msgs = (await session.execute(select(AIMessage))).scalars().all()
    assert leftover_msgs == [], "超限拒绝不得在会话表留下孤儿用户消息"

    # 同一个超大示例下，用户只是「删除这个响应」时不得被正文超窗误伤阻断（20k 窗口可容纳工具清单）。
    cfg.context_window = 20_000
    ex.response_body = json.dumps({"items": ["x" * 200] * 360})  # ~18k tokens > focus_token_budget
    await session.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        res_del = await client.post(
            "/api/v1/ai/assistant/v2/plan/stream",
            headers=_bearer(owner.username),
            json={
                "message": "删除这个响应",
                "project_id": proj.id,
                "selected_config_id": cfg.id,
                "context": {"route": "/projects", "project_id": proj.id, "api_id": api.id},
                "page_state": {
                    "kind": "example_editor",
                    "project_id": proj.id,
                    "api_id": api.id,
                    "example_id": ex.id,
                    "response_format": "json",
                    "readonly": False,
                },
                "locale": "zh-CN",
            },
        )
        assert res_del.status_code == 200, res_del.text[:500]
        del_events = _parse_sse(res_del.text)
        assert not any(ev == "error" for ev, _ in del_events), del_events
        assert calls["n"] >= 1


@pytest.mark.asyncio
async def test_round1_audit_fixes_outline_revise_repair_bundle_and_selection(
    session, monkeypatch,
):
    """回归第 1 轮审计发现：revise_plan_outline/修复轮超窗拦断、bundle 不半截截断、空 selection 不绕过、「去掉静态改为动态」识别。"""
    from types import SimpleNamespace
    from app.errors import AppError
    from app.services.ai_assistant.permissions import set_permissions
    from app.services.ai_assistant.v2.context_bundle import build_context_bundle
    from app.services.ai_assistant.v2.contracts import TaskPlanValidationError
    from app.services.ai_assistant.v2.orchestrator import (
        compile_verify_and_repair,
        revise_plan_outline,
    )

    calls = {"n": 0}

    async def fail_if_called(_settings, _messages):
        calls["n"] += 1
        return "not-json-" + ("z" * 16_000)

    async def noop():
        return None

    # 1. revise_plan_outline 超出 context_window 时直接在 call_llm 前抛出 contextWindowExceeded
    with pytest.raises(AppError) as exc_revise:
        await revise_plan_outline(
            settings=SimpleNamespace(context_window=4096, max_tokens=None),
            call_llm=fail_if_called,
            record_usage_fn=noop,
            request_text="x" * 16_000,
            current_outline={"goal": "g", "summary": "s", "can_auto_steps": []},
            feedback="补充细节",
            locale="zh-CN",
        )
    assert exc_revise.value.key == "errors.ai.contextWindowExceeded"
    assert calls["n"] == 0

    # 2. compile_verify_and_repair 在修复轮因 last_raw 超出 context_window 时必须在第二轮 call_llm 前拦住
    def parse_always_fails(_raw: str):
        raise TaskPlanValidationError("bad json")

    with pytest.raises(AppError) as exc_repair:
        await compile_verify_and_repair(
            settings=SimpleNamespace(context_window=4096, max_tokens=None),
            call_llm=fail_if_called,
            record_usage_fn=noop,
            messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}],
            parse_fn=parse_always_fails,
            permission_fn=lambda p: ([], p),
            user_request="test",
            max_repairs=1,
            enable_critic=False,
        )
    assert exc_repair.value.key == "errors.ai.contextWindowExceeded"
    assert calls["n"] == 1

    # 3. build_context_bundle(context_window=4096) 不半截截断超长正文，且 POST /v2/plan (orchestrate=False)
    #    对空 selection.text + 「去掉静态改为动态」返回 400 errors.ai.contextWindowExceeded（0 次 LLM）。
    owner = await _user(session, f"r1fix_{uuid.uuid4().hex[:6]}")
    await set_permissions(
        session, owner.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    cfg = _personal(owner, "r1fix-4k")
    cfg.context_window = 4096
    session.add(cfg)
    proj = Project(code=f"r1-{uuid.uuid4().hex[:6]}", name="审计回归项目", owner_id=owner.id, is_public=False)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, method="GET", path="/big-item", name="托盘大图接口")
    session.add(api)
    await session.flush()
    ex = ApiExample(
        api_id=api.id, name="大图示例", status_code=200,
        response_format="json", response_body="x" * 20_000, is_default=True,
    )
    session.add(ex)
    await session.commit()

    bundle = await build_context_bundle(
        session, owner, proj.id,
        {"project_id": proj.id, "items": [{"client_id": "a1", "kind": "api", "id": api.id}]},
        context_window=4096,
    )
    ex_entry = bundle["items"][0]["bundle"]["examples"][0]
    assert "response_body" not in ex_entry
    assert ex_entry["exceeds_context_window"] is True
    assert bundle["context_window_overflow"]["context_window"] == 4096

    calls["n"] = 0
    monkeypatch.setattr(ai_assist_mod, "_call_llm", fail_if_called)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        res = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            headers=_bearer(owner.username),
            json={
                "message": "去掉静态改为动态",
                "project_id": proj.id,
                "selected_config_id": cfg.id,
                "context": {
                    "route": "/projects",
                    "project_id": proj.id,
                    "items": [{"client_id": "a1", "kind": "api", "id": api.id}],
                    "selection": {"client_id": "a1", "field": "response_template", "text": ""},
                },
                "orchestrate": False,
                "locale": "zh-CN",
            },
        )
    assert res.status_code == 400, res.text
    assert res.json().get("message_key") == "errors.ai.contextWindowExceeded"
    assert calls["n"] == 0


async def test_outline_stream_endpoints_keepalive_and_error_contracts(session, monkeypatch):
    """SSE /outline/revise/stream 与 /outline/confirm/stream：进度阶段、心跳保活、404/409/400/500 兜底契约。"""
    import app.routers.ai_assistant as ai_assistant_router
    from app.services.ai_assistant.permissions import set_permissions

    tag = uuid.uuid4().hex[:6]
    owner = await _user(session, f"ostm_{tag}")
    other = await _user(session, f"oother_{tag}")
    await set_permissions(
        session, owner.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    session.add(_personal(owner, f"ostm-cfg-{tag}"))
    proj = Project(code=f"ostm-{tag}", name="大纲流式项目", owner_id=owner.id)
    session.add(proj)
    await session.commit()
    _patch_usage(monkeypatch)
    monkeypatch.setattr(ai_assistant_router, "SSE_KEEPALIVE_S", 0.02)

    state = {"repaired": False}

    async def fake_llm(settings, messages):
        sys_text = messages[0]["content"]
        last_user = messages[-1]["content"]
        if "Stage-1 discovery" in sys_text:
            return json.dumps({
                "action": "ready",
                "intent": "write",
                "needs_outline_confirmation": True,
                "outline": {
                    "goal": "新建接口并配置响应模板",
                    "summary": "新建接口并设置动态 JSON 模板",
                    "can_auto_steps": [
                        {"title": "新建接口", "description": "创建 /orders 接口", "tool_hint": "api.create"},
                        {"title": "创建响应模板", "description": "写入动态 JSON", "tool_hint": "api_example.create"},
                    ],
                    "manual_checkpoints": [],
                    "assumptions": ["默认返回 200"],
                    "questions": ["是否需要鉴权？"],
                    "explicit_project_creation": False,
                    "target_project_id": proj.id,
                    "domains": ["api"],
                },
            }, ensure_ascii=False)
        if "refine an execution outline" in sys_text:
            await asyncio.sleep(0.06)
            return json.dumps({
                "outline": {
                    "goal": "新建 POST /orders 接口并配置响应模板",
                    "summary": "按意见改用 POST 方法并补全模板",
                    "can_auto_steps": [
                        {"title": "新建 POST 接口", "description": "创建 POST /orders 接口", "tool_hint": "api.create"},
                        {"title": "创建响应模板", "description": "写入动态 JSON", "tool_hint": "api_example.create"},
                    ],
                    "manual_checkpoints": [],
                    "assumptions": ["方法改为 POST"],
                    "questions": [],
                    "explicit_project_creation": False,
                    "target_project_id": proj.id,
                    "domains": ["api"],
                    "needs_confirmation": True,
                },
            }, ensure_ascii=False)
        if "independent QA Critic" in sys_text:
            return json.dumps({"verdict": "pass", "issues": []})
        if "rejected by server-side validation" not in last_user and not state["repaired"]:
            state["repaired"] = True
            await asyncio.sleep(0.05)
            # Deliberately return invalid JSON template first to trigger repairing progress
            return json.dumps({
                "plan_version": "2",
                "goal": "新建 POST /orders 接口",
                "summary": "先建接口再补模板",
                "steps": [
                    {
                        "step_id": "create_api",
                        "tool": "api.create",
                        "title": "新建接口",
                        "preview": "创建 POST /orders",
                        "input": {"project_id": proj.id, "method": "POST", "path": "/orders", "name": "订单接口"},
                        "depends_on": [],
                    },
                    {
                        "step_id": "create_tpl",
                        "tool": "api_example.create",
                        "title": "创建模板",
                        "preview": "创建 JSON 模板",
                        "input": {
                            "api_id": {"$ref": "step_output", "step_id": "create_api", "path": "/id"},
                            "name": "默认响应",
                            "status_code": 200,
                            "response_format": "json",
                            "response_body": "{broken json",
                        },
                        "depends_on": ["create_api"],
                    },
                ],
                "clarifications": [],
            }, ensure_ascii=False)
        return json.dumps({
            "plan_version": "2",
            "goal": "新建 POST /orders 接口",
            "summary": "先建接口再补模板",
            "steps": [
                {
                    "step_id": "create_api",
                    "tool": "api.create",
                    "title": "新建接口",
                    "preview": "创建 POST /orders",
                    "input": {"project_id": proj.id, "method": "POST", "path": "/orders", "name": "订单接口"},
                    "depends_on": [],
                },
                {
                    "step_id": "create_tpl",
                    "tool": "api_example.create",
                    "title": "创建模板",
                    "preview": "创建 JSON 模板",
                    "input": {
                        "api_id": {"$ref": "step_output", "step_id": "create_api", "path": "/id"},
                        "name": "默认响应",
                        "status_code": 200,
                        "response_format": "json",
                        "response_body": '{"id": "${uuid_v4()}"}',
                    },
                    "depends_on": ["create_api"],
                },
            ],
            "clarifications": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        plan_res = await client.post(
            "/api/v1/ai/assistant/v2/plan/stream",
            json={"message": "在项目里新建接口并加动态响应", "project_id": proj.id, "locale": "zh-CN"},
            headers=_bearer(owner.username),
        )
        assert plan_res.status_code == 200
        plan_events = _parse_sse(plan_res.text)
        task_id = plan_events[-1][1]["task"]["id"]

        # 1. Cross-user isolation via SSE streams emits error with status_code 404
        for url, payload in (
            (f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/revise/stream", {"revision": 1, "feedback": "x"}),
            (f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/confirm/stream", {"revision": 1}),
        ):
            r_other = await client.post(url, json=payload, headers=_bearer(other.username))
            assert r_other.status_code == 200
            ev_other = _parse_sse(r_other.text)
            assert ev_other[-1][0] == "error"
            assert ev_other[-1][1]["status_code"] == 404
            assert ev_other[-1][1]["message_key"] == "errors.ai.workflowTaskNotFound"

        # 2. Revise outline stream emits keepalive, revising progress, and done with revision=2
        rev_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/revise/stream",
            json={"revision": 1, "feedback": "改用 POST 方法", "locale": "zh-CN"},
            headers=_bearer(owner.username),
        )
        assert rev_res.status_code == 200
        assert ": keepalive\n\n" in rev_res.text
        rev_events = _parse_sse(rev_res.text)
        assert rev_events[0][0] == "open"
        assert any(name == "progress" and data.get("stage") == "revising" for name, data in rev_events)
        assert rev_events[-1][0] == "done"
        assert rev_events[-1][1]["revision"] == 2
        assert rev_events[-1][1]["status"] == "awaiting_outline"

        # 3. Stale revision over confirm stream emits error with status_code=409
        stale_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/confirm/stream",
            json={"revision": 1, "locale": "zh-CN"},
            headers=_bearer(owner.username),
        )
        assert stale_res.status_code == 200
        stale_ev = _parse_sse(stale_res.text)
        assert stale_ev[-1][0] == "error"
        assert stale_ev[-1][1]["status_code"] == 409
        assert stale_ev[-1][1]["message_key"] == "errors.ai.workflowRevisionConflict"

        # 4. Confirm outline stream emits stages (discovering/compiling/verifying/repairing/critiquing) + keepalive + done
        conf_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/confirm/stream",
            json={"revision": 2, "locale": "zh-CN"},
            headers=_bearer(owner.username),
        )
        assert conf_res.status_code == 200
        assert ": keepalive\n\n" in conf_res.text
        conf_events = _parse_sse(conf_res.text)
        stages = [data.get("stage") for name, data in conf_events if name == "progress"]
        assert "discovering" in stages
        assert "compiling" in stages
        assert "verifying" in stages
        assert "repairing" in stages
        assert "critiquing" in stages
        assert conf_events[-1][0] == "done"
        assert conf_events[-1][1]["status"] == "awaiting_approval"
        assert len(conf_events[-1][1]["steps"]) == 2

        # 5. Re-confirming after leaving awaiting_outline emits error with status_code=400
        invalid_state_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/confirm/stream",
            json={"revision": conf_events[-1][1]["revision"], "locale": "zh-CN"},
            headers=_bearer(owner.username),
        )
        assert invalid_state_res.status_code == 200
        invalid_ev = _parse_sse(invalid_state_res.text)
        assert invalid_ev[-1][0] == "error"
        assert invalid_ev[-1][1]["status_code"] == 400
        assert invalid_ev[-1][1]["message_key"] == "errors.ai.workflowOutlineFailed"

        # 6. Unexpected exception fallback inside _sse_workflow_stream emits bad_request + status_code=400
        async def boom(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(ai_assistant_router, "_execute_outline_revise", boom)
        boom_res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task_id}/outline/revise/stream",
            json={"revision": 1, "feedback": "anything"},
            headers=_bearer(owner.username),
        )
        assert boom_res.status_code == 200
        boom_ev = _parse_sse(boom_res.text)
        assert boom_ev[-1][0] == "error"
        assert boom_ev[-1][1]["code"] == "bad_request"
        assert boom_ev[-1][1]["status_code"] == 400
        assert boom_ev[-1][1]["message_key"] == "errors.ai.workflowOutlineFailed"


@pytest.mark.asyncio
async def test_resolve_manual_checkpoint_preserves_completed_prefill_step(session):
    """回归（Challenger F1）：resolve_manual_checkpoint 续编含多个同类型 prefill 工具时，
    不得改写已完成 prefill 步骤的 apply_mode（必须传 skip_step_ids），否则触发 replan_invalid。"""
    from app.models.ai_conversation import AIConversation
    from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
    from app.services.ai_assistant.v2.contracts import TaskPlan
    from app.services.ai_assistant.v2.workflow import resolve_manual_checkpoint

    owner = await _user(session, "cp-prefill-owner")
    proj = Project(name="cp-prefill-p", code="cpprefillp", owner_id=owner.id)
    session.add(proj)
    await session.flush()
    conv = AIConversation(user_id=owner.id, scope="project", project_id=proj.id, title="t")
    session.add(conv)
    await session.flush()

    done_input = {
        "project_id": proj.id,
        "name": "第一个查询操作",
        "op_type": "db_query",
        "sql_text": "SELECT 1",
        "apply_mode": "prefill",
    }
    initial_plan = {
        "plan_version": "2",
        "goal": "g",
        "summary": "s",
        "steps": [
            {
                "step_id": "s_done",
                "tool": "bank_operation.create",
                "title": "第一步",
                "preview": "p1",
                "input": done_input,
                "depends_on": [],
            },
            {
                "step_id": "s_cp",
                "tool": "workflow.manual_checkpoint",
                "title": "人工检查点",
                "preview": "p2",
                "input": {
                    "action_kind": "datasource_setup",
                    "title": "配数据源",
                    "instruction": "配数据源后继续",
                    "skippable": False,
                },
                "depends_on": ["s_done"],
            },
        ],
        "clarifications": [],
    }
    task = AIWorkflowTask(
        user_id=owner.id,
        conversation_id=conv.id,
        project_id=proj.id,
        request_text="r",
        context_json={"_page_state": {"page_kind": "bank_op", "project_id": proj.id}},
        goal="g",
        summary="s",
        plan_json=initial_plan,
        status="awaiting_checkpoint",
        protocol_version=2,
    )
    session.add(task)
    await session.flush()
    session.add_all([
        AIWorkflowStep(
            task_id=task.id, step_key="s_done", tool_name="bank_operation.create",
            input_json=done_input, dependency_keys=[], status="completed",
            idempotency_key="cp-prefill-s-done",
        ),
        AIWorkflowStep(
            task_id=task.id, step_key="s_cp", tool_name="workflow.manual_checkpoint",
            input_json=initial_plan["steps"][1]["input"], dependency_keys=["s_done"],
            status="waiting_manual", idempotency_key="cp-prefill-s-cp",
        ),
    ])
    await session.commit()

    continuation = TaskPlan.model_validate({
        **initial_plan,
        "steps": [
            *initial_plan["steps"],
            {
                "step_id": "s_next",
                "tool": "bank_operation.create",
                "title": "第二步",
                "preview": "p3",
                "input": {
                    "project_id": proj.id,
                    "name": "第二个查询操作",
                    "op_type": "db_query",
                    "sql_text": "SELECT 2",
                },
                "depends_on": ["s_cp"],
            },
        ],
    })

    updated_task, _step = await resolve_manual_checkpoint(
        session,
        task_id=task.id,
        user_id=owner.id,
        step_key="s_cp",
        resolution="completed",
        continuation_plan=continuation,
        effective_project_id=proj.id,
    )
    by_key = {s["step_id"]: s for s in updated_task.plan_json["steps"]}
    assert by_key["s_done"]["input"]["apply_mode"] == "prefill"
    assert by_key["s_next"]["input"]["apply_mode"] == "direct"
