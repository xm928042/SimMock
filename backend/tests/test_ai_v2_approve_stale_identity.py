"""锁读后决策字段必须取「锁生效时的行值」（fake session TDD，不连库）。

覆盖三个同窗服务：approve_step / run_replan / execute_next_step。真实顺序：

- approve：路由 ``approve_v2_task_step`` 先 ``v2_owned_task`` 普通读（identity
  map 装入旧实例）→ 并发方提交 cancel/revision → 服务层 ``owned_task(lock=True)``。
- replan：路由 ``run_v2_task_replan`` 先普通读 → 服务层锁读（首锁 + LLM 后二锁）
  与 ``_record_replan_error`` 的二次锁读。
- execute：路由 ``run_v2_task_step`` 先普通读 → ``execute_next_step`` 锁读。

FOR UPDATE 只锁行、不刷新 identity map（真引擎语义由
``test_example_versions.py::test_locking_example_load_refreshes_identity_map``
钉住；``owned_task`` docstring 与 write_actions I-4 注释三处同证）。不加
``populate_existing`` 时 cancel/revision/status 门读到的是旧值。

Fake 只实现被触到的 SQL 面，并按 ORM 契约回放：
- 无 populate_existing 的 SELECT：identity map 有实例 → 原样返回（不刷新）；
- 带 populate_existing：从 backing（并发方已提交的行值）重读并覆盖实例属性；
- 对 steps 表的 UPDATE 可配置哨兵异常（证明「绕过门后继续 claim」）。
若 fake 不实现 reload，GREEN 用例会因未见 populate_seen 而失败——fake 自身
被自证用例钉住（自证样本不得比实现窄）。backing 是纯字典，无真实审批。
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

os.environ.setdefault(
    "SIMMOCK_DB_URL",
    "mysql+aiomysql://probe:probe@127.0.0.1:13306/simmock_probe_unused",
)
os.environ.setdefault(
    "SIMMOCK_JWT_SECRET", "probe-only-secret-key-0123456789abcdef0123",
)

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import dialect as _sqlite_dialect

from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import replan as replan_mod
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.workflow import (
    WorkflowError, approve_step, execute_next_step, step_digest,
)

_DIALECT = _sqlite_dialect()

_PLAN_JSON = {
    "plan_version": "2",
    "goal": "g",
    "summary": "s",
    "steps": [{
        "step_id": "step_a", "tool": "test.ext", "title": "t",
        "input": {"code": "c1"}, "depends_on": [],
    }],
    "clarifications": [],
}

# 并发方「已提交」的变体（backing 里只放发生变化的部分列）。
_CANCELLED = {"cancel_requested": 1, "status": "cancelling"}
_REVISION_BUMP = {"revision": 2}


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


async def _ok_executor(payload):
    return {"ok": True, "code": payload.code}


def _registry(*definitions: ToolDefinition) -> ToolRegistry:
    registry = ToolRegistry()
    for definition in definitions:
        registry.register(definition)
    registry.freeze()  # build_replan_messages 的清单要求已冻结
    return registry


def _read_tool() -> ToolDefinition:
    return ToolDefinition(
        name="test.ext", description="测试只读工具", input_model=_Input,
        action="read", required_rbac="project.read", executor=_ok_executor,
    )


def _perms() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


class _ReachedClaim(WorkflowError):
    """哨兵：基线允许穿过 cancel 门继续 claim（RED 证据）。"""

    def __init__(self):
        super().__init__("claim_reached")


def _make_task(**overrides) -> AIWorkflowTask:
    values = dict(
        id=1, user_id=7, request_text="r", goal="g", summary="s",
        plan_json=dict(_PLAN_JSON), plan_version=1, revision=1,
        status="awaiting_approval", cancel_requested=0, pause_requested=0,
    )
    values.update(overrides)
    return AIWorkflowTask(**values)


def _make_step(**overrides) -> AIWorkflowStep:
    values = dict(
        id=1, task_id=1, step_key="step_a", tool_name="test.ext",
        schema_version="1", input_json={"code": "c1"}, dependency_keys=[],
        status="awaiting_approval", attempts=0, crash_count=0,
    )
    values.update(overrides)
    return AIWorkflowStep(**values)


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None

    def scalars(self):
        return _Scalars(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class FakeSession:
    """backing = 并发方已提交的行值；identity = 预读后 identity map 里的旧实例。"""

    def __init__(self, backing, identity, *, raise_on_step_write=False):
        self.backing = backing
        self.identity = identity
        self.raise_on_step_write = raise_on_step_write
        self.added = []
        self.commits = 0
        self.populate_seen = 0
        self.last_reloaded = None
        self.step_populate_seen = 0
        self.step_last_reloaded = None
        self.step_writes = 0

    async def execute(self, stmt, *args, **kwargs):
        sql = str(stmt.compile(dialect=_DIALECT))
        upper = sql.upper()
        if upper.startswith(("UPDATE", "INSERT", "DELETE")):
            if "SIMMOCK_AI_WORKFLOW_STEPS" in upper:
                self.step_writes += 1
                if self.raise_on_step_write:
                    raise _ReachedClaim()
            return _Result([])
        opts = getattr(stmt, "_execution_options", {})
        if "simmock_ai_workflow_tasks" in sql:
            inst = self.identity.get((AIWorkflowTask, 1))
            if opts.get("populate_existing"):
                self.populate_seen += 1
                row = self.backing.get("task") or {}
                for name, value in row.items():
                    setattr(inst, name, value)
                self.last_reloaded = dict(row)
            return _Result([inst] if inst is not None else [])
        if "simmock_ai_workflow_steps" in sql:
            inst = self.identity.get((AIWorkflowStep, 1))
            if opts.get("populate_existing"):
                self.step_populate_seen += 1
                row = self.backing.get("step") or {}
                for name, value in row.items():
                    setattr(inst, name, value)
                self.step_last_reloaded = dict(row)
            return _Result([inst] if inst is not None else [])
        return _Result([])

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1

    async def flush(self):
        pass

    async def refresh(self, obj, *args, **kwargs):
        pass

    async def rollback(self):
        pass


def _session(task, step, task_row, step_row=None, *,
             raise_on_step_write=False) -> FakeSession:
    backing = {"task": dict(task_row)}
    if step_row is not None:
        backing["step"] = dict(step_row)
    return FakeSession(
        backing=backing,
        identity={(AIWorkflowTask, 1): task, (AIWorkflowStep, 1): step},
        raise_on_step_write=raise_on_step_write,
    )


async def _noop_authorize(_task, _step, _validated):
    return None


def _fake_settings() -> SimpleNamespace:
    return SimpleNamespace()


# ---------------------------------------------------------------------------
# fake 自证：契约本身
# ---------------------------------------------------------------------------


async def test_fake_reloads_only_with_populate_existing():
    """无 populate_existing 不刷新；有则按已提交行值重读。"""
    task = _make_task()
    session = _session(task, _make_step(), {"cancel_requested": 1})
    stmt = select(AIWorkflowTask).where(AIWorkflowTask.id == 1)
    (await session.execute(stmt)).scalar_one_or_none()
    assert task.cancel_requested == 0, "无 populate_existing 必须返回旧实例"

    fresh = (await session.execute(
        stmt.execution_options(populate_existing=True)
    )).scalar_one_or_none()
    assert fresh is task
    assert task.cancel_requested == 1, "populate_existing 必须按已提交行值重读"
    assert session.last_reloaded == {"cancel_requested": 1}


# ---------------------------------------------------------------------------
# approve_step
# ---------------------------------------------------------------------------


async def test_approve_rejects_cancel_committed_after_route_preread():
    """并发取消已提交后 approve 必须被拦：旧 identity map 实例不得放行。"""
    task, step = _make_task(), _make_step()
    digest = step_digest(task, step)
    session = _session(task, step, _CANCELLED)
    with pytest.raises(WorkflowError) as excinfo:
        await approve_step(
            session, task_id=1, step_key="step_a", user_id=7,
            digest=digest, registry=None,
        )
    assert excinfo.value.code == "task_cancelled"
    assert session.populate_seen == 1, "修复必须让锁读走 populate_existing"


async def test_approve_revision_if_match_reads_committed_revision():
    """If-Match revision 同理：并发 PATCH 已提交 revision=2，旧实例不得放行。"""
    task, step = _make_task(), _make_step()
    digest = step_digest(task, step)
    session = _session(task, step, _REVISION_BUMP)
    with pytest.raises(WorkflowError) as excinfo:
        await approve_step(
            session, task_id=1, step_key="step_a", user_id=7,
            digest=digest, revision=1, registry=None,
        )
    assert excinfo.value.code == "revision_conflict"
    assert session.populate_seen == 1


@pytest.mark.parametrize("step_status", ["failed", "completed"])
async def test_approve_rejects_step_terminal_committed_after_preread(
    step_status,
):
    """并发执行方已提交 step 终态：旧 awaiting_approval 实例不得放行。"""
    task_status = "failed" if step_status == "failed" else "awaiting_approval"
    task = _make_task(status=task_status)
    step = _make_step()
    digest = step_digest(task, step)
    # failed：执行失败同时把任务置 failed（failed 允许 approve，门在 step）；
    # completed：其它步骤仍待批，任务保持 awaiting_approval。
    task_row = {"status": task_status} if step_status == "failed" else {}
    session = _session(task, step, task_row, {"status": step_status})
    with pytest.raises(WorkflowError) as excinfo:
        await approve_step(
            session, task_id=1, step_key="step_a", user_id=7,
            digest=digest, registry=None,
        )
    assert excinfo.value.code == "step_not_approvable"
    assert step.status == step_status, "终态步骤不得被重置为 pending"
    assert session.commits == 0 and session.added == [], "拒绝时不得留审批痕迹"
    assert session.populate_seen == 1
    assert session.step_populate_seen == 1, (
        "step 锁读必须 populate_existing，否则终态不可见"
    )


async def test_approve_normal_path_still_succeeds():
    """P2：无并发变更时正常 approve 必须成功（防误杀方向只靠域回归）。"""
    task, step = _make_task(), _make_step()
    digest = step_digest(task, step)
    session = _session(task, step, {})
    returned = await approve_step(
        session, task_id=1, step_key="step_a", user_id=7,
        digest=digest, registry=None,
    )
    assert returned is step
    assert step.status == "pending"
    assert task.status == "queued"
    assert session.commits == 1
    assert session.added, "正常路径必须写审批快照"


# ---------------------------------------------------------------------------
# run_replan
# ---------------------------------------------------------------------------


def _replan_task() -> AIWorkflowTask:
    return _make_task(
        status="replanning", cancel_requested=0, replan_target_key="step_a",
        replan_feedback="改成删除",
    )


async def test_run_replan_cancel_committed_after_preread_never_reaches_llm(
    monkeypatch,
):
    """首锁：并发 cancel 已提交 → 必须在 build_replan_messages/LLM 之前拦截。"""
    task, step = _replan_task(), _make_step()
    # 只翻转 cancel 标志（status 门另行覆盖）：隔离首锁的取消门。
    session = _session(task, step, {"cancel_requested": 1})
    reached = []

    async def fake_llm(_settings, _messages):
        reached.append(True)
        raise RuntimeError("provider down")

    monkeypatch.setattr(replan_mod, "_call_llm", fake_llm)
    with pytest.raises(WorkflowError) as excinfo:
        await replan_mod.run_replan(
            session, task_id=1, user_id=7, worker_id="w1",
            settings=_fake_settings(), registry=_registry(_read_tool()),
            permissions=_perms(),
        )
    assert excinfo.value.code == "task_cancelled"
    assert reached == [], "取消已提交时不得进入 LLM"
    assert session.populate_seen == 1


async def test_run_replan_cancel_during_llm_discards_result(monkeypatch):
    """二锁：LLM 思考期间 cancel 提交 → 结果必须丢弃，不得进入 apply。"""
    task, step = _replan_task(), _make_step()
    session = _session(task, step, {})
    applied = []

    async def fake_llm(_settings, _messages):
        # 模拟思考期间并发 cancel 提交（锁读必须能看到）。
        session.backing["task"].update(_CANCELLED)
        return json.dumps(_PLAN_JSON)

    async def fake_apply(*_args, **_kwargs):
        applied.append(True)
        raise WorkflowError("apply_reached")

    monkeypatch.setattr(replan_mod, "_call_llm", fake_llm)
    monkeypatch.setattr(replan_mod, "_apply_single", fake_apply)
    with pytest.raises(WorkflowError) as excinfo:
        await replan_mod.run_replan(
            session, task_id=1, user_id=7, worker_id="w1",
            settings=_fake_settings(), registry=_registry(_read_tool()),
            permissions=_perms(),
        )
    assert excinfo.value.code == "task_cancelled"
    assert applied == [], "取消已提交时不得落库重排结果"
    assert session.populate_seen == 2, "首锁与二锁都必须 populate_existing"


async def test_record_replan_error_reads_committed_status(monkeypatch):
    """_record_replan_error 的锁后读也要取新行值：状态已变则不写错误。"""
    task, step = _replan_task(), _make_step()
    session = _session(task, step, {})

    async def fake_llm(_settings, _messages):
        session.backing["task"].update(_CANCELLED)
        raise RuntimeError("provider down")

    monkeypatch.setattr(replan_mod, "_call_llm", fake_llm)
    returned = await replan_mod.run_replan(
        session, task_id=1, user_id=7, worker_id="w1",
        settings=_fake_settings(), registry=_registry(_read_tool()),
        permissions=_perms(),
    )
    assert returned.replan_error_json is None, (
        "状态已不是 replanning：不得把错误写回已取消的任务"
    )
    assert returned.lease_owner is None
    assert session.populate_seen == 2, "首锁与错误回写锁都必须 populate_existing"


# ---------------------------------------------------------------------------
# execute_next_step
# ---------------------------------------------------------------------------


async def test_execute_cancel_committed_after_preread_never_claims():
    """并发 cancel 已提交 → execute_next_step 必须走取消收口，不得 claim。"""
    task = _make_task(status="queued")
    step = _make_step(status="pending")
    # 只翻转 cancel 标志（status 门由 require_action 另行覆盖）：隔离取消门。
    session = _session(
        task, step, {"cancel_requested": 1}, raise_on_step_write=True,
    )
    returned = await execute_next_step(
        session, task_id=1, user_id=7, worker_id="request-user-7",
        registry=_registry(_read_tool()), authorize=_noop_authorize,
        permissions=_perms(),
    )
    assert returned.status == "cancelled"
    assert step.status == "cancelled"
    assert session.step_writes == 0, "取消已提交时不得 claim/写步骤行"
    assert session.populate_seen == 1