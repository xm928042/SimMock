"""PATCH 步骤输入：partial merge、完整校验、审批重置。

用户裁决（2026-11-07）：审批卡不再编辑整份计划 JSON，而是按步骤业务字段
修改。本文件钉住后端的写入口径：

- 只接受该工具表单声明的字段（input model 是唯一白名单）；
- 与现有 input 做 partial merge，未提交字段不能丢；
- 合并后必须用完整 input model 校验（类型/正则/跨字段）；
- 保存即作废旧审批（digest/approved_at 清空），步骤回到 awaiting_approval；
- 大正文（response_body）在 plan_json 里是截断摘要，PATCH 前必须从
  body_text 还原，否则改个名字就会把 1MB 模板截成 2k；
- revision 不匹配拒绝（乐观并发）。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import (
    UserAIPermissions,
    set_permissions,
)
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    approve_step,
    create_task,
    execute_next_step,
    preflight_step_refs,
    step_digest,
    update_step_input,
)


def _plan(
    *, tool: str = "project.create",
    input: dict | None = None,
    clarifications: list[dict] | None = None,
) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建测试项目",
        "summary": "创建一个测试项目",
        "steps": [{
            "step_id": "create_project",
            "tool": tool,
            "title": "创建项目",
            "input": input if input is not None else {"code": "abc", "name": "ABC"},
            "depends_on": [],
        }],
        "clarifications": clarifications or [],
    })


async def _user(session, username: str = "plan-edit-user") -> User:
    user = User(username=username, password_hash="x", is_admin=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _create(session, user: User, **kwargs) -> object:
    return await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(**kwargs), request_text="创建项目",
    )


async def _step(session, task_id: int, key: str = "create_project") -> AIWorkflowStep:
    return (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == key,
        )
    )).scalar_one()


async def test_patch_resets_approval_and_bumps_revision(session):
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)
    step = await _step(session, task.id)
    await approve_step(
        session, task_id=task.id, step_key="create_project",
        user_id=user.id, digest=step_digest(task, step),
    )

    original_revision = task.revision
    updated = await update_step_input(
        session, task_id=task.id, user_id=user.id, step_key="create_project",
        patch={"name": "新项目名", "description": "新描述"},
        revision=original_revision, registry=registry,
    )

    assert updated.revision == original_revision + 1
    patched = await _step(session, task.id)
    assert patched.approval_digest is None
    assert patched.approved_at is None
    assert patched.status == "awaiting_approval"
    # partial merge：没提交的 code 还在，提交的字段生效。
    assert patched.input_json["name"] == "新项目名"
    assert patched.input_json["code"] == "abc"
    assert patched.input_json["description"] == "新描述"
    # plan_json 与 input_json 同步（任务卡与重排都读 plan_json）。
    plan_input = updated.plan_json["steps"][0]["input"]
    assert plan_input["name"] == "新项目名"
    assert plan_input["code"] == "abc"


async def test_patch_rejects_field_outside_editable_fields(session):
    user = await _user(session)
    task = await _create(
        session, user, tool="api.create",
        input={"project_id": 1, "method": "GET", "path": "/hello"},
    )
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await update_step_input(
            session, task_id=task.id, user_id=user.id, step_key="create_project",
            patch={"is_public": True}, revision=task.revision, registry=registry,
        )
    assert exc.value.code == "field_not_editable"


async def test_patch_rejects_invalid_value(session):
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await update_step_input(
            session, task_id=task.id, user_id=user.id, step_key="create_project",
            patch={"code": "no"}, revision=task.revision, registry=registry,
        )
    assert exc.value.code == "invalid_step_input"


async def test_patch_rejects_stale_revision(session):
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await update_step_input(
            session, task_id=task.id, user_id=user.id, step_key="create_project",
            patch={"name": "改名"}, revision=task.revision + 3, registry=registry,
        )
    assert exc.value.code == "revision_conflict"


async def test_blocked_task_can_save_single_step(session):
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)
    step = await _step(session, task.id)
    step.status = "blocked"
    step.error_code = "project_code_exists"
    task.status = "blocked"
    await session.commit()

    original_revision = task.revision
    updated = await update_step_input(
        session, task_id=task.id, user_id=user.id, step_key="create_project",
        patch={"name": "改名后的项目"}, revision=original_revision, registry=registry,
    )

    patched = await _step(session, task.id)
    assert patched.status == "awaiting_approval"
    assert patched.error_code is None
    assert updated.revision == original_revision + 1


async def test_patch_allowed_while_needs_clarification(session):
    """2026-11-07 裁决：等补充信息的任务也能改步骤输入。

    用户裁决的体验是「修改」按钮在 needs_clarification 下同样可用：
    保存走既有 PATCH 链（review 重跑会把无效 plan 打回 blocked），
    但批准/执行仍被 needs_input 检查拦住——回答问题才是执行前提。
    """
    user = await _user(session)
    task = await _create(
        session, user,
        clarifications=[{
            "key": "project.code", "prompt": "项目编码是什么？", "required": True,
            "step_id": "create_project", "field_path": "input.code",
        }],
    )
    registry = build_registry(session, user)

    updated = await update_step_input(
        session, task_id=task.id, user_id=user.id, step_key="create_project",
        patch={"name": "改名"}, revision=task.revision, registry=registry,
    )

    # 保存生效且状态不被改写：任务仍停在 needs_clarification 等回答，
    # 不能被 _apply_step_patch 抬回 awaiting_approval。
    patched = await _step(session, task.id)
    assert patched.input_json["name"] == "改名"
    assert updated.status == "needs_clarification"
    assert patched.approval_digest is None


async def test_patch_preserves_truncated_body(session):
    """plan_json 只存 2000 字符摘要；改其他字段不能把完整正文截掉。"""
    big_body = '{"data": "' + ("x" * 5000) + '"}'
    user = await _user(session)
    task = await _create(
        session, user, tool="api_example.create",
        input={"api_id": 1, "name": "默认响应", "response_body": big_body},
    )
    registry = build_registry(session, user)
    step = await _step(session, task.id)
    assert step.body_text == big_body
    assert len(step.input_json["response_body"]) < len(big_body)

    await update_step_input(
        session, task_id=task.id, user_id=user.id, step_key="create_project",
        patch={"name": "改名后的响应"}, revision=task.revision, registry=registry,
    )

    patched = await _step(session, task.id)
    assert patched.body_text == big_body
    assert patched.input_json["name"] == "改名后的响应"
    assert patched.input_json["response_body"] == big_body[:2000]


async def test_patch_route_returns_updated_task(session):
    user = await _user(session)
    task = await _create(session, user)
    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.patch(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/create_project/input",
            headers=headers,
            json={"input": {"name": "路由改名"}, "revision": task.revision},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["revision"] == task.revision + 1
    assert body["steps"][0]["input"]["name"] == "路由改名"
    assert body["steps"][0]["approval_digest"]


async def test_patch_route_hides_foreign_task(session):
    owner = await _user(session, "plan-edit-owner")
    stranger = await _user(session, "plan-edit-stranger")
    task = await _create(session, owner)
    headers = {"Authorization": f"Bearer {create_access_token(stranger.username)}"}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.patch(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/create_project/input",
            headers=headers,
            json={"input": {"name": "越权改名"}, "revision": task.revision},
        )

    assert response.status_code == 404, response.text


async def test_old_digest_rejected_after_patch(session):
    """PATCH 递增 revision；按旧快照算出的 digest 必须失效。"""
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)
    step = await _step(session, task.id)
    old_digest = step_digest(task, step)

    await update_step_input(
        session, task_id=task.id, user_id=user.id, step_key="create_project",
        patch={"name": "新项目名"}, revision=task.revision, registry=registry,
    )
    with pytest.raises(WorkflowError) as exc:
        await approve_step(
            session, task_id=task.id, step_key="create_project",
            user_id=user.id, digest=old_digest, registry=registry,
        )
    assert exc.value.code == "approval_digest_mismatch"


async def test_dependency_change_invalidates_digest(session):
    """digest 绑定 depends_on + plan_version：只改依赖关系也必须失效。"""
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)
    step = await _step(session, task.id)
    old_digest = step_digest(task, step)

    task.plan_version = (task.plan_version or 1) + 1
    step.dependency_keys = ["upstream_step"]
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await approve_step(
            session, task_id=task.id, step_key="create_project",
            user_id=user.id, digest=old_digest, registry=registry,
        )
    assert exc.value.code == "approval_digest_mismatch"


async def test_approve_with_patch_is_atomic(session):
    """未保存的表单改动随批准一起提交：落库、递增 revision、置 pending 一次完成。"""
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)
    original_revision = task.revision

    await approve_step(
        session, task_id=task.id, step_key="create_project", user_id=user.id,
        digest=None, input_patch={"name": "批准时改名"},
        revision=original_revision, registry=registry,
    )

    patched = await _step(session, task.id)
    assert patched.input_json["name"] == "批准时改名"
    assert patched.input_json["code"] == "abc"
    assert patched.status == "pending"
    assert patched.approved_at is not None
    fresh = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
    )).scalar_one()
    assert fresh.revision == original_revision + 1
    assert fresh.plan_json["steps"][0]["input"]["name"] == "批准时改名"
    assert patched.approval_digest == step_digest(fresh, patched)


async def test_approve_without_digest_or_patch_is_rejected(session):
    user = await _user(session)
    task = await _create(session, user)
    registry = build_registry(session, user)

    with pytest.raises(WorkflowError) as exc:
        await approve_step(
            session, task_id=task.id, step_key="create_project",
            user_id=user.id, digest=None, registry=registry,
        )
    assert exc.value.code == "approval_digest_required"


def _chain_plan() -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "级联创建三个项目",
        "summary": "A -> B -> C",
        "steps": [
            {"step_id": "a", "tool": "project.create", "title": "A",
             "input": {"code": "aaa", "name": "A"}, "depends_on": []},
            {"step_id": "b", "tool": "project.create", "title": "B",
             "input": {"code": "bbb", "name": "B"}, "depends_on": ["a"]},
            {"step_id": "c", "tool": "project.create", "title": "C",
             "input": {"code": "ccc", "name": "C"}, "depends_on": ["b"]},
        ],
        "clarifications": [],
    })


async def test_upstream_change_resets_transitive_dependents(session):
    user = await _user(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_chain_plan(), request_text="级联创建",
    )
    registry = build_registry(session, user)
    steps = {step.step_key: step for step in (
        await session.execute(
            select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
        )
    ).scalars()}
    for key in ("a", "b", "c"):
        await approve_step(
            session, task_id=task.id, step_key=key, user_id=user.id,
            digest=step_digest(task, steps[key]), registry=registry,
        )

    await update_step_input(
        session, task_id=task.id, user_id=user.id, step_key="a",
        patch={"name": "A 改名"}, revision=task.revision, registry=registry,
    )

    refreshed = {step.step_key: step for step in (
        await session.execute(
            select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
        )
    ).scalars()}
    assert refreshed["a"].approval_digest is None
    assert refreshed["b"].approval_digest is None
    assert refreshed["b"].status == "awaiting_approval"
    assert refreshed["c"].approval_digest is None
    assert refreshed["c"].status == "awaiting_approval"


def _ref_plan(path: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "先建项目再建接口",
        "summary": "引用上一步的项目 id",
        "steps": [
            {"step_id": "make_project", "tool": "project.create", "title": "建项目",
             "input": {"code": "refp", "name": "Ref"}, "depends_on": []},
            {"step_id": "make_api", "tool": "api.create", "title": "建接口",
             "input": {
                 "project_id": {
                     "$ref": "step_output", "step_id": "make_project", "path": path,
                 },
                 "method": "GET", "path": "/hello",
             },
             "depends_on": ["make_project"]},
        ],
        "clarifications": [],
    })


def test_ref_path_must_exist_in_output_fields(session):
    registry = build_registry(session, object())
    good = _ref_plan("/id")
    bad = _ref_plan("/missing")
    good_task = type("T", (), {})()
    good_task.plan_json = good.model_dump(mode="json", by_alias=True)
    bad_task = type("T", (), {})()
    bad_task.plan_json = bad.model_dump(mode="json", by_alias=True)
    good_step = type("S", (), {
        "step_key": "make_api", "tool_name": "api.create",
        "status": "awaiting_approval", "input_json": good.steps[1].input,
        "body_text": None, "dependency_keys": ["make_project"],
    })()
    bad_step = type("S", (), {
        "step_key": "make_api", "tool_name": "api.create",
        "status": "awaiting_approval", "input_json": bad.steps[1].input,
        "body_text": None, "dependency_keys": ["make_project"],
    })()

    assert preflight_step_refs(good_task, [good_step], registry) == []
    issues = preflight_step_refs(bad_task, [bad_step], registry)
    assert [issue.code for issue in issues] == ["step_ref_field_missing"]


def _wrong_entity_plan() -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "建项目、接口与上游模板",
        "summary": "把项目 id 误绑成 upstream_api_id",
        "steps": [
            {"step_id": "make_project", "tool": "project.create", "title": "建项目",
             "input": {"code": "wrongent", "name": "Wrong"}, "depends_on": []},
            {"step_id": "make_api", "tool": "api.create", "title": "建接口",
             "input": {
                 "project_id": {
                     "$ref": "step_output", "step_id": "make_project", "path": "/id",
                 },
                 "method": "GET", "path": "/new",
             }, "depends_on": ["make_project"]},
            {"step_id": "make_example", "tool": "api_example.create", "title": "建模板",
             "input": {
                 "api_id": {
                     "$ref": "step_output", "step_id": "make_api", "path": "/id",
                 },
                 "upstream_api_id": {
                     "$ref": "step_output", "step_id": "make_project", "path": "/id",
                 },
                 "upstream_response_field": "username",
                 "response_format": "html",
                 "response_body": (
                     "<p>${default(upstream.api[__step_output__:make_project:/id]"
                     ".body.username, '访客')}</p>"
                 ),
             }, "depends_on": ["make_project", "make_api"]},
        ],
        "clarifications": [],
    })


async def test_preflight_rejects_api_ref_from_non_api_step(session):
    registry = build_registry(session, object())
    plan = _wrong_entity_plan()
    task = type("T", (), {})()
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    step = type("S", (), {
        "step_key": "make_example", "tool_name": "api_example.create",
        "status": "awaiting_approval", "input_json": plan.steps[2].input,
        "body_text": None, "dependency_keys": ["make_project", "make_api"],
    })()
    issues = preflight_step_refs(task, [step], registry)
    assert "step_ref_wrong_entity" in [issue.code for issue in issues]


async def test_execute_blocks_on_invalid_ref(session):
    user = await _user(session)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_ref_plan("/missing"), request_text="建项目再建接口",
    )
    registry = build_registry(session, user)
    steps = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().all()
    for step in steps:
        await approve_step(
            session, task_id=task.id, step_key=step.step_key,
            user_id=user.id, digest=step_digest(task, step), registry=registry,
        )

    async def _allow(*_args) -> None:
        return None

    blocked = await execute_next_step(
        session, task_id=task.id, user_id=user.id, worker_id="test-worker",
        registry=registry, authorize=_allow,
        permissions=UserAIPermissions(True, True, True, True),
    )

    assert blocked.status == "blocked"
    refreshed = {step.step_key: step for step in (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars()}
    assert refreshed["make_api"].status == "blocked"
    assert refreshed["make_api"].error_code == "step_ref_field_missing"
    # 预解析先于选步：上游步骤没有被误执行。
    assert refreshed["make_project"].status == "pending"


def task_allowed_actions(task) -> frozenset:
    from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS

    return ALLOWED_ACTIONS.get(task.status, frozenset())



# ---------------------------------------------------------------------------
# 第二路对抗审计（2026-11-07）P1-4：review 拦截不得无差别封锁，
# 问题清空后必须恢复。
#

def _two_step_plan() -> TaskPlan:
    """用不合法 JSON 正文制造真实 blocking issue，PATCH 只改正文即可修好。"""
    return TaskPlan.model_validate({
        "plan_version": "2", "goal": "两步", "summary": "两步计划",
        "steps": [
            {"step_id": "make_project", "tool": "project.create", "title": "项目",
             "input": {"code": "ok-proj", "name": "好的"},
             "depends_on": []},
            {"step_id": "make_example", "tool": "api_example.create", "title": "模板",
             "input": {
                 "api_id": {"$ref": "step_output", "step_id": "make_api", "path": "/id"},
                 "name": "登录页", "response_format": "json",
                 "response_body": "<html></html>",
             },
             "depends_on": ["make_api"]},
            {"step_id": "make_api", "tool": "api.create", "title": "接口",
             "input": {"method": "GET", "path": "/x", "name": "X",
                        "project_id": {"$ref": "step_output",
                                        "step_id": "make_project", "path": "/id"}},
             "depends_on": ["make_project"]},
        ],
        "clarifications": [],
    })


def _blocking_review_for_example() -> object:
    from types import SimpleNamespace

    def issue(step_id: str, code: str, message: str):
        return SimpleNamespace(
            step_id=step_id, code=code, message=message, detail=message,
            path=("input",), severity="error", full_message=message,
        )

    review = SimpleNamespace(
        blocking_errors=[issue(
            "make_example", "invalid_input",
            "JSON response templates must contain valid JSON text",
        )],
        issues=[],
        approvals=[],
    )
    return review


async def test_review_recovery_restores_unrelated_blocked_steps(session):
    """P1-4：review 拦截时无自身问题的步骤允许连带 blocked，但 issue 清空
    后必须恢复 awaiting_approval，不能永远卡在 blocked_by_plan_validation。"""
    from app.routers.ai_assistant import (
        _mark_task_blocked_by_review, _recover_review_blocked_steps,
    )
    from app.services.ai_assistant.v2.tools import build_registry

    user = await _user(session)
    task = await _create(session, user, tool="project.create")
    # 手工摆出三步计划 + step 行。
    plan = _two_step_plan()
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    task.status = "blocked"
    await session.flush()
    from app.models.ai_workflow import AIWorkflowStep
    for item in plan.steps:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=item.step_id, tool_name=item.tool,
            input_json=item.input, dependency_keys=item.depends_on,
            status="blocked", idempotency_key=f"t:{task.id}:{item.step_id}",
        ))
    await session.commit()

    # 先按现状封锁（连带 make_project / make_api 无自身问题也 blocked）。
    review = _blocking_review_for_example()
    await _mark_task_blocked_by_review(session, task, review)

    rows = {s.step_key: s for s in (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id),
    )).scalars().all()}
    assert rows["make_example"].status == "blocked"
    assert rows["make_project"].error_detail.get("code") == "blocked_by_plan_validation"

    # 用户修好了唯一有问题的步骤（PATCH 路径会同步 plan_json 与 step 行）
    # → review 通过 → 其余步骤必须恢复。
    fixed_input = {
        "api_id": {"$ref": "step_output", "step_id": "make_api", "path": "/id"},
        "name": "登录页", "response_format": "json", "response_body": "{}",
    }
    example = await _step(session, task.id, "make_example")
    example.input_json = fixed_input
    task.plan_json["steps"] = [
        {**item, "input": fixed_input} if item["step_id"] == "make_example" else item
        for item in task.plan_json["steps"]
    ]
    await session.commit()
    registry = build_registry(session, user)
    clean_review = registry.review(TaskPlan.model_validate(task.plan_json))
    assert not clean_review.blocking_errors
    recovered = await _recover_review_blocked_steps(session, task, clean_review)
    assert recovered >= 1

    rows = {s.step_key: s for s in (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id),
    )).scalars().all()}
    assert rows["make_project"].status == "awaiting_approval", (
        "无自身问题的连带封锁步骤必须恢复"
    )
    assert rows["make_api"].status == "awaiting_approval"
    assert rows["make_project"].error_detail is None
    assert task.status == "awaiting_approval"


async def test_review_recovery_keeps_step_with_own_issue_blocked(session):
    """P1-4 反向：仍有自身 issue 的步骤必须保持 blocked，不得误恢复。"""
    from app.routers.ai_assistant import (
        _mark_task_blocked_by_review, _recover_review_blocked_steps,
    )
    from app.services.ai_assistant.v2.tools import build_registry

    user = await _user(session)
    task = await _create(session, user, tool="project.create")
    plan = _two_step_plan()
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    task.status = "blocked"
    await session.flush()
    from app.models.ai_workflow import AIWorkflowStep
    for item in plan.steps:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=item.step_id, tool_name=item.tool,
            input_json=item.input, dependency_keys=item.depends_on,
            status="blocked", idempotency_key=f"t:{task.id}:{item.step_id}",
        ))
    await session.commit()

    review = _blocking_review_for_example()
    await _mark_task_blocked_by_review(session, task, review)

    # 什么都不修 → review 仍报同一问题 → 只有无关步骤恢复、自己保持 blocked。
    registry = build_registry(session, user)
    dirty_review = registry.review(TaskPlan.model_validate(task.plan_json))
    assert any(i.step_id == "make_example" for i in dirty_review.blocking_errors)
    await _recover_review_blocked_steps(session, task, dirty_review)

    rows = {s.step_key: s for s in (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id),
    )).scalars().all()}
    assert rows["make_example"].status == "blocked"
    assert rows["make_project"].status == "awaiting_approval"
    assert rows["make_api"].status == "awaiting_approval"
    # 任务整体保持 blocked：目标步骤自身仍被 review 点名，approve/run
    # 必须继续被拦（blocked 矩阵只放 edit/retry/reject/cancel）。
    assert task.status == "blocked"
    assert "approve" not in task_allowed_actions(task)


async def test_patch_route_recovers_unrelated_blocked_steps(session):
    """P1-4 路由层：PATCH 保存一个步骤后整份 review 通过，此前被连带
    封锁的其他步骤必须在同一次响应里恢复（不只 service 函数可复现）。"""
    from app.models.ai_workflow import AIWorkflowStep

    user = await _user(session)
    task = await _create(session, user, tool="project.create")
    plan = _two_step_plan()
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    task.status = "blocked"
    await session.flush()
    for item in plan.steps:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=item.step_id, tool_name=item.tool,
            input_json=item.input, dependency_keys=item.depends_on,
            status="blocked", idempotency_key=f"t:{task.id}:{item.step_id}",
        ))
    await session.commit()

    from app.routers.ai_assistant import _mark_task_blocked_by_review

    review = _blocking_review_for_example()
    await _mark_task_blocked_by_review(session, task, review)

    # 用户修好 make_example：PATCH 表单白名单内的字段（api_id 是引用键，
    # 不在白名单），response_body 改成合法 JSON 后消除自身 issue；review 应通过，
    # make_project/make_api 在同一次响应里回到 awaiting_approval。
    fixed_input = {"response_format": "json", "response_body": "{}"}
    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.patch(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/make_example/input",
            headers=headers,
            json={"input": fixed_input, "revision": task.revision},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    steps = {s["step_key"]: s for s in body["steps"]}
    assert steps["make_project"]["status"] == "awaiting_approval", (
        "PATCH 路由必须触发连带封锁恢复"
    )
    assert steps["make_api"]["status"] == "awaiting_approval"
    assert body["status"] == "awaiting_approval"



async def test_review_blocking_does_not_demote_terminal_steps(session):
    """P3-6：review 封锁不得把已完成/执行中/已取消的步骤降级。

    ``_mark_task_blocked_by_review`` 无条件把每个 step 置 blocked，而
    ``_recover_review_blocked_steps`` 会把无自身 issue 的步骤恢复成
    awaiting_approval——completed 步骤因此会「复活」并被再次执行，
    cancelled 步骤也会重新冒出来。终态步骤必须原样保留。
    """
    from app.routers.ai_assistant import _mark_task_blocked_by_review

    user = await _user(session)
    task = await _create(session, user, tool="project.create")
    plan = _two_step_plan()
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    task.status = "awaiting_approval"
    await session.flush()
    from app.models.ai_workflow import AIWorkflowStep
    statuses = {
        "make_project": "completed",
        "make_api": "running",
        "make_example": "cancelled",
    }
    for item in plan.steps:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=item.step_id, tool_name=item.tool,
            input_json=item.input, dependency_keys=item.depends_on,
            status=statuses[item.step_id],
            idempotency_key=f"t:{task.id}:{item.step_id}",
        ))
    await session.commit()

    await _mark_task_blocked_by_review(session, task, _blocking_review_for_example())

    rows = {s.step_key: s for s in (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id),
    )).scalars().all()}
    assert rows["make_project"].status == "completed"
    assert rows["make_api"].status == "running"
    assert rows["make_example"].status == "cancelled"
    assert rows["make_project"].error_code is None
    assert rows["make_project"].error_detail is None
    assert task.status == "blocked"


async def test_approve_with_patch_route_recovers_blocked_steps(session):
    """P1-4 路由层（approve 分支）：approve+patch 的 review 通过路径
    也必须解除连带封锁。

    真实状态来源：run 的收尾判定先看 awaiting_approval 再看 blocked，
    所以「一步待批 + 一步运行期 blocked（如 tool_unavailable）」的任务
    状态是 awaiting_approval，approve 可达；批准后 review 通过，那个
    与本次编辑无关的 blocked 步骤必须恢复，不能停在旧错误上。

    注意：blocked 步骤刻意与被批准步骤无依赖关系——依赖链会被
    ``reset_dependents`` 直接恢复，绕开本用例要保护的 recovery 调用。
    """
    user = await _user(session)
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    task = await _create(session, user, tool="project.create")
    plan = TaskPlan.model_validate({
        "plan_version": "2", "goal": "三步", "summary": "三步计划",
        "steps": [
            {"step_id": "make_project", "tool": "project.create", "title": "项目",
             "input": {"code": "ok-proj", "name": "好的"}, "depends_on": []},
            {"step_id": "make_api", "tool": "api.create", "title": "接口",
             "input": {"method": "GET", "path": "/x", "name": "X",
                        "project_id": {"$ref": "step_output",
                                        "step_id": "make_project", "path": "/id"}},
             "depends_on": ["make_project"]},
            {"step_id": "make_project2", "tool": "project.create", "title": "另一个项目",
             "input": {"code": "ok-proj2", "name": "第二个"}, "depends_on": []},
        ],
        "clarifications": [],
    })
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    task.status = "awaiting_approval"
    await session.flush()
    # _create 的默认计划行不是本用例的三步计划，删掉以免污染恢复计数。
    await session.execute(
        AIWorkflowStep.__table__.delete().where(
            AIWorkflowStep.task_id == task.id,
            AIWorkflowStep.step_key == "create_project",
        )
    )
    statuses = {
        "make_project": "completed",
        "make_api": "awaiting_approval",
        "make_project2": "blocked",
    }
    for item in plan.steps:
        row = AIWorkflowStep(
            task_id=task.id, step_key=item.step_id, tool_name=item.tool,
            input_json=item.input, dependency_keys=item.depends_on,
            status=statuses[item.step_id],
            idempotency_key=f"t:{task.id}:{item.step_id}",
        )
        if item.step_id == "make_project2":
            row.error_code = "tool_unavailable"
            row.error_detail = {"code": "tool_unavailable", "message": "工具不可用"}
        session.add(row)
    await session.commit()
    await session.refresh(task)

    step = await _step(session, task.id, "make_api")
    digest = step_digest(task, step)
    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/make_api/approve",
            headers=headers,
            json={
                "digest": digest, "revision": task.revision,
                "input": {"name": "改名后的接口"},
            },
        )

    assert response.status_code == 200, response.text
    steps = {s["step_key"]: s for s in response.json()["steps"]}
    assert steps["make_project2"]["status"] == "awaiting_approval", (
        "approve+patch 路由必须触发连带封锁恢复（独立步骤，不靠依赖链重置）"
    )
    assert steps["make_project2"]["error_code"] is None
    assert steps["make_api"]["status"] == "pending"


async def test_review_recovery_is_committed(session):
    """审计 P1-1：恢复只改了 ORM 对象没有 commit——响应看起来已恢复，
    新请求（新会话）读到的仍是 blocked。"""
    from app.models.ai_workflow import AIWorkflowStep

    user = await _user(session)
    task = await _create(session, user, tool="project.create")
    plan = _two_step_plan()
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    task.status = "blocked"
    await session.flush()
    for item in plan.steps:
        session.add(AIWorkflowStep(
            task_id=task.id, step_key=item.step_id, tool_name=item.tool,
            input_json=item.input, dependency_keys=item.depends_on,
            status="blocked", idempotency_key=f"t:{task.id}:{item.step_id}",
        ))
    await session.commit()

    from app.routers.ai_assistant import _mark_task_blocked_by_review

    await _mark_task_blocked_by_review(session, task, _blocking_review_for_example())

    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        patched = await client.patch(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/make_example/input",
            headers=headers,
            json={"input": {"response_format": "json", "response_body": "{}"},
                  "revision": task.revision},
        )
        assert patched.status_code == 200, patched.text
        # 新请求 = 新会话：未 commit 的恢复会在这里现形。
        detail = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
        )
    assert detail.status_code == 200, detail.text
    steps = {s["step_key"]: s for s in detail.json()["steps"]}
    assert steps["make_project"]["status"] == "awaiting_approval", (
        "恢复必须持久化（新会话仍读到 awaiting_approval）"
    )
    assert steps["make_api"]["status"] == "awaiting_approval"
    assert detail.json()["status"] == "awaiting_approval"


async def test_review_recovery_resets_attempts(session):
    """审计 P2：attempts 耗尽的步骤被恢复成 awaiting_approval 后，批准
    仍会被执行层按 attempts>=MAX 永久跳过——恢复必须同时清零 attempts。"""
    from app.routers.ai_assistant import (
        _mark_task_blocked_by_review, _recover_review_blocked_steps,
    )
    from app.services.ai_assistant.v2.tools import build_registry

    user = await _user(session)
    task = await _create(session, user, tool="project.create")
    plan = _two_step_plan()
    task.plan_json = plan.model_dump(mode="json", by_alias=True)
    task.status = "blocked"
    await session.flush()
    for item in plan.steps:
        row = AIWorkflowStep(
            task_id=task.id, step_key=item.step_id, tool_name=item.tool,
            input_json=item.input, dependency_keys=item.depends_on,
            status="blocked", idempotency_key=f"t:{task.id}:{item.step_id}",
        )
        if item.step_id == "make_project":
            row.status = "blocked"
            row.attempts = 3
        session.add(row)
    await session.commit()

    await _mark_task_blocked_by_review(session, task, _blocking_review_for_example())
    example = await _step(session, task.id, "make_example")
    example.input_json = {
        "api_id": {"$ref": "step_output", "step_id": "make_api", "path": "/id"},
        "name": "登录页", "response_format": "json", "response_body": "{}",
    }
    task.plan_json["steps"] = [
        {**item, "input": example.input_json} if item["step_id"] == "make_example" else item
        for item in task.plan_json["steps"]
    ]
    await session.commit()
    registry = build_registry(session, user)
    clean_review = registry.review(TaskPlan.model_validate(task.plan_json))
    assert not clean_review.blocking_errors
    await _recover_review_blocked_steps(session, task, clean_review)

    rows = {s.step_key: s for s in (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id),
    )).scalars().all()}
    assert rows["make_project"].status == "awaiting_approval"
    assert rows["make_project"].attempts == 0, (
        "恢复后 attempts 必须清零，否则批准后执行层永久跳过"
    )


async def _plain_user(session, username: str) -> User:
    """非管理员：can_write_project 不会因 is_admin 无条件放行。"""
    user = User(username=username, password_hash="x", is_admin=False)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


def _bank_operation_plan(project_id: int, datasource_id: int) -> dict:
    return {
        "plan_version": "2",
        "goal": "创建数据库查询",
        "summary": "在项目里创建一个数据库查询",
        "steps": [{
            "step_id": "create_bank_op",
            "tool": "bank_operation.create",
            "title": "创建查询",
            "input": {
                "project_id": project_id,
                "name": "查询",
                "datasource_id": datasource_id,
                "sql_text": "SELECT 1",
            },
            "depends_on": [],
        }],
        "clarifications": [],
    }


async def test_plan_form_does_not_leak_foreign_project_datasources(session):
    """P1 回归：计划可整份 PUT，表单数据源选项必须按写权限裁剪。

    实测漏洞路径：A 把自己的任务计划改成指向 B 的项目/数据源，PUT 200 后
    GET 任务即可从 form.fields[datasource_id].options 枚举 B 的数据源
    id + 名称。修复后无权项目的 options 必须为空，且不区分「不存在/无权」。
    """
    user = await _plain_user(session, "form-leak-user")
    stranger = await _plain_user(session, "form-leak-stranger")
    own = Project(code="formleakown", name="自己的项目", owner_id=user.id)
    own_other = Project(
        code="formleakown2", name="自己的另一个项目", owner_id=user.id,
    )
    foreign = Project(
        code="formleakforeign", name="别人的项目", owner_id=stranger.id,
    )
    session.add_all([own, own_other, foreign])
    await session.commit()
    await session.refresh(own)
    await session.refresh(own_other)
    await session.refresh(foreign)
    # id 升序与 label 字典序故意相反，并多插一个同属主但不同项目的源：
    # options 必须只含本项目、且按 id 升序（真实 session，不靠替身回放）。
    own_ds = DataSource(
        project_id=own.id, name="Z-数据源", host="127.0.0.1",
        database_name="a", username="u", password_enc="x",
    )
    own_ds2 = DataSource(
        project_id=own.id, name="A-数据源", host="127.0.0.1",
        database_name="a2", username="u", password_enc="x",
    )
    own_other_ds = DataSource(
        project_id=own_other.id, name="另一个项目的数据源", host="127.0.0.1",
        database_name="c", username="u", password_enc="x",
    )
    foreign_ds = DataSource(
        project_id=foreign.id, name="B-机密数据源", host="127.0.0.1",
        database_name="b", username="u", password_enc="x",
    )
    session.add_all([own_ds, own_ds2, own_other_ds, foreign_ds])
    await session.commit()
    await session.refresh(own_ds)
    await session.refresh(own_ds2)
    await session.refresh(own_other_ds)
    await session.refresh(foreign_ds)
    await set_permissions(
        session, user.id,
        allow_create=True, allow_update=False,
        allow_delete=False, allow_datasource_query=False,
    )
    task = await _create(session, user)
    headers = {"Authorization": f"Bearer {create_access_token(user.username)}"}
    task_url = f"/api/v1/ai/assistant/v2/tasks/{task.id}"

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        # 自己项目：下拉必须有值（证明权限闸没有误杀正常路径）。
        # 合同变更（2026-11-21）：PUT /plan 现在要求 revision If-Match；
        # 旧断言固化了「无版本门」的行为，这里补上传入版本，不改其它语义。
        response = await client.put(
            f"{task_url}/plan", headers=headers,
            json={
                "plan": _bank_operation_plan(own.id, own_ds.id),
                "revision": task.revision,
            },
        )
        assert response.status_code == 200, response.text
        revision_after_first = response.json()["revision"]
        detail = await client.get(task_url, headers=headers)
        assert detail.status_code == 200, detail.text
        ds_field = next(
            field for field in detail.json()["steps"][0]["form"]["fields"]
            if field["name"] == "datasource_id"
        )
        assert ds_field["options"] == [
            {"value": own_ds.id, "label": "Z-数据源"},
            {"value": own_ds2.id, "label": "A-数据源"},
        ]

        # 别人的项目：同样的 PUT 仍可保存（计划结构合法），但表单不得回显名称。
        response = await client.put(
            f"{task_url}/plan", headers=headers,
            json={
                "plan": _bank_operation_plan(foreign.id, foreign_ds.id),
                "revision": revision_after_first,
            },
        )
        assert response.status_code == 200, response.text
        detail = await client.get(task_url, headers=headers)
        assert detail.status_code == 200, detail.text
        ds_field = next(
            field for field in detail.json()["steps"][0]["form"]["fields"]
            if field["name"] == "datasource_id"
        )
        assert ds_field["options"] == []


async def test_step_form_ref_label_prefers_upstream_object_name():
    """$ref 回显上游将创建对象的名称，而不是步骤标题（用户实拍）。

    「步骤输出：新建项目」看不出是哪个项目；该步骤 input.name 才是用户
    在审批表单里看到的项目名。
    """
    from types import SimpleNamespace

    from app.routers.ai_assistant import _step_form

    step = SimpleNamespace(tool_name="api.create", input_json={})
    task = SimpleNamespace(
        project_id=None,
        plan_json={"steps": [{
            "step_id": "create_timestamp_project",
            "title": "新建项目",
            "input": {"name": "时间戳演示项目", "code": "mock-project"},
        }]},
    )
    form = await _step_form(
        None, task, step,
        {
            "method": "GET",
            "path": "/timestamp",
            "name": "获取当前时间戳",
            "project_id": {
                "$ref": "step_output", "path": "/id",
                "step_id": "create_timestamp_project",
            },
        },
        None,
    )

    by_name = {target["name"]: target for target in form["targets"]}
    assert by_name["project_id"]["display_value"] == "步骤输出：时间戳演示项目"
    assert by_name["project_id"]["display_value"] != "步骤输出：新建项目"
    assert "create_timestamp_project" not in by_name["project_id"]["display_value"]


async def test_step_form_ref_label_falls_back_to_step_title_without_name():
    """上游步骤没有可用 input.name 时回退步骤标题。"""
    from types import SimpleNamespace

    from app.routers.ai_assistant import _step_form

    step = SimpleNamespace(tool_name="api.create", input_json={})
    ref = {"$ref": "step_output", "path": "/id", "step_id": "create_api"}
    for step_input in ({}, {"code": "mock-project"}, {"name": ""}, {"name": 123}):
        task = SimpleNamespace(
            project_id=None,
            plan_json={"steps": [{
                "step_id": "create_api",
                "title": "新建项目",
                "input": step_input,
            }]},
        )
        form = await _step_form(
            None, task, step,
            {"method": "GET", "path": "/t", "name": "n", "project_id": ref},
            None,
        )
        by_name = {target["name"]: target for target in form["targets"]}
        assert by_name["project_id"]["display_value"] == "步骤输出：新建项目"


async def test_step_form_ref_label_falls_back_to_step_key_without_plan():
    """没有计划上下文（旧任务）时退回 step_id：宁可回显键也不丢失指向。"""
    from types import SimpleNamespace

    from app.routers.ai_assistant import _step_form

    step = SimpleNamespace(tool_name="api.create", input_json={})
    form = await _step_form(
        None, SimpleNamespace(project_id=None), step,
        {
            "method": "GET", "path": "/timestamp", "name": "获取当前时间戳",
            "project_id": {
                "$ref": "step_output", "path": "/id",
                "step_id": "create_timestamp_project",
            },
        },
        None,
    )

    by_name = {target["name"]: target for target in form["targets"]}
    assert by_name["project_id"]["display_value"] == (
        "步骤输出：create_timestamp_project"
    )


async def test_step_form_ref_label_survives_malformed_plan_steps():
    """脏库里的 plan_json.steps 形态异常时回退 step_id，不能让卡片 500。"""
    from types import SimpleNamespace

    from app.routers.ai_assistant import _step_form

    step = SimpleNamespace(tool_name="api.create", input_json={})
    ref = {"$ref": "step_output", "path": "/id", "step_id": "create_api"}
    for plan_json in ({"steps": 5}, {"steps": "x"}, {"steps": None}, []):
        form = await _step_form(
            None, SimpleNamespace(project_id=None, plan_json=plan_json), step,
            {"method": "GET", "path": "/t", "name": "n", "project_id": ref},
            None,
        )
        by_name = {target["name"]: target for target in form["targets"]}
        assert by_name["project_id"]["display_value"] == "步骤输出：create_api"


async def test_step_form_target_names_are_scoped_to_project(session):
    """目标名称只解析目标项目内的实体：计划指向别人资源时不泄露名称。

    真实 session 钉住 where 归属条件：替身只回放预置行，删掉过滤也会「通过」。
    """
    from app.models.api import Api
    from app.models.example import ApiExample
    from app.routers.ai_assistant import _step_form

    user = await _plain_user(session, "form-target-user")
    stranger = await _plain_user(session, "form-target-stranger")
    own = Project(code="formtargetown", name="自己的项目", owner_id=user.id)
    foreign = Project(
        code="formtargetforeign", name="别人的项目", owner_id=stranger.id,
    )
    session.add_all([own, foreign])
    await session.commit()
    await session.refresh(own)
    await session.refresh(foreign)
    own_api = Api(
        project_id=own.id, method="GET", path="/own", name="自己的接口",
    )
    foreign_api = Api(
        project_id=foreign.id, method="GET", path="/foreign",
        name="B-机密接口",
    )
    session.add_all([own_api, foreign_api])
    await session.commit()
    await session.refresh(own_api)
    await session.refresh(foreign_api)
    own_example = ApiExample(api_id=own_api.id, name="自己的模板")
    foreign_example = ApiExample(api_id=foreign_api.id, name="B-机密模板")
    session.add_all([own_example, foreign_example])
    await session.commit()
    await session.refresh(own_example)
    await session.refresh(foreign_example)

    # 正向：本项目实体显示名称（证明权限/归属闸没有误杀正常路径）。
    form = await _step_form(
        session, SimpleNamespace(project_id=own.id),
        SimpleNamespace(tool_name="api_example.update"),
        {"api_id": own_api.id, "example_id": own_example.id}, user,
    )
    by_name = {target["name"]: target for target in form["targets"]}
    assert by_name["api_id"]["display_value"] == "自己的接口"
    assert by_name["example_id"]["display_value"] == "自己的模板"
    assert by_name["project_id"]["display_value"] == "自己的项目"

    # 负向：计划可整份 PUT，指向别人的接口/模板时只留 id（前端占位），
    # 不把别人项目的实体名称带出来。
    form = await _step_form(
        session, SimpleNamespace(project_id=own.id),
        SimpleNamespace(tool_name="api_example.update"),
        {"api_id": foreign_api.id, "example_id": foreign_example.id}, user,
    )
    by_name = {target["name"]: target for target in form["targets"]}
    assert "display_value" not in by_name["api_id"]
    assert "display_value" not in by_name["example_id"]
    assert by_name["api_id"]["value"] == foreign_api.id
    assert by_name["example_id"]["value"] == foreign_example.id


async def test_step_form_datasource_query_filters_project_and_orders_by_id(session):
    """真实 session 钉住查询语义：只取本项目、按 id 升序。

    `_step_form` 的替身测试无法发现 where/order_by 被删（替身忽略语句、
    只回放预置行），这里用真实 DB 执行并检查编译后的 SQL 形状。
    """
    from app.routers.ai_assistant import _step_form

    user = await _plain_user(session, "form-query-user")
    project = Project(code="formqueryp", name="本项目", owner_id=user.id)
    other = Project(code="formqueryo", name="同属主另一项目", owner_id=user.id)
    session.add_all([project, other])
    await session.commit()
    await session.refresh(project)
    await session.refresh(other)
    # label 字典序与 id 序相反，防止「碰巧按名称排」也过。
    first = DataSource(
        project_id=project.id, name="Z-数据源", host="127.0.0.1",
        database_name="q1", username="u", password_enc="x",
    )
    second = DataSource(
        project_id=project.id, name="A-数据源", host="127.0.0.1",
        database_name="q2", username="u", password_enc="x",
    )
    other_ds = DataSource(
        project_id=other.id, name="别的项目", host="127.0.0.1",
        database_name="q3", username="u", password_enc="x",
    )
    session.add_all([first, second, other_ds])
    await session.commit()
    await session.refresh(first)
    await session.refresh(second)

    statements: list[str] = []

    class _SpySession:
        async def get(self, model, pk):
            return await session.get(model, pk)

        async def execute(self, stmt):
            statements.append(
                str(stmt.compile(compile_kwargs={"literal_binds": True}))
            )
            return await session.execute(stmt)

    form = await _step_form(
        _SpySession(),
        SimpleNamespace(project_id=None),
        SimpleNamespace(tool_name="bank_operation.create"),
        {
            "project_id": project.id, "name": "查询",
            "datasource_id": first.id, "sql_text": "SELECT 1",
        },
        user,
    )
    ds_field = next(
        field for field in form["fields"] if field["name"] == "datasource_id"
    )
    assert ds_field["options"] == [
        {"value": first.id, "label": "Z-数据源"},
        {"value": second.id, "label": "A-数据源"},
    ]
    assert len(statements) == 1
    assert "simmock_data_sources.project_id" in statements[0]
    assert "ORDER BY simmock_data_sources.id" in statements[0]
