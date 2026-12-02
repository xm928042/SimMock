"""/v2/plan 计划校验失败的可读错误与一次性修复轮。

两件事必须同时成立：
1. blocking issue 的 message 落到对应步骤，其他步骤不再被冠上兜底码
   ``plan_validation_failed``（它只说明“有错误”，不说明是谁的错误）。
2. 首次计划被拒后，服务端带具体 issue 再问模型一次；修复成功就用修复稿，
   修复失败才把原计划持久化为 blocked。

请求文本统一用整句「新建项目」：这些用例的 mock 计划都含 ``project.create``
且请求没有项目上下文，P0-1 闸门（conv166）只放行显式整句新建命令；计划里的
name/code 已给出，服务端默认身份不会覆盖。断言意图（校验/修复/落库）不变。
"""
from __future__ import annotations

import base64
import hashlib
import json

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.services.ai_assist as ai_assist_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_image import AIImage
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.storage_object import StorageObject
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions
from app.services.secret_box import encrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    # 本文件测计划校验/修复轮，不测权限拒绝；显式全开以保持原有基线。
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


async def _image(session, user: User) -> AIImage:
    """造一条未绑定的可绑定图片（db 后端，避免依赖对象存储）。"""
    raw = f"planerr-image-{user.id}".encode()
    obj = StorageObject(
        source="db", mime="image/webp", size_bytes=len(raw),
        thumb_size_bytes=0, sha256=hashlib.sha256(raw).hexdigest(),
        content_b64=base64.b64encode(raw).decode("ascii"),
    )
    session.add(obj)
    await session.flush()
    row = AIImage(user_id=user.id, object_id=obj.id, expires_at=None)
    session.add(row)
    await session.flush()
    return row


def _plan(*, html_with_upstream: bool, bound_reference: bool = True) -> str:
    example_input: dict = {
        "api_id": {
            "$ref": "step_output", "step_id": "make_api", "path": "/id",
        },
        "name": "登录页",
        "response_format": "html",
        "response_body": "<html><body>hello</body></html>",
    }
    if html_with_upstream:
        if bound_reference:
            example_input["response_body"] = (
                "<html><body>${default(upstream.api["
                "__step_output__:make_api:/id].body.username, '访客')}"
                "</body></html>"
            )
        example_input.update({
            "upstream_api_id": {
                "$ref": "step_output", "step_id": "make_api", "path": "/id",
            },
            "upstream_response_field": "username",
            "output_field": "username",
        })
    return json.dumps({
        "plan_version": "2",
        "goal": "Create a login page",
        "summary": "Create one project, one API and one HTML template.",
        "steps": [
            {
                "step_id": "make_project", "tool": "project.create",
                "title": "Create project",
                "input": {"code": "plan-errors", "name": "plan-errors"},
                "depends_on": [],
            },
            {
                "step_id": "make_api", "tool": "api.create",
                "title": "Create API",
                "input": {
                    "name": "test02", "path": "/test02", "method": "GET",
                    "project_id": {
                        "$ref": "step_output",
                        "step_id": "make_project", "path": "/id",
                    },
                },
                "depends_on": ["make_project"],
            },
            {
                "step_id": "make_example", "tool": "api_example.create",
                "title": "Create template",
                "input": example_input,
                "depends_on": ["make_api"],
            },
        ],
        "clarifications": [],
    })


def _plan_missing_reference(*, count: int = 1) -> str:
    """HTML 正文漏写绑定占位符：仍须以 invalid_input blocking。"""
    payload = json.loads(_plan(html_with_upstream=True, bound_reference=False))
    step = payload["steps"][-1]
    if count > 1:
        second = json.loads(json.dumps(step))
        second["step_id"] = "make_example2"
        second["title"] = "Create template 2"
        payload["steps"].append(second)
    return json.dumps(payload)


