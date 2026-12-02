"""Task 6：/stream 与 C 系列生成 / apply 的服务端权限强制层。

钉住四件事：
1. runner 在进入动作分支前按 ``action_for_capability`` 判定；拒绝时
   ``action is None``、``permission_denied`` 固定顺序、固定人工步骤正文，
   且不调模型 / generate_sql / 数据源读取。
2. ``/stream`` done 帧与 ``AIMessage.meta`` 都带 ``permission_denied``。
3. 五个 apply/grant 路由在业务副作用前 403：projects/delete/sql/examples
   apply + grant；sql/apply 的 create/update 唯一判据是服务端构造的
   ``_build_sql_payload_from_request(payload)["creating"]``。
4. ``undo`` 永远不检查权限；项目 RBAC 与管理员不豁免保持原契约。
"""
from __future__ import annotations

import json
import logging

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

import app.services.ai_assist as ai_assist_mod
import app.services.ai_assistant.runner as runner_mod
from app.main import app
from app.models.ai_action import AIAction
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIMessage
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import (
    ACTION_LABELS, UserAIPermissions, set_permissions,
)
from app.services.ai_assistant.runner import run_assistant_turn
from tests.test_ai_assistant_c8_page_state import _bank_page, _fake_generate_sql
from tests.test_ai_assistant_c8_update import _seed
# B6-02 域 4：本文件钉的是迁移前 V1 的 C8 路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1("bank_operation", "project")


def all_closed() -> UserAIPermissions:
    return UserAIPermissions(False, False, False, False)


def all_open() -> UserAIPermissions:
    return UserAIPermissions(True, True, True, True)


def _bearer(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def boom_counting(calls: dict[str, int]):
    async def fake_generate_sql(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("generate_sql 不应被调用")
    return fake_generate_sql


async def persisted_meta(session, conv_id: int) -> dict:
    row = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id)
    )).scalars().all()[-1]
    return dict(row.meta or {})


async def persisted_contexts(session, conv_id: int) -> list[dict]:
    rows = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv_id)
    )).scalars().all()
    return [dict(row.context or {}) for row in rows]


async def _assert_sql_denied(session, monkeypatch, username, *, page_state):
    calls = {"n": 0}
    monkeypatch.setattr(ai_assist_mod, "generate_sql", boom_counting(calls))
    user, proj, api, ex, ds, op = await _seed(session, username)
    state = page_state(proj, ds, op)
    conv = await create_global_conversation(session, user_id=user.id)
    turn = await run_assistant_turn(
        session, user, conversation_id=conv.id, message="生成 SQL 查订单",
        locale="zh-CN", context=None, page_state=state,
        generation_hint=None, permissions=all_closed(),
    )
    assert calls["n"] == 0
    assert turn.action is None and turn.permission_denied == ["datasource_query"]
    assert await persisted_meta(session, conv.id) == {
        "permission_denied": ["datasource_query"]}
    return user, conv


async def test_stream_classic_sql_denied_does_not_call_generate_sql(
    session, monkeypatch,
):
    await _assert_sql_denied(
        session, monkeypatch, "perm-c8-classic", page_state=lambda p, d, o: None)


async def test_stream_form_sql_denied_does_not_call_generate_sql(
    session, monkeypatch,
):
    await _assert_sql_denied(
        session, monkeypatch, "perm-c8-form", page_state=_bank_page)


async def test_none_permissions_is_fail_closed_not_skip(session, monkeypatch):
    """``permissions=None`` 只能等价全关，不能当成「跳过检查」。"""
    calls = {"n": 0}
    monkeypatch.setattr(ai_assist_mod, "generate_sql", boom_counting(calls))
    user, proj, api, ex, ds, op = await _seed(session, "perm-none-closed")
    conv = await create_global_conversation(session, user_id=user.id)
    turn = await run_assistant_turn(
        session, user, conversation_id=conv.id, message="生成 SQL 查订单",
        locale="zh-CN", context=None, permissions=None,
    )
    assert calls["n"] == 0
    assert turn.action is None
    assert turn.permission_denied == ["datasource_query"]


