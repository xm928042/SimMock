"""C6/C7/C8 的 pre-image 绑定（2026-10-31 审计 P0-1/P0-2/P0-3/P0-4/P2-6）。

C4/C5 已把「被覆盖的那一版」并进票据摘要；同一缺陷族在 C6/C7/C8 与撤销
路径上仍开着口子：用户确认 `X → Y`，窗口内别人改成 `Z`，apply 写 `Y`、
`Z` 静默丢失。这里逐条钉住：拒绝执行，且并发写入的值必须还在。
"""
from __future__ import annotations

import pytest
from sqlalchemy import update

from app.db import SessionLocal
from app.models.ai_action import AIAction
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project
from app.services.ai_assistant import write_actions as wa
from app.services.ai_assistant.write_actions import (
    build_project_payload,
    build_sql_operation_payload,
    c4_payload_digest,
    confirm_and_apply_sql_operation,
    confirm_and_create_project,
    sql_payload_digest,
    undo_template_apply,
)
from app.services.confirm_token import issue as issue_token
from tests.test_ai_assistant_c5_c8 import _conv, _grant, _seed
from tests.test_ai_assistant_c6_c7_routes import (
    _bearer,
    _client,
    _conv as _conv67,
    _mk_api,
    _seed_owner,
)
from tests.test_ai_assistant_confirm_toctou import (
    _conv as _conv_t,
    _seed as _seed_t,
)

# B6-02 域 3：C7 删 api 的旧 V1 写路径用例；默认已切 v2_only。
pytestmark = pytest.mark.pre_migration_v1("bank_variable", "workbench", "delete")


async def test_c8_update_rejects_concurrent_sql_change(session, monkeypatch):
    """签票后 SQL 被改成 C：apply 必须拒绝，C 不能被写回 B。"""
    user, proj, api, ex, ds = await _seed(session, "preimg8u")
    conv = await _conv(session, user, proj.id)
    op = BankOperation(project_id=proj.id, name="op1", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT a FROM t1")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    await _grant(session, user, proj, conv, "sql", action="update")

    payload = build_sql_operation_payload(
        project_id=proj.id, name="op1", datasource_id=ds.id,
        sql_text="SELECT b FROM t1", operation_id=op.id,
        bind_example_id=None, creating=False,
    )
    token = issue_token(
        sql_payload_digest(payload, op=op), None,
        {"project_id": proj.id, "operation_id": op.id}, True,
    )

    # 并发修改必须落在「票据已消费、行锁尚未取得」的窗口里。若在 apply
    # 之前就改，票据摘要会先把它拒掉——那样测的是摘要，不是请求内窗口。
    real_verify = wa.verify_token

    async def _verify_then_change_sql(*args, **kwargs):
        ok, why = await real_verify(*args, **kwargs)
        if ok:
            await session.execute(
                update(BankOperation).where(BankOperation.id == op.id)
                .values(sql_text="SELECT c FROM t1")
            )
        return ok, why

    monkeypatch.setattr(wa, "verify_token", _verify_then_change_sql)

    async with SessionLocal() as svc:
        ok, err, action_id = await confirm_and_apply_sql_operation(
            svc, user=user, conversation_id=conv.id,
            project_id=proj.id, payload=payload, token=token,
        )
        await svc.commit()

    assert ok is False, "并发修改未被拒绝"
    assert "SQL 已变更" in (err or ""), err
    await session.refresh(op)
    assert op.sql_text == "SELECT c FROM t1", "并发写入的 c 被静默覆盖成 b"


async def test_c8_create_rejects_concurrent_pre_step(session, monkeypatch):
    """签票后示例被追加一步：apply 必须拒绝，999 不能被整体赋值覆盖。"""
    user, proj, api, ex, ds = await _seed(session, "preimg8c")
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "sql", action="create")

    payload = build_sql_operation_payload(
        project_id=proj.id, name="newop", datasource_id=ds.id,
        sql_text="SELECT 1", bind_example_id=ex.id, creating=True,
    )
    token = issue_token(
        sql_payload_digest(payload, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )

    real_verify = wa.verify_token

    async def _verify_then_append(*args, **kwargs):
        ok, why = await real_verify(*args, **kwargs)
        if ok:
            # 另一个会话在「票据已消费、写 pre_steps 之前」提交了一步。
            await session.execute(
                ApiExample.__table__.update()
                .where(ApiExample.id == ex.id)
                .values(pre_steps=[{"op_id": 999, "order": 0,
                                    "continue_on_error": False}])
            )
        return ok, why

    monkeypatch.setattr(wa, "verify_token", _verify_then_append)

    async with SessionLocal() as svc:
        ok, err, action_id = await confirm_and_apply_sql_operation(
            svc, user=user, conversation_id=conv.id,
            project_id=proj.id, payload=payload, token=token,
        )
        await svc.commit()

    assert ok is False, "并发追加的步骤未被拒绝"
    assert "前置步骤已变更" in (err or ""), err
    await session.refresh(ex)
    assert any(s.get("op_id") == 999 for s in (ex.pre_steps or [])), (
        "并发追加的 pre_step(999) 被静默覆盖 —— C8 create 没有绑定 pre_steps"
    )


async def test_c7_delete_rejects_example_added_after_preview(session, monkeypatch):
    """预览时 1 个示例、apply 时 2 个：必须拒绝，新示例不能被级联删除。"""
    owner, proj = await _seed_owner(session, "preimgc7")
    api = await _mk_api(session, proj)
    ex1 = ApiExample(api_id=api.id, name="e1", response_body="{}")
    session.add(ex1)
    await session.commit()
    conv = await _conv67(session, owner, proj.id)

    # 新增必须落在「票据已消费、锁尚未取得」的窗口里；放在 apply 之前会
    # 被票据摘要先拒，测不到请求内的第二次快照（审计 P0-1 的窗口）。
    created: list[int] = []
    real_verify = wa.verify_token

    async def _verify_then_add_example(*args, **kwargs):
        ok, why = await real_verify(*args, **kwargs)
        if ok:
            ex2 = ApiExample(api_id=api.id, name="e2-added-later",
                             response_body="{}")
            session.add(ex2)
            await session.commit()
            await session.refresh(ex2)
            created.append(ex2.id)
        return ok, why

    monkeypatch.setattr(wa, "verify_token", _verify_then_add_example)

    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
            headers=_bearer("preimgc7"),
        )
        assert r.status_code == 200, r.text[:500]
        body = r.json()
        assert body["targets"][0]["example_count"] == 1
        digest = body["payload_digest"]

        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "api",
                  "target_ids": [api.id], "payload_digest": digest},
            headers=_bearer("preimgc7"),
        )
        assert r.status_code == 200, r.text[:500]
        token = r.json()["token"]

        # 另一个成员/标签页在预览之后、apply 之前新增了一个示例。
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id],
                  "confirm_token": token},
            headers=_bearer("preimgc7"),
        )
        assert r.status_code == 400, r.text[:500]

    assert created, "并发新增没有发生，测试没打到请求内窗口"
    ex2 = await session.get(ApiExample, created[0])
    assert ex2 is not None, "新加的示例被未确认地级联删除"


