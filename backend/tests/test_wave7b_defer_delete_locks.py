"""Wave 7B (F-5): api_example.delete 与 bank_operation.delete 锁内级联校验与延迟删图。"""
from __future__ import annotations

import base64
import hashlib
import uuid

import pytest
from sqlalchemy import select

from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_image import AIImage
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.comment import Comment
from app.models.example import ApiExample
from app.models.project import Project
from app.models.storage_object import StorageObject
from app.models.user import User
from app.services import resource_delete as rd
from app.services.ai_assistant.v2.delete_tools import (
    BankOperationDeleteInput,
    ExampleDeleteInput,
    execute_delete_step,
    step_delete_impact,
)
from app.services.ai_assistant.v2.workflow import WorkflowError, create_task
from app.services.ai_assistant.v2.contracts import TaskPlan
from app.services.resource_delete import DeleteImpactChanged, delete_bank_operation, delete_examples


async def _seed_user_project(session, tag: str):
    u = User(username=f"w7b-{tag}-{uuid.uuid4().hex[:6]}", password_hash="x")
    session.add(u)
    await session.flush()
    p = Project(name=f"p-{tag}", code=f"w7b-{tag}-{uuid.uuid4().hex[:6]}", owner_id=u.id)
    session.add(p)
    await session.flush()
    return u, p


@pytest.mark.asyncio
async def test_delete_examples_aborts_with_zero_deletions_on_child_drift(session):
    """审批后示例新增评论（级联变化）：带 expected_cascade_ids 执行必须零删除并抛 DeleteImpactChanged。"""
    u, proj = await _seed_user_project(session, "ex")
    api = Api(project_id=proj.id, method="GET", path="/w7b-ex")
    session.add(api)
    await session.flush()
    ex = ApiExample(api_id=api.id, name="ex1", status_code=200, response_body="{}")
    session.add(ex)
    await session.commit()
    proj_id, api_id, ex_id = int(proj.id), int(api.id), int(ex.id)

    dry = await delete_examples(session, api_id=api_id, project_id=proj_id, example_ids=[ex_id], dry_run=True)

    # 审批到执行窗口间新增一条评论
    c = Comment(project_id=proj_id, api_id=api_id, example_id=ex_id, user_id=u.id, body="late comment")
    session.add(c)
    await session.commit()
    c_id = int(c.id)

    with pytest.raises(DeleteImpactChanged):
        await delete_examples(
            session, api_id=api_id, project_id=proj_id, example_ids=[ex_id],
            dry_run=False, expected_cascade_ids=dry.cascade_ids,
        )
    await session.rollback()

    assert (await session.get(ApiExample, ex_id)) is not None
    assert (await session.get(Comment, c_id)) is not None


@pytest.mark.asyncio
async def test_delete_bank_operation_aborts_without_purging_images_and_deletes_rel_before_purge(session, monkeypatch):
    """bank_operation 删除：1) 子表漂移时零删除且不触碰删图；2) 成功执行时关系行先于 purge_image_rows 删除。"""
    u, proj = await _seed_user_project(session, "op")
    op = BankOperation(project_id=proj.id, name="op-w7b", op_type="db_query", sql_text="SELECT 1")
    session.add(op)
    await session.flush()
    conv1 = AIConversation(user_id=u.id, scope="bank_op", project_id=proj.id, op_id=op.id, title="c1")
    session.add(conv1)
    await session.flush()

    raw = f"w7b-img-{uuid.uuid4().hex}".encode()
    obj = StorageObject(
        source="db", mime="image/webp", size_bytes=len(raw), thumb_size_bytes=0,
        sha256=hashlib.sha256(raw).hexdigest(), content_b64=base64.b64encode(raw).decode(),
    )
    session.add(obj)
    await session.flush()
    img1 = AIImage(user_id=u.id, conversation_id=conv1.id, object_id=obj.id)
    session.add(img1)
    await session.commit()
    proj_id, op_id, conv1_id, img1_id = int(proj.id), int(op.id), int(conv1.id), int(img1.id)

    dry = await delete_bank_operation(session, op_id=op_id, project_id=proj_id, dry_run=True)

    # 窗口期新增消息，且监控 purge_image_rows 不得被调到
    purge_calls: list[dict] = []
    orig_purge = rd.purge_image_rows

    async def spy_purge(s, rows, **kw):
        # 校验进入 purge_image_rows 时，BankOperation 与 AIConversation 在同事务内已 DELETE+flush
        op_left = (await s.execute(select(BankOperation.id).where(BankOperation.id == op_id))).scalar_one_or_none()
        conv_left = (await s.execute(select(AIConversation.id).where(AIConversation.id == conv1_id))).scalar_one_or_none()
        purge_calls.append({"ids": [r.id for r in rows], "op_left": op_left, "conv_left": conv_left})
        return await orig_purge(s, rows, **kw)

    monkeypatch.setattr(rd, "purge_image_rows", spy_purge)

    late_msg = AIMessage(conversation_id=conv1_id, role="user", content="late")
    session.add(late_msg)
    await session.commit()

    with pytest.raises(DeleteImpactChanged):
        await delete_bank_operation(
            session, op_id=op_id, project_id=proj_id,
            dry_run=False, expected_cascade_ids=dry.cascade_ids,
        )
    await session.rollback()
    assert purge_calls == []
    assert (await session.get(BankOperation, op_id)) is not None
    assert (await session.get(AIImage, img1_id)) is not None

    # 带最新干跑基线执行：关系行先删再 purge_image_rows
    fresh_dry = await delete_bank_operation(session, op_id=op_id, project_id=proj_id, dry_run=True)
    outcome = await delete_bank_operation(
        session, op_id=op_id, project_id=proj_id,
        dry_run=False, expected_cascade_ids=fresh_dry.cascade_ids,
    )
    assert outcome.applied is True
    assert len(purge_calls) == 1
    assert purge_calls[0]["ids"] == [img1_id]
    assert purge_calls[0]["op_left"] is None
    assert purge_calls[0]["conv_left"] is None
    assert (await session.get(BankOperation, op_id)) is None
    assert (await session.get(AIImage, img1_id)) is None


