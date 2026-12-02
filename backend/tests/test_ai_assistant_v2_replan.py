"""驳回与异步单步重规划（Task 8）。

口径（用户 2026-11-07 裁决）：
- 驳回只重做被驳回的那一步；但必须带整个任务上下文让 AI 评估影响；
- 目标步骤已完成、或有传递依赖 → 生成整份重排提案（live plan 不动，
  用户确认后再生效）；
- 模型失败/配额不足/非法 JSON 都回到可重试的 replanning，不留半状态；
- 重排执行用租约防重入，LLM 调用在锁与长事务之外。
"""
from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.ai_workflow import (
    AIWorkflowPlanHistory, AIWorkflowStep, AIWorkflowTask,
)
from app.models.api import Api
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.v2 import replan as replan_service
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.replan import (
    confirm_replan, reject_replan, reject_step, replan_mode, run_replan,
    transitive_dependents,
)
from app.services.ai_assistant.permissions import UserAIPermissions, set_permissions
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError, apply_plan_preserving_completed, create_task, replace_plan,
)


async def _open_permissions(session, user_id: int) -> None:
    """路由级回归：Task 4 接线前由 DB 快照提供服务端全开权限。"""
    await set_permissions(
        session, user_id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )


def all_allowed() -> UserAIPermissions:
    """Task 3 回归夹具：直接调用 replan 服务必须显式传服务端全开快照。"""
    return UserAIPermissions(True, True, True, True)

def _single_plan(name: str = "ABC") -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建测试项目",
        "summary": "创建一个测试项目",
        "steps": [{
            "step_id": "create_project", "tool": "project.create",
            "title": "创建项目",
            "input": {"code": "abc", "name": name},
            "depends_on": [],
        }],
    })


def _chain_plan() -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建项目并加接口",
        "summary": "先建项目，再在项目里加接口",
        "steps": [
            {
                "step_id": "create_project", "tool": "project.create",
                "title": "创建项目",
                "input": {"code": "abc", "name": "ABC"},
                "depends_on": [],
            },
            {
                "step_id": "create_api", "tool": "api.create",
                "title": "创建接口",
                "input": {
                    "method": "GET", "path": "/ping", "name": "Ping",
                    "project_id": {"$ref": "step_output", "step_id": "create_project", "path": "/id"},
                },
                "depends_on": ["create_project"],
            },
        ],
    })


async def _user(session, username: str = "replan-user") -> User:
    user = User(username=username, password_hash="x", is_admin=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _create(session, user, plan: TaskPlan) -> AIWorkflowTask:
    return await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=plan, request_text="测试",
    )


async def _step(session, task_id: int, key: str) -> AIWorkflowStep:
    return (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id, AIWorkflowStep.step_key == key,
        )
    )).scalar_one()


def _single_output(api_name: str) -> str:
    """单步模式也必须返回完整计划（依赖引用要能通过契约校验）；
    服务端只应用目标步骤，其余步骤的差异一律忽略。"""
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "创建项目并加接口", "summary": "接口改名",
        "steps": [
            {
                "step_id": "create_project", "tool": "project.create",
                "title": "创建项目",
                "input": {"code": "abc", "name": "ABC"},
                "depends_on": [],
            },
            {
                "step_id": "create_api", "tool": "api.create", "title": "创建接口",
                "input": {"method": "GET", "path": "/ping", "name": api_name,
                          "project_id": {"$ref": "step_output",
                                          "step_id": "create_project", "path": "/id"}},
                "depends_on": ["create_project"],
            },
        ],
    }).model_dump_json(by_alias=True)


def _fake_llm(output: str):
    calls: list[list[dict]] = []

    async def call(settings, messages):
        calls.append(messages)
        return output

    call.calls = calls
    return call


def _three_step_plan(*, body_c: str | None = None) -> TaskPlan:
    """A → B → C。驳回 B 时 C 传递依赖 B，必然走整份提案。"""
    suffix = uuid.uuid4().hex[:8]
    steps: list[dict] = [
        {
            "step_id": "step_a", "tool": "project.create", "title": "创建 A",
            "input": {"code": f"zz-a-{suffix}", "name": "A"}, "depends_on": [],
        },
        {
            "step_id": "step_b", "tool": "project.create", "title": "创建 B",
            "input": {"code": f"zz-b-{suffix}", "name": "B"},
            "depends_on": ["step_a"],
        },
    ]
    if body_c is None:
        steps.append({
            "step_id": "step_c", "tool": "project.create", "title": "创建 C",
            "input": {"code": f"zz-c-{suffix}", "name": "C"},
            "depends_on": ["step_b"],
        })
    else:
        # B 是项目；响应模板必须挂在真实接口上，补一个建接口步骤，
        # 让 api_id 的 typed 引用指向 api.create 而不是项目 id。
        steps.append({
            "step_id": "step_api", "tool": "api.create", "title": "创建接口",
            "input": {
                "project_id": {"$ref": "step_output", "step_id": "step_b", "path": "/id"},
                "method": "GET", "path": f"/b-{suffix}", "name": "B 的接口",
            },
            "depends_on": ["step_b"],
        })
        steps.append({
            "step_id": "step_c", "tool": "api_example.create", "title": "创建响应",
            "input": {
                "api_id": {"$ref": "step_output", "step_id": "step_api", "path": "/id"},
                "name": "默认响应", "response_format": "json",
                "response_body": body_c,
            },
            "depends_on": ["step_api"],
        })
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "三步链", "summary": "A→B→C",
        "steps": steps,
    })


def _plan_payload(
    plan: TaskPlan, *, name_b: str, body_c: str | None = None,
    name_a: str | None = None,
) -> str:
    payload = plan.model_dump(mode="json", by_alias=True)
    for item in payload["steps"]:
        if item["step_id"] == "step_a" and name_a is not None:
            item["input"]["name"] = name_a
        if item["step_id"] == "step_b":
            item["input"]["name"] = name_b
        if item["step_id"] == "step_c" and body_c is not None:
            item["input"]["response_body"] = body_c
    return json.dumps(payload)


async def _make_proposal(
    session, monkeypatch, *, username: str, name_b: str = "B 改",
    name_a: str | None = None,
    body_c: str | None = None, model_body_c: str | None = None,
):
    """构造一个整份重排提案；A 已完成，B 是被驳回的目标。

    ``model_body_c`` 模拟模型只能看到计划里的有界摘要：它把摘要原样抄回
    提案时，服务端必须从 step 行把全文接回去，否则 review 会因截断的
    JSON 正文失败（也绝不能把 1MB 模板截成 2k 落库）。
    """
    user = await _user(session, username)
    await _open_permissions(session, user.id)
    plan = _three_step_plan(body_c=body_c)
    task = await _create(session, user, plan)
    step_a = await _step(session, task.id, "step_a")
    step_a.status = "completed"
    step_a.output_json = {"id": 9001, "code": "kept", "name": "A"}
    step_a.attempts = 2
    step_a.approval_digest = "old-digest"
    await session.commit()

    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="step_b", feedback="B 改名，C 跟着确认",
    )
    payload_body = body_c if model_body_c is None else model_body_c
    monkeypatch.setattr(
        replan_service, "_call_llm",
        _fake_llm(_plan_payload(
            plan, name_b=name_b, body_c=payload_body, name_a=name_a,
        )),
    )
    registry = build_registry(session, user)
    proposal = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="confirm-worker",
        settings=None, registry=registry,
        permissions=all_allowed(),
    )
    assert proposal.status == "awaiting_plan_confirmation"
    return user, plan, proposal, registry