async def test_form_sql_allowed_still_calls_generate_sql(session, monkeypatch):
    """反向：权限开启时同一路径必须真正调用 generate_sql（不过度拦截）。"""
    calls = _fake_generate_sql(monkeypatch)
    user, proj, api, ex, ds, op = await _seed(session, "perm-c8-open")
    conv = await create_global_conversation(session, user_id=user.id)
    turn = await run_assistant_turn(
        session, user, conversation_id=conv.id, message="生成 SQL 查订单",
        locale="zh-CN", context=None,
        page_state=_bank_page(proj, ds, op), permissions=all_open(),
    )
    assert calls["n"] == 1
    assert turn.permission_denied == []
    assert turn.action is not None and turn.action["kind"] == "diff"


@pytest.mark.parametrize(
    ("message", "expected", "needs_target"),
    [
        ("生成响应模板", "update", True),
        ("生成前置步骤", "update", True),
        ("新建一个项目", "create", False),
        ("删除变量 apivar", "delete", False),
        ("生成 SQL 查订单", "datasource_query", False),
    ],
)
async def test_denied_capabilities_never_reach_action_layer(
    session, monkeypatch, message, expected, needs_target,
):
    """C4/C5/C6/C7/C8 五类动作：拒绝发生在 _write_action/_sql_action 之前。"""
    cases = {"write": 0, "sql": 0, "llm": 0}

    async def boom_write(*args, **kwargs):
        cases["write"] += 1
        raise AssertionError("_write_action 不应被调用")

    async def boom_sql(*args, **kwargs):
        cases["sql"] += 1
        raise AssertionError("_sql_action 不应被调用")

    async def boom_llm(*args, **kwargs):
        cases["llm"] += 1
        raise AssertionError("_call_llm 不应被调用")

    monkeypatch.setattr(runner_mod, "_write_action", boom_write)
    monkeypatch.setattr(runner_mod, "_sql_action", boom_sql)
    monkeypatch.setattr(runner_mod, "_call_llm", boom_llm)
    user, proj, api, ex, ds, op = await _seed(session, f"perm-cap-{expected}-{needs_target}")
    conv = await create_global_conversation(session, user_id=user.id)
    kwargs = {"target_api_id": api.id} if needs_target else {}
    turn = await run_assistant_turn(
        session, user, conversation_id=conv.id, message=message,
        locale="zh-CN", context={"project_id": proj.id, "api_id": api.id},
        permissions=all_closed(), **kwargs,
    )
    assert cases == {"write": 0, "sql": 0, "llm": 0}
    assert turn.action is None
    assert turn.permission_denied == [expected]
    assert ACTION_LABELS[expected] in turn.answer
    assert "可以这样手动操作：" in turn.answer
    assert "我无法直接给你" in turn.answer
    assert turn.notice is None
    assert await persisted_meta(session, conv.id) == {
        "permission_denied": [expected]}
    # 被拒动作不得写任何目标表（C6 项目 / C7 变量 / C8 操作）。
    assert (await session.execute(
        select(func.count()).select_from(BankOperation)
    )).scalar_one() == 1
    assert (await session.execute(
        select(func.count()).select_from(Project)
    )).scalar_one() == 1
    assert (await session.execute(
        select(func.count()).select_from(ApiExample)
    )).scalar_one() == 1


async def test_denied_form_c8_does_not_leak_page_state_or_hint(
    session, monkeypatch, caplog,
):
    """拒绝路径不落 page_state/generation_hint 到 prompt / 日志 / meta。"""
    calls = {"n": 0}
    monkeypatch.setattr(ai_assist_mod, "generate_sql", boom_counting(calls))

    async def boom_llm(*args, **kwargs):
        raise AssertionError("_call_llm 不应被调用")

    monkeypatch.setattr(runner_mod, "_call_llm", boom_llm)
    user, proj, api, ex, ds, op = await _seed(session, "perm-secret")
    conv = await create_global_conversation(session, user_id=user.id)
    state = _bank_page(proj, ds, op)
    state.update({
        "current_sql": "SECRET_SQL_T6",
        "name": "SECRET_NAME_T6",
        "page_token": "SECRET_PAGE_TOKEN_T6",
    })
    caplog.set_level(logging.DEBUG, logger="app.services.ai_assistant.runner")
    turn = await run_assistant_turn(
        session, user, conversation_id=conv.id, message="生成 SQL 查订单",
        locale="zh-CN", context=None, page_state=state,
        generation_hint="SECRET_HINT_T6", permissions=all_closed(),
    )
    assert turn.permission_denied == ["datasource_query"]
    assert calls["n"] == 0
    rows = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv.id)
    )).scalars().all()
    persisted = json.dumps(
        [{"content": r.content, "context": r.context, "meta": r.meta} for r in rows],
        ensure_ascii=False, default=str,
    )
    for marker in ("SECRET_SQL_T6", "SECRET_NAME_T6",
                   "SECRET_PAGE_TOKEN_T6", "SECRET_HINT_T6"):
        assert marker not in persisted
        assert marker not in caplog.text
    for context in await persisted_contexts(session, conv.id):
        assert "_page_state" not in context
        assert "_generation_hint" not in context