async def test_html_plan_with_visible_bound_upstream_reference_is_accepted(
    session, monkeypatch,
):
    """新契约：HTML 正文与 typed 引用一致时，不再强制 JSON 响应格式。"""
    user = await _user(session, "planerr-bound")
    session.add(_personal(user, "planerr-bound-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _plan(html_with_upstream=True)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "新建项目", "locale": "zh-CN"},
            headers=_bearer("planerr-bound"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"]["status"] == "awaiting_approval"
    assert all(step["error_code"] is None for step in data["task"]["steps"])


async def test_blocked_plan_persists_real_issue_and_does_not_blame_other_steps(
    session, monkeypatch,
):
    user = await _user(session, "planerr1")
    session.add(_personal(user, "planerr1-cfg"))
    await session.commit()

    async def fake_llm(settings, messages):
        return _plan_missing_reference()

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "新建项目", "locale": "zh-CN"},
            headers=_bearer("planerr1"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"]["status"] == "blocked"

    steps = {step["step_key"]: step for step in data["task"]["steps"]}
    assert steps["make_example"]["error_code"] == "invalid_input"
    assert "exactly one restricted upstream placeholder" in (
        steps["make_example"]["error_message"]
    )
    assert "<html>" not in steps["make_example"]["error_message"]
    assert steps["make_project"]["error_code"] is None
    assert steps["make_project"]["error_message"] == (
        "计划中其他步骤未通过校验，本步骤未执行。"
    )
    assert steps["make_project"]["error_message_en"] == (
        "Another step in this plan failed validation, so this step was not executed."
    )
    assert steps["make_example"]["error_message_en"] == (
        "exactly one restricted upstream placeholder is required when upstream_api_id is bound"
    )
    # 顶层 issues 与零步分支同口径：也要带 Pydantic 细节，不能只剩稳定前缀。
    invalid_issue = next(
        issue for issue in data["issues"] if issue["code"] == "invalid_input"
    )
    assert "exactly one restricted upstream placeholder" in (
        invalid_issue["message"]
    )
    assert "<html>" not in invalid_issue["message"]

    rows = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == data["task"]["id"]),
    )).scalars().all()
    by_key = {row.step_key: row for row in rows}
    assert by_key["make_example"].error_detail["code"] == "invalid_input"
    assert by_key["make_project"].error_code is None
    assert by_key["make_project"].error_detail["code"] == "blocked_by_plan_validation"