@pytest.mark.asyncio
async def test_v2_delete_tools_map_child_drift_to_workflow_error(session):
    """V2 execute_delete_step 对 api_example.delete / bank_operation.delete 子表漂移抛 delete_impact_changed。"""
    u, proj = await _seed_user_project(session, "v2")
    api = Api(project_id=proj.id, method="GET", path="/w7b-v2")
    op = BankOperation(project_id=proj.id, name="op-w7b-v2", op_type="db_query", sql_text="SELECT 1")
    session.add_all([api, op])
    await session.flush()
    ex = ApiExample(api_id=api.id, name="ex-v2", status_code=200, response_body="{}")
    session.add(ex)
    await session.commit()
    proj_id, api_id, ex_id, op_id = int(proj.id), int(api.id), int(ex.id), int(op.id)

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "del",
        "summary": "del",
        "steps": [
            {"step_id": "del_ex", "tool": "api_example.delete", "title": "删示例", "input": {"example_id": ex_id}, "depends_on": []},
            {"step_id": "del_op", "tool": "bank_operation.delete", "title": "删操作", "input": {"op_id": op_id}, "depends_on": []},
        ],
    })
    task = await create_task(session, user_id=u.id, conversation_id=None, project_id=proj_id, plan=plan, request_text="del")
    from app.services.ai_assistant.v2.workflow import task_steps
    steps = {s.step_key: s for s in await task_steps(session, task_id=task.id)}

    imp_ex = await step_delete_impact(session, task=task, step=steps["del_ex"])
    imp_op = await step_delete_impact(session, task=task, step=steps["del_op"])
    steps["del_ex"].impact_digest = imp_ex["impact_digest"]
    steps["del_op"].impact_digest = imp_op["impact_digest"]
    await session.commit()

    # 仅漂移 cascade_ids 而不改 payload 其他字段（由 resource_delete 锁内捕获 DeleteImpactChanged）
    session.add(Comment(project_id=proj_id, api_id=api_id, example_id=ex_id, user_id=u.id, body="drift"))
    session.add(AIConversation(user_id=u.id, scope="bank_op", project_id=proj_id, op_id=op_id, title="drift"))
    await session.commit()

    with pytest.raises(WorkflowError) as e1:
        await execute_delete_step(session, task=task, user=u, step=steps["del_ex"], input=ExampleDeleteInput(example_id=ex_id))
    assert e1.value.code == "delete_impact_changed"

    with pytest.raises(WorkflowError) as e2:
        await execute_delete_step(session, task=task, user=u, step=steps["del_op"], input=BankOperationDeleteInput(op_id=op_id))
    assert e2.value.code == "delete_impact_changed"


@pytest.mark.asyncio
async def test_v2_example_delete_locks_api_before_example(session, monkeypatch):
    """P1 回归：execute_delete_step(api_example.delete) 锁序必须先 Api 后 ApiExample。"""
    from app.services.ai_assistant.v2 import delete_tools

    u, proj = await _seed_user_project(session, "lockord")
    api = Api(project_id=proj.id, method="GET", path="/w7b-lockord")
    session.add(api)
    await session.flush()
    ex = ApiExample(api_id=api.id, name="ex-lock", status_code=200, response_body="{}")
    session.add(ex)
    await session.commit()
    proj_id, api_id, ex_id = int(proj.id), int(api.id), int(ex.id)

    plan = TaskPlan.model_validate({
        "plan_version": "2",
        "goal": "del",
        "summary": "del",
        "steps": [
            {"step_id": "del_ex", "tool": "api_example.delete", "title": "删示例", "input": {"example_id": ex_id}, "depends_on": []},
        ],
    })
    task = await create_task(session, user_id=u.id, conversation_id=None, project_id=proj_id, plan=plan, request_text="del")
    from app.services.ai_assistant.v2.workflow import task_steps
    step = (await task_steps(session, task_id=task.id))[0]
    step.impact_digest = (await step_delete_impact(session, task=task, step=step))["impact_digest"]
    await session.commit()

    lock_seq: list[str] = []
    orig_select_rows = delete_tools._select_rows

    async def spy_select_rows(sess, model, ids, *, lock):
        if lock:
            lock_seq.append(f"{model.__name__}:{list(ids)}")
        return await orig_select_rows(sess, model, ids, lock=lock)

    monkeypatch.setattr(delete_tools, "_select_rows", spy_select_rows)

    out = await execute_delete_step(session, task=task, user=u, step=step, input=ExampleDeleteInput(example_id=ex_id))
    assert out["deleted"] is True
    assert lock_seq[:2] == [f"Api:[{api_id}]", f"ApiExample:[{ex_id}]"]
    assert (await session.get(ApiExample, ex_id)) is None
    assert (await session.get(Api, api_id)) is not None