async def test_confirm_applies_proposal_and_keeps_completed_steps(
    session, monkeypatch,
):
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-keep",
    )
    step_a_before = await _step(session, proposal.id, "step_a")
    step_b_before = await _step(session, proposal.id, "step_b")
    step_c_before = await _step(session, proposal.id, "step_c")
    plan_version_before = proposal.plan_version

    confirmed = await confirm_replan(
        session, task_id=proposal.id, user_id=user.id,
        revision=proposal.revision, registry=registry,
        permissions=all_allowed(),
    )

    assert confirmed.status == "awaiting_approval"
    assert confirmed.proposed_plan_json is None
    assert confirmed.replan_feedback is None
    assert confirmed.replan_target_key is None
    assert confirmed.plan_version == plan_version_before + 1

    step_a = await _step(session, confirmed.id, "step_a")
    assert step_a.id == step_a_before.id
    assert step_a.status == "completed"
    assert step_a.output_json == {"id": 9001, "code": "kept", "name": "A"}
    assert step_a.attempts == 2
    assert step_a.approval_digest == "old-digest"

    step_b = await _step(session, confirmed.id, "step_b")
    assert step_b.id != step_b_before.id
    assert step_b.input_json["name"] == "B 改"
    assert step_b.status == "awaiting_approval"
    assert step_b.approval_digest is None
    assert step_b.idempotency_key != step_b_before.idempotency_key

    step_c = await _step(session, confirmed.id, "step_c")
    assert step_c.id != step_c_before.id
    assert step_c.status == "awaiting_approval"

    history = (await session.execute(
        select(AIWorkflowPlanHistory).where(
            AIWorkflowPlanHistory.task_id == confirmed.id,
        )
    )).scalars().all()
    assert len(history) == 1
    assert history[0].plan_version == confirmed.plan_version
    assert history[0].revision == confirmed.revision
    assert history[0].reason == "B 改名，C 跟着确认"
    assert [item["step_id"] for item in history[0].plan_json["steps"]] == [
        "step_a", "step_b", "step_c",
    ]


async def test_confirm_restores_full_body_for_unchanged_downstream_step(
    session, monkeypatch,
):
    long_body = json.dumps({"data": "x" * 2500})
    assert len(long_body) > 2000
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-body", body_c=long_body,
        # 模型只拿到计划里的 2000 字摘要，抄回来的 JSON 是被截断的。
        model_body_c=long_body[:2000],
    )
    # 提案里 C 的正文只剩 2000 字摘要；确认时必须把旧行里的全文接回去。
    proposed_c = next(
        item for item in proposal.proposed_plan_json["steps"]
        if item["step_id"] == "step_c"
    )
    assert proposed_c["input"]["body_truncated"] is True

    confirmed = await confirm_replan(
        session, task_id=proposal.id, user_id=user.id,
        revision=proposal.revision, registry=registry,
        permissions=all_allowed(),
    )

    step_c = await _step(session, confirmed.id, "step_c")
    assert step_c.body_text == long_body
    assert step_c.input_json["body_truncated"] is True
    assert len(step_c.input_json["response_body"]) <= 2000


async def test_confirm_with_stale_revision_is_rejected(session, monkeypatch):
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-stale",
    )

    with pytest.raises(WorkflowError) as exc:
        await confirm_replan(
            session, task_id=proposal.id, user_id=user.id,
            revision=0, registry=registry,
            permissions=all_allowed(),
        )
    assert exc.value.code == "revision_conflict"

    await session.refresh(proposal)
    assert proposal.status == "awaiting_plan_confirmation"
    assert proposal.proposed_plan_json is not None


async def test_confirm_rejects_change_to_completed_step(session, monkeypatch):
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-immutable", name_a="A 被改",
    )

    with pytest.raises(WorkflowError) as exc:
        await confirm_replan(
            session, task_id=proposal.id, user_id=user.id,
            revision=proposal.revision, registry=registry,
            permissions=all_allowed(),
        )
    assert exc.value.code == "replan_invalid"

    await session.refresh(proposal)
    assert proposal.status == "awaiting_plan_confirmation"
    assert proposal.proposed_plan_json is not None
    step_a = await _step(session, proposal.id, "step_a")
    assert step_a.input_json["name"] == "A"
    assert step_a.status == "completed"


async def test_confirm_rejects_db_conflict_and_keeps_proposal(
    session, monkeypatch,
):
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-conflict",
    )
    # 另一个项目已占用提案里 B 的 code；确认前必须拦下，而不是执行时 500。
    code_b = plan.steps[1].input["code"]
    session.add(Project(code=code_b, name="已存在", owner_id=user.id))
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await confirm_replan(
            session, task_id=proposal.id, user_id=user.id,
            revision=proposal.revision, registry=registry,
            permissions=all_allowed(),
        )
    assert exc.value.code == "replan_invalid"

    await session.refresh(proposal)
    assert proposal.status == "awaiting_plan_confirmation"
    assert proposal.proposed_plan_json is not None
    step_b = await _step(session, proposal.id, "step_b")
    assert step_b.input_json["name"] == "B"


async def test_reject_clears_proposal(session, monkeypatch):
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-reject",
    )
    live_before = dict(proposal.plan_json)

    rejected = await reject_replan(
        session, task_id=proposal.id, user_id=user.id,
    )

    assert rejected.proposed_plan_json is None
    assert rejected.proposed_revision is None
    assert rejected.replan_target_key is None
    assert rejected.status == "awaiting_approval"
    assert rejected.plan_json == live_before
    # 用户说明按 spec 保留，供任务卡继续展示。
    assert rejected.replan_feedback == "B 改名，C 跟着确认"


def _long_body_plan(*, code: str, body: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "长正文", "summary": "已完成步骤带长正文",
        "steps": [
            {
                "step_id": "step_x", "tool": "api_example.create",
                "title": "响应", "depends_on": [],
                "input": {"api_id": 1, "response_format": "json",
                          "response_body": body},
            },
            {
                "step_id": "step_y", "tool": "project.create", "title": "项目",
                "input": {"code": code, "name": "Y"},
                "depends_on": ["step_x"],
            },
        ],
    })


async def test_apply_keeps_completed_step_with_long_body(session):
    """已完成的长正文步骤在整份重排里没改，就不能因摘要/全文差异被误拒。"""
    long_body = json.dumps({"deep": "y" * 2500})
    user = await _user(session, "apply-long-body")
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_long_body_plan(code=f"zz-lb-{uuid.uuid4().hex[:8]}", body=long_body),
        request_text="测试",
    )
    step_x = await _step(session, task.id, "step_x")
    step_x.status = "completed"
    step_x.output_json = {"id": 11}
    step_x.attempts = 1
    await session.commit()

    plan = _long_body_plan(code=f"zz-lb2-{uuid.uuid4().hex[:8]}", body=long_body)
    applied = await apply_plan_preserving_completed(
        session, task, plan, reason="改名",
    )
    await session.commit()

    kept = await _step(session, applied.id, "step_x")
    assert kept.status == "completed"
    assert kept.output_json == {"id": 11}
    assert kept.body_text == long_body
    assert kept.input_json["body_truncated"] is True
    assert (await _step(session, applied.id, "step_y")).status == "awaiting_approval"


