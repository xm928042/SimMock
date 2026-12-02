"""Wave 8B 回归测试：AI v2 失租回滚、提交后删图、对账锁读、目录授权、长正文还原、账本重试与全部 Defer 项。"""
from __future__ import annotations

import base64
import hashlib
import json
import uuid
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.db import SessionLocal
from app.errors import AppError
from app.main import app
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation
from app.models.ai_effect import AIWorkflowEffect, AIWorkflowEffectScope
from app.models.ai_image import AIImage
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.directory import Directory
from app.models.project import Project
from app.models.storage_object import StorageObject
from app.models.user_ai_permissions import UserAIPermission
from app.models.user import User
from app.routers import port as port_router
from app.routers import users as users_router
from app.security import create_access_token, hash_password
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services import ai_image_cleanup
from app.services.ai_assistant.v2 import body_text as bt
from app.services.ai_assistant.v2 import effects as ef
from app.services.ai_assistant.v2 import replan as rp
from app.services.ai_assistant.v2 import workflow as wf
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.ai_assistant.v2.tools import build_registry
from app.services.resource_delete import delete_bank_operation
from app.services.secret_box import encrypt_secret


async def _seed_user_project(session, tag: str, *, is_admin: bool = False):
    u = User(
        username=f"w8b-{tag}-{uuid.uuid4().hex[:6]}",
        password_hash=hash_password("p"),
        is_admin=is_admin,
    )
    session.add(u)
    await session.flush()
    p = Project(
        name=f"w8b-{tag}",
        code=f"w8b-{tag}-{uuid.uuid4().hex[:6]}",
        owner_id=u.id,
    )
    session.add(p)
    await session.flush()
    await session.commit()
    return u, p


@pytest.mark.asyncio
async def test_fenced_platform_db_write_rolls_back_instead_of_committing(monkeypatch):
    """P0: platform_db_write 失租时（committed != 1 且无账本句柄）必须回滚工具写入。"""
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as s:
        u = User(username=f"w8b-fence-{tag}", password_hash=hash_password("p"))
        s.add(u)
        await s.flush()
        p = Project(name=f"p-{tag}", code=f"w8b-fence-{tag}", owner_id=u.id)
        s.add(p)
        await s.commit()
        uid, proj_id = int(u.id), int(p.id)

    try:
        async with SessionLocal() as s:
            u = await s.get(User, uid)
            plan = TaskPlan.model_validate({
                "plan_version": "2",
                "goal": "create var",
                "summary": "create var",
                "steps": [{
                    "step_id": "s1",
                    "tool": "bank_variable.create",
                    "title": "建变量",
                    "input": {"project_id": proj_id, "name": f"fenced_{tag}", "value": "v1", "scope": "global"},
                    "depends_on": [],
                }],
            })
            task = await wf.create_task(
                s, user_id=uid, conversation_id=None, project_id=proj_id, plan=plan, request_text="v",
            )
            task_id = int(task.id)
            step = (await wf.task_steps(s, task_id=task_id))[0]
            await wf.approve_step(
                s, task_id=task_id, step_key=step.step_key,
                user_id=uid, digest=wf.step_digest(task, step),
            )

            async def fake_commit_step(*a, **kw):
                return 0  # 模拟租约被另一 Worker 抢占

            monkeypatch.setattr(wf, "commit_step", fake_commit_step)

            async def fake_auth(_t, _s, _d):
                return None

            out_task = await wf.execute_next_step(
                s, task_id=task_id, user_id=uid, worker_id="worker-a",
                registry=build_registry(s, u),
                authorize=fake_auth,
                permissions=UserAIPermissions(True, True, True, True),
            )
            assert out_task.id == task_id

        async with SessionLocal() as check_s:
            leaked = (await check_s.execute(
                select(BankVariable).where(
                    BankVariable.project_id == proj_id,
                    BankVariable.name == f"fenced_{tag}",
                )
            )).scalar_one_or_none()
            assert leaked is None, "失租围栏失败时不得提交 platform_db_write 的变量写入"
    finally:
        async with SessionLocal() as s:
            await s.execute(text("DELETE FROM simmock_bank_variables WHERE project_id = :pid"), {"pid": proj_id})
            await s.execute(text("DELETE FROM simmock_ai_workflow_approval_records WHERE task_id IN (SELECT id FROM simmock_ai_workflow_tasks WHERE project_id = :pid)"), {"pid": proj_id})
            await s.execute(text("DELETE FROM simmock_ai_workflow_steps WHERE task_id IN (SELECT id FROM simmock_ai_workflow_tasks WHERE project_id = :pid)"), {"pid": proj_id})
            await s.execute(text("DELETE FROM simmock_ai_workflow_tasks WHERE project_id = :pid"), {"pid": proj_id})
            await s.execute(text("DELETE FROM simmock_projects WHERE id = :pid"), {"pid": proj_id})
            await s.execute(text("DELETE FROM simmock_users WHERE id = :uid"), {"uid": uid})
            await s.commit()