async def test_stream_done_frame_carries_permission_denied(session):
    """HTTP 契约：/stream 服务端加载权限 → done 帧与 meta 同源。"""
    user = User(username="perm-stream-done", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/stream",
            headers=_bearer("perm-stream-done"),
            json={"message": "生成 SQL 查订单", "locale": "zh-CN"},
        )
    assert res.status_code == 200, res.text[:300]
    done = None
    for block in res.text.split("\n\n"):
        if block.startswith("event: done"):
            done = json.loads(block.split("data: ", 1)[1])
    assert done is not None
    assert done["permission_denied"] == ["datasource_query"]
    assert done["action"] is None
    assert "可以这样手动操作：" in done["answer"]
    assert "我无法直接给你查询" in done["answer"]
    conv_id = done["conversation_id"]
    assert await persisted_meta(session, conv_id) == {
        "permission_denied": ["datasource_query"]}


async def _seed_route_user(session, username: str):
    user, proj, api, ex, ds, op = await _seed(session, username)
    conv = await create_global_conversation(session, user_id=user.id)
    return user, proj, api, ex, ds, op, conv


async def _count(session, model) -> int:
    return (await session.execute(
        select(func.count()).select_from(model)
    )).scalar_one()


async def test_apply_and_grant_routes_deny_when_closed_without_side_effects(
    session,
):
    """五个入口默认全关：403 且目标表零新增/零修改。"""
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-closed-routes")
    base = {"conversation_id": conv.id}
    async with _client() as client:
        headers = _bearer("perm-closed-routes")
        res = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=headers,
            json={**base, "project_id": proj.id, "capability": "project",
                  "action": "create"},
        )
        assert res.status_code == 403, res.text[:300]
        assert res.json().get("message_key") == "errors.aiAssistant.permissionDenied"
        assert await _count(session, AICapabilityGrant) == 0

        res = await client.post(
            "/api/v1/ai/assistant/actions/projects/apply", headers=headers,
            json={**base, "code": "perm-closed-proj", "name": "closed"},
        )
        assert res.status_code == 403, res.text[:300]
        assert (await session.execute(select(Project).where(
            Project.code == "perm-closed-proj"))).scalars().all() == []

        res = await client.post(
            "/api/v1/ai/assistant/actions/delete/apply", headers=headers,
            json={**base, "project_id": proj.id, "target_type": "api",
                  "target_ids": [api.id]},
        )
        assert res.status_code == 403, res.text[:300]
        assert await session.get(Api, api.id) is not None

        res = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json={**base, "project_id": proj.id, "name": "newop",
                  "datasource_id": ds.id, "sql_text": "SELECT 1",
                  "bind_example_id": ex.id},
        )
        assert res.status_code == 403, res.text[:300]
        assert await _count(session, BankOperation) == 1

        res = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json={**base, "project_id": proj.id, "operation_id": op.id,
                  "sql_text": "SELECT 2"},
        )
        assert res.status_code == 403, res.text[:300]
        sql_after = (await session.execute(
            select(BankOperation.sql_text).where(BankOperation.id == op.id)
        )).scalar_one()
        assert sql_after == "SELECT id FROM orders"

        res = await client.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            headers=headers,
            json={**base, "response_body": '{"b":2}'},
        )
        assert res.status_code == 403, res.text[:300]
        body_after = (await session.execute(
            select(ApiExample.response_body).where(ApiExample.id == ex.id)
        )).scalar_one()
        assert body_after == '{"a":1}'