async def test_apply_rejects_plan_with_only_completed_steps(session):
    user = await _user(session, "apply-only-completed")
    plan = _single_plan(f"只有已完成-{uuid.uuid4().hex[:6]}")
    task = await _create(session, user, plan)
    step = await _step(session, task.id, "create_project")
    step.status = "completed"
    step.output_json = {"id": 5}
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await apply_plan_preserving_completed(session, task, plan)
    assert exc.value.code == "replan_invalid"


def test_transitive_dependents_follows_depends_on_chain():
    plan = _chain_plan()
    deps = transitive_dependents(plan.model_dump(mode="json", by_alias=True)["steps"],
                                 "create_project")
    assert deps == {"create_api"}
    assert transitive_dependents(plan.model_dump(mode="json", by_alias=True)["steps"],
                                 "create_api") == set()


def test_replan_mode_forces_full_for_completed_or_dependent_target():
    plan = _chain_plan()
    steps = plan.model_dump(mode="json", by_alias=True)["steps"]
    assert replan_mode(steps, "create_project") == "full"
    assert replan_mode(steps, "create_api") == "single"
    completed = [dict(steps[1], step_id="create_api", depends_on=[])]
    assert replan_mode(completed, "create_api", completed={"create_api"}) == "full"


async def test_reject_sets_replanning_and_feedback(session):
    user = await _user(session)
    task = await _create(session, user, _single_plan())

    rejected = await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="项目名改成中文",
    )
    assert rejected.status == "replanning"
    assert rejected.replan_feedback == "项目名改成中文"
    assert rejected.replan_error_json is None


async def test_reject_requires_feedback(session):
    user = await _user(session, "replan-empty-feedback")
    task = await _create(session, user, _single_plan())

    with pytest.raises(WorkflowError) as exc:
        await reject_step(
            session, task_id=task.id, user_id=user.id,
            step_key="create_project", feedback="   ",
        )
    assert exc.value.code == "replan_feedback_required"


async def test_reject_rejects_completed_step(session):
    user = await _user(session, "replan-completed")
    task = await _create(session, user, _single_plan())
    step = await _step(session, task.id, "create_project")
    step.status = "completed"
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await reject_step(
            session, task_id=task.id, user_id=user.id,
            step_key="create_project", feedback="重做",
        )
    assert exc.value.code == "step_not_rejectable"


async def test_run_replan_single_updates_only_target(session, monkeypatch):
    user = await _user(session, "replan-single")
    task = await _create(session, user, _chain_plan())
    # 先驳回目标 A —— A 有依赖者，必须走整份；本用例只重排 B 才验证单步。
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_api", feedback="接口改名",
    )
    output = _single_output("Ping V2")
    monkeypatch.setattr(replan_service, "_call_llm", _fake_llm(output))
    registry = build_registry(session, user)

    applied = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="w1",
        settings=None, registry=registry,
        permissions=all_allowed(),
    )

    assert applied.status == "awaiting_approval"
    assert applied.replan_feedback is None
    step = await _step(session, task.id, "create_api")
    assert step.input_json["name"] == "Ping V2"
    assert step.status == "awaiting_approval"
    assert (await _step(session, task.id, "create_project")).input_json["name"] == "ABC"


async def test_run_replan_full_creates_proposal_without_touching_live_plan(
    session, monkeypatch,
):
    user = await _user(session, "replan-full")
    task = await _create(session, user, _chain_plan())
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="项目名改成中文，接口跟着改",
    )
    output = TaskPlan.model_validate({
        "plan_version": "2", "goal": "创建项目并加接口", "summary": "整份重排",
        "steps": [
            {"step_id": "create_project", "tool": "project.create",
             "title": "创建项目", "input": {"code": "abc", "name": "中文项目"},
             "depends_on": []},
            {"step_id": "create_api", "tool": "api.create", "title": "创建接口",
             "input": {"method": "GET", "path": "/ping", "name": "Ping",
                       "project_id": {"$ref": "step_output",
                                       "step_id": "create_project", "path": "/id"}},
             "depends_on": ["create_project"]},
        ],
    }).model_dump_json(by_alias=True)
    monkeypatch.setattr(replan_service, "_call_llm", _fake_llm(output))
    registry = build_registry(session, user)
    live_before = dict(task.plan_json)

    proposed = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="w2",
        settings=None, registry=registry,
        permissions=all_allowed(),
    )

    assert proposed.status == "awaiting_plan_confirmation"
    assert proposed.plan_json == live_before
    assert proposed.proposed_plan_json is not None
    assert proposed.proposed_revision == proposed.revision
    names = [
        item["input"].get("name") for item in proposed.proposed_plan_json["steps"]
    ]
    assert "中文项目" in names


async def test_replan_llm_failure_is_retryable(session, monkeypatch):
    user = await _user(session, "replan-failure")
    task = await _create(session, user, _chain_plan())
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_api", feedback="改名",
    )

    async def boom(settings, messages):
        raise RuntimeError("quota exceeded")

    monkeypatch.setattr(replan_service, "_call_llm", boom)
    registry = build_registry(session, user)

    failed = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="w3",
        settings=None, registry=registry,
        permissions=all_allowed(),
    )
    assert failed.status == "replanning"
    assert failed.replan_error_json["code"] == "replan_failed"
    assert failed.lease_owner is None

    output = _single_output("Ping Retry")
    monkeypatch.setattr(replan_service, "_call_llm", _fake_llm(output))

    retried = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="w3",
        settings=None, registry=registry,
        permissions=all_allowed(),
    )
    assert retried.status == "awaiting_approval"
    assert retried.replan_error_json is None
    assert (await _step(session, task.id, "create_api")).input_json["name"] == "Ping Retry"


async def test_replan_lease_blocks_second_worker(session, monkeypatch):
    from datetime import datetime, timedelta, timezone

    user = await _user(session, "replan-lease")
    task = await _create(session, user, _single_plan())
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="改名",
    )
    task.lease_owner = "other-worker"
    task.lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=60)
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await run_replan(
            session, task_id=task.id, user_id=user.id, worker_id="w4",
            settings=None, registry=build_registry(session, user),
            permissions=all_allowed(),
        )
    assert exc.value.code == "replan_busy"


async def test_reject_route_returns_replanning(session):
    user = await _user(session, "replan-route")
    task = await _create(session, user, _single_plan())
    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/create_project/reject",
            headers=headers,
            json={"feedback": "项目名不够清楚"},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "replanning"
    assert body["replan_feedback"] == "项目名不够清楚"
    assert "run" not in body["allowed_actions"]
    assert "replan_confirm" not in body["allowed_actions"]