@pytest.mark.asyncio
async def test_simmock_session_post_commit_image_purge_atomicity_and_rollback():
    """P1 + Wave 7B Defer P2: SimMockAsyncSession 消除内层 commit，回滚全保、提交后回收 StorageObject。"""
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as s:
        assert getattr(s, "_supports_post_commit_purge", False) is True
        u = User(username=f"w8b-img-{tag}", password_hash="x")
        s.add(u)
        await s.flush()
        p = Project(name=f"p-{tag}", code=f"w8b-img-{tag}", owner_id=u.id)
        s.add(p)
        await s.flush()
        op = BankOperation(project_id=p.id, name="op-img", op_type="db_query", sql_text="SELECT 1")
        s.add(op)
        await s.flush()
        conv = AIConversation(user_id=u.id, scope="bank_op", project_id=p.id, op_id=op.id, title="c")
        s.add(conv)
        await s.flush()
        raw = f"w8b-{tag}".encode()
        obj = StorageObject(
            source="db", mime="image/webp", size_bytes=len(raw), thumb_size_bytes=0,
            sha256=hashlib.sha256(raw).hexdigest(), content_b64=base64.b64encode(raw).decode(),
        )
        s.add(obj)
        await s.flush()
        img = AIImage(user_id=u.id, conversation_id=conv.id, object_id=obj.id)
        s.add(img)
        await s.commit()
        uid, pid, op_id, conv_id, img_id, obj_id = (
            int(u.id), int(p.id), int(op.id), int(conv.id), int(img.id), int(obj.id),
        )

    try:
        # 1) 外层失败回滚：delete_bank_operation 不触发内层 commit，StorageObject/BankOperation/AIImage 全部保住
        async with SessionLocal() as s:
            await delete_bank_operation(s, op_id=op_id, project_id=pid, dry_run=False)
            assert s.info.get("_pending_purge_object_ids") == {obj_id}
            await s.rollback()
            assert "_pending_purge_object_ids" not in s.info

        async with SessionLocal() as s:
            assert await s.get(BankOperation, op_id) is not None
            assert await s.get(AIImage, img_id) is not None
            assert await s.get(StorageObject, obj_id) is not None

        # 2) 外层成功 commit()：先原子提交业务删除，再 post-commit 清理 StorageObject
        async with SessionLocal() as s:
            outcome = await delete_bank_operation(s, op_id=op_id, project_id=pid, dry_run=False)
            assert outcome.applied is True
            await s.commit()

        async with SessionLocal() as s:
            assert await s.get(BankOperation, op_id) is None
            assert await s.get(AIConversation, conv_id) is None
            assert await s.get(AIImage, img_id) is None
            assert await s.get(StorageObject, obj_id) is None
    finally:
        async with SessionLocal() as s:
            await s.execute(text("DELETE FROM simmock_ai_images WHERE id = :id"), {"id": img_id})
            await s.execute(text("DELETE FROM simmock_storage_objects WHERE id = :id"), {"id": obj_id})
            await s.execute(text("DELETE FROM simmock_ai_conversations WHERE id = :id"), {"id": conv_id})
            await s.execute(text("DELETE FROM simmock_bank_operations WHERE id = :id"), {"id": op_id})
            await s.execute(text("DELETE FROM simmock_projects WHERE id = :id"), {"id": pid})
            await s.execute(text("DELETE FROM simmock_users WHERE id = :id"), {"id": uid})
            await s.commit()


