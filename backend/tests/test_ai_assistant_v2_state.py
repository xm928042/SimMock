"""V2 任务状态机：集中式 action 矩阵。

新状态（replanning / awaiting_plan_confirmation）与既有状态共用一个
``status -> allowed actions`` 表。所有 mutating 入口先过 ``require_action``，
避免「某个新状态漏接门禁」——这类漏洞在评审里表现为「replanning 期间仍能
run/approve」，而不是报错。

这里同时钉住矩阵的覆盖率：workflow 里写出的每个 task.status 都必须在表中
有显式条目，新增状态却不加门禁会直接红。
"""
from __future__ import annotations

import ast
import pathlib

import pytest

from app.models.user import User
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.state import ALLOWED_ACTIONS, require_action
from app.services.ai_assistant.v2.workflow import (
    WorkflowError,
    create_task,
    pause_task,
    resume_task,
)


def test_replanning_blocks_run_and_approve():
    assert "run" not in ALLOWED_ACTIONS["replanning"]
    assert "approve" not in ALLOWED_ACTIONS["replanning"]
    assert "retry" not in ALLOWED_ACTIONS["replanning"]
    assert "cancel" in ALLOWED_ACTIONS["replanning"]


def test_awaiting_plan_confirmation_blocks_run():
    assert "run" not in ALLOWED_ACTIONS["awaiting_plan_confirmation"]
    assert "approve" not in ALLOWED_ACTIONS["awaiting_plan_confirmation"]
    assert "replan_confirm" in ALLOWED_ACTIONS["awaiting_plan_confirmation"]
    assert "replan_reject" in ALLOWED_ACTIONS["awaiting_plan_confirmation"]


def test_needs_clarification_cannot_approve_or_run():
    assert "approve" not in ALLOWED_ACTIONS["needs_clarification"]
    assert "run" not in ALLOWED_ACTIONS["needs_clarification"]


def test_needs_clarification_allows_edit_and_reject():
    # 2026-11-07 裁决：等补充信息不等于锁死——用户可以改步骤输入（保存
    # 后 review 会把无效 plan 打回 blocked），也可以驳回走重排；但批准/
    # 执行仍被 workflow 层的 needs_input 检查拦住，回答问题仍是唯一放行路。
    assert "edit" in ALLOWED_ACTIONS["needs_clarification"]
    assert "reject" in ALLOWED_ACTIONS["needs_clarification"]
    assert "cancel" in ALLOWED_ACTIONS["needs_clarification"]


def test_blocked_blocks_approve_and_run_but_allows_edit():
    # Task 4 裁决：blocking 只阻止 approve/run，不阻止保存。
    assert "approve" not in ALLOWED_ACTIONS["blocked"]
    assert "run" not in ALLOWED_ACTIONS["blocked"]
    assert "edit" in ALLOWED_ACTIONS["blocked"]


def test_terminal_states_allow_nothing():
    assert ALLOWED_ACTIONS["completed"] == frozenset()
    assert ALLOWED_ACTIONS["cancelled"] == frozenset()


def test_pause_only_where_task_can_advance_by_itself():
    """暂停只在任务会自行推进时出现（2026-11-16 用户实拍裁决）。

    awaiting_approval 是静止的人工地闸：没有正在执行的步骤，暂停只会把
    状态翻成 paused，再恢复又回到 awaiting_approval，对用户没有实际作用。
    queued/running 期间前端会按依赖链连续执行已放行的步骤，pause 能让
    自动链在下一步之前停下，恢复后继续。
    """
    assert "pause" not in ALLOWED_ACTIONS["awaiting_approval"]
    assert "pause" in ALLOWED_ACTIONS["queued"]
    assert "pause" in ALLOWED_ACTIONS["running"]
    assert "resume" in ALLOWED_ACTIONS["paused"]


def test_require_action_raises_workflow_error():
    task = type("T", (), {"status": "replanning"})()
    with pytest.raises(WorkflowError) as exc:
        require_action(task, "run")
    assert exc.value.code == "action_not_allowed"


def test_matrix_covers_every_written_status():
    """AST 遍历所有任务状态写入点：写出的字符串都要有矩阵条目。

    用 AST 而不是正则：条件表达式（`"a" if x else "b"`）里的两个分支都要
    计数，正则版本会漏掉其中一半。扫描面覆盖 v2 服务包与路由——新模块
    （如 replan.py）或路由里的状态写入同样不能绕过矩阵。
    """
    package = (
        pathlib.Path(__file__).resolve().parents[1]
        / "app/services/ai_assistant/v2"
    )
    sources = sorted(package.glob("*.py")) + [
        pathlib.Path(__file__).resolve().parents[1] / "app/routers/ai_assistant.py",
    ]
    written: set[str] = set()
    for source_path in sources:
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if not (
                    isinstance(target, ast.Attribute)
                    and target.attr == "status"
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "task"
                ):
                    continue
                for child in ast.walk(node.value):
                    if isinstance(child, ast.Constant) and isinstance(child.value, str):
                        written.add(child.value)
    missing = sorted(written - set(ALLOWED_ACTIONS))
    assert not missing, f"代码写出但矩阵缺条目的状态：{missing}"


def _clarify_plan() -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "创建项目",
        "summary": "需要先补充编码",
        "steps": [{
            "step_id": "create_project", "tool": "project.create",
            "title": "创建项目", "input": {"code": "abc", "name": "ABC"},
            "depends_on": [],
        }],
        "clarifications": [{
            "key": "project.code", "prompt": "项目编码是什么？", "required": True,
            "step_id": "create_project", "field_path": "input.code",
        }],
    })


async def test_resume_keeps_needs_clarification(session):
    """paused → resume 不能把「待补充信息」洗成 awaiting_approval。"""
    user = User(username="state-resume", password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_clarify_plan(), request_text="创建项目",
    )
    assert task.status == "needs_clarification"

    task.status = "paused"
    task.pause_requested = 1
    await session.commit()

    resumed = await resume_task(session, task_id=task.id, user_id=user.id)
    assert resumed.status == "needs_clarification"
    assert resumed.pause_requested == 0


async def test_pause_on_completed_task_is_rejected(session):
    user = User(username="state-pause", password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_clarify_plan(), request_text="创建项目",
    )
    task.status = "completed"
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await pause_task(session, task_id=task.id, user_id=user.id)
    assert exc.value.code == "action_not_allowed"


async def test_pause_on_awaiting_approval_is_rejected(session):
    """等待人批准时没有可暂停的执行：接口层也必须拒绝（前端靠矩阵隐藏按钮）。

    只改矩阵、不校验入口的话，旧客户端仍能 POST /pause 把静止任务翻成
    paused；这里用真实 pause_task 钉住入口门禁与矩阵同口径。
    """
    user = User(username="state-pause-approval", password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    task = await create_task(
        session, user_id=user.id, conversation_id=None, project_id=None,
        plan=_clarify_plan(), request_text="创建项目",
    )
    task.status = "awaiting_approval"
    await session.commit()

    with pytest.raises(WorkflowError) as exc:
        await pause_task(session, task_id=task.id, user_id=user.id)
    assert exc.value.code == "action_not_allowed"
