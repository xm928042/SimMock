"""api.create 的项目锁与去重（审计 P1，2026-11-20）。

两处真实缺陷：
1. 授权阶段对写工具统一取项目 S 锁，而 api.create 执行器为并发去重取
   项目 X 锁；同项目两个正常任务都先持 S 再 S→X，MySQL 1213 死锁，其中一个
   任务失败。
2. 去重查询是普通 SELECT；同一事务在 worker 里先发生过普通读，REPEATABLE
   READ 的旧快照不会因为拿到项目锁而刷新，查重看不到对方刚提交的行，重复
   落库。

修复：授权阶段 api.create 首锁取 X（`_authorization_lock_mode`），去重
查询改成当前读（FOR UPDATE）。本文件用真实 /run 接线与独立会话复现。
"""

from __future__ import annotations

import asyncio
import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.main import app
from app.models.ai_conversation import AIConversation
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.routers.ai_assistant import _authorization_lock_mode
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.tools import ApiCreateInput, build_registry
from app.services.ai_assistant.v2.workflow import WorkflowError, create_task
from app.services.secret_box import encrypt_secret  # noqa: F401  (fixture parity)
from tests.test_ai_v2_withdrawal_planning import _bearer, _user


async def _seed(session):
    suffix = uuid.uuid4().hex[:8]
    actor = User(username=f"lock-admin-{suffix}", password_hash="x", is_admin=True)
    session.add(actor)
    await session.commit()
    await session.refresh(actor)
    project = Project(code=f"lock-{suffix}", name="lock", owner_id=actor.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return actor, project


def test_api_create_uses_exclusive_authorization_lock():
    assert _authorization_lock_mode("api.create") == "exclusive"
    assert _authorization_lock_mode("project.update") == "exclusive"
    assert _authorization_lock_mode("project.delete") == "executor"
    assert _authorization_lock_mode("api.update") == "shared"
    assert _authorization_lock_mode("directory.create") == "shared"


async def test_duplicate_check_uses_current_read_after_snapshot(session):
    actor, project = await _seed(session)
    project_id = project.id
    engine = create_async_engine(get_settings().db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as first, maker() as second:
            # 真实 worker 在执行器前发生过普通读：RR 快照已建立。
            assert (await second.execute(select(Api.id))).scalars().all() == []
            payload = ApiCreateInput(
                project_id=project_id, method="GET", path="/normal",
            )
            await build_registry(first, actor).get("api.create").executor(payload)
            await first.commit()

            rejected = False
            try:
                await build_registry(second, actor).get("api.create").executor(
                    payload)
                await second.commit()
            except WorkflowError as exc:
                await second.rollback()
                assert exc.code == "api_exists"
                rejected = True

            ids = (await session.execute(select(Api.id))).scalars().all()
            assert rejected and len(ids) == 1, {"rejected": rejected, "ids": ids}
    finally:
        await engine.dispose()


async def test_two_normal_api_create_tasks_both_complete(session, monkeypatch):
    """真实 /run 接线：两个同项目、不同 path 的正常任务都完成。"""
    actor = await _user(session, "lock-route")
    project = Project(
        code=f"lock-route-{uuid.uuid4().hex[:8]}", name="lock-route",
        owner_id=actor.id,
    )
    session.add(project)
    await session.commit()
    await session.refresh(project)
    conversation = AIConversation(
        user_id=actor.id, scope="global", kind="assistant", title="lock",
    )
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)

    task_ids: list[int] = []
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        headers = _bearer(actor.username)
        for index in range(2):
            plan = TaskPlan.model_validate({
                "plan_version": "2", "goal": "Create API",
                "summary": "Create API",
                "steps": [{
                    "step_id": "create_api", "tool": "api.create",
                    "title": "Create API",
                    "input": {
                        "project_id": project.id, "method": "GET",
                        "path": f"/normal-{index}",
                    },
                    "depends_on": [],
                }],
                "clarifications": [],
            })
            task = await create_task(
                session, user_id=actor.id, conversation_id=conversation.id,
                project_id=project.id, plan=plan, request_text="Create API",
            )
            task_ids.append(task.id)
            detail = await client.get(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}", headers=headers,
            )
            digest = detail.json()["steps"][0]["approval_digest"]
            granted = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/create_api/grant",
                headers=headers,
            )
            assert granted.status_code == 200, granted.text[:300]
            approved = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/steps/create_api/approve",
                headers=headers, json={"digest": digest},
            )
            assert approved.status_code == 200, approved.text[:300]

        # 把授权阶段的 S 锁放大成栅栏：两个任务都拿到 S 之后再各自升级。
        # 修复后 api.create 不经过 shared 锁，栅栏不会被触发；若退回 shared，
        # 两个事务在这里形成 S→X 环（MySQL 1213），测试必然红。
        import app.services.project_locks as locks

        original = locks.lock_project_shared
        both_shared = asyncio.Event()
        arrivals = 0

        async def barrier(active_session, project_id):
            nonlocal arrivals
            result = await original(active_session, project_id)
            arrivals += 1
            if arrivals == 2:
                both_shared.set()
            await asyncio.wait_for(both_shared.wait(), timeout=10)
            return result

        monkeypatch.setattr(locks, "lock_project_shared", barrier)
        responses = await asyncio.wait_for(asyncio.gather(*[
            client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task_id}/run", headers=headers,
            )
            for task_id in task_ids
        ]), timeout=20)
        outcomes = [
            (
                response.status_code,
                response.json().get("status"),
                [
                    (step.get("status"), step.get("error_code"))
                    for step in response.json().get("steps", [])
                ],
            )
            for response in responses
        ]
        assert all(
            response.status_code == 200
            and response.json().get("status") == "completed"
            for response in responses
        ), outcomes