@pytest.mark.asyncio
async def test_reconcile_multi_ordinal_under_concurrent_repeatable_read():
    """P1: REPEATABLE READ 下双 ordinal 对账不得因 _slot_latest_states 读旧快照导致任务永久卡死。"""
    from app.services.ai_assistant.v2.reconcile import reconcile_succeeded

    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as s:
        u = User(username=f"w8b-rec-{tag}", password_hash="x", is_admin=True)
        s.add(u)
        await s.flush()
        task = AIWorkflowTask(
            user_id=u.id, status="awaiting_reconciliation", request_text="r",
            goal="r", summary="r", plan_json={"plan_version": "2", "goal": "r", "summary": "r", "steps": []},
        )
        s.add(task)
        await s.flush()
        step = AIWorkflowStep(
            task_id=task.id, step_key="s1", tool_name="bank_operation.execute",
            input_json={}, dependency_keys=[], status="awaiting_reconciliation",
            idempotency_key=f"rec-{tag}",
        )
        s.add(step)
        scope = AIWorkflowEffectScope(user_id=u.id, effect_scope_key=f"sc-{tag}")
        s.add(scope)
        await s.flush()
        e0 = AIWorkflowEffect(
            effect_identity=f"id0-{tag}", task_id=task.id, step_key="s1",
            effect_ordinal=0, generation=0, input_digest="d", state="ambiguous",
            effect_scope_key=f"sc-{tag}", user_id=u.id,
        )
        e1 = AIWorkflowEffect(
            effect_identity=f"id1-{tag}", task_id=task.id, step_key="s1",
            effect_ordinal=1, generation=0, input_digest="d", state="ambiguous",
            effect_scope_key=f"sc-{tag}", user_id=u.id,
        )
        s.add_all([e0, e1])
        await s.commit()
        uid, tid, sid, e0_id, e1_id = int(u.id), int(task.id), int(step.id), int(e0.id), int(e1.id)

    try:
        async with SessionLocal() as sa, SessionLocal() as sb:
            # sa 先读建立早于 sb 提交的 ReadView
            await sa.execute(select(AIWorkflowEffect).where(AIWorkflowEffect.task_id == tid))
            actor_b = await sb.get(User, uid)
            eff_b = await sb.get(AIWorkflowEffect, e1_id)
            await reconcile_succeeded(sb, effect=eff_b, actor=actor_b, evidence="ok1")

            actor_a = await sa.get(User, uid)
            eff_a = await sa.get(AIWorkflowEffect, e0_id)
            await reconcile_succeeded(sa, effect=eff_a, actor=actor_a, evidence="ok0")

        async with SessionLocal() as check_s:
            t_final = await check_s.get(AIWorkflowTask, tid)
            s_final = await check_s.get(AIWorkflowStep, sid)
            assert s_final.status == "completed"
            assert t_final.status == "completed"
    finally:
        async with SessionLocal() as s:
            await s.execute(text("DELETE FROM simmock_ai_workflow_effects WHERE task_id = :tid"), {"tid": tid})
            await s.execute(text("DELETE FROM simmock_ai_workflow_effect_scopes WHERE user_id = :uid"), {"uid": uid})
            await s.execute(text("DELETE FROM simmock_ai_workflow_steps WHERE task_id = :tid"), {"tid": tid})
            await s.execute(text("DELETE FROM simmock_ai_workflow_tasks WHERE id = :tid"), {"tid": tid})
            await s.execute(text("DELETE FROM simmock_users WHERE id = :uid"), {"uid": uid})
            await s.commit()


