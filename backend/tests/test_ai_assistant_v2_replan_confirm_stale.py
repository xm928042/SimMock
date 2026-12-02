"""confirm 的 revision If-Match 必须在锁后读到当前 task 行。

最小 RED：请求会话先按普通 SELECT 预载 task（同时建立 RR 快照），另一个
会话在 confirm 前提交一次 plan/revision 变更；confirm 的 Task X 锁必须让
它看到新 revision 并拒绝，而不是拿旧实例把新计划覆盖掉。

两事务显式排序，无 sleep、无真实 LLM、无真实业务 task。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models.ai_workflow import AIWorkflowTask
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import replan as replan_service
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.replan import confirm_replan
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError, create_task, owned_task,
)


def _plan(name: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建测试项目",
        "summary": "创建一个测试项目",
        "steps": [{
            "step_id": "create_project",
            "tool": "project.create",
            "title": "创建项目",
            "input": {"code": "abc", "name": name},
            "depends_on": [],
        }],
    })


def _payload(name: str) -> dict:
    return _plan(name).model_dump(mode="json", by_alias=True)


@pytest.mark.asyncio
async def test_confirm_rejects_revision_changed_after_preload(monkeypatch):
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as request_session:
            user = User(username="confirm-stale-preload", password_hash="x", is_admin=True)
            request_session.add(user)
            await request_session.commit()
            await request_session.refresh(user)

            task = await create_task(
                request_session, user_id=user.id, conversation_id=None,
                project_id=None, plan=_plan("原计划"), request_text="stale-confirm",
            )
            task.proposed_plan_json = _payload("提案")
            task.proposed_revision = task.revision or 1
            task.status = "awaiting_plan_confirmation"
            await request_session.commit()
            await request_session.refresh(task)

            task_id = task.id
            old_revision = task.revision
            proposal = dict(task.proposed_plan_json)
            # 请求会话先普通读一次 task：建立 RR 快照，并在 identity map 中
            # 保留 task 的强引用（模拟路由 2895 的预载）。此会话一直保持到
            # confirm 结束，不重新 attach、不换事务。
            preloaded = await owned_task(
                request_session, task_id=task_id, user_id=user.id,
            )
            assert preloaded is task
            assert request_session.in_transaction()

            # 另一事务在 confirm 拿到 Task X 之前提交新计划 + revision。
            concurrent = _payload("并发赢家")
            async with maker() as writer_session:
                row = await writer_session.get(AIWorkflowTask, task_id)
                assert row is not None
                row.plan_json = concurrent
                row.revision = old_revision + 1
                await writer_session.commit()

            observed: dict[str, object] = {}
            original_owned_task = replan_service.owned_task

            async def spy_owned_task(session, **kwargs):
                obj = await original_owned_task(session, **kwargs)
                if kwargs.get("lock"):
                    observed["same_instance"] = obj is preloaded
                    observed["revision_at_lock"] = obj.revision
                return obj

            monkeypatch.setattr(replan_service, "owned_task", spy_owned_task)

            rejected = None
            try:
                await confirm_replan(
                    request_session, task_id=task_id, user_id=user.id,
                    revision=old_revision,
                    registry=build_registry(request_session, user),
                    permissions=UserAIPermissions(True, True, True, True),
                )
            except WorkflowError as exc:
                rejected = exc.code
            finally:
                # 拒绝分支没有 commit；显式回滚释放 Task X，再做独立会话读取。
                await request_session.rollback()

        async with maker() as fresh_session:
            fresh = (await fresh_session.execute(
                select(AIWorkflowTask).where(AIWorkflowTask.id == task_id)
            )).scalar_one()
            live_plan = dict(fresh.plan_json or {})
            live_revision = fresh.revision
            live_proposal = fresh.proposed_plan_json

        assert rejected == "revision_conflict", {
            "observed": observed,
            "live_plan_matches_concurrent": live_plan == concurrent,
            "live_revision": live_revision,
            "live_proposal_matches": live_proposal == proposal,
        }
        assert live_plan == concurrent
        assert live_revision == old_revision + 1
        assert live_proposal == proposal, "拒绝时不得清掉待确认提案"
    finally:
        await engine.dispose()