async def _set_mixed(session, user_id: int, **flags) -> None:
    """只开指定开关；用于区分「门用了哪个动作」。"""
    base = {
        "allow_create": False, "allow_update": False,
        "allow_delete": False, "allow_datasource_query": False,
    }
    base.update(flags)
    await set_permissions(session, user_id, **base)


async def test_projects_apply_gate_uses_create_action(session):
    """projects/apply 必须查 create；只开 update 时仍 403 permissionDenied。

    反向守卫：把路由里的 "create" 改成 "update"，本用例必须变红。
    """
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-map-project")
    await _set_mixed(session, user.id, allow_update=True)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            headers=_bearer("perm-map-project"),
            json={"conversation_id": conv.id, "code": "perm-map-proj",
                  "name": "mapped"},
        )
    assert res.status_code == 403, res.text[:300]
    assert res.json().get("message_key") == "errors.aiAssistant.permissionDenied"
    assert (await session.execute(select(Project).where(
        Project.code == "perm-map-proj"))).scalars().all() == []


async def test_delete_apply_gate_uses_delete_action(session):
    """delete/apply 必须查 delete；只开 create 时仍 403 且目标行不变。"""
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-map-delete")
    await _set_mixed(session, user.id, allow_create=True)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            headers=_bearer("perm-map-delete"),
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
        )
    assert res.status_code == 403, res.text[:300]
    assert res.json().get("message_key") == "errors.aiAssistant.permissionDenied"
    assert await session.get(Api, api.id) is not None


async def test_examples_apply_gate_uses_update_action(session):
    """examples/apply 必须查 update；只开 create 时仍 403 且模板不变。"""
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-map-example")
    await _set_mixed(session, user.id, allow_create=True)
    async with _client() as client:
        res = await client.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            headers=_bearer("perm-map-example"),
            json={"conversation_id": conv.id, "response_body": '{"b":2}'},
        )
    assert res.status_code == 403, res.text[:300]
    assert res.json().get("message_key") == "errors.aiAssistant.permissionDenied"
    body_after = (await session.execute(
        select(ApiExample.response_body).where(ApiExample.id == ex.id)
    )).scalar_one()
    assert body_after == '{"a":1}'


async def test_grant_gate_uses_payload_action_mapping(session):
    """grant 门必须查 payload.action 映射的 create；只开 update 时仍 403。"""
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-map-grant")
    await _set_mixed(session, user.id, allow_update=True)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/actions/grant",
            headers=_bearer("perm-map-grant"),
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "project", "action": "create"},
        )
    assert res.status_code == 403, res.text[:300]
    assert res.json().get("message_key") == "errors.aiAssistant.permissionDenied"
    assert await _count(session, AICapabilityGrant) == 0


async def test_sql_apply_uses_built_creating_for_permission_branch(session):
    """create/update 分支由 built["creating"] 派生（变异：恒 True/False 各红一条）。"""
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-sql-branches")
    base = {"conversation_id": conv.id, "project_id": proj.id}
    create_body = {**base, "name": "newop", "datasource_id": ds.id,
                   "sql_text": "SELECT 1", "bind_example_id": ex.id}
    update_body = {**base, "operation_id": op.id, "sql_text": "SELECT 2"}
    async with _client() as client:
        headers = _bearer("perm-sql-branches")
        # create 开、update 关：create 分支放行到授权/票据门（400），
        # update 仍被权限门拦（403）。
        await set_permissions(
            session, user.id, allow_create=True, allow_update=False,
            allow_delete=False, allow_datasource_query=True,
        )
        res = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=create_body,
        )
        assert res.status_code == 400, res.text[:300]
        res = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=update_body,
        )
        assert res.status_code == 403, res.text[:300]

        # update 开、create 关：反向断言，保证 creating 不是常量。
        await set_permissions(
            session, user.id, allow_create=False, allow_update=True,
            allow_delete=False, allow_datasource_query=True,
        )
        res = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=create_body,
        )
        assert res.status_code == 403, res.text[:300]
        res = await client.post(
            "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
            json=update_body,
        )
        assert res.status_code == 400, res.text[:300]

        # datasource_query 开但 create/update 都关：sql/apply 仍然拒绝。
        await set_permissions(
            session, user.id, allow_create=False, allow_update=False,
            allow_delete=False, allow_datasource_query=True,
        )
        for body in (create_body, update_body):
            res = await client.post(
                "/api/v1/ai/assistant/actions/sql/apply", headers=headers,
                json=body,
            )
            assert res.status_code == 403, res.text[:300]