@pytest.mark.asyncio
async def test_resolve_step_grant_target_supports_directory_id(session):
    """P1: resolve_step_grant_target 支持字面量与 $ref directory_id 解析目标项目。"""
    u, proj = await _seed_user_project(session, "dirg")
    d = Directory(project_id=proj.id, name="d1")
    session.add(d)
    await session.flush()
    await session.commit()

    prior = SimpleNamespace(step_key="mk", output_json={"id": d.id})
    s_lit = SimpleNamespace(input_json={"directory_id": d.id, "name": "d1b"})
    s_ref = SimpleNamespace(input_json={"directory_id": {"$ref": "step_output", "step_id": "mk", "path": "/id"}})
    s_bool = SimpleNamespace(input_json={"directory_id": True, "project_id": True})

    assert await wf.resolve_step_grant_target(session, step=s_lit, steps=[]) == proj.id
    assert await wf.resolve_step_grant_target(session, step=s_ref, steps=[prior]) == proj.id
    assert await wf.resolve_step_grant_target(session, step=s_bool, steps=[]) is None


@pytest.mark.asyncio
async def test_restore_plan_bodies_handles_clarifications_over_2kb(session):
    """P1: >2KB response_body 在非提案澄清路径还原正文并通过校验且不丢全文。"""
    u, proj = await _seed_user_project(session, "body")
    session.add(UserAIPermission(user_id=u.id, allow_create=True, allow_update=True, allow_delete=True, allow_datasource_query=True))
    api = Api(project_id=proj.id, method="POST", path="/big")
    session.add(api)
    await session.commit()

    big_body = json.dumps({"payload": "x" * 2600})
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "big body",
        "summary": "big body",
        "clarifications": [{
            "key": "c_name",
            "step_id": "s1",
            "field_path": "input.name",
            "prompt": "模板名称",
            "required": True,
        }],
        "steps": [{
            "step_id": "s1",
            "tool": "api_example.create",
            "title": "建大模板",
            "input": {"api_id": api.id, "status_code": 200, "response_body": big_body},
            "depends_on": [],
        }],
    })
    task = await wf.create_task(
        session, user_id=u.id, conversation_id=None, project_id=proj.id, plan=plan, request_text="big",
    )
    steps = await wf.task_steps(session, task_id=task.id)
    assert steps[0].body_text == big_body
    assert task.plan_json["steps"][0]["input"].get("body_truncated") is True

    restored = bt.restore_plan_bodies(task.plan_json, steps)
    assert restored["steps"][0]["input"]["response_body"] == big_body
    assert "body_truncated" not in restored["steps"][0]["input"]

    tok = create_access_token(u.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            f"/api/v1/ai/assistant/v2/tasks/{task.id}/clarifications",
            headers={"Authorization": f"Bearer {tok}"},
            json={"answers": {"c_name": "filled-name"}, "revision": task.revision},
        )
    assert res.status_code == 200, res.text[:500]
    steps_after = await wf.task_steps(session, task_id=task.id)
    assert steps_after[0].body_text == big_body


@pytest.mark.asyncio
async def test_ledger_generation_scoped_approval_and_failed_known_retry(session):
    """P1: confirm_retry 后批准写新审批记录；failed_known 重试分配新代且不撞唯一键。"""
    u, proj = await _seed_user_project(session, "led")
    op = BankOperation(project_id=proj.id, name="op-led", op_type="db_query", sql_text="SELECT 1")
    session.add(op)
    await session.commit()

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "exec op",
        "summary": "exec op",
        "steps": [{
            "step_id": "s1",
            "tool": "bank.operation.run",
            "title": "跑操作",
            "input": {"op_id": op.id},
            "depends_on": [],
        }],
    })
    task = await wf.create_task(
        session, user_id=u.id, conversation_id=None, project_id=proj.id, plan=plan, request_text="run",
    )
    defn = SimpleNamespace(
        name="bank.operation.run",
        schema_version="2",
        capability="bank_op",
        effect_class="external_sql_read",
        approval_mode="per_action",
        effect_ordinals=(0,),
        requires_impact=False,
        requires_project=False,
        grant_mode="none",
        grant_action=None,
        action="read",
    )
    fake_reg = SimpleNamespace(get=lambda _n: defn)
    step = (await wf.task_steps(session, task_id=task.id))[0]

    # 1) failed_known 落账后调 retry_failed_step 必须分配 generation=1
    eff0 = await ef.prepare_effect(
        session, task=task, step=step, definition=defn,
        effect_ordinal=0, generation=0,
    )
    owner1 = await ef.dispatch_effect(
        session, effect_id=eff0.id, owner_token=eff0.dispatch_owner_token,
    )
    assert await ef.mark_effect_outcome(
        session, effect_id=eff0.id, owner_token=owner1, state="failed_known",
    ) == 1
    step.status = "failed"
    task.status = "failed"
    await session.commit()

    await wf.retry_failed_step(session, task_id=task.id, step_key="s1", user_id=u.id)
    assert await ef.current_generation(
        session, task_id=task.id, step_key="s1", effect_ordinal=0,
    ) == 1

    # 旧代次 prepare_effect 显式拒绝而非抛 IntegrityError
    with pytest.raises(wf.WorkflowError) as ei:
        await ef.prepare_effect(
            session, task=task, step=step, definition=defn,
            effect_ordinal=0, generation=0,
        )
    assert ei.value.code == "effect_generation_exhausted"

    # 2) 新代次尚无 effect 行时，_unconsumed_effect_ordinals 必须返回 (0,) 并创建新审批记录
    step_refreshed = (await wf.task_steps(session, task_id=task.id))[0]
    assert await wf._unconsumed_effect_ordinals(
        session, step=step_refreshed, definition=defn,
    ) == (0,)
    task_refreshed = await session.get(AIWorkflowTask, task.id)
    await wf.approve_step(
        session, task_id=task.id, step_key="s1", user_id=u.id,
        digest=wf.step_digest(task_refreshed, step_refreshed), registry=fake_reg,
    )
    eff1 = await ef.prepare_effect(
        session, task=task, step=step_refreshed, definition=defn,
        effect_ordinal=0, generation=1,
    )
    assert eff1.generation == 1 and eff1.id != eff0.id


@pytest.mark.asyncio
async def test_bank_variable_audit_snapshot_before_and_probe_error_redaction(session, monkeypatch):
    """P2: update_bank_variable snapshot_before 记录改前值；probe_thinking 错误经脱敏。"""
    u, proj = await _seed_user_project(session, "p2", is_admin=True)
    var = BankVariable(project_id=proj.id, name="old_key", value="v", scope="global", api_id=None)
    cfg = AIConfig(
        scope="system", name="sys", base_url="https://api.example.com/v1",
        model="gpt-4o", api_key_enc=encrypt_secret("sk-supersecret123456"),
    )
    session.add_all([var, cfg])
    await session.commit()

    registry = build_registry(session, u)
    defn = registry.get("bank_variable.update")
    inp = defn.input_model.model_validate({
        "project_id": proj.id, "var_id": var.id, "name": "new_key",
    })
    await defn.executor(inp)
    await session.commit()
    audit = (await session.execute(
        select(AuditLog).where(
            AuditLog.project_id == proj.id,
            AuditLog.resource_type == "bank_variable",
            AuditLog.action == "update",
        )
    )).scalar_one()
    assert audit.snapshot_before["name"] == "old_key"
    assert audit.snapshot_after["name"] == "new_key"

    import app.services.thinking_probe as thinking_probe_svc

    async def boom_probe(*a, **kw):
        raise RuntimeError("connect failed Bearer sk-leak-token-abcdef at https://user:pw@evil.local")

    monkeypatch.setattr(thinking_probe_svc, "probe_thinking", boom_probe)

    tok = create_access_token(u.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            f"/api/v1/ai-configs/{cfg.id}/probe-thinking",
            headers={"Authorization": f"Bearer {tok}"},
        )
    assert res.status_code == 200, res.text[:400]
    pe = res.json().get("probed_error") or ""
    assert "sk-leak-token" not in pe and "user:pw@" not in pe