async def test_plan_repair_turn_uses_validation_details_and_accepts_fix(
    session, monkeypatch,
):
    user = await _user(session, "planerr2")
    session.add(_personal(user, "planerr2-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _plan_missing_reference()
        # 修复稿去掉 upstream 绑定后，HTML 正文不再需要占位符。
        return _plan(html_with_upstream=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "新建项目", "locale": "zh-CN"},
            headers=_bearer("planerr2"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert len(calls) == 2, "首次计划被拒后必须再问一次模型"
    repair_text = calls[1][-1]["content"]
    assert "rejected by server-side validation" in repair_text
    assert "exactly one restricted upstream placeholder" in repair_text
    assert data["task"]["status"] == "awaiting_approval"
    assert all(step["status"] == "awaiting_approval" for step in data["task"]["steps"])
    assert all(step["error_code"] is None for step in data["task"]["steps"])

    task = (await session.execute(
        select(AIWorkflowTask).where(AIWorkflowTask.id == data["task"]["id"]),
    )).scalar_one()
    example_input = next(
        step["input"] for step in task.plan_json["steps"]
        if step["step_id"] == "make_example"
    )
    assert "upstream_api_id" not in example_input


def _two_invalid_plan() -> str:
    """两条 HTML 正文都缺绑定占位符：blocking error 数为 2。"""
    return _plan_missing_reference(count=2)


async def test_repair_empty_plan_is_not_adopted(session, monkeypatch):
    """空计划错误更少也不能采用：0 步会走零步旁路，原任务的诊断会丢。"""
    user = await _user(session, "planerr3")
    session.add(_personal(user, "planerr3-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _two_invalid_plan()
        return json.dumps({
            "plan_version": "2", "goal": "g", "summary": "s",
            "steps": [], "clarifications": [],
        })

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "新建项目", "locale": "zh-CN"},
            headers=_bearer("planerr3"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert len(calls) == 2
    # 采用原计划：任务仍在、两条 invalid_input 都保留；采用空计划会 task=None。
    assert data["task"] is not None
    assert data["task"]["status"] == "blocked"
    steps = {step["step_key"]: step for step in data["task"]["steps"]}
    assert steps["make_example"]["error_code"] == "invalid_input"
    assert steps["make_example2"]["error_code"] == "invalid_input"


async def test_retry_clears_persisted_plan_error_detail(session):
    """重试后不能继续展示上一轮的计划校验文案。

    error_detail 是持久化字段；只清 error_code 会让任务卡在 awaiting_approval
    状态下仍渲染旧错误（前端虽按状态兜底，后端数据也必须干净）。
    """
    from app.services.ai_assistant.v2.workflow import retry_failed_step

    user = await _user(session, "planerr4")
    task = AIWorkflowTask(
        user_id=user.id, request_text="x", goal="g", summary="",
        plan_json={"steps": [], "clarifications": []}, status="failed",
    )
    session.add(task)
    await session.flush()
    step = AIWorkflowStep(
        task_id=task.id, step_key="stale", tool_name="t",
        input_json={}, dependency_keys=[], status="failed",
        error_code="invalid_input",
        error_detail={"code": "invalid_input", "message": "旧错误"},
        idempotency_key="planerr4-retry",
    )
    session.add(step)
    await session.commit()

    await retry_failed_step(
        session, task_id=task.id, step_key="stale", user_id=user.id,
    )
    refreshed = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.id == step.id),
    )).scalar_one()
    assert refreshed.status == "awaiting_approval"
    assert refreshed.error_code is None
    assert refreshed.error_detail is None


async def test_legacy_api_ref_error_copy_is_rewritten_in_task_read(session):
    """旧任务落库的文案带 step_id/字段名/id，任务读取必须归一化后再下发。"""
    user = await _user(session, "planerrlegacy")
    legacy = (
        "步骤“update_example_body”的 api_id=435 不在当前上下文可引用的接口"
        "范围内；请改用步骤输出引用或先让用户把该接口加入上下文。"
    )
    task = AIWorkflowTask(
        user_id=user.id, request_text="x", goal="g", summary="",
        plan_json={
            "plan_version": "2", "goal": "g", "summary": "s",
            "steps": [{
                "step_id": "update_example_body", "tool": "api.create",
                "title": "为当前响应模板填入示例内容",
                "input": {"name": "n", "api_id": 435}, "depends_on": [],
            }],
            "clarifications": [],
        },
        status="blocked",
    )
    session.add(task)
    await session.flush()
    session.add(AIWorkflowStep(
        task_id=task.id, step_key="update_example_body", tool_name="api.create",
        input_json={"name": "n", "api_id": 435}, dependency_keys=[],
        status="blocked", error_code="api_reference_outside_context",
        error_detail={
            "code": "api_reference_outside_context", "message": legacy,
            "path": ["api_id"], "severity": "error",
        },
        idempotency_key="planerr-legacy-api-ref",
    ))
    await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.get(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}",
            headers=_bearer("planerrlegacy"),
        )
    assert response.status_code == 200, response.text[:500]
    message = response.json()["steps"][0]["error_message"]
    assert message == (
        "这一步引用的接口不在当前上下文范围内；"
        "请改用前面步骤的输出引用，或先把该接口加入上下文。"
    )
    assert "update_example_body" not in message
    assert "435" not in message
    # 归一化只发生在读取层：持久化原文必须保持不动，重试/重排仍能拿它诊断。
    # expire_all 强制回库读，避免 identity map 直接返回上面 add 的旧对象。
    session.expire_all()
    stored = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.idempotency_key ==
                                     "planerr-legacy-api-ref"),
    )).scalar_one()
    assert stored.error_detail["message"] == legacy


