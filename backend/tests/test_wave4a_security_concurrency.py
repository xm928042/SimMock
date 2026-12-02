"""Wave 4A 高危面并发、状态机与安全鉴权回归测试。"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, text, update

from app.db import SessionLocal
from app.deps import lock_user_current, refresh_actor_current
from app.main import app
from app.models.ai_effect import AIWorkflowEffect
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services import outbound_guard as og
from app.services import upstream_snapshots as us_svc
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.v2 import effects as fx
from app.services.ai_assistant.v2 import replan as replan_svc
from app.services.ai_assistant.v2 import workflow as wf
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.registry import ToolDefinition, ToolRegistry
from app.services.ai_assistant.v2.reconcile import _actor_can_reconcile
from app.services.ai_assistant.v2.tools import build_registry


class _TestInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str


async def _ok_exec(payload):
    return {"ok": True, "code": payload.code}


def _ext_tool(name: str = "test.w4a_ext", executor=_ok_exec) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description="Wave4A test external effect",
        input_model=_TestInput,
        action="create",
        required_rbac="project.write",
        capability="variables",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
        effect_class="external_http",
        executor=executor,
    )


def _registry(*defs: ToolDefinition) -> ToolRegistry:
    reg = ToolRegistry()
    for d in defs:
        reg.register(d)
    reg.freeze()
    return reg


def _single_plan(tool: str = "test.w4a_ext", code: str = "c1") -> TaskPlan:
    return TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "w4a test",
        "summary": "single",
        "steps": [{
            "step_id": "s1",
            "tool": tool,
            "title": "s1",
            "input": {"code": code},
            "depends_on": [],
        }],
    })


def _all_perms() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


async def _mk_user(session, *, is_admin: bool = False, is_disabled: bool = False) -> User:
    u = User(
        username=f"w4a_{uuid.uuid4().hex[:8]}",
        password_hash=hash_password("p"),
        is_admin=is_admin,
        is_disabled=is_disabled,
    )
    session.add(u)
    await session.flush()
    return u


@pytest.mark.asyncio
async def test_be02_lock_effect_scope_uses_dedicated_conn_and_releases_on_rollback_and_cancel(
    session,
):
    """BE-02：业务 session 回滚、抛错或任务取消均不得泄漏 MySQL GET_LOCK。"""
    scope_key = f"w4a-scope-{uuid.uuid4().hex[:8]}"
    lock_name = fx.scope_lock_name(999999, scope_key)

    # 1. 内部业务 session.rollback() + 异常退出
    with pytest.raises(RuntimeError, match="boom"):
        async with fx.lock_effect_scope(session, user_id=999999, scope_key=scope_key):
            await session.rollback()
            raise RuntimeError("boom")

    # 另一连接立即可以获取同一把锁，说明锁已完整释放
    async with SessionLocal() as verify_s:
        got = (
            await verify_s.execute(
                text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}
            )
        ).scalar()
        assert int(got or 0) == 1
        await verify_s.execute(
            text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name}
        )

    # 2. 块内 CancelledError 也不得泄漏锁
    entered = asyncio.Event()
    release_gate = asyncio.Event()

    async def _runner():
        async with SessionLocal() as s1:
            async with fx.lock_effect_scope(
                s1, user_id=999999, scope_key=scope_key
            ):
                entered.set()
                await release_gate.wait()

    t = asyncio.create_task(_runner())
    await entered.wait()
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t

    async with SessionLocal() as verify_s2:
        got2 = (
            await verify_s2.execute(
                text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}
            )
        ).scalar()
        assert int(got2 or 0) == 1
        await verify_s2.execute(
            text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name}
        )


@pytest.mark.asyncio
async def test_be03_confirm_retry_refreshes_preloaded_task_and_effect(session):
    """BE-03：路由预载后若并发取消把 task 置为 cancelled_with_effect，confirm_retry 不得复活任务。"""
    u = await _mk_user(session)
    task = await wf.create_task(
        session,
        user_id=u.id,
        conversation_id=None,
        project_id=None,
        plan=_single_plan(),
        request_text="t",
    )
    eff = AIWorkflowEffect(
        effect_identity=uuid.uuid4().hex,
        task_id=task.id,
        step_key="s1",
        effect_ordinal=0,
        generation=0,
        tool_name="test.w4a_ext",
        input_digest="d" * 64,
        state="reconciled_not_executed",
        attempt_no=1,
        scope_epoch=1,
        dispatch_owner_token=uuid.uuid4().hex,
        effect_scope_key="k" * 64,
        user_id=u.id,
    )
    session.add(eff)
    task.status = "awaiting_reconciliation"
    await session.commit()
    eff_id = eff.id
    task_id = task.id

    async with SessionLocal() as s_actor:
        # 模拟 reconcile.confirm_retry 预载了旧 task/effect 到 identity map
        pre_eff = await s_actor.get(AIWorkflowEffect, eff_id)
        pre_task = await s_actor.get(AIWorkflowTask, task_id)
        assert pre_task.status == "awaiting_reconciliation"
        assert pre_eff.state == "reconciled_not_executed"

        # 并发取消提交
        async with SessionLocal() as s_cancel:
            await s_cancel.execute(
                update(AIWorkflowTask)
                .where(AIWorkflowTask.id == task_id)
                .values(status="cancelled_with_effect", cancel_requested=True)
            )
            await s_cancel.commit()

        with pytest.raises(wf.WorkflowError) as exc:
            await wf.confirm_retry(
                s_actor,
                task_id=task_id,
                step_key="s1",
                effect_ordinal=0,
                effect_id=eff_id,
                confirmation_token="tok-be03",
                reason="reconcile_not_executed",
                user_id=u.id,
            )
        assert exc.value.code == "action_not_allowed"


@pytest.mark.asyncio
async def test_be05_commit_rolled_back_does_not_park_in_awaiting_reconciliation(
    session, monkeypatch
):
    """BE-05：commit_effect 返回 commit_rolled_back 时，不得因对 prepared 做 CAS 错转 awaiting_reconciliation。"""
    u = await _mk_user(session)
    tool = _ext_tool("test.be05_rb")
    reg = _registry(tool)
    task = await wf.create_task(
        session,
        user_id=u.id,
        conversation_id=None,
        project_id=None,
        plan=_single_plan("test.be05_rb"),
        request_text="t",
    )
    step = (
        await session.execute(
            select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
        )
    ).scalar_one()
    await session.commit()
    await wf.approve_step(
        session,
        task_id=task.id,
        step_key="s1",
        user_id=u.id,
        digest=wf.step_digest(task, step),
        registry=reg,
    )

    async def _fake_commit_rb(sess, *, effect_ids):
        return "commit_rolled_back"

    monkeypatch.setattr(wf, "commit_effect", _fake_commit_rb)

    async def _allow(*a, **k):
        return None

    updated = await wf.execute_next_step(
        session,
        task_id=task.id,
        user_id=u.id,
        registry=reg,
        authorize=_allow,
        worker_id="w-be05",
        permissions=_all_perms(),
    )
    assert updated.status == "failed"
    step_after = (
        await session.execute(
            select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
        )
    ).scalar_one()
    assert step_after.status == "failed"
    assert step_after.error_code == "effect_dispatch_rolled_back"


@pytest.mark.asyncio
async def test_be06_commit_outcome_unknown_preserves_cancel_requested(
    session, monkeypatch
):
    """BE-06：commit_outcome_unknown 若同时存在 cancel_requested，任务必须落 cancelled_with_effect。"""
    u = await _mk_user(session)
    tool = _ext_tool("test.be06_unk")
    reg = _registry(tool)
    task = await wf.create_task(
        session,
        user_id=u.id,
        conversation_id=None,
        project_id=None,
        plan=_single_plan("test.be06_unk"),
        request_text="t",
    )
    step = (
        await session.execute(
            select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
        )
    ).scalar_one()
    await session.commit()
    await wf.approve_step(
        session,
        task_id=task.id,
        step_key="s1",
        user_id=u.id,
        digest=wf.step_digest(task, step),
        registry=reg,
    )

    async def _fake_commit_unk(sess, *, effect_ids):
        async with SessionLocal() as s_cancel:
            await s_cancel.execute(
                update(AIWorkflowTask)
                .where(AIWorkflowTask.id == task.id)
                .values(cancel_requested=True, status="cancelling")
            )
            await s_cancel.commit()
        return "commit_outcome_unknown"

    monkeypatch.setattr(wf, "commit_effect", _fake_commit_unk)

    async def _allow(*a, **k):
        return None

    updated = await wf.execute_next_step(
        session,
        task_id=task.id,
        user_id=u.id,
        registry=reg,
        authorize=_allow,
        worker_id="w-be06",
        permissions=_all_perms(),
    )
    assert updated.status == "cancelled_with_effect"


@pytest.mark.asyncio
async def test_be04_execute_next_step_success_respects_concurrent_cancel_after_lock(
    session,
):
    """BE-04：executor 执行期间若并发取消把 task 设为 cancelled_with_effect，收尾写回不得覆写。"""
    u = await _mk_user(session)

    async def _slow_exec(payload):
        async with SessionLocal() as s_cancel:
            await s_cancel.execute(
                update(AIWorkflowTask)
                .where(AIWorkflowTask.user_id == u.id)
                .values(status="cancelled_with_effect", cancel_requested=True)
            )
            await s_cancel.commit()
        return {"ok": True}

    tool = ToolDefinition(
        name="test.be04_read",
        description="read",
        input_model=_TestInput,
        action="read",
        required_rbac="project.read",
        effect_class="none",
        executor=_slow_exec,
    )
    reg = _registry(tool)
    task = await wf.create_task(
        session,
        user_id=u.id,
        conversation_id=None,
        project_id=None,
        plan=_single_plan("test.be04_read"),
        request_text="t",
    )
    step = (
        await session.execute(
            select(AIWorkflowStep).where(AIWorkflowStep.task_id == task.id)
        )
    ).scalar_one()
    step.status = "pending"
    task.status = "queued"
    await session.commit()

    async def _allow(*a, **k):
        return None

    updated = await wf.execute_next_step(
        session,
        task_id=task.id,
        user_id=u.id,
        registry=reg,
        authorize=_allow,
        worker_id="w-be04",
        permissions=_all_perms(),
    )
    assert updated.status == "cancelled_with_effect"


@pytest.mark.asyncio
async def test_be07_concurrent_same_user_replan_route_fenced_with_replan_busy(
    session, monkeypatch
):
    """BE-07：同用户并发调 /replan/run 必须分配不同 worker_id，第二次被 replan_busy 拦截且不双调 LLM。"""
    from types import SimpleNamespace
    from app.routers import ai_assistant as ai_router
    from app.services.ai_assistant import context_budget as cb_mod

    u = await _mk_user(session)
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "w4a be07",
        "summary": "create project",
        "steps": [{
            "step_id": "s1",
            "tool": "project.create",
            "title": "创建项目",
            "input": {"code": f"w4abe07-{uuid.uuid4().hex[:6]}", "name": "Wave4A BE07"},
            "depends_on": [],
        }],
    })
    task = await wf.create_task(
        session,
        user_id=u.id,
        conversation_id=None,
        project_id=None,
        plan=plan,
        request_text="创建项目",
    )
    await session.commit()
    await replan_svc.reject_step(
        session,
        task_id=task.id,
        user_id=u.id,
        step_key="s1",
        feedback="重试规划",
    )

    async def _fake_resolve_ai_settings(*a, **k):
        return SimpleNamespace(
            ai_config_id=None,
            model="fake-model",
            context_window=128000,
            max_tokens=1024,
        )

    monkeypatch.setattr(ai_router, "resolve_ai_settings", _fake_resolve_ai_settings)
    monkeypatch.setattr(cb_mod, "effective_context_window", lambda *a, **k: 128000)
    monkeypatch.setattr(replan_svc, "effective_context_window", lambda *a, **k: 128000)
    monkeypatch.setattr(replan_svc, "effective_max_tokens", lambda *a, **k: 1024)

    llm_entered = asyncio.Event()
    llm_release = asyncio.Event()
    llm_calls = 0

    async def _slow_llm(*a, **k):
        nonlocal llm_calls
        llm_calls += 1
        llm_entered.set()
        await llm_release.wait()
        raise RuntimeError("stop-test")

    monkeypatch.setattr(replan_svc, "_call_llm", _slow_llm)

    headers = {"Authorization": f"Bearer {create_access_token(u.username)}"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r1 = asyncio.create_task(
            client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
                headers=headers,
            )
        )
        try:
            try:
                await asyncio.wait_for(llm_entered.wait(), timeout=5.0)
            except TimeoutError as exc:
                detail = (
                    f"r1 done={r1.done()} res={(r1.result().status_code, r1.result().text)}"
                    if r1.done() and not r1.cancelled() and r1.exception() is None
                    else f"r1 done={r1.done()} exc={r1.exception() if r1.done() else None}"
                )
                raise AssertionError(f"r1 did not enter _call_llm: {detail}") from exc
            r2 = await client.post(
                f"/api/v1/ai/assistant/v2/tasks/{task.id}/replan/run",
                headers=headers,
            )
        finally:
            llm_release.set()
            await r1

    assert r2.status_code == 400, r2.text
    assert llm_calls == 1


@pytest.mark.asyncio
async def test_be09_upstream_cleanup_shields_timeout_restore_on_cancel(
    session, monkeypatch
):
    """BE-09：_maybe_cleanup 在 CancelledError 时仍通过 shield 恢复 innodb_lock_wait_timeout。"""
    executed_sql: list[str] = []

    class _FakeScalar:
        def __init__(self, val):
            self._v = val

        def scalar_one(self):
            return self._v

    class _FakeBind:
        class dialect:
            name = "mysql"

    class _FakeSession:
        bind = _FakeBind()

        async def execute(self, stmt, *a, **k):
            sql = str(stmt)
            executed_sql.append(sql)
            if "SELECT @@SESSION.innodb_lock_wait_timeout" in sql:
                return _FakeScalar(42)
            return _FakeScalar(None)

    async def _cancel_cleanup(*a, **k):
        raise asyncio.CancelledError()

    monkeypatch.setattr(us_svc, "cleanup_expired", _cancel_cleanup)
    us_svc._last_cleanup.clear()
    with pytest.raises(asyncio.CancelledError):
        await us_svc._maybe_cleanup(_FakeSession(), 919191)

    assert "SET SESSION innodb_lock_wait_timeout=1" in executed_sql
    assert "SET SESSION innodb_lock_wait_timeout=42" in executed_sql


@pytest.mark.asyncio
async def test_sec01_sec02_sec03_sec04_authz_and_outbound_guard(
    session, monkeypatch
):
    """SEC-01/02/03/04：禁用用户当前读拒签、reconcile 去除短路、update_project 刷新身份、sqlite_data_dir 回落环境变量。"""
    owner = await _mk_user(session)
    admin = await _mk_user(session, is_admin=True)
    proj = Project(code=f"w4a-{uuid.uuid4().hex[:6]}", name="p", owner_id=owner.id)
    session.add(proj)
    await session.flush()

    # SEC-01：is_disabled=True 用户调用 lock_user_current / refresh_actor_current 必须返回 None
    owner.is_disabled = True
    await session.commit()
    assert await lock_user_current(session, owner) is None
    assert await refresh_actor_current(session, owner) is None
    owner.is_disabled = False
    await session.commit()

    # SEC-02：task.user_id == actor.id，但被移除成员 / 降级 viewer / 禁用后，_actor_can_reconcile 必须返回 False
    member = await _mk_user(session)
    pm = ProjectMember(project_id=proj.id, user_id=member.id, role="member")
    session.add(pm)
    await session.flush()
    task_m = await wf.create_task(
        session,
        user_id=member.id,
        conversation_id=None,
        project_id=proj.id,
        plan=_single_plan(),
        request_text="t",
    )
    await session.commit()

    assert await _actor_can_reconcile(session, task=task_m, actor=member) is True
    # 降级成 viewer -> False
    pm.role = "viewer"
    await session.commit()
    assert await _actor_can_reconcile(session, task=task_m, actor=member) is False
    # 恢复 member 但禁用账号 -> False
    pm.role = "member"
    member.is_disabled = True
    await session.commit()
    assert await _actor_can_reconcile(session, task=task_m, actor=member) is False

    # 无项目归属任务若原创建者被禁用 -> False
    task_no_proj = await wf.create_task(
        session,
        user_id=member.id,
        conversation_id=None,
        project_id=None,
        plan=_single_plan(),
        request_text="t",
    )
    await session.commit()
    assert await _actor_can_reconcile(session, task=task_no_proj, actor=member) is False

    # SEC-03：update_project 在原 admin 对象内存未刷新、库内已降权时必须拒绝
    stale_admin = User(id=admin.id, username=admin.username, is_admin=True)
    admin.is_admin = False
    await session.commit()
    tools_reg = build_registry(session, stale_admin)
    upd_tool = tools_reg.get("project.update")
    assert upd_tool is not None
    upd_input = upd_tool.input_model(
        project_id=proj.id,
        name="hijacked",
        expected_version=None,
    )
    with pytest.raises(wf.WorkflowError) as exc:
        await upd_tool.executor(upd_input)
    assert exc.value.code == "project_write_forbidden"

    # SEC-04：get_sqlite_data_dir 在读库抛错且配置了 SIMMOCK_SQLITE_DATA_DIR 时不得退化成 ""
    from app.config import get_settings as _gs

    monkeypatch.setattr(og, "_read_setting_sync", lambda k: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setenv("SIMMOCK_SQLITE_DATA_DIR", "/srv/sqlite_safe")
    _gs.cache_clear()
    try:
        assert og.get_sqlite_data_dir() == "/srv/sqlite_safe"
    finally:
        _gs.cache_clear()


@pytest.mark.asyncio
async def test_a2_lock_effect_scope_invalidates_conn_when_release_fails(
    monkeypatch,
):
    """A2 回归：RELEASE_LOCK 失败时必须 invalidate 废弃该连接，防止带会话级 GET_LOCK 归还连接池。"""
    invalidated = False
    exec_calls: list[str] = []

    class _ScalarOne:
        def scalar(self):
            return 1

    class _FakeConn:
        async def execute(self, stmt, params=None):
            sql = str(stmt)
            exec_calls.append(sql)
            if "RELEASE_LOCK" in sql:
                raise RuntimeError("release failed")
            return _ScalarOne()

        async def commit(self):
            pass

        async def invalidate(self):
            nonlocal invalidated
            invalidated = True

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeEngine:
        def connect(self):
            return _FakeConn()

    class _FakeSess:
        bind = _FakeEngine()

    async with fx.lock_effect_scope(_FakeSess(), user_id=7, scope_key="s"):
        pass

    assert any("GET_LOCK" in c for c in exec_calls)
    assert any("RELEASE_LOCK" in c for c in exec_calls)
    assert invalidated is True


@pytest.mark.asyncio
async def test_a4_delegated_reconcile_confirm_retry_works_when_creator_disabled(
    session,
):
    """A4 回归：原创建者已禁用时，在职项目成员委派调用 reconcile.confirm_retry 应放行；禁用者直接调 workflow.confirm_retry 仍被拒。"""
    from app.services.ai_assistant.v2.reconcile import confirm_retry as reconcile_confirm_retry

    creator = await _mk_user(session)
    active_member = await _mk_user(session)
    proj = Project(code=f"a4-{uuid.uuid4().hex[:6]}", name="a4", owner_id=active_member.id)
    session.add(proj)
    await session.flush()
    session.add(ProjectMember(project_id=proj.id, user_id=creator.id, role="member"))
    await session.flush()

    task = await wf.create_task(
        session,
        user_id=creator.id,
        conversation_id=None,
        project_id=proj.id,
        plan=_single_plan(),
        request_text="t",
    )
    eff = AIWorkflowEffect(
        effect_identity=uuid.uuid4().hex,
        task_id=task.id,
        step_key="s1",
        effect_ordinal=0,
        generation=0,
        tool_name="test.w4a_ext",
        input_digest="d" * 64,
        state="reconciled_not_executed",
        attempt_no=1,
        scope_epoch=1,
        dispatch_owner_token=uuid.uuid4().hex,
        effect_scope_key="k" * 64,
        user_id=creator.id,
    )
    session.add(eff)
    task.status = "awaiting_reconciliation"
    creator.is_disabled = True
    await session.commit()

    # 1. 禁用者本人直接调用 workflow.confirm_retry -> 拒绝
    with pytest.raises(wf.WorkflowError) as exc_direct:
        await wf.confirm_retry(
            session,
            task_id=task.id,
            step_key="s1",
            effect_ordinal=0,
            effect_id=eff.id,
            confirmation_token="tok-a4-direct",
            reason="reconcile_not_executed",
            user_id=creator.id,
        )
    assert exc_direct.value.code == "ai_permission_denied"

    # 2. 在职项目 owner/成员通过 reconcile.confirm_retry 委派重发 -> 放行并记录委派审计
    gen_row = await reconcile_confirm_retry(
        session,
        task_id=task.id,
        effect_id=eff.id,
        actor=active_member,
        confirmation_token="tok-a4-delegated",
        reason="reconcile_not_executed",
    )
    assert gen_row.from_generation == 0
    assert gen_row.token == "tok-a4-delegated"