@pytest.mark.asyncio
async def test_defer_items_n1_and_f4(session):
    """Defer N1 + F4: error_key 白名单优先于 empty-host；超长目录名使用独立 errors.import.dirNameTooLong。"""
    with pytest.raises(ValueError):
        await users_router._validate_outbound_save("", "base_url", error_key="errors.invalid.key")

    u, proj = await _seed_user_project(session, "f4")
    with pytest.raises(AppError) as ei:
        await port_router._ensure_directory(session, proj.id, "/" + ("x" * 101), {}, [0])
    assert ei.value.key == "errors.import.dirNameTooLong"
    assert ei.value.params == {"p1": "101"}


@pytest.mark.asyncio
async def test_drain_pending_image_purges_isolates_read_views_between_objects(monkeypatch):
    """W8B-R1-01: drain 第 1 个 oid 未删除时必须 rollback，避免后续 oid 在旧 ReadView 误删新引用。"""
    tag = uuid.uuid4().hex[:6]
    orig_gc_single = ai_image_cleanup._gc_single_object
    injected = {"done": False}
    u_id = conv_id = oid1 = oid2 = img1_id = img2_id = None

    async with SessionLocal() as s:
        u = User(username=f"w8b-rv-{tag}", password_hash=hash_password("p"))
        s.add(u)
        await s.flush()
        u_id = int(u.id)
        conv = AIConversation(user_id=u.id, scope="global", title="rv")
        s.add(conv)
        await s.flush()
        conv_id = int(conv.id)
        raw1 = f"rv1-{tag}".encode()
        raw2 = f"rv2-{tag}".encode()
        o1 = StorageObject(
            source="db",
            mime="image/webp",
            size_bytes=len(raw1),
            thumb_size_bytes=0,
            sha256=hashlib.sha256(raw1).hexdigest(),
            content_b64=base64.b64encode(raw1).decode(),
        )
        o2 = StorageObject(
            source="db",
            mime="image/webp",
            size_bytes=len(raw2),
            thumb_size_bytes=0,
            sha256=hashlib.sha256(raw2).hexdigest(),
            content_b64=base64.b64encode(raw2).decode(),
        )
        s.add_all([o1, o2])
        await s.flush()
        oid1, oid2 = min(int(o1.id), int(o2.id)), max(int(o1.id), int(o2.id))
        # oid1 仍被 img1 引用（drain 时 removed=False），oid2 暂未引用
        img1 = AIImage(user_id=u.id, conversation_id=conv.id, object_id=oid1)
        s.add(img1)
        await s.flush()
        img1_id = int(img1.id)
        await s.commit()

    async def patched_gc(gc_sess, oid, *, candidate_child_ids=None):
        res = await orig_gc_single(gc_sess, oid, candidate_child_ids=candidate_child_ids)
        if oid == oid1 and not injected["done"]:
            injected["done"] = True
            # 在另一个已提交事务里为 oid2 新增引用（模拟并发 sha256 去重上传）
            async with SessionLocal() as s2:
                img2 = AIImage(user_id=u_id, conversation_id=conv_id, object_id=oid2)
                s2.add(img2)
                await s2.flush()
                nonlocal img2_id
                img2_id = int(img2.id)
                await s2.commit()
        return res

    monkeypatch.setattr(ai_image_cleanup, "_gc_single_object", patched_gc)
    try:
        removed_count = await ai_image_cleanup.drain_pending_image_purges({oid1, oid2})
        assert removed_count == 0
        async with SessionLocal() as check_s:
            assert await check_s.get(StorageObject, oid2) is not None
    finally:
        async with SessionLocal() as clean_s:
            await clean_s.execute(text("DELETE FROM simmock_ai_images WHERE id IN (:i1, :i2)"), {"i1": img1_id, "i2": img2_id or 0})
            await clean_s.execute(text("DELETE FROM simmock_storage_objects WHERE id IN (:o1, :o2)"), {"o1": oid1, "o2": oid2})
            await clean_s.execute(text("DELETE FROM simmock_ai_conversations WHERE id = :cid"), {"cid": conv_id})
            await clean_s.execute(text("DELETE FROM simmock_users WHERE id = :uid"), {"uid": u_id})
            await clean_s.commit()