async def test_undo_is_never_permission_gated(session):
    """undo 不是新增/修改/删除数据：权限全关也仍可撤销。"""
    user = User(username="perm-undo", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    proj = Project(code="permundo", name="permundo", owner_id=user.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    conv = await create_global_conversation(session, user_id=user.id)
    action = AIAction(
        user_id=user.id, conversation_id=conv.id, project_id=None,
        capability="project", action_type="applied", status="applied",
        target_type="project", target_id=proj.id, payload_digest="x",
        payload={}, snapshot_before=None,
        snapshot_after={"code": proj.code, "name": proj.name},
    )
    session.add(action)
    await session.commit()
    await session.refresh(action)
    assert await session.get(UserAIPermission, user.id) is None  # 全关

    async with _client() as client:
        res = await client.post(
            f"/api/v1/ai/assistant/actions/{action.id}/undo",
            headers=_bearer("perm-undo"),
            json={"conversation_id": conv.id},
        )
    assert res.status_code == 200, res.text[:300]
    assert res.json()["undone"] is True
    assert (await session.execute(select(Project).where(
        Project.id == proj.id))).scalars().all() == []


async def test_project_rbac_still_blocks_non_member_with_open_permissions(
    session,
):
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-rbac-owner")
    intruder = User(username="perm-rbac-intruder",
                    password_hash=hash_password("p"))
    session.add(intruder)
    await session.commit()
    await session.refresh(intruder)
    await set_permissions(
        session, intruder.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    intruder_conv = await create_global_conversation(
        session, user_id=intruder.id)
    async with _client() as client:
        headers = _bearer("perm-rbac-intruder")
        res = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=headers,
            json={"conversation_id": intruder_conv.id,
                  "project_id": proj.id, "capability": "project",
                  "action": "create"},
        )
        assert res.status_code == 403, res.text[:300]
        res = await client.post(
            "/api/v1/ai/assistant/actions/delete/apply", headers=headers,
            json={"conversation_id": intruder_conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
        )
        assert res.status_code == 403, res.text[:300]


async def test_admin_is_not_exempt_from_permissions(session):
    admin = User(username="perm-admin", password_hash=hash_password("p"),
                 is_admin=True)
    session.add(admin)
    await session.commit()
    await session.refresh(admin)
    proj = Project(code="permadmin", name="permadmin", owner_id=admin.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    conv = await create_global_conversation(session, user_id=admin.id)
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/actions/grant", headers=_bearer("perm-admin"),
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "project", "action": "create"},
        )
    assert res.status_code == 403, res.text[:300]


async def test_grant_delete_keeps_d8_rejection_under_closed_permissions(session):
    """delete 授权固定 400（D8），不能被权限开关改写成 403。"""
    user, proj, api, ex, ds, op, conv = await _seed_route_user(
        session, "perm-grant-delete")
    async with _client() as client:
        res = await client.post(
            "/api/v1/ai/assistant/actions/grant",
            headers=_bearer("perm-grant-delete"),
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "delete", "action": "delete"},
        )
    assert res.status_code == 400, res.text[:300]
    assert await _count(session, AICapabilityGrant) == 0


async def test_removed_sql_assist_endpoint_returns_404(session):
    """transition-only：旧 sql_assist 端点为终态删除，不得复活。"""
    user = User(username="perm-old-sql", password_hash=hash_password("p"))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    proj = Project(code="permoldsql", name="permoldsql", owner_id=user.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    async with _client() as client:
        res = await client.post(
            f"/api/v1/projects/{proj.id}/ai/sql-assist",
            headers=_bearer("perm-old-sql"), json={},
        )
    assert res.status_code == 404, res.text[:300]