async def test_replan_run_route_applies_single_step(session, monkeypatch):
    from types import SimpleNamespace

    from app.routers import ai_assistant as router

    user = await _user(session, "replan-run-route")
    await _open_permissions(session, user.id)
    task = await _create(session, user, _single_plan())
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="项目名不够清楚",
    )

    async def fake_settings(*args, **kwargs):
        return SimpleNamespace(ai_config_id=None, model="fake")

    async def fake_guards(*args, **kwargs):
        return {}, set(), {}, {}

    async def fake_resources(*args, **kwargs):
        return None

    monkeypatch.setattr(router, "resolve_ai_settings", fake_settings)
    monkeypatch.setattr(router, "_v2_plan_guards", fake_guards)
    monkeypatch.setattr(router, "_v2_project_resources", fake_resources)
    output = TaskPlan.model_validate({
        "plan_version": "2", "goal": "创建测试项目", "summary": "改名",
        "steps": [{
            "step_id": "create_project", "tool": "project.create",
            "title": "创建项目", "input": {"code": "abc", "name": "路由新名"},
            "depends_on": [],
        }],
    }).model_dump_json(by_alias=True)
    monkeypatch.setattr(replan_service, "_call_llm", _fake_llm(output))

    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers=headers,
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "awaiting_approval"
    assert body["steps"][0]["input"]["name"] == "路由新名"


async def test_replan_run_route_passes_saved_page_state_to_guards(
    session, monkeypatch,
):
    """建任务时保存的 page_state hints 必须传给目标守卫。

    否则用户在模板页驳回一步后原地重排，守卫只拿到托盘 items，当前页面的
    api/example 又会被判成上下文外（与首次 /v2/plan 口径分裂）。
    """
    from types import SimpleNamespace

    from app.routers import ai_assistant as router

    user = await _user(session, "replan-page-state")
    await _open_permissions(session, user.id)
    project = Project(code="rp-page-state", name="rp", owner_id=user.id)
    session.add(project)
    await session.commit()
    api = Api(project_id=project.id, method="GET", path="/page-state", name="ps")
    session.add(api)
    await session.commit()
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=project.id,
        plan=_single_plan(), request_text="测试",
        context={"_page_state": {
            "page_kind": "example_editor", "project_id": project.id,
            "api_id": api.id, "example_id": None, "readonly": False,
        }},
    )
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_project", feedback="项目名不够清楚",
    )

    captured: dict = {}

    async def fake_settings(*args, **kwargs):
        return SimpleNamespace(ai_config_id=None, model="fake")

    async def fake_guards(_session, _user, _context, page_state=None, **_kwargs):
        captured["page_state"] = page_state
        return {}, set(), {}, {"api": {"id": api.id}}

    async def fake_resources(*args, **kwargs):
        return {"datasources": [{"id": 1}]}

    real_run_replan = replan_service.run_replan

    async def spy_run_replan(*args, **kwargs):
        captured["resources"] = kwargs.get("resources")
        return await real_run_replan(*args, **kwargs)

    monkeypatch.setattr(router, "resolve_ai_settings", fake_settings)
    monkeypatch.setattr(router, "_v2_plan_guards", fake_guards)
    monkeypatch.setattr(router, "_v2_project_resources", fake_resources)
    monkeypatch.setattr(replan_service, "run_replan", spy_run_replan)
    monkeypatch.setattr(
        replan_service, "_call_llm",
        _fake_llm(_single_plan().model_dump_json(by_alias=True)),
    )

    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
            headers=headers,
        )

    assert response.status_code == 200, response.text
    assert captured["page_state"]["api_id"] == api.id
    assert captured["page_state"]["page_kind"] == "example_editor"
    # 守卫放行的 page_scope 必须并进规划器资源（否则模型看不到当前页 id）
    assert captured["resources"]["datasources"] == [{"id": 1}]
    assert captured["resources"]["page_scope"] == {"api": {"id": api.id}}


async def test_replan_confirm_route_passes_saved_page_state_to_guards(
    session, monkeypatch,
):
    """确认提案前重建守卫时，也必须沿用建任务时保存的页面 hints。"""
    from app.routers import ai_assistant as router

    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-page-state",
    )
    proposal.context_json = {"_page_state": {
        "page_kind": "example_editor", "project_id": 7,
        "api_id": 123, "example_id": None, "readonly": False,
    }}
    await session.commit()

    captured: dict = {}

    async def fake_guards(_session, _user, _context, page_state=None):
        captured["page_state"] = page_state
        return {}, set(), {}, {}

    monkeypatch.setattr(router, "_v2_plan_guards", fake_guards)

    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{proposal.id}/replan/confirm",
            headers=headers, json={"revision": proposal.revision},
        )

    assert response.status_code == 200, response.text
    assert captured["page_state"]["api_id"] == 123
    assert captured["page_state"]["page_kind"] == "example_editor"


async def test_replan_confirm_route_applies_proposal(session, monkeypatch):
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="confirm-route",
    )
    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{proposal.id}/replan/confirm",
            headers=headers, json={"revision": proposal.revision},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "awaiting_approval"
    assert body["proposed_plan"] is None
    assert "approve" in body["allowed_actions"]
    names = {
        item["step_key"]: item["input"].get("name") for item in body["steps"]
    }
    assert names["step_b"] == "B 改"


async def test_replan_reject_route_clears_proposal(session, monkeypatch):
    user, plan, proposal, registry = await _make_proposal(
        session, monkeypatch, username="reject-route",
    )
    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{proposal.id}/replan/reject",
            headers=headers,
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "awaiting_approval"
    assert body["proposed_plan"] is None
    assert body["replan_feedback"] == "B 改名，C 跟着确认"


# ---------------------------------------------------------------------------
# 第二路对抗审计（2026-11-07）发现的四个 P1 的回归钉。
#

async def test_single_replan_resets_attempts(session, monkeypatch):
    """P1-2：重试耗尽（attempts=3）的步骤被单步重排后必须清 attempts。

    否则批准后执行层按 attempts >= MAX_ATTEMPTS 跳过，任务永久卡
    blocked，且没有用户逃生路径（retry 只认 failed，save 不改 attempts）。
    """
    user = await _user(session, "replan-attempts")
    task = await _create(session, user, _chain_plan())
    step_api = await _step(session, task.id, "create_api")
    step_api.attempts = 3
    step_api.status = "failed"
    await session.commit()

    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_api", feedback="换一个名字",
    )
    monkeypatch.setattr(
        replan_service, "_call_llm", _fake_llm(_single_output("B 单步")),
    )
    registry = build_registry(session, user)
    await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="w-attempts",
        settings=None, registry=registry,
        permissions=all_allowed(),
    )

    step_api = await _step(session, task.id, "create_api")
    assert step_api.status == "awaiting_approval"
    assert step_api.attempts == 0, "单步重排必须重置 attempts（否则永久死锁）"