@pytest.mark.asyncio
async def test_replan_single_step_excludes_target_from_restore_plan_bodies(session, monkeypatch):
    """W8B-R1-02: 单步重排不得将旧 step.body_text 覆写到被重排步骤（含换工具与改正文）。"""
    u, proj = await _seed_user_project(session, "rpb")
    session.add(UserAIPermission(
        user_id=u.id, allow_create=True, allow_update=True, allow_delete=True, allow_datasource_query=True,
    ))
    api = Api(project_id=proj.id, method="POST", path="/rpb")
    session.add(api)
    await session.flush()
    old_big_body = json.dumps({"payload": "OLD-" + ("x" * 2600)})
    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "rpb",
        "summary": "rpb",
        "steps": [{
            "step_id": "s1",
            "tool": "api_example.create",
            "title": "建模板",
            "input": {"api_id": api.id, "name": "ex1", "status_code": 200, "response_body": old_big_body},
            "depends_on": [],
        }],
    })
    task = await wf.create_task(
        session, user_id=u.id, conversation_id=None, project_id=proj.id, plan=plan, request_text="rpb",
    )
    registry = build_registry(session, u)

    # 1) 同工具修改 response_body：review 收到的必须是新正文而非旧 body_text
    seen_bodies = []
    orig_review = registry.review

    def spy_review(review_plan, **kwargs):
        seen_bodies.append(review_plan.steps[0].input.get("response_body"))
        return orig_review(review_plan, **kwargs)

    monkeypatch.setattr(registry, "review", spy_review)
    new_body = json.dumps({"ok": True})
    rep1 = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "rpb",
        "summary": "rpb",
        "steps": [{
            "step_id": "s1",
            "tool": "api_example.create",
            "title": "建新模板",
            "input": {"api_id": api.id, "name": "ex2", "status_code": 201, "response_body": new_body},
            "depends_on": [],
        }],
    })
    res1 = await rp._apply_single(
        session, task=task, plan=rep1, step_key="s1",
        registry=registry, allowed_api_ids={api.id}, example_to_api={},
    )
    assert res1.replan_error_json is None, res1.replan_error_json
    assert seen_bodies[-1] == new_body
    rows1 = await wf.task_steps(session, task_id=task.id)
    assert rows1[0].body_text is None
    assert rows1[0].input_json["response_body"] == new_body

    # 2) 重排把有旧 body_text 的步骤换成非 BODY_TOOLS 工具（api.update），不得注入 response_body 触发 extra=forbid
    rows1[0].body_text = old_big_body
    await session.commit()
    rep2 = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "rpb",
        "summary": "rpb",
        "steps": [{
            "step_id": "s1",
            "tool": "api.update",
            "title": "改接口",
            "input": {"api_id": api.id, "description": "updated"},
            "depends_on": [],
        }],
    })
    res2 = await rp._apply_single(
        session, task=task, plan=rep2, step_key="s1",
        registry=registry, allowed_api_ids={api.id}, example_to_api={},
    )
    assert res2.replan_error_json is None, res2.replan_error_json
    assert seen_bodies[-1] is None
