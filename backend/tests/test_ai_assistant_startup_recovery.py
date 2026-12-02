"""B2-02b：``recover_startup`` 接入应用启动（真跑 lifespan）。

钉住的口径：
- 启动收敛必须有生产调用点：预置一条 ``running`` 任务 → 进入 lifespan →
  按步骤状态归并（本用例为 ``queued``）。只测 ``recover_startup`` 函数本身
  测不到「调用点存在」，必须真跑 lifespan；
- 第二次进入 lifespan 不重复改（条件 UPDATE 幂等；多 worker 各自启动也安全）；
- 收敛异常不得阻断启动：session 工厂抛错时 lifespan 仍正常进出，且明确打
  出「跳过」告警（证明异常来自收敛分支，不是被整体静默吞掉）。

httpx 的 ASGITransport 默认不执行 lifespan，这里直接驱动
``app.router.lifespan_context``（Starlette 的真 lifespan 入口）。
"""
from __future__ import annotations

import logging
import uuid

from sqlalchemy import select, update

import app.db as app_db
from app.main import app
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.workflow import create_task

_RECOVERY_SKIP_MARK = "AI 任务启动收敛跳过"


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


async def _seed_running_task(session) -> tuple[int, int]:
    """预置一条上一进程遗留的 ``running`` 任务（步骤 pending）。"""
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"b202b_{tag}", password_hash="x")
    session.add(user)
    await session.flush()
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(f"b202b-{tag}"), request_text="创建项目",
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().one()
    task_id, step_id = task.id, step.id
    # 绕过 ORM 直接落库：模拟「进程在任务执行中崩溃」留下的现场。
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task_id)
        .values(status="running")
    )
    await session.execute(
        update(AIWorkflowStep).where(AIWorkflowStep.id == step_id)
        .values(status="pending")
    )
    return task_id, step_id


async def _reload_task(session, task_id: int) -> AIWorkflowTask:
    """绕过 identity map 读最新行（核心 UPDATE 不经过 ORM）。"""
    session.expire_all()
    return await session.get(AIWorkflowTask, task_id)


async def test_lifespan_converges_running_task(session):
    task_id, step_id = await _seed_running_task(session)
    before = await _reload_task(session, task_id)
    assert before.status == "running", "前置：任务应停在 running"

    async with app.router.lifespan_context(app):
        pass

    task = await _reload_task(session, task_id)
    assert task.status == "queued", (
        "启动必须收敛遗留的 running 任务（步骤 pending → 任务 queued）"
    )
    step = await session.get(AIWorkflowStep, step_id)
    assert step.status == "pending", "启动收敛不应改动未开始执行的步骤"


async def test_second_lifespan_entry_is_idempotent(session):
    task_id, _step_id = await _seed_running_task(session)

    async with app.router.lifespan_context(app):
        pass
    first = await _reload_task(session, task_id)
    assert first.status == "queued"
    snapshot = (first.status, first.updated_at, first.crash_count)

    # 多 worker / 进程重启会再次进入 lifespan：已收敛的任务不再是 running，
    # 第二次扫描必须一行都不改。
    async with app.router.lifespan_context(app):
        pass
    second = await _reload_task(session, task_id)
    assert (second.status, second.updated_at, second.crash_count) == snapshot, (
        "第二次启动扫描必须幂等：不得重复改写已收敛任务"
    )


async def test_lifespan_survives_recovery_failure(session, monkeypatch, caplog):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("db unavailable")

    # main.py 在调用点执行 ``from app.db import SessionLocal``；替换模块属性
    # 即可同时命中该调用点（regex 体检同样会失败，但它自己也有兜底）。
    monkeypatch.setattr(app_db, "SessionLocal", _boom)

    with caplog.at_level(logging.WARNING, logger="app.main"):
        async with app.router.lifespan_context(app):
            pass

    messages = [record.getMessage() for record in caplog.records]
    assert any(
        _RECOVERY_SKIP_MARK in message and "db unavailable" in message
        for message in messages
    ), (
        "收敛异常必须被记录为「跳过」告警；只断言 lifespan 不抛错无法证明"
        "收敛调用点存在（没有调用时同样不抛错）"
    )