def _delete_rebuild_payload(*, api_id: int, project_id: int, with_rebuild: bool = True) -> dict:
    """整份重排提案：删除旧接口 + 重建 + 下游 $ref 指向旧产出步骤。"""
    steps = [
        {
            "step_id": "make_api", "tool": "api.create", "title": "旧建接口",
            "input": {"method": "GET", "path": "/old", "name": "旧",
                       "project_id": project_id},
            "depends_on": [],
        },
        {
            "step_id": "drop_old", "tool": "api.delete", "title": "删除旧接口",
            "input": {"api_id": api_id}, "depends_on": [],
        },
    ]
    if with_rebuild:
        steps.append({
            "step_id": "rebuild_api", "tool": "api.create", "title": "重建接口",
            # 与旧接口同方法/路径：这是删除重建最常见的形态，也正是
            # P1-3 误杀的形状——preflight 撞上尚未删除的旧行。
            "input": {"method": "GET", "path": "/old", "name": "新",
                       "project_id": project_id},
            "depends_on": ["drop_old"],
        })
    steps.append({
        "step_id": "make_example", "tool": "api_example.create", "title": "模板",
        "input": {
            "api_id": {"$ref": "step_output", "step_id": "make_api", "path": "/id"},
            "name": "默认响应", "response_format": "json", "response_body": "{}",
        },
        "depends_on": ["make_api"],
    })
    return {
        "plan_version": "2", "goal": "删除重建", "summary": "删除重建接口",
        "steps": steps, "clarifications": [],
    }


async def _task_with_delete_rebuild(
    session, user, *, api_id: int, project_id: int, with_rebuild: bool = True,
):
    """make_api 已完成（产出旧 api id），其余待执行；live plan == 提案。"""
    payload = _delete_rebuild_payload(
        api_id=api_id, project_id=project_id, with_rebuild=with_rebuild,
    )
    task = AIWorkflowTask(
        user_id=user.id, project_id=project_id, request_text="重建接口",
        plan_json=payload, goal=payload["goal"], summary=payload["summary"],
        status="awaiting_plan_confirmation",
    )
    session.add(task)
    await session.flush()
    for item in payload["steps"]:
        row = AIWorkflowStep(
            task_id=task.id, step_key=item["step_id"], tool_name=item["tool"],
            input_json=item["input"], dependency_keys=item["depends_on"],
            idempotency_key=f"test:{task.id}:{item['step_id']}",
        )
        if item["step_id"] == "make_api":
            row.status = "completed"
            row.output_json = {"id": api_id, "project_id": project_id,
                               "method": "GET", "path": "/old", "name": "旧"}
        else:
            row.status = "awaiting_approval"
        session.add(row)
    task.proposed_plan_json = payload
    task.proposed_revision = task.revision or 1
    await session.commit()
    await session.refresh(task)
    return task


async def test_confirm_db_preflight_excludes_entities_deleted_by_this_plan(session):
    """P1-3：删除重建提案的 DB preflight 必须排除「本任务将删除的实体」，
    否则同路径重建撞上尚未删除的旧行，整类提案永远 replan_invalid。"""
    from app.models.api import Api

    user = await _user(session, "replan-preflight2")
    project = Project(code=f"zz-db-{uuid.uuid4().hex[:8]}", name="P", owner_id=user.id)
    session.add(project)
    await session.flush()
    old_api = Api(project_id=project.id, method="GET", path="/old", name="旧接口")
    session.add(old_api)
    await session.commit()

    task = await _task_with_delete_rebuild(
        session, user, api_id=old_api.id, project_id=project.id,
    )
    registry = build_registry(session, user)

    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=task.revision or 1, registry=registry,
        permissions=all_allowed(),
    )
    assert confirmed.status == "awaiting_approval", (
        "删除重建提案不应被 DB preflight 误杀（旧接口在本任务里将被删除）"
    )


async def test_confirm_rewrites_pending_refs_to_rebuild_step(session):
    """P1-1：提案删除已完成步骤的产物并重建时，下游指向旧产物的 $ref
    必须重写到重建步骤（并把重建步骤加进依赖），否则执行到一半才失败。"""
    from app.models.api import Api

    user = await _user(session, "replan-refrw")
    project = Project(code=f"zz-rw-{uuid.uuid4().hex[:8]}", name="P", owner_id=user.id)
    session.add(project)
    await session.flush()
    old_api = Api(project_id=project.id, method="GET", path="/old", name="旧接口")
    session.add(old_api)
    await session.commit()

    task = await _task_with_delete_rebuild(
        session, user, api_id=old_api.id, project_id=project.id,
    )
    registry = build_registry(session, user)

    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=task.revision or 1, registry=registry,
        permissions=all_allowed(),
    )
    assert confirmed.status == "awaiting_approval"
    plan_steps = {i["step_id"]: i for i in confirmed.plan_json["steps"]}
    ref = plan_steps["make_example"]["input"]["api_id"]
    assert ref["step_id"] == "rebuild_api", (
        f"下游 $ref 必须重写到重建步骤（实际指向 {ref.get('step_id')}）"
    )
    assert "rebuild_api" in plan_steps["make_example"]["depends_on"]


async def test_confirm_rejects_delete_without_rebuild_for_pending_refs(session):
    """P1-1 反向：删除了被下游引用的产物却没有重建步骤 → 整份拒绝，
    不能放行一份执行到一半必然失败的计划。"""
    from app.models.api import Api

    user = await _user(session, "replan-noreb")
    project = Project(code=f"zz-nr-{uuid.uuid4().hex[:8]}", name="P", owner_id=user.id)
    session.add(project)
    await session.flush()
    old_api = Api(project_id=project.id, method="GET", path="/old", name="旧接口")
    session.add(old_api)
    await session.commit()

    task = await _task_with_delete_rebuild(
        session, user, api_id=old_api.id, project_id=project.id,
        with_rebuild=False,
    )
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await confirm_replan(
            session, task_id=task.id, user_id=user.id,
            revision=task.revision or 1, registry=registry,
            permissions=all_allowed(),
        )
    assert exc.value.code == "replan_invalid"


async def test_confirm_does_not_rewrite_refs_to_unrelated_create(session):
    """P1-1 收紧：未执行 create 不依赖删除步骤时，不得被当成重建产物；
    此时删除被引用实体 → 提案整体拒绝，而不是把 $ref 误写到无关步骤。"""
    from app.models.api import Api

    user = await _user(session, "replan-unrel")
    project = Project(code=f"zz-un-{uuid.uuid4().hex[:8]}", name="P", owner_id=user.id)
    session.add(project)
    await session.flush()
    old_api = Api(project_id=project.id, method="GET", path="/old", name="旧接口")
    session.add(old_api)
    await session.commit()

    payload = _delete_rebuild_payload(
        api_id=old_api.id, project_id=project.id, with_rebuild=False,
    )
    # 加一个与删除无关的 create 步骤（不依赖 drop_old）。
    payload["steps"].insert(2, {
        "step_id": "other_api", "tool": "api.create", "title": "别的接口",
        "input": {"method": "POST", "path": "/other", "name": "别的",
                   "project_id": project.id},
        "depends_on": [],
    })
    task = AIWorkflowTask(
        user_id=user.id, project_id=project.id, request_text="无关重建",
        plan_json=payload, goal=payload["goal"], summary=payload["summary"],
        status="awaiting_plan_confirmation",
    )
    session.add(task)
    await session.flush()
    for item in payload["steps"]:
        row = AIWorkflowStep(
            task_id=task.id, step_key=item["step_id"], tool_name=item["tool"],
            input_json=item["input"], dependency_keys=item["depends_on"],
            idempotency_key=f"t:{task.id}:{item['step_id']}",
        )
        if item["step_id"] == "make_api":
            row.status = "completed"
            row.output_json = {"id": old_api.id, "project_id": project.id,
                               "method": "GET", "path": "/old", "name": "旧"}
        else:
            row.status = "awaiting_approval"
        session.add(row)
    task.proposed_plan_json = payload
    task.proposed_revision = task.revision or 1
    await session.commit()
    await session.refresh(task)

    registry = build_registry(session, user)
    with pytest.raises(WorkflowError) as exc:
        await confirm_replan(
            session, task_id=task.id, user_id=user.id,
            revision=task.revision or 1, registry=registry,
            permissions=all_allowed(),
        )
    assert exc.value.code == "replan_invalid"


