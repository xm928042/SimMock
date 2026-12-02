"""Task 2 contract: revision/form/proposal are exposed, list hides plan body."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from app.models.project import Project
from app.routers import ai_assistant as router
from app.services.ai_assistant.v2.body_text import restore_body, split_body


def _task(**overrides):
    base = dict(
        id=1, request_text="r", plan_json={"clarifications": [], "steps": []},
        goal="g", summary="s", status="needs_clarification", project_id=None,
        user_id=1,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        plan_version=2, revision=3, proposed_plan_json=None, replan_feedback=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class _Session:
    """读取 grant_mode 需要用户：_v2_task_response 会 session.get(User, ...)。

    这些用例只关心响应组装，不碰数据库，用最小替身满足用户/项目查询。
    """

    def __init__(self, *, projects: dict[int, object] | None = None):
        self.projects = projects or {}

    async def get(self, model, pk):
        if model is Project:
            return self.projects.get(pk)
        return SimpleNamespace(id=pk, is_admin=False)

    async def execute(self, _stmt):
        # 非 owner 的写权限判定会查 ProjectMember；这些用例没有成员行。
        return SimpleNamespace(scalar_one_or_none=lambda: None)


def _step(**overrides):
    base = dict(
        step_key="s1", tool_name="project.create", status="awaiting_approval",
        input_json={"code": "abc", "name": "ABC"}, dependency_keys=[],
        output_json=None, error_code=None, error_detail=None, attempts=0,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_task_response_exposes_revision_and_form(monkeypatch):
    async def fake_steps(session, *, task_id):
        return [_step()]

    monkeypatch.setattr(router, "v2_task_steps", fake_steps)
    out = asyncio.run(router._v2_task_response(_Session(), _task()))
    assert out.revision == 3
    assert out.plan_version == 2
    assert out.steps[0].form["tool"] == "project.create"
    assert out.steps[0].form["key_values"][0]["value"] == "ABC"


def test_list_response_hides_plan_body(monkeypatch):
    async def fake_steps(session, *, task_id):
        return [_step()]

    monkeypatch.setattr(router, "v2_task_steps", fake_steps)
    out = asyncio.run(router._v2_task_response(_Session(), _task(), include_plan=False))
    assert out.plan == {}


def test_task_response_exposes_allowed_actions(monkeypatch):
    """按钮可用性由后端矩阵下发，前端不再手写第二份状态清单。"""
    async def fake_steps(session, *, task_id):
        # completed 不参与 digest 计算，替身步骤不需要 schema_version/body_text。
        return [_step(status="completed")]

    monkeypatch.setattr(router, "v2_task_steps", fake_steps)
    out = asyncio.run(router._v2_task_response(_Session(), _task(status="awaiting_approval")))
    assert "approve" in out.allowed_actions
    assert "replan_confirm" not in out.allowed_actions

    replanning = asyncio.run(router._v2_task_response(_Session(), _task(status="replanning")))
    assert replanning.allowed_actions == ["cancel"]


def test_update_form_prefills_current_project_values(monkeypatch):
    """用户 2026-11-08 实测：只说「改项目描述」时，卡片上项目名/可见性
    不能显示成空白——既像会被清空，也看不出改的是哪个项目。"""
    async def fake_steps(session, *, task_id):
        return [_step(
            tool_name="project.update",
            input_json={"project_id": 7, "description": "新描述"},
        )]

    monkeypatch.setattr(router, "v2_task_steps", fake_steps)
    project = SimpleNamespace(
        id=7, name="原项目", description="原描述", is_public=True, owner_id=1,
    )
    out = asyncio.run(router._v2_task_response(
        _Session(projects={7: project}), _task(),
    ))
    by_name = {f["name"]: f["value"] for f in out.steps[0].form["fields"]}
    assert by_name["name"] == "原项目"          # 当前值兜底
    assert by_name["description"] == "新描述"   # 用户显式值优先
    assert by_name["is_public"] is True
    assert out.steps[0].form["key_values"][0]["value"] == "原项目"


def test_update_form_does_not_leak_foreign_project(monkeypatch):
    """无权修改的项目（非 owner 且非管理员）不能借表单带出内容。"""
    async def fake_steps(session, *, task_id):
        return [_step(
            tool_name="project.update",
            input_json={"project_id": 8, "description": "改别人"},
        )]

    monkeypatch.setattr(router, "v2_task_steps", fake_steps)
    project = SimpleNamespace(
        id=8, name="别人的项目", description="秘密", is_public=True, owner_id=2,
    )
    out = asyncio.run(router._v2_task_response(
        _Session(projects={8: project}), _task(),
    ))
    by_name = {f["name"]: f["value"] for f in out.steps[0].form["fields"]}
    assert by_name["name"] is None
    assert by_name["description"] == "改别人"
    assert out.steps[0].form["key_values"] == []


def test_large_response_body_is_summarized_and_restorable():
    big = "x" * 3000
    summary, body = split_body("api_example.create", {"response_body": big})
    assert len(summary["response_body"]) == 2000
    assert summary["body_truncated"] is True
    assert body == big
    assert restore_body(summary, body)["response_body"] == big