async def test_cancel_clears_persisted_plan_error_detail(session):
    """取消后的步骤不再有当前错误；API 不能继续下发旧 error_detail。"""
    from app.services.ai_assistant.v2.workflow import request_cancel

    user = await _user(session, "planerr8")
    task = AIWorkflowTask(
        user_id=user.id, request_text="x", goal="g", summary="",
        plan_json={"steps": [], "clarifications": []}, status="blocked",
    )
    session.add(task)
    await session.flush()
    step = AIWorkflowStep(
        task_id=task.id, step_key="blocked", tool_name="t",
        input_json={}, dependency_keys=[], status="blocked",
        error_code="invalid_input",
        error_detail={"code": "invalid_input", "message": "旧错误"},
        idempotency_key="planerr8-cancel",
    )
    session.add(step)
    await session.commit()

    await request_cancel(session, task_id=task.id, user_id=user.id)
    refreshed = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.id == step.id),
    )).scalar_one()
    assert refreshed.status == "cancelled"
    assert refreshed.error_code is None
    assert refreshed.error_detail is None


async def test_repair_that_drops_a_step_is_not_adopted(session, monkeypatch):
    """错误数从 2 降到 0，但修复稿删了 make_example2 → 不是修复。"""
    user = await _user(session, "planerr5")
    session.add(_personal(user, "planerr5-cfg"))
    await session.commit()
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return _two_invalid_plan()
        # 修复稿去掉 upstream 绑定后，HTML 正文不再需要占位符。
        return _plan(html_with_upstream=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "新建项目", "locale": "zh-CN"},
            headers=_bearer("planerr5"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert len(calls) == 2
    assert data["task"]["status"] == "blocked"
    steps = {step["step_key"]: step for step in data["task"]["steps"]}
    assert "make_example2" in steps
    assert steps["make_example"]["error_code"] == "invalid_input"


async def test_repair_that_drops_required_clarification_is_not_adopted(
    session, monkeypatch,
):
    """修复稿删掉必答澄清、把问题猜成值 → 不是修复，原计划保留。"""
    user = await _user(session, "planerr6")
    session.add(_personal(user, "planerr6-cfg"))
    await session.commit()
    payload = json.loads(_plan_missing_reference())
    payload["clarifications"] = [{
        "key": "project.name",
        "prompt": "项目名是什么？",
        "required": True,
        "step_id": "make_project",
        "field_path": "input.name",
    }]
    calls: list[list[dict]] = []

    async def fake_llm(settings, messages):
        calls.append(messages)
        if len(calls) == 1:
            return json.dumps(payload)
        # 修复稿去掉 upstream 绑定后，HTML 正文不再需要占位符。
        return _plan(html_with_upstream=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "新建项目", "locale": "zh-CN"},
            headers=_bearer("planerr6"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert len(calls) == 2
    assert data["task"]["status"] == "blocked"
    assert [q["key"] for q in data["plan"]["clarifications"]] == ["project.name"]


async def test_planning_failure_unbinds_images_and_allows_retry(
    session, monkeypatch,
):
    """规划 400 后必须删掉预落库的用户消息并解绑图片，同一批图可重试。"""
    user = await _user(session, "planerr7")
    cfg = _personal(user, "planerr7-cfg")
    cfg.supports_vision = True
    session.add(cfg)
    image = await _image(session, user)
    await session.commit()
    calls = 0

    async def fake_llm(settings, messages):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("provider down")
        # 修复稿去掉 upstream 绑定后，HTML 正文不再需要占位符。
        return _plan(html_with_upstream=False)

    monkeypatch.setattr(ai_assist_mod, "_call_llm", fake_llm)
    body = {"message": "新建项目", "locale": "zh-CN",
            "image_ids": [image.id]}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        first = await client.post(
            "/api/v1/ai/assistant/v2/plan", json=body,
            headers=_bearer("planerr7"),
        )
        assert first.status_code == 400, first.text[:500]
        assert first.json()["message_key"] == "errors.ai.workflowPlanningFailed"

        await session.refresh(image)
        assert image.conversation_id is None
        assert image.message_id is None
        messages = (await session.execute(
            select(AIMessage)
            .join(AIConversation, AIConversation.id == AIMessage.conversation_id)
            .where(AIConversation.user_id == user.id),
        )).scalars().all()
        assert messages == []

        second = await client.post(
            "/api/v1/ai/assistant/v2/plan", json=body,
            headers=_bearer("planerr7"),
        )
    assert second.status_code == 200, second.text[:500]
    await session.refresh(image)
    assert image.conversation_id is not None
    assert image.message_id is not None