async def test_confirm_project_delete_rebuild_preflight_excluded(session):
    """P1-3 project 分支：删除旧项目 + 同 code 重建的提案也不能被
    project_code_taken 误杀（与 api 分支同一判据，两侧都要钉）。"""
    user = await _user(session, "replan-pd")
    old_project = Project(
        code=f"zz-pd-{uuid.uuid4().hex[:8]}", name="旧项目", owner_id=user.id,
    )
    session.add(old_project)
    await session.commit()

    payload = {
        "plan_version": "2", "goal": "删除重建项目", "summary": "同 code 重建",
        "steps": [
            {"step_id": "drop_old", "tool": "project.delete", "title": "删除旧项目",
             "input": {"project_id": old_project.id}, "depends_on": []},
            {"step_id": "rebuild", "tool": "project.create", "title": "重建项目",
             "input": {"code": old_project.code, "name": "新项目"},
             "depends_on": ["drop_old"]},
        ],
        "clarifications": [],
    }
    task = AIWorkflowTask(
        user_id=user.id, request_text="重建项目",
        plan_json=payload, goal=payload["goal"], summary=payload["summary"],
        status="awaiting_plan_confirmation",
    )
    session.add(task)
    await session.flush()
    for item in payload["steps"]:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=item["step_id"], tool_name=item["tool"],
            input_json=item["input"], dependency_keys=item["depends_on"],
            status="awaiting_approval",
            idempotency_key=f"t:{task.id}:{item['step_id']}",
        ))
    task.proposed_plan_json = payload
    task.proposed_revision = task.revision or 1
    await session.commit()
    await session.refresh(task)

    registry = build_registry(session, user)
    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=task.revision or 1, registry=registry,
        permissions=all_allowed(),
    )
    assert confirmed.status == "awaiting_approval", (
        "同 code 删除重建不应被 project_code_taken 误杀"
    )


def _explicit_plan(payload: dict) -> AIWorkflowTask:
    task = AIWorkflowTask(
        user_id=0,  # 调用方覆盖
        request_text="显式 id", plan_json=payload,
        goal=payload["goal"], summary=payload["summary"],
        status="awaiting_plan_confirmation",
    )
    return task


async def _task_rows(
    session, user, payload: dict, *, completed: dict[str, dict],
) -> AIWorkflowTask:
    task = AIWorkflowTask(
        user_id=user.id, request_text="显式 id", plan_json=payload,
        goal=payload["goal"], summary=payload["summary"],
        status="awaiting_plan_confirmation",
    )
    session.add(task)
    await session.flush()
    for item in payload["steps"]:
        row = AIWorkflowStep(
            task_id=task.id, step_key=item["step_id"], tool_name=item["tool"],
            input_json=item["input"], dependency_keys=item["depends_on"],
            idempotency_key=f"test:{task.id}:{item['step_id']}",
        )
        if item["step_id"] in completed:
            row.status = "completed"
            row.output_json = completed[item["step_id"]]
        else:
            row.status = "awaiting_approval"
        session.add(row)
    task.proposed_plan_json = payload
    task.proposed_revision = task.revision or 1
    await session.commit()
    await session.refresh(task)
    return task


async def test_confirm_preflight_does_not_cross_api_project_namespaces(session):
    """审计 P1-3：exclude 集合把 project id 与 api id 混在一个 set 里，
    删除 project id=N 会顺带排除 Api.id=N 的路径冲突检查，静默放行
    一条执行时才会撞唯一键的计划。"""
    from app.models.api import Api

    user = await _user(session, "replan-ns")
    deleted_project = Project(
        id=900, code=f"zz-ns-del-{uuid.uuid4().hex[:6]}",
        name="将被删项目", owner_id=user.id,
    )
    host_project = Project(
        id=901, code=f"zz-ns-host-{uuid.uuid4().hex[:6]}",
        name="宿主项目", owner_id=user.id,
    )
    session.add_all([deleted_project, host_project])
    await session.commit()
    # Api.id 恰好等于被删 project 的 id：跨命名空间同值。
    existing_api = Api(
        id=900, project_id=host_project.id, method="GET", path="/ns-dup", name="撞车接口",
    )
    session.add(existing_api)
    await session.commit()

    payload = {
        "plan_version": "2", "goal": "跨命名空间", "summary": "同值不同表",
        "steps": [
            {"step_id": "drop_project", "tool": "project.delete", "title": "删项目",
             "input": {"project_id": deleted_project.id}, "depends_on": []},
            {"step_id": "new_api", "tool": "api.create", "title": "新接口",
             "input": {"method": "GET", "path": "/ns-dup", "name": "新接口",
                        "project_id": host_project.id},
             "depends_on": []},
        ],
        "clarifications": [],
    }
    task = await _task_rows(session, user, payload, completed={})
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await confirm_replan(
            session, task_id=task.id, user_id=user.id,
            revision=task.revision or 1, registry=registry,
            permissions=all_allowed(),
        )
    assert exc.value.code == "replan_invalid", (
        "Api.id=N 不能被 project 删除目标的同值 id 排除"
    )


async def test_confirm_rebuild_requires_matching_method_and_path(session):
    """审计 P1-4：同项目、依赖删除步骤但方法/路径不同的 create 不是重建，
    不得把下游 $ref 静默改指过去（执行时会指向错误的接口）。"""
    from app.models.api import Api

    user = await _user(session, "replan-path")
    project = Project(
        code=f"zz-path-{uuid.uuid4().hex[:8]}", name="P", owner_id=user.id,
    )
    session.add(project)
    await session.flush()
    old_api = Api(project_id=project.id, method="GET", path="/old", name="旧接口")
    session.add(old_api)
    await session.commit()

    payload = _delete_rebuild_payload(
        api_id=old_api.id, project_id=project.id, with_rebuild=False,
    )
    payload["steps"].append({
        "step_id": "create_other", "tool": "api.create", "title": "不同路径",
        "input": {"method": "GET", "path": "/other", "name": "别的",
                   "project_id": project.id},
        "depends_on": ["drop_old"],
    })
    task = await _task_rows(
        session, user, payload,
        completed={"make_api": {
            "id": old_api.id, "project_id": project.id,
            "method": "GET", "path": "/old", "name": "旧",
        }},
    )
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await confirm_replan(
            session, task_id=task.id, user_id=user.id,
            revision=task.revision or 1, registry=registry,
            permissions=all_allowed(),
        )
    assert exc.value.code == "replan_invalid", (
        "GET /other 不是 GET /old 的重建，下游引用不能改指过去"
    )


