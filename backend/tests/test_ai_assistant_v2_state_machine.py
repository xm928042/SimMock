"""V2 状态机第一批与 lease fencing（B2-02）。

MySQL-only：租约 fencing 依赖 ``UPDATE ... WHERE lease_token = ?`` 的真实
rowcount 与行锁语义；SQLite 的 ``with_for_update`` 是 no-op，不能冒充。
本仓库测试基线本身就是 MySQL 8（见 ``tests/conftest.py``），因此不另加
pytest marker。

钉住的口径：
- 旧 lease_token 的 commit 必须 0 行（fencing，而不是「检查后再写」）；
- 租约回收只 bump ``crash_count``，不消耗语义 ``attempts``；
- ``cancelling`` 的启动收敛是幂等的（第二次扫描 0 行变更）；
- ``replanning`` 过期租约可被收回，新 worker 接管后旧 token 的释放 0 行；
- ``awaiting_reconciliation`` / ``cancelled_with_effect`` 进入状态矩阵。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS, require_action
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    claim_step,
    commit_step,
    create_task,
    heartbeat_step,
    recover_startup,
    release_task_lease,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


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


async def _seed(session) -> tuple[User, AIWorkflowTask, AIWorkflowStep]:
    tag = uuid.uuid4().hex[:8]
    user = User(username=f"v2sm_{tag}", password_hash="x")
    session.add(user)
    await session.flush()
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_plan(f"sm-{tag}"), request_text="创建项目",
    )
    step = (await session.execute(
        select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
    )).scalars().one()
    # create_task 落在 awaiting_approval；这里直接进入可领取态，避免把
    # approve 链路的 digest 逻辑混进 fencing 用例。
    step.status = "pending"
    await session.flush()
    return user, task, step


async def _reload(session, task_id: int, step_id: int):
    """绕过 identity map 的陈旧值：核心 UPDATE 不经过 ORM。"""
    session.expire_all()
    task = await session.get(AIWorkflowTask, task_id)
    step = await session.get(AIWorkflowStep, step_id)
    return task, step


async def test_commit_step_fences_stale_lease_token(session):
    _user, task, step = await _seed(session)
    token_a = await claim_step(
        session, task_id=task.id, step_key=step.step_key, worker_id="worker-a",
    )
    _task, step = await _reload(session, task.id, step.id)
    assert token_a
    assert step.status == "running"
    assert step.attempts == 1

    # worker-a 崩溃：任务停在 running，租约过期；恢复扫描把步骤放回 pending。
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(status="running")
    )
    await session.execute(
        update(AIWorkflowStep).where(AIWorkflowStep.id == step.id)
        .values(lease_expires_at=_now() - timedelta(seconds=1))
    )
    await recover_startup(session)
    token_b = await claim_step(
        session, task_id=task.id, step_key=step.step_key, worker_id="worker-b",
    )
    assert token_b != token_a

    stale_rows = await commit_step(
        session, task_id=task.id, step_key=step.step_key,
        lease_token=token_a, status="completed", output_json={"winner": "a"},
    )
    assert stale_rows == 0, "旧 lease_token 的提交必须 0 行"

    fresh_rows = await commit_step(
        session, task_id=task.id, step_key=step.step_key,
        lease_token=token_b, status="completed", output_json={"winner": "b"},
    )
    assert fresh_rows == 1

    _task, step = await _reload(session, task.id, step.id)
    assert step.status == "completed"
    assert step.output_json == {"winner": "b"}
    assert step.lease_token is None
    assert step.lease_owner is None


async def test_recovery_reclaims_lease_without_consuming_attempts(session):
    _user, task, step = await _seed(session)
    await claim_step(
        session, task_id=task.id, step_key=step.step_key, worker_id="dead-worker",
    )
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(status="running")
    )
    await session.execute(
        update(AIWorkflowStep).where(AIWorkflowStep.id == step.id)
        .values(lease_expires_at=_now() - timedelta(seconds=1))
    )

    stats = await recover_startup(session)
    task, step = await _reload(session, task.id, step.id)
    assert stats["running"] >= 1
    assert step.attempts == 1, "租约回收不消耗语义 attempts"
    assert step.crash_count == 1, "回收按 crash_count 计数，与 attempts 独立"
    assert step.status == "pending"
    assert step.lease_token is None
    assert task.crash_count == 1
    assert task.status == "queued"

    # 再次领取：attempts 才 +1，crash_count 不动。
    await claim_step(
        session, task_id=task.id, step_key=step.step_key, worker_id="worker-b",
    )
    task, step = await _reload(session, task.id, step.id)
    assert step.attempts == 2
    assert step.crash_count == 1


async def test_recover_startup_converges_cancelling_once(session):
    _user, task, step = await _seed(session)
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(status="cancelling", cancel_requested=1)
    )
    await session.execute(
        update(AIWorkflowStep).where(AIWorkflowStep.id == step.id)
        .values(
            status="running", lease_owner="dead-worker",
            lease_expires_at=_now() + timedelta(seconds=30),
            lease_token="dead-token",
        )
    )

    first = await recover_startup(session)
    task, step = await _reload(session, task.id, step.id)
    assert first["cancelling"] == 1
    assert task.status == "cancelled"
    assert task.completed_at is not None
    assert step.status == "cancelled"
    assert step.lease_token is None
    snapshot = (task.completed_at, task.crash_count, step.status, step.crash_count)

    second = await recover_startup(session)
    task, step = await _reload(session, task.id, step.id)
    assert second["cancelling"] == 0, "第二次扫描不应再发现 cancelling 任务"
    assert (
        task.completed_at, task.crash_count, step.status, step.crash_count
    ) == snapshot, "cancelling 收敛必须幂等"


async def test_replanning_takeover_fences_old_worker(session):
    _user, task, step = await _seed(session)
    user_id = task.user_id
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(
            status="replanning", lease_owner="old-worker",
            lease_expires_at=_now() - timedelta(seconds=5),
            lease_token="old-token", replan_target_key=step.step_key,
        )
    )

    await recover_startup(session)
    task, _step = await _reload(session, task.id, step.id)
    assert task.status == "replanning", "接管态必须保持 replanning"
    assert task.lease_owner is None
    assert task.lease_expires_at is None
    assert task.lease_token is None
    assert task.crash_count == 1

    # 新 worker 接管（模拟 run_replan 的租约写入）。
    await session.execute(
        update(AIWorkflowTask).where(AIWorkflowTask.id == task.id)
        .values(
            lease_owner="new-worker",
            lease_expires_at=_now() + timedelta(seconds=90),
            lease_token="new-token",
        )
    )

    # 旧 worker 迟到的失败回写必须变成 no-op（0 行变更）。
    from app.services.ai_assistant.v2.replan import _record_replan_error

    await _record_replan_error(
        session, task_id=task.id, user_id=user_id, worker_id="old-worker",
        code="replan_failed", message="late failure from dead worker",
    )
    task, _step = await _reload(session, task.id, step.id)
    assert task.lease_owner == "new-worker"
    assert task.lease_token == "new-token"
    assert task.replan_error_json is None
    assert task.last_error_code is None

    # fencing 原语：旧 token 释放 0 行，新 token 才生效。
    assert await release_task_lease(
        session, task_id=task.id, lease_token="old-token",
    ) == 0
    assert await release_task_lease(
        session, task_id=task.id, lease_token="new-token",
    ) == 1
    task, _step = await _reload(session, task.id, step.id)
    assert task.lease_owner is None
    assert task.lease_token is None


async def test_heartbeat_step_requires_current_token(session):
    _user, task, step = await _seed(session)
    token = await claim_step(
        session, task_id=task.id, step_key=step.step_key, worker_id="worker-a",
    )
    _task, before = await _reload(session, task.id, step.id)
    # 同一 identity-map 实例会被下一次 reload 原地更新，先取标量快照。
    before_expiry = before.lease_expires_at

    rows = await heartbeat_step(
        session, task_id=task.id, step_key=step.step_key,
        lease_token=token, lease_seconds=180,
    )
    assert rows == 1
    _task, after = await _reload(session, task.id, step.id)
    assert before_expiry is not None
    assert after.lease_expires_at > before_expiry

    assert await heartbeat_step(
        session, task_id=task.id, step_key=step.step_key,
        lease_token="stale-token", lease_seconds=180,
    ) == 0


def test_awaiting_reconciliation_actions_are_registered():
    allowed = ALLOWED_ACTIONS["awaiting_reconciliation"]
    assert {"reconcile_succeeded", "reconcile_not_executed", "cancel"} <= allowed
    assert "run" not in allowed
    assert "approve" not in allowed
    # P1-1：旧断言把 cancelled_with_effect 钉成空集 = 固化「债务无法收口」
    # 的缺陷（spec §7.6 要求取消后仍需对账）。对账两动作是收口，推进动作
    # 仍然关闭。
    cancelled = ALLOWED_ACTIONS["cancelled_with_effect"]
    assert cancelled == frozenset({
        "reconcile_succeeded", "reconcile_not_executed",
    })
    assert not cancelled & {"confirm_retry", "run", "retry", "approve"}


def test_unregistered_status_is_denied():
    with pytest.raises(WorkflowError) as exc:
        require_action(SimpleNamespace(status="not_a_registered_state"), "cancel")
    assert exc.value.code == "action_not_allowed"

    require_action(
        SimpleNamespace(status="awaiting_reconciliation"), "reconcile_succeeded",
    )
    with pytest.raises(WorkflowError):
        require_action(SimpleNamespace(status="awaiting_reconciliation"), "run")