async def test_undo_template_rejects_concurrent_edit(session):
    """undo 的内容判据必须在行锁内：并发改成 C 后撤销不能写回 A。"""
    owner, proj, api, ex = await _seed_t(session, "preimgu")
    conv = await _conv_t(session, owner, proj.id)
    await _grant(session, owner, proj, conv, "response_template", action="update")
    ex.response_body = '{"v": "B"}'
    action = AIAction(
        user_id=owner.id, conversation_id=conv.id, project_id=proj.id,
        capability="response_template", action_type="applied",
        status="applied", target_type="example", target_id=ex.id,
        payload_digest="x", payload={},
        snapshot_before={"response_body": '{"v": "A"}'},
        snapshot_after={"response_body": '{"v": "B"}'},
    )
    session.add(action)
    await session.commit()
    await session.refresh(action)

    eng = SessionLocal()
    try:
        async with eng as svc:
            # 旧值先进 identity map（模拟路由/服务先读过这条模板）。
            # 必须接住返回值：identity map 是弱引用，不持有引用会被 GC 掉，
            # select 就会重新读库，测试便打不到「旧实例覆盖新值」这条路径。
            stale = await svc.get(ApiExample, ex.id)
            assert stale.response_body == '{"v": "B"}'
            # 另一个会话随后把 B 改成 C 并提交。
            await session.execute(
                update(ApiExample).where(ApiExample.id == ex.id)
                .values(response_body='{"v": "C"}')
            )
            ok, err = await undo_template_apply(
                svc, user=owner, conversation_id=conv.id,
                project_id=proj.id, action_id=action.id,
            )
            await svc.commit()
        assert ok is False, "撤销没有发现并发修改"
        assert "手动修改" in (err or ""), f"拒绝原因不是内容判据：{err}"
        await session.refresh(ex)
        assert ex.response_body == '{"v": "C"}', "撤销把并发写入的 C 覆盖成 A"
    finally:
        await eng.close()


async def test_c6_duplicate_code_race_returns_friendly_error(session, monkeypatch):
    """查重与插入之间并发建同 code：唯一索引兜底，返回可读错误而不是 500。"""
    owner, proj = await _seed_owner(session, "preimgc6")
    conv = await _conv67(session, owner, None)
    from app.services.ai_assistant.authorize import authorize_grant

    await authorize_grant(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="preimg6race", name="race")
    token = issue_token(c4_payload_digest(payload), None,
                        {"account": owner.id}, True)

    real_verify = wa.verify_token

    async def _verify_then_insert(*args, **kwargs):
        ok, why = await real_verify(*args, **kwargs)
        if ok:
            session.add(Project(code="preimg6race", name="other",
                                owner_id=owner.id))
            await session.commit()
        return ok, why

    monkeypatch.setattr(wa, "verify_token", _verify_then_insert)

    async with SessionLocal() as svc:
        ok, err, action_id = await confirm_and_create_project(
            svc, user=owner, conversation_id=conv.id,
            payload=payload, token=token,
        )
        await svc.commit()

    assert ok is False
    assert "已被占用" in (err or ""), err