async def test_confirm_does_not_rewrite_delete_step_own_ref(session):
    """审计 P1-2：删除步骤的 api_id 用 $ref 指向旧产物时，重写不得把
    删除步骤自己改成依赖重建步骤（成环 → TaskPlan 校验 500）。"""
    from app.models.api import Api

    user = await _user(session, "replan-delref")
    project = Project(
        code=f"zz-dr-{uuid.uuid4().hex[:8]}", name="P", owner_id=user.id,
    )
    session.add(project)
    await session.flush()
    old_api = Api(project_id=project.id, method="GET", path="/old", name="旧接口")
    session.add(old_api)
    await session.commit()

    payload = _delete_rebuild_payload(
        api_id=old_api.id, project_id=project.id,
    )
    # 删除步骤不再用字面 id，而是引用已完成步骤的输出（合法的补偿形态）。
    for item in payload["steps"]:
        if item["step_id"] == "drop_old":
            item["input"] = {
                "api_id": {"$ref": "step_output", "step_id": "make_api", "path": "/id"},
            }
            # 契约要求：引用产出步骤就必须声明依赖（make_api 已完成）。
            item["depends_on"] = ["make_api"]
    task = await _task_rows(
        session, user, payload,
        completed={"make_api": {
            "id": old_api.id, "project_id": project.id,
            "method": "GET", "path": "/old", "name": "旧",
        }},
    )
    registry = build_registry(session, user)

    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=task.revision or 1, registry=registry,
        permissions=all_allowed(),
    )
    steps = {i["step_id"]: i for i in confirmed.plan_json["steps"]}
    assert steps["drop_old"]["input"]["api_id"]["step_id"] == "make_api", (
        "删除步骤自己的引用是删除目标，不得被改写成重建步骤"
    )
    assert steps["make_example"]["input"]["api_id"]["step_id"] == "rebuild_api"
    assert "rebuild_api" not in steps["drop_old"]["depends_on"]


def test_dangling_check_matches_ref_kind_not_raw_value():
    """审计 P2：按值判类型会双向出错——project 引用值恰好等于被删 api id
    时误杀合法计划；同时 api 引用必须仍被认出。"""
    from types import SimpleNamespace

    from app.services.ai_assistant.v2.replan import (
        _DeleteTarget, _pending_refs_to_deleted_entities,
    )

    plan = TaskPlan.model_validate({
        "plan_version": "2", "goal": "类型", "summary": "类型",
        "steps": [
            {"step_id": "make_api", "tool": "api.create", "title": "接口",
             "input": {"method": "GET", "path": "/k", "name": "K",
                        "project_id": 7}, "depends_on": []},
            {"step_id": "drop_api_7", "tool": "api.delete", "title": "删接口 7",
             "input": {"api_id": 7}, "depends_on": []},
            {"step_id": "drop_api_5", "tool": "api.delete", "title": "删接口 5",
             "input": {"api_id": 5}, "depends_on": []},
            {"step_id": "make_api2", "tool": "api.create", "title": "接口二",
             "input": {"method": "GET", "path": "/k2", "name": "K2",
                        "project_id": {"$ref": "step_output",
                                        "step_id": "make_api", "path": "/project_id"}},
             "depends_on": ["make_api"]},
            {"step_id": "make_example", "tool": "api_example.create", "title": "模板",
             "input": {"api_id": {"$ref": "step_output",
                                   "step_id": "make_api", "path": "/id"},
                        "name": "E", "response_format": "json",
                        "response_body": "{}"},
             "depends_on": ["make_api"]},
        ],
        "clarifications": [],
    })
    completed = {
        "make_api": SimpleNamespace(
            step_key="make_api", tool_name="api.create",
            output_json={"id": 5, "project_id": 7, "method": "GET",
                         "path": "/k", "name": "K"},
        ),
    }
    api_targets = [
        _DeleteTarget(delete_step="drop_api_7", kind="api", entity=7),
        _DeleteTarget(delete_step="drop_api_5", kind="api", entity=5),
    ]
    found = _pending_refs_to_deleted_entities(plan, completed, api_targets, [])
    assert found == [("make_example", "make_api")], (
        "project_id=7 引用的是 Project（不得误判），api /id=5 才是 dangling"
    )


async def test_db_preflight_excludes_only_within_namespace(session):
    """审计 P1-3 直测：传入 project 排除集不得压制 api 冲突检查。

    两个排除集合按表分开；合并成一个 set[int] 时，Api.id == 被删
    Project.id 的行会被静默放行（执行期才撞唯一键）。
    """
    from app.models.api import Api
    from app.services.ai_assistant.v2.replan import _db_preflight

    user = await _user(session, "replan-ns-unit")
    host_project = Project(
        id=901, code=f"zz-nsu-{uuid.uuid4().hex[:6]}",
        name="宿主", owner_id=user.id,
    )
    session.add(host_project)
    await session.commit()
    session.add(Api(
        id=900, project_id=host_project.id, method="GET",
        path="/ns-dup", name="撞车接口",
    ))
    await session.commit()

    plan = TaskPlan.model_validate({
        "plan_version": "2", "goal": "命名空间", "summary": "命名空间",
        "steps": [{
            "step_id": "new_api", "tool": "api.create", "title": "新接口",
            "input": {"method": "GET", "path": "/ns-dup", "name": "新接口",
                       "project_id": host_project.id},
            "depends_on": [],
        }],
        "clarifications": [],
    })
    issues = await _db_preflight(
        session, plan, outputs={}, user_id=user.id,
        exclude_api_ids=set(), exclude_project_ids={900},
    )
    assert [(i.step_id, i.code) for i in issues] == [("new_api", "api_path_taken")], (
        "project 排除集不能压制 Api.id=900 的冲突"
    )


# ---------------------------------------------------------------------------
# apply_mode 规范化：replan / 计划编辑复用初始 /v2/plan 的同一判据
# ---------------------------------------------------------------------------


def _bank_op_plan(project_id: int, datasource_id: int) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "新建数据银行查询",
        "summary": "新建一条只读查询",
        "steps": [{
            "step_id": "create_op",
            "tool": "bank_operation.create",
            "title": "新建查询",
            "preview": "查询用户",
            "input": {
                "project_id": project_id,
                "name": "查用户",
                "datasource_id": datasource_id,
                "sql_text": "SELECT id FROM users LIMIT 1",
            },
            "depends_on": [],
        }],
    })


def _bank_op_ref_plan(
    project_id: int, datasource_id: int, api_id: int,
) -> TaskPlan:
    """create 步骤被下游 $ref 依赖：即使页面是 bank_op 也不能 prefill。"""
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "新建查询并挂前置步骤",
        "summary": "先建查询，再挂到模板",
        "steps": [
            {
                "step_id": "create_op",
                "tool": "bank_operation.create",
                "title": "新建查询",
                "preview": "查询用户",
                "input": {
                    "project_id": project_id,
                    "name": "查用户",
                    "datasource_id": datasource_id,
                    "sql_text": "SELECT id FROM users LIMIT 1",
                },
                "depends_on": [],
            },
            {
                "step_id": "attach_steps",
                "tool": "api_steps.update",
                "title": "挂前置步骤",
                "preview": "把查询挂到模板前置步骤",
                "input": {
                    "project_id": project_id,
                    "api_id": api_id,
                    "op_ids": [{
                        "$ref": "step_output",
                        "step_id": "create_op",
                        "path": "/id",
                    }],
                },
                "depends_on": ["create_op"],
            },
        ],
    })


