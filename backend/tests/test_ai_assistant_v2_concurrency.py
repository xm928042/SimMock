"""V2 步骤并发写入口径（Task 12）。

SQLite 的 ``with_for_update`` 是 no-op，本文件只能在 MySQL 基线验证：

- 两个会话同时 PATCH 同一步骤（都带同一 revision）→ 恰好一个成功，
  另一个 ``revision_conflict``；最终只保留赢家的输入、revision 只 +1；
- 任务 ``running`` 期间 PATCH 被状态矩阵拒绝（``action_not_allowed``），
  输入保持不变（执行中的步骤输入不可改）。

并发形态与 ``test_example_versions_concurrency.py`` 同源：两个独立事务 +
屏障同时起跑，服务端的任务行锁负责串行化。
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any, Callable, Coroutine

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession, create_async_engine

from app.config import get_settings
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.user import User
from app.security import hash_password
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.tools import build_registry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    create_task,
    update_step_input,
)


def _plan(code: str) -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建测试项目",
        "summary": "创建一个测试项目",
        "steps": [{
            "step_id": "create_project",
            "tool": "project.create",
            "title": "创建项目",
            "input": {"code": code, "name": "初始名称"},
            "depends_on": [],
        }],
    })


async def _seed(session: AsyncSession) -> tuple[int, int]:
    """返回 (user_id, task_id)；用户名/code 带随机后缀，便于同库重跑。"""
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"v2conc_{tag}", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(f"conc-{tag}"), request_text="创建项目",
    )
    return user.id, task.id


def _maker():
    engine = create_async_engine(get_settings().db_url)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _wait(barrier: asyncio.Barrier) -> None:
    try:
        await asyncio.wait_for(barrier.wait(), timeout=15)
    except asyncio.TimeoutError:
        raise AssertionError("并发双方没能同时到达屏障（测试自身超时）")


async def _run_pair(
    fn: Callable[[AsyncSession, asyncio.Barrier], Coroutine[Any, Any, None]],
) -> list[BaseException | None]:
    """两个独立事务同时执行 fn；返回各自的异常（None = 成功）。"""
    engine, maker = _maker()
    barrier = asyncio.Barrier(2)

    async def worker() -> None:
        async with maker() as s:
            # 锁等待快速失败，别把测试拖到 50s
            await s.execute(text("SET SESSION innodb_lock_wait_timeout = 5"))
            await fn(s, barrier)
            await s.commit()

    try:
        results = await asyncio.gather(
            worker(), worker(), return_exceptions=True,
        )
    finally:
        await engine.dispose()
    return [r if isinstance(r, BaseException) else None for r in results]


async def test_concurrent_patch_same_revision_allows_one(session):
    """同一 revision 的双 PATCH：行锁串行化后，后到者必须 revision_conflict。"""
    user_id, task_id = await _seed(session)
    outcomes: list[str] = []
    names = ["并发甲", "并发乙"]
    cursor = {"i": 0}

    async def work(s: AsyncSession, barrier: asyncio.Barrier) -> None:
        idx = cursor["i"]
        cursor["i"] += 1
        user = await s.get(User, user_id)
        registry = build_registry(s, user)
        await _wait(barrier)
        try:
            await update_step_input(
                s, task_id=task_id, user_id=user_id,
                step_key="create_project", patch={"name": names[idx]},
                revision=1, registry=registry,
            )
        except WorkflowError as exc:
            outcomes.append(exc.code)
            return
        outcomes.append("ok")

    errors = await _run_pair(work)
    assert errors == [None, None], f"并发 PATCH 抛出未预期异常：{errors}"
    assert sorted(outcomes) == ["ok", "revision_conflict"], outcomes

    # 测试 session 的 identity map 可能持有并发前的旧实例（强引用不会被 GC，
    # 也不会自动重查）；先过期，再读最终状态。
    session.expire_all()
    task = await session.get(AIWorkflowTask, task_id)
    assert task.revision == 2, "只允许一次成功写入 → revision 只 +1"
    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == "create_project",
        )
    )).scalar_one()
    assert step.input_json["name"] in names


async def test_patch_rejected_while_task_running(session):
    """running 期间禁止改步骤输入：矩阵先拒，事务不落任何值。"""
    user_id, task_id = await _seed(session)
    await session.execute(
        update(AIWorkflowTask)
        .where(AIWorkflowTask.id == task_id)
        .values(status="running")
    )
    await session.commit()

    user = await session.get(User, user_id)
    registry = build_registry(session, user)
    with pytest.raises(WorkflowError) as exc:
        await update_step_input(
            session, task_id=task_id, user_id=user_id,
            step_key="create_project", patch={"name": "执行中改名"},
            revision=None, registry=registry,
        )
    assert exc.value.code == "action_not_allowed"

    step = (await session.execute(
        select(AIWorkflowStep).where(
            AIWorkflowStep.task_id == task_id,
            AIWorkflowStep.step_key == "create_project",
        )
    )).scalar_one()
    assert step.input_json["name"] == "初始名称"


async def test_concurrent_approve_with_edits_allows_one(session):
    """同一 revision 的「带修改批准」并发：先到者 bump revision，后到者必须冲突。

    纯 approve（无 input_patch）是幂等的（只把步骤置 pending，不产生执行），
    并发两次都成功不算缺陷；真正需要串行化的是「批准同时落用户改动」——
    两个不同输入都声称基于同一 revision，只能有一个生效。
    """
    from app.services.ai_assistant.v2.workflow import approve_step, step_digest, task_steps

    user_id, task_id = await _seed(session)
    steps = await task_steps(session, task_id=task_id)
    step_key = steps[0].step_key
    task = await session.get(AIWorkflowTask, task_id)
    digest = step_digest(task, steps[0])
    names = ["审批甲", "审批乙"]
    outcomes: list[str] = []
    cursor = {"i": 0}

    async def work(s: AsyncSession, barrier: asyncio.Barrier) -> None:
        idx = cursor["i"]
        cursor["i"] += 1
        user = await s.get(User, user_id)
        registry = build_registry(s, user)
        await _wait(barrier)
        try:
            await approve_step(
                s, task_id=task_id, step_key=step_key, user_id=user_id,
                digest=digest, input_patch={"name": names[idx]},
                revision=1, registry=registry,
            )
        except WorkflowError as exc:
            outcomes.append(exc.code)
            return
        outcomes.append("ok")

    errors = await _run_pair(work)
    assert errors == [None, None], f"并发 approve 抛出未预期异常：{errors}"
    assert sorted(outcomes) == ["ok", "revision_conflict"], outcomes

    session.expire_all()
    task = await session.get(AIWorkflowTask, task_id)
    assert task.revision == 2, "只有一次带修改的批准生效 → revision 只 +1"
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task_id)
    )).scalar_one()
    assert step.status == "pending"
    assert step.input_json["name"] in names