async def _bank_op_targets(session, user):
    suffix = uuid.uuid4().hex[:8]
    project = Project(code=f"rp-{suffix}", name="rp", owner_id=user.id)
    session.add(project)
    await session.flush()
    ds = DataSource(
        project_id=project.id, name=f"ds-{suffix}", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="reader", password_enc="enc",
    )
    api = Api(
        project_id=project.id, method="GET", path=f"/rp-{suffix}", name="ping",
    )
    session.add_all([ds, api])
    await session.flush()
    return project, ds, api


def _bank_op_context(project_id: int) -> dict:
    return {"_page_state": {
        "page_kind": "bank_op",
        "project_id": project_id,
        "api_id": None,
        "example_id": None,
        "operation_id": None,
        "datasource_id": None,
        "readonly": False,
    }}


async def test_replan_normalizes_bank_op_prefill_from_task_page_state(
    session, monkeypatch,
):
    """page_state=bank_op 时，replan 生成的新步骤必须走 prefill。"""
    user = await _user(session, "replan-prefill")
    project, ds, _ = await _bank_op_targets(session, user)
    plan = _bank_op_plan(project.id, ds.id)
    task = await create_task(
        session, user_id=user.id, conversation_id=None,
        project_id=project.id, plan=plan, request_text="建查询",
        context=_bank_op_context(project.id),
    )
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_op", feedback="查询改成用户",
    )
    monkeypatch.setattr(
        replan_service, "_call_llm",
        _fake_llm(plan.model_dump_json(by_alias=True)),
    )

    applied = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="prefill-worker",
        settings=None, registry=build_registry(session, user),
        permissions=all_allowed(),
    )

    assert applied.status == "awaiting_approval"
    step = await _step(session, task.id, "create_op")
    assert step.input_json["apply_mode"] == "prefill"


async def test_replan_keeps_bank_op_direct_when_downstream_ref(
    session, monkeypatch,
):
    """被下游 $ref 依赖时，即便页面是 bank_op 也必须 direct。"""
    user = await _user(session, "replan-prefill-ref")
    project, ds, api = await _bank_op_targets(session, user)
    plan = _bank_op_ref_plan(project.id, ds.id, api.id)
    task = await create_task(
        session, user_id=user.id, conversation_id=None,
        project_id=project.id, plan=plan, request_text="建查询并挂载",
        context=_bank_op_context(project.id),
    )
    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="create_op", feedback="查询改成用户，挂载跟着改",
    )
    monkeypatch.setattr(
        replan_service, "_call_llm",
        _fake_llm(plan.model_dump_json(by_alias=True)),
    )

    proposed = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="prefill-ref-worker",
        settings=None, registry=build_registry(session, user),
        permissions=all_allowed(),
    )

    assert proposed.status == "awaiting_plan_confirmation"
    create_step = next(
        item for item in proposed.proposed_plan_json["steps"]
        if item["step_id"] == "create_op"
    )
    assert create_step["input"]["apply_mode"] == "direct"


async def test_replace_plan_normalizes_bank_op_prefill_from_task_context(
    session,
):
    """计划编辑（PUT /plan）落库前也复用同一份规范化。"""
    user = await _user(session, "plan-edit-prefill")
    project, ds, _ = await _bank_op_targets(session, user)
    task = await create_task(
        session, user_id=user.id, conversation_id=None,
        project_id=project.id, plan=_single_plan(), request_text="测试",
        context=_bank_op_context(project.id),
    )

    await replace_plan(
        session, task_id=task.id, user_id=user.id,
        plan=_bank_op_plan(project.id, ds.id),
    )

    step = await _step(session, task.id, "create_op")
    assert step.input_json["apply_mode"] == "prefill"


def _mixed_plan_with_completed_bank_op(
    project_id: int, datasource_id: int,
) -> TaskPlan:
    suffix = uuid.uuid4().hex[:8]
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "先建查询再建项目",
        "summary": "已完成查询，重排剩余步骤",
        "steps": [
            {
                "step_id": "done_op",
                "tool": "bank_operation.create",
                "title": "新建查询",
                "preview": "查询用户",
                "input": {
                    "project_id": project_id,
                    "name": "已完成的查询",
                    "datasource_id": datasource_id,
                    "sql_text": "SELECT id FROM users LIMIT 1",
                },
                "depends_on": [],
            },
            {
                "step_id": "rename_project",
                "tool": "project.create",
                "title": "创建项目",
                "input": {"code": f"zz-{suffix}", "name": "A"},
                "depends_on": [],
            },
            {
                "step_id": "add_api",
                "tool": "api.create",
                "title": "创建接口",
                "input": {
                    "project_id": {
                        "$ref": "step_output",
                        "step_id": "rename_project",
                        "path": "/id",
                    },
                    "method": "GET",
                    "path": f"/x-{suffix}",
                    "name": "ping",
                },
                "depends_on": ["rename_project"],
            },
        ],
    })


async def test_confirm_keeps_completed_bank_op_step_byte_identical(
    session, monkeypatch,
):
    """已完成 bank op 步骤不能被规范化补 apply_mode（否则确认判为改动）。"""
    user = await _user(session, "replan-completed-bank-op")
    project, ds, _ = await _bank_op_targets(session, user)
    plan = _mixed_plan_with_completed_bank_op(project.id, ds.id)
    task = await create_task(
        session, user_id=user.id, conversation_id=None,
        project_id=project.id, plan=plan, request_text="测试",
        context=_bank_op_context(project.id),
    )
    done = await _step(session, task.id, "done_op")
    done.status = "completed"
    done.output_json = {"id": 9001, "project_id": project.id}
    done.attempts = 1
    done.approval_digest = "old-digest"
    await session.commit()

    await reject_step(
        session, task_id=task.id, user_id=user.id,
        step_key="rename_project", feedback="项目改名，接口跟着确认",
    )
    monkeypatch.setattr(
        replan_service, "_call_llm",
        _fake_llm(plan.model_dump_json(by_alias=True)),
    )
    registry = build_registry(session, user)
    proposed = await run_replan(
        session, task_id=task.id, user_id=user.id, worker_id="skip-worker",
        settings=None, registry=registry, permissions=all_allowed(),
    )
    assert proposed.status == "awaiting_plan_confirmation"
    proposed_done = next(
        item for item in proposed.proposed_plan_json["steps"]
        if item["step_id"] == "done_op"
    )
    assert "apply_mode" not in proposed_done["input"]

    confirmed = await confirm_replan(
        session, task_id=task.id, user_id=user.id,
        revision=proposed.revision, registry=registry,
        permissions=all_allowed(),
    )
    assert confirmed.status == "awaiting_approval"
    done_after = await _step(session, confirmed.id, "done_op")
    assert done_after.status == "completed"
    assert done_after.output_json == {"id": 9001, "project_id": project.id}
    assert "apply_mode" not in done_after.input_json
