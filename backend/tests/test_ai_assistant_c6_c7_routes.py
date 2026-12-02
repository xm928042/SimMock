"""Task 7 路由层：授权签发 + C6/C7 预览与执行端点。

Task 3 已钉 C4 的 preview/apply/undo；这里钉前端确认卡需要的其余端点：

1. POST /actions/grant —— 用户在授权卡上点「同意」后签发授权。
   RBAC 先于授权（非成员不能给非成员项目签授权）；五元组幂等；
   capability/action 白名单外 400（项目错误码体系无 422）；delete 拒收（D8 每次现问）。
2. POST /actions/projects/preview + /apply + 撤销 —— C6 创建项目。
3. POST /actions/delete/preview + /apply —— C7 删除（影响范围 + 确认）。
   undo 走已有的 /actions/{action_id}/undo（undo_project_create 已在
   服务层支持 project 类型，路由层按 action.capability 分派）。

契约与 C4 相同：载荷由服务端构造（客户端传表单值/目标 ID，不传
project_id 等授权键），授权键与目标键同源，无错位缝隙。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_owner(session, username: str):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"t7{username}", name=username, owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    session.add(UserAIPermission(
        user_id=u.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    return u, proj


async def _conv(session, user, project_id=None):
    from app.models.ai_conversation import AIConversation

    conv = AIConversation(
        project_id=project_id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


pytestmark = pytest.mark.pre_migration_v1(
    "bank_variable", "workbench", "bank_operation", "steps", "delete",
    "project",
)


async def _mk_api(session, proj):
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/tpl")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _delete_ticket(
    session, *, target_type: str, target_ids: list[int],
    project_id: int, names: list[str],
) -> tuple[dict, str]:
    """按当前协议手工签一张 C7 票（版本段由服务端读，测试只做搬运）。

    灰度迁移（B6-01）：``apply`` 侧按新协议构建载荷并校验票据上下文，
    旧形状（无 ``versions``）的票会被 typed 拒绝——所以测试脚手架必须
    与线上签票端点同源，不能省略版本段。
    """
    from app.services.ai_assistant.write_actions import (
        build_delete_payload,
        delete_impact_snapshot,
        delete_payload_digest,
        delete_target_versions,
    )
    from app.services.confirm_token import bind_versions as bind_token_versions
    from app.services.confirm_token import issue as issue_token

    versions = await delete_target_versions(
        session, target_type=target_type, target_ids=target_ids,
    )
    payload = build_delete_payload(
        target_type=target_type, target_ids=target_ids,
        project_id=project_id, names=names, target_versions=versions,
    )
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {"project_id": project_id, "impact": payload["impact_digest"],
         "versions": versions},
        True,
    )
    # 与线上签票端点同源（0095）：执行期 typed 分类依赖这条绑定。
    await bind_token_versions(session, token, versions)
    return payload, token


# ---------------------------------------------------------------------------
# 授权签发端点
# ---------------------------------------------------------------------------


async def test_grant_route_issues_and_is_idempotent(session):
    """授权签发：成员可签、五元组幂等、返回 granted=True。"""
    owner, proj = await _seed_owner(session, "t7grant")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        for _ in range(2):  # 两次签发 → 库里仍只有一行（幂等）
            r = await c.post(
                "/api/v1/ai/assistant/actions/grant",
                json={"conversation_id": conv.id, "project_id": proj.id,
                      "capability": "response_template", "action": "update"},
                headers=_bearer("t7grant"),
            )
            assert r.status_code == 200, r.text[:200]
            assert r.json()["granted"] is True
    from app.models.ai_capability_grant import AICapabilityGrant

    rows = (await session.execute(
        AICapabilityGrant.__table__.select().where(
            AICapabilityGrant.conversation_id == conv.id)
    )).fetchall()
    assert len(rows) == 1
    assert rows[0].capability == "response_template"


async def test_grant_route_rejects_delete_and_unknown(session):
    """delete 不落库（D8）；白名单外 capability 400（错误码体系无 422）。"""
    owner, proj = await _seed_owner(session, "t7grant2")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "delete", "action": "update"},
            headers=_bearer("t7grant2"),
        )
        assert r.status_code == 400, f"delete 授权必须被拒，实际 {r.status_code}"
        r = await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "drop_database", "action": "update"},
            headers=_bearer("t7grant2"),
        )
        assert r.status_code == 400


async def test_grant_route_requires_membership(session):
    """非成员给别人的项目签授权 → 403（RBAC 先于代办授权）。"""
    owner, proj = await _seed_owner(session, "t7grantown")
    intruder = User(username="t7grantevil", password_hash=hash_password("p"))
    session.add(intruder)
    await session.commit()
    await session.refresh(intruder)
    session.add(UserAIPermission(
        user_id=intruder.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    conv = await _conv(session, intruder, None)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "response_template", "action": "update"},
            headers=_bearer("t7grantevil"),
        )
    assert r.status_code == 403, f"非成员必须 403，实际 {r.status_code}"
    from app.models.ai_capability_grant import AICapabilityGrant

    rows = (await session.execute(
        AICapabilityGrant.__table__.select().where(
            AICapabilityGrant.conversation_id == conv.id)
    )).fetchall()
    assert not rows, "403 后零写入"


async def test_grant_route_account_level_ok(session):
    """账户级授权（project_id=None，如创建项目）也走这个端点。"""
    owner, _ = await _seed_owner(session, "t7grantacc")
    conv = await _conv(session, owner, None)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": None,
                  "capability": "project", "action": "create"},
            headers=_bearer("t7grantacc"),
        )
    assert r.status_code == 200, r.text[:200]
    assert r.json()["granted"] is True


# ---------------------------------------------------------------------------
# C6 创建项目：preview + apply
# ---------------------------------------------------------------------------


async def test_c6_preview_returns_digest(session):
    """C6 preview：已授权 → 给摘要与回显；未授权 → requires_grant。"""
    owner, _ = await _seed_owner(session, "t7c6prev")
    conv = await _conv(session, owner, None)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/preview",
            json={"conversation_id": conv.id, "code": "t7c6demo",
                  "name": "演示项目"},
            headers=_bearer("t7c6prev"),
        )
        assert r.status_code == 200, r.text[:200]
        body = r.json()
        assert body["requires_grant"] is True
        assert "payload_digest" not in body, "未授权不给摘要（授权卡在前）"

        # 授权后再预览 → 摘要 + 表单回显
        r = await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": None,
                  "capability": "project", "action": "create"},
            headers=_bearer("t7c6prev"),
        )
        assert r.status_code == 200
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/preview",
            json={"conversation_id": conv.id, "code": "t7c6demo",
                  "name": "演示项目"},
            headers=_bearer("t7c6prev"),
        )
        assert r.status_code == 200
        body = r.json()
        assert body["requires_grant"] is False
        assert body["payload_digest"]
        assert body["form"]["code"] == "t7c6demo"
        assert body["form"]["name"] == "演示项目"


async def test_c6_apply_creates_and_routes(session):
    """C6 全流程：preview 拿摘要 → 票据 → apply → 返回项目 id 与路由。"""
    owner, _ = await _seed_owner(session, "t7c6apply")
    conv = await _conv(session, owner, None)
    from app.services.confirm_token import issue as issue_token

    form = {"code": "t7c6real", "name": "真实项目"}
    async with _client() as c:
        await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": None,
                  "capability": "project", "action": "create"},
            headers=_bearer("t7c6apply"),
        )
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/preview",
            json={"conversation_id": conv.id, **form},
            headers=_bearer("t7c6apply"),
        )
        digest = r.json()["payload_digest"]
        token = issue_token(digest, None, {"account": owner.id}, True)
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            json={"conversation_id": conv.id, **form, "confirm_token": token},
            headers=_bearer("t7c6apply"),
        )
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert body["applied"] is True and body["action_id"]
        # 项目真的建出来了
        row = (await session.execute(
            Project.__table__.select().where(Project.code == "t7c6real")
        )).mappings().first()
        assert row is not None and row["owner_id"] == owner.id
        assert body["project_id"] == row["id"]


async def test_c6_apply_writes_audit(session):
    """C6 apply 必须写审计（与 POST /projects 同表，ai: 前缀区分来源）。"""
    owner, _ = await _seed_owner(session, "t7c6audit")
    conv = await _conv(session, owner, None)
    from app.services.confirm_token import issue as issue_token

    form = {"code": "t7c6aud", "name": "审计项目"}
    async with _client() as c:
        await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": None,
                  "capability": "project", "action": "create"},
            headers=_bearer("t7c6audit"),
        )
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/preview",
            json={"conversation_id": conv.id, **form},
            headers=_bearer("t7c6audit"),
        )
        digest = r.json()["payload_digest"]
        token = issue_token(digest, None, {"account": owner.id}, True)
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            json={"conversation_id": conv.id, **form, "confirm_token": token},
            headers=_bearer("t7c6audit"),
        )
        assert r.status_code == 200, r.text[:300]
    from sqlalchemy import text as _text

    row = (await session.execute(
        _text("SELECT username, action, resource_type FROM simmock_audit_logs "
              "WHERE resource_type='project' ORDER BY id DESC LIMIT 1")
    )).mappings().first()
    assert row is not None, "审计行必须存在"
    assert row["action"] == "create"
    assert (row["username"] or "").startswith("ai:"), \
        f"AI 代办审计必须带 ai: 前缀，实际 {row['username']}"


async def test_c6_apply_rejects_bad_code(session):
    """C6 apply 带非法 code → 400 语义（不建行）。"""
    owner, _ = await _seed_owner(session, "t7c6bad")
    conv = await _conv(session, owner, None)
    async with _client() as c:
        await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": None,
                  "capability": "project", "action": "create"},
            headers=_bearer("t7c6bad"),
        )
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            json={"conversation_id": conv.id, "code": "ab",
                  "name": "短编码", "confirm_token": "x"},
            headers=_bearer("t7c6bad"),
        )
        assert r.status_code == 400, f"非法 code 应 400，实际 {r.status_code}"
        rows = (await session.execute(
            Project.__table__.select().where(Project.code == "ab")
        )).fetchall()
        assert not rows


# ---------------------------------------------------------------------------
# C7 删除：preview（影响范围）+ apply
# ---------------------------------------------------------------------------


async def _seed_delete_target(session, username: str):
    owner, proj = await _seed_owner(session, username)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/del")
    session.add(api)
    await session.flush()
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body="{}")
    session.add(ex)
    v = BankVariable(project_id=proj.id, api_id=None, name="g1",
                     value="1", scope="global", source="手动")
    session.add_all([ex, v])
    await session.commit()
    await session.refresh(api)
    return owner, proj, api, v


async def test_c7_preview_returns_impact(session):
    """C7 preview：返回影响范围计数（删除确认卡的数据源）。"""
    owner, proj, api, v = await _seed_delete_target(session, "t7c7prev")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
            headers=_bearer("t7c7prev"),
        )
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert body["targets"][0]["id"] == api.id
        assert body["targets"][0]["example_count"] >= 1
        assert body["recoverable"] is False


async def test_c7_preview_empty_targets_is_400(session):
    """空目标 preview → 400，不是 500（第四轮审计 P1-3）。

    build_delete_payload 的 ValueError 此前在 try 外；脚本/客户端可直接
    构造 target_ids=[] 把端点打成 500。
    """
    owner, proj, api, v = await _seed_delete_target(session, "t7c7empty")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": []},
            headers=_bearer("t7c7empty"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_confirm_token_unknown_delete_type_is_400(session):
    """未知删除类型签票 → 400，不是 500（第四轮审计 P1-3）。"""
    owner, proj, api, v = await _seed_delete_target(session, "t7c7type")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "not_a_table",
                  "target_ids": [api.id], "payload_digest": "x"},
            headers=_bearer("t7c7type"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c7_apply_deletes_with_token(session):
    """C7 apply：票据 → 删除 → 返回 action_id。"""
    owner, proj, api, v = await _seed_delete_target(session, "t7c7apply")
    conv = await _conv(session, owner, proj.id)
    _payload, token = await _delete_ticket(
        session, target_type="bank_variable", target_ids=[v.id],
        project_id=proj.id, names=[v.name],
    )
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id],
                  "names": [v.name], "confirm_token": token},
            headers=_bearer("t7c7apply"),
        )
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert body["applied"] is True and body["action_id"]
        # 删除发生在 app 自己的事务里；用原生 SQL 读绕开 identity map
        # （expire 后的 ORM 刷新会撞跨 loop greenlet，且缓存行会骗人）
        from sqlalchemy import text as _text

        gone = (await session.execute(
            _text("SELECT id FROM simmock_bank_variables WHERE id = :i"),
            {"i": v.id},
        )).first()
        assert gone is None, "变量应已被删除"
        # 删除必须留痕（Task 8 实测抓到的缺口：C7 apply 漏审计）
        from sqlalchemy import text as _t2

        audit = (await session.execute(
            _t2("SELECT id, username, action, resource_type, resource_id "
                "FROM simmock_audit_logs WHERE username = 'ai:t7c7apply' "
                "ORDER BY id DESC LIMIT 1")
        )).first()
        assert audit is not None, "C7 apply 必须写审计（ai: 前缀）"
        assert audit[2] == "delete" and audit[3] == "bank_variable"
        assert audit[4] == v.id


async def test_c7_apply_api_audit_has_restorable_snapshot(session):
    """AI 删接口的审计快照必须是真快照（第四轮审计 P1-2）。

    审计页「还原」只认非空 snapshot_before；占位字典会让按钮出现，
    点下去 restore_api_from_snapshot 读 method/path 直接 KeyError。
    """
    owner, proj, api, v = await _seed_delete_target(session, "t7c7snap")
    conv = await _conv(session, owner, proj.id)
    _payload, token = await _delete_ticket(
        session, target_type="api", target_ids=[api.id],
        project_id=proj.id, names=[api.path],
    )
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id],
                  "names": [api.path], "confirm_token": token},
            headers=_bearer("t7c7snap"),
        )
        assert r.status_code == 200, r.text[:300]
    from sqlalchemy import select

    from app.models.audit_log import AuditLog

    audit = (await session.execute(
        select(AuditLog).where(AuditLog.username == "ai:t7c7snap")
        .order_by(AuditLog.id.desc()).limit(1)
    )).scalar_one()
    snap = audit.snapshot_before
    assert isinstance(snap, dict), "审计快照不能是占位/空值"
    assert snap["method"] == "GET" and snap["path"] == "/del"
    assert [e["name"] for e in snap["examples"]] == ["ex"]
    # 第三轮审计 P1-3：API 级联删除还会带走评论/版本/上游快照/interface
    # 变量，快照结构不含它们 —— 必须禁止"一键还原"的假成功。
    from app.errors import AppError
    from app.services.recycle import (
        RESTORE_BLOCKED_KEY,
        restore_api_from_snapshot,
    )

    assert snap[RESTORE_BLOCKED_KEY] == "ai_assistant_delete"
    with pytest.raises(AppError) as ei:
        await restore_api_from_snapshot(session, proj.id, snap)
    assert ei.value.code_enum.value == "bad_request"
    # 审计页入口同样拒绝（不是只有服务函数里才拦）。
    async with _client() as c:
        r = await c.post(
            f"/api/v1/audit-logs/{audit.id}/restore",
            headers=_bearer("t7c7snap"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c7_apply_without_token_rejected(session):
    """C7 apply 缺票据 → 400（每次删除都要问，D8）。"""
    owner, proj, api, v = await _seed_delete_target(session, "t7c7notok")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id],
                  "names": [v.name]},
            headers=_bearer("t7c7notok"),
        )
        assert r.status_code == 400
        assert await session.get(BankVariable, v.id) is not None


async def test_c7_apply_version_conflict_maps_to_conflict(session, monkeypatch):
    """验收 62：V1 的版本冲突必须映射成 CONFLICT + 同一个 message key。

    服务层的 typed 异常→HTTP 码是路由层唯一职责；确认重读窗口很窄，
    ASGI 端到端造不出来，这里用同签名的桩触发映射（删除逻辑本身由
    ``test_ai_assistant_gray_rollback`` 与 ``test_ai_assistant_c7_delete``
    覆盖）。桩在构建载荷之后被调用，恰好代表「构建完、重读时冲突」。
    """
    owner, proj, api, v = await _seed_delete_target(session, "t7c7ver")
    conv = await _conv(session, owner, proj.id)
    _payload, token = await _delete_ticket(
        session, target_type="bank_variable", target_ids=[v.id],
        project_id=proj.id, names=[v.name],
    )
    import app.routers.ai_assistant as router_mod
    from app.services.ai_assistant.write_actions import TargetVersionConflict

    async def _conflict(*_args, **_kwargs):
        raise TargetVersionConflict(["t:old|v"], ["t:new|v"])

    monkeypatch.setattr(router_mod, "_confirm_and_delete_targets", _conflict)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id],
                  "confirm_token": token},
            headers=_bearer("t7c7ver"),
        )
    assert r.status_code == 409, r.text[:300]
    body = r.json()
    assert body["error"] == "conflict"
    assert body["message_key"] == "errors.aiAssistant.applyRejected"
    assert await session.get(BankVariable, v.id) is not None, "冲突必须零删除"


# ---------------------------------------------------------------------------
# 票据签发端点（/actions/confirm-token）
# ---------------------------------------------------------------------------


async def test_confirm_token_issues_for_template(session):
    """C4 签票：授权 → preview 摘要 → 签票成功；摘要不符拒签。"""
    owner, proj = await _seed_owner(session, "t7tok")
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/t")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body='{"old": 1}')
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "capability": "response_template", "action": "update"},
            headers=_bearer("t7tok"),
        )
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": '{"new": 2}'},
            headers=_bearer("t7tok"),
        )
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": '{"new": 2}',
                  "payload_digest": digest},
            headers=_bearer("t7tok"),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["token"], "必须返回票据"
        # 摘要被换 → 拒签（载荷与预览不一致）
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": '{"hacked": 1}',
                  "payload_digest": digest},
            headers=_bearer("t7tok"),
        )
        assert r.status_code == 400, f"摘要不一致必须拒签，实际 {r.status_code}"


async def test_delete_confirm_token_binds_versions_without_echoing(session):
    """0095：签 delete 票时落版本绑定；响应体只有 token/expires_in。

    绑定是跨请求 typed 分类的服务端输入，**不得出现在任何响应体**。
    """
    import time as _time

    from app.models.confirm_token_binding import ConfirmTokenBinding
    from app.services.confirm_token import token_digest

    owner, proj, api, v = await _seed_delete_target(session, "t7c7bind")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "api", "target_ids": [api.id]},
            headers=_bearer("t7c7bind"),
        )
        assert r.status_code == 200, r.text[:300]
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "api",
                  "target_ids": [api.id], "payload_digest": digest},
            headers=_bearer("t7c7bind"),
        )
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert set(body) == {"token", "expires_in"}, (
            f"响应体不得携带绑定明细，实际键 {sorted(body)}"
        )
        assert "versions_json" not in r.text
        token = body["token"]

    row = await session.get(ConfirmTokenBinding, token_digest(token))
    assert row is not None, "签票端点必须落 0095 绑定（跨请求分类输入）"
    assert row.versions_json.startswith("[")
    assert row.expires_at > int(_time.time())


async def test_confirm_token_requires_grant(session):
    """未授权签票 → 403（票据比 preview 更靠后的一道门）。"""
    owner, proj = await _seed_owner(session, "t7tok2")
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/t2")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body="{}")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "response_body": '{"x": 1}',
                  "payload_digest": "whatever"},
            headers=_bearer("t7tok2"),
        )
        assert r.status_code == 403, f"未授权签票必须 403，实际 {r.status_code}"


# ---------------------------------------------------------------------------
# undo 分派：C6 的撤销走已有端点
# ---------------------------------------------------------------------------


async def test_undo_dispatches_project_create(session):
    """undo 端点按 action.capability 分派：project → undo_project_create。"""
    owner, _ = await _seed_owner(session, "t7undo")
    conv = await _conv(session, owner, None)
    from app.services.ai_assistant.write_actions import (
        build_project_payload,
        c4_payload_digest,
        confirm_and_create_project,
    )
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.confirm_token import issue as issue_token

    await authorize_grant(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=None, capability="project", action="create",
    )
    payload = build_project_payload(code="t7undoproj", name="撤销项目")
    token = issue_token(
        c4_payload_digest(payload), None, {"account": owner.id}, True)
    ok, err, action_id = await confirm_and_create_project(
        session, user=owner, conversation_id=conv.id,
        payload=payload, token=token,
    )
    assert ok is True, err
    await session.commit()

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("t7undo"),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["undone"] is True
    row = (await session.execute(
        Project.__table__.select().where(Project.code == "t7undoproj")
    )).first()
    assert row is None, "撤销后项目应被删除"
    # 撤销是一次删除操作，必须留痕审计（用户安全约束：不可静默清数据）
    from app.models.audit_log import AuditLog

    audit = (await session.execute(
        AuditLog.__table__.select()
        .where(AuditLog.username == "ai:t7undo")
        .order_by(AuditLog.id.desc())
        .limit(1)
    )).first()
    assert audit is not None, "撤销必须写审计（username=ai: 前缀）"
    assert audit.action == "delete", f"撤销项目的审计 action 应为 delete，实际 {audit.action}"
    assert audit.resource_type == "project", (
        f"审计 resource_type 应为 project，实际 {audit.resource_type}"
    )


async def test_undo_template_apply_writes_audit(session):
    """C4 撤销（恢复 before）同样留痕：action=update, resource_type=example。"""
    owner, proj = await _seed_owner(session, "t7undotpl")
    conv = await _conv(session, owner, proj.id)
    ex = ApiExample(
        api_id=(await _mk_api(session, proj)).id, name="tpl", response_body='{"v":1}',
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    from app.services.ai_assistant.write_actions import (
        build_template_payload,
        c4_payload_digest,
        template_payload_digest,
        confirm_and_apply_template,
        undo_template_apply,
    )
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.confirm_token import issue as issue_token

    await authorize_grant(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"v":2}',
    )
    token = issue_token(template_payload_digest(payload, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_template(
        session, user=owner, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    await session.commit()

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("t7undotpl"),
        )
        assert r.status_code == 200, r.text[:300]
    from app.models.audit_log import AuditLog as _AL

    audit = (await session.execute(
        _AL.__table__.select()
        .where(_AL.username == "ai:t7undotpl")
        .order_by(_AL.id.desc())
        .limit(1)
    )).first()
    assert audit is not None, "C4 撤销必须写审计"
    assert audit.action == "update", f"C4 撤销的审计 action 应为 update，实际 {audit.action}"
    assert audit.resource_id == ex.id, "审计应指向被恢复的示例"
    assert (audit.snapshot_after or {}).get("response_body") == '{"v":1}', (
        "审计 after 快照应记录恢复后的 response_body（before 值）"
    )


async def test_undo_rejected_for_removed_member(session):
    """I3：被移出项目成员后不得撤销该项目内的写动作。

    undo 端点此前只校验 action 归属（user/conversation），没校验当前
    成员资格：用户被移出项目后仍能用旧会话撤销（删除）项目内资源。
    """
    owner, proj = await _seed_owner(session, "t7undorem")
    conv = await _conv(session, owner, proj.id)
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_template_payload,
        c4_payload_digest,
        template_payload_digest,
        confirm_and_apply_template,
    )
    from app.services.confirm_token import issue as issue_token

    api = await _mk_api(session, proj)
    ex = ApiExample(api_id=api.id, name="tpl", response_body='{"v":1}')
    session.add(ex)
    await session.commit()
    await session.refresh(ex)

    await authorize_grant(
        session, user_id=owner.id, conversation_id=conv.id,
        project_id=proj.id, capability="response_template", action="update",
    )
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"v":2}',
    )
    token = issue_token(template_payload_digest(payload, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_template(
        session, user=owner, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    await session.commit()

    # 模拟被移出成员：删成员行 + 把 owner 转给别人（owner_id 也算写权限）
    other = User(username="t7undorem2", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()
    await session.refresh(other)
    from sqlalchemy import delete as _del
    from sqlalchemy import update as _upd

    from app.models.project import ProjectMember

    proj.owner_id = other.id
    await session.execute(_upd(Project).where(Project.id == proj.id).values(owner_id=other.id))
    await session.execute(_del(ProjectMember).where(ProjectMember.project_id == proj.id))
    await session.commit()

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("t7undorem"),
        )
        assert r.status_code == 403, f"非成员撤销应 403，实际 {r.status_code}"
    row = (await session.execute(
        ApiExample.__table__.select().where(ApiExample.id == ex.id)
    )).first()
    assert row is not None and row.response_body == '{"v":2}', (
        "非成员撤销不得改数据"
    )


# ---------------------------------------------------------------------------
# final review C-2：project 类型目标的归属校验（三处同堵）
# ---------------------------------------------------------------------------


async def test_c7_project_target_ownership_enforced_end_to_end(session):
    """C-2：成员用自己项目作 project_id 删他人项目 → 三步全拒。

    攻击链（修复前全通）：preview 泄露 B 的内部结构（name/api_count）→
    签票只校验 project_id=A 的成员资格 → apply 的删除谓词无归属条件，
    cascade_delete_projects 把 B 全级联删掉。人类删除项目的口径是
    require_owner（projects.py），AI 删除链必须同口径。
    """
    victim, proj_b = await _seed_owner(session, "t7c2victim")
    member, proj_a = await _seed_owner(session, "t7c2member")
    conv = await _conv(session, member, proj_a.id)
    url = "/api/v1/ai/assistant/actions/delete"
    async with _client() as c:
        # 1) preview：跨项目目标必须拒（404 语义：不泄露 B 的存在与结构）
        r = await c.post(
            f"{url}/preview",
            json={"conversation_id": conv.id, "project_id": proj_a.id,
                  "target_type": "project", "target_ids": [proj_b.id]},
            headers=_bearer("t7c2member"),
        )
        assert r.status_code in (400, 403, 404), (
            f"跨项目 preview 必须拒，实际 {r.status_code}: {r.text[:200]}")
        body = r.json()
        assert "name" not in str(body.get("detail", "")), "不得回显他人项目名"

        # 2) 签票：也必须拒（不能给无归属目标签出票据）
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj_a.id, "target_type": "project",
                  "target_ids": [proj_b.id],
                  "payload_digest": "x" * 32},
            headers=_bearer("t7c2member"),
        )
        assert r.status_code in (400, 403, 404), (
            f"跨项目签票必须拒，实际 {r.status_code}: {r.text[:200]}")

        # 3) apply：即便伪造票据也不得删 B
        from app.services.ai_assistant.write_actions import (
            build_delete_payload,
            delete_impact_snapshot,
            delete_payload_digest,
        )
        from app.services.confirm_token import issue as issue_token

        payload = build_delete_payload(
            target_type="project", target_ids=[proj_b.id],
            project_id=proj_a.id,
        )
        token = issue_token(
            delete_payload_digest(
                payload, await delete_impact_snapshot(session, payload)),
            None,
            {"project_id": proj_a.id, "impact": payload["impact_digest"]},
            True,
        )
        r = await c.post(
            f"{url}/apply",
            json={"conversation_id": conv.id, "project_id": proj_a.id,
                  "target_type": "project", "target_ids": [proj_b.id],
                  "confirm_token": token},
            headers=_bearer("t7c2member"),
        )
        assert r.status_code in (400, 403, 404), (
            f"跨项目删除必须拒，实际 {r.status_code}: {r.text[:200]}")
    row = (await session.execute(
        Project.__table__.select().where(Project.id == proj_b.id)
    )).first()
    assert row is not None, "他人项目 B 必须完好无损"


async def test_c7_apply_rejected_for_removed_member_with_valid_token(session):
    """C-1：被移出成员 + TTL 内有效票据 → apply 必须 403。

    攻击链（修复前全通）：成员走 preview → 签票拿到删除票据（600s TTL），
    被移出项目后在 TTL 内直接 apply——RBAC 门只在签票时刻存在，执行时刻
    缺席，删除成功。票据验证只比 HMAC/摘要/消费态，不带成员状态。
    """
    owner, proj = await _seed_owner(session, "t7c1rem")
    member = User(username="t7c1mem", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    from app.models.project import ProjectMember

    session.add(ProjectMember(project_id=proj.id, user_id=member.id,
                              role="member"))
    session.add(UserAIPermission(
        user_id=member.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    conv = await _conv(session, member, proj.id)
    v = BankVariable(project_id=proj.id, api_id=None, name="c1var",
                     value="1", scope="global", source="手动")
    session.add(v)
    await session.commit()
    await session.refresh(v)
    from app.services.ai_assistant.write_actions import (
        build_delete_payload,
        delete_impact_snapshot,
        delete_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    payload = build_delete_payload(
        target_type="bank_variable", target_ids=[v.id], project_id=proj.id,
        names=[v.name],
    )
    token = issue_token(
        delete_payload_digest(
            payload, await delete_impact_snapshot(session, payload)),
        None,
        {"project_id": proj.id, "impact": payload["impact_digest"]}, True,
    )
    # 模拟移出：删成员行 + owner 转给别人（owner_id 也算写权限）
    from sqlalchemy import delete as _del
    from sqlalchemy import update as _upd

    other = User(username="t7c1own2", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()
    await session.refresh(other)
    await session.execute(
        _upd(Project).where(Project.id == proj.id).values(owner_id=other.id))
    await session.execute(
        _del(ProjectMember).where(ProjectMember.project_id == proj.id))
    await session.commit()

    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id],
                  "names": [v.name], "confirm_token": token},
            headers=_bearer("t7c1mem"),
        )
        assert r.status_code == 403, (
            f"被移出成员 apply 必须 403，实际 {r.status_code}: {r.text[:200]}")
    row = (await session.execute(
        BankVariable.__table__.select().where(BankVariable.id == v.id)
    )).first()
    assert row is not None, "非成员不得删除任何数据"


async def test_c6_apply_audit_attaches_to_created_project(session):
    """C-3 复验（实测裁决）：成功路径的审计行挂新项目真实 id。

    reviewer C-3 的主场景（'正常路径落 0'）经实测不成立：
    confirm_and_create_project flush 后 target_id 已是新项目 id，or 0
    不触发。修复（or 0 → 透传）保留的目的是堵 action is None 边界
    （此时写 0 是脏数据，NULL 才正确）。
    """
    owner, _ = await _seed_owner(session, "t7c3b")
    conv = await _conv(session, owner, None)
    from app.services.confirm_token import issue as issue_token

    form = {"code": "t7c3realb", "name": "对账口径"}
    async with _client() as c:
        await c.post(
            "/api/v1/ai/assistant/actions/grant",
            json={"conversation_id": conv.id, "project_id": None,
                  "capability": "project", "action": "create"},
            headers=_bearer("t7c3b"),
        )
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/preview",
            json={"conversation_id": conv.id, **form},
            headers=_bearer("t7c3b"),
        )
        digest = r.json()["payload_digest"]
        token = issue_token(digest, None, {"account": owner.id}, True)
        r = await c.post(
            "/api/v1/ai/assistant/actions/projects/apply",
            json={"conversation_id": conv.id, **form, "confirm_token": token},
            headers=_bearer("t7c3b"),
        )
        assert r.status_code == 200, r.text[:300]
        new_pid = r.json()["project_id"]
        assert isinstance(new_pid, int) and new_pid > 0
    from sqlalchemy import text as _text

    row = (await session.execute(
        _text("SELECT project_id FROM simmock_audit_logs "
              "WHERE resource_type='project' AND action='create' "
              "AND resource_name='对账口径' "
              "ORDER BY id DESC LIMIT 1")
    )).mappings().first()
    assert row is not None
    assert row["project_id"] == new_pid, (
        f"成功路径审计必须挂新项目 id {new_pid}，实际 {row['project_id']}")


def test_c6_apply_audit_no_or_zero_coercion():
    """C-3 静态守卫：审计调用不得写 project_id=project_id or 0。

    成功路径 target_id 已是真 id（or 0 不触发），但 action is None 时
    or 0 会把 None 转 0 落脏数据。该行为面无法用集成测试触发（get
    刚 flush 的 id 实际不会 None），用源码静态断言钉住。
    """
    src = open("app/routers/ai_assistant.py").read()
    assert "project_id or 0" not in src, (
        "C6 审计不得用 or 0 把 None 压成 0（脏数据）；必须 None 透传")


async def test_c7_apply_audit_uses_server_side_ids_and_names(session):
    """I-1：审计清单取服务端去重 ID + 执行前重读的实时名称。

    修复前两个洞：(1) 客户端 target_ids=[7,7,9] → 审计写 3 条（虚增）；
    (2) 前端 delete 卡不带 names → resource_name 恒空串——审计回答不了
    「删了哪些数据」（用户约束 3）。
    """
    owner, proj = await _seed_owner(session, "t7i1aud")
    conv = await _conv(session, owner, proj.id)
    v1 = BankVariable(project_id=proj.id, api_id=None, name="i1var",
                      value="1", scope="global", source="手动")
    session.add(v1)
    await session.commit()
    await session.refresh(v1)
    # 票据按去重后 [v1.id] 签；客户端 apply 传重复 ID + 不带 names
    # 票据按 I-5 新口径签：names 与服务端重查同源（[v1.name]）
    _payload, token = await _delete_ticket(
        session, target_type="bank_variable", target_ids=[v1.id],
        project_id=proj.id, names=[v1.name],
    )
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable",
                  "target_ids": [v1.id, v1.id],
                  "names": None, "confirm_token": token},
            headers=_bearer("t7i1aud"),
        )
        assert r.status_code == 200, r.text[:300]
    from sqlalchemy import text as _text

    rows = (await session.execute(
        _text("SELECT resource_id, resource_name FROM simmock_audit_logs "
              "WHERE username='ai:t7i1aud' AND action='delete'")
    )).mappings().all()
    assert len(rows) == 1, (
        f"重复 ID 不得虚增审计行（服务端去重），实际 {len(rows)} 条")
    assert rows[0]["resource_id"] == v1.id
    assert rows[0]["resource_name"] == "i1var", (
        f"审计名称必须是执行前重读的实时名称，实际 {rows[0]['resource_name']!r}")


async def test_undo_sql_action_dispatches_to_sql_undo(session):
    """I-2：capability=sql 的动作撤销必须走 undo_sql_operation。

    修复前 undo 端点只认 project 两分支，"sql" 落 undo_template_apply——
    按 target_id 查 ApiExample，BankOperation.id 撞号时还会误改无辜模板；
    多数时候报「目标模板已被删除」并把动作错误地标成 undone（状态机说
    撤了，BankOperation 原样还在）。
    """
    owner, proj = await _seed_owner(session, "t7i2undo")
    conv = await _conv(session, owner, proj.id)
    from app.models.bank_operation import BankOperation
    from app.models.data_source import DataSource
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_sql_operation_payload,
        confirm_and_apply_sql_operation,
        sql_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    api = await _mk_api(session, proj)
    ex = ApiExample(api_id=api.id, name="i2ex", response_body="{}")
    ds = DataSource(project_id=proj.id, name="ds", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="demo",
                    username="u", password_enc="enc")
    session.add_all([ex, ds])
    await session.commit()
    await session.refresh(ex)
    await session.refresh(ds)

    await authorize_grant(session, user_id=owner.id,
                          conversation_id=conv.id, project_id=proj.id,
                          capability="sql", action="create")
    payload = build_sql_operation_payload(
        project_id=proj.id, name="i2操作", datasource_id=ds.id,
        sql_text="SELECT 1", bind_example_id=ex.id, creating=True,
    )
    token = issue_token(
        sql_payload_digest(payload, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_sql_operation(
        session, user=owner, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    await session.commit()
    action_row = await session.get(_AA_model(), action_id)
    assert action_row.capability == "sql"
    op_id = action_row.target_id

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("t7i2undo"),
        )
        assert r.status_code == 200, r.text[:300]
    # 撤销后操作行必须真的没了（不是「状态翻转、数据原样」）
    assert await session.get(BankOperation, op_id) is None, (
        "sql 动作撤销必须删除 BankOperation（undo_sql_operation），"
        "不是只翻状态")
    # 示例 pre_steps 的挂接也必须摘掉
    await session.refresh(ex)
    assert all(s.get("op_id") != op_id for s in (ex.pre_steps or []))


def _AA_model():
    from app.models.ai_action import AIAction

    return AIAction


async def test_undo_audit_records_pre_steps_restore_and_name(session):
    """I-4：C5 撤销审计必须记「恢复了什么」（pre_steps）+ 实例名称。

    修复前：else 分支硬编码 response_body——C5 动作快照没有该键，
    审计 after 记 null，回答不了「这次撤销把前置步骤恢复成了什么」；
    example_name 从不进快照 → resource_name 恒空串。
    """
    owner, proj = await _seed_owner(session, "t7i4undo")
    conv = await _conv(session, owner, proj.id)
    api = await _mk_api(session, proj)
    ex = ApiExample(api_id=api.id, name="i4实例", response_body='{"v":1}',
                    pre_steps=[{"op_id": 9, "order": 0,
                                "continue_on_error": False}])
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_pre_steps_payload,
        c4_payload_digest,
        template_payload_digest,
        confirm_and_apply_template,
    )
    from app.services.confirm_token import issue as issue_token

    await authorize_grant(session, user_id=owner.id,
                          conversation_id=conv.id, project_id=proj.id,
                          capability="pre_steps", action="update")
    # 引用的操作必须真实存在（审计 P2-1）
    from app.models.bank_operation import BankOperation

    op = BankOperation(project_id=proj.id, name="op10", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.flush()
    new_steps = [{"op_id": op.id, "order": 0, "continue_on_error": False}]
    payload = build_pre_steps_payload(
        example_id=ex.id, project_id=proj.id, pre_steps=new_steps,
    )
    token = issue_token(template_payload_digest(payload, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_template(
        session, user=owner, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    await session.commit()

    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("t7i4undo"),
        )
        assert r.status_code == 200, r.text[:300]
    from app.models.audit_log import AuditLog

    audit = (await session.execute(
        AuditLog.__table__.select()
        .where(AuditLog.username == "ai:t7i4undo")
        .order_by(AuditLog.id.desc()).limit(1)
    )).first()
    assert audit is not None, "C5 撤销必须写审计"
    assert audit.resource_name == "i4实例", (
        f"撤销审计名称应为实例名，实际 {audit.resource_name!r}")
    after = audit.snapshot_after or {}
    assert after.get("pre_steps") == [{"op_id": 9, "order": 0,
                                       "continue_on_error": False}], (
        f"撤销审计 after 必须记恢复后的 pre_steps（before 值），实际 {after}")




async def test_c4_apply_audit_before_is_pre_change_value(session):
    """M-2：C4 apply（端点）审计的 before 必须是赋值前的旧值。"""
    owner, proj = await _seed_owner(session, "t7m2aud")
    conv = await _conv(session, owner, proj.id)
    api = await _mk_api(session, proj)
    ex = ApiExample(api_id=api.id, name="m2实例", response_body='{"old": 1}')
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    from app.services.ai_assistant.authorize import authorize_grant
    from app.services.ai_assistant.write_actions import (
        build_template_payload,
        c4_payload_digest,
        template_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    await authorize_grant(session, user_id=owner.id,
                          conversation_id=conv.id, project_id=proj.id,
                          capability="response_template", action="update")
    payload = build_template_payload(
        example_id=ex.id, project_id=proj.id, response_body='{"new": 2}',
    )
    token = issue_token(
        template_payload_digest(payload, ex), None,
        {"example_id": ex.id, "project_id": proj.id}, True,
    )
    async with _client() as c:
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id,
                  "response_body": '{"new": 2}',
                  "confirm_token": token},
            headers=_bearer("t7m2aud"),
        )
        assert r.status_code == 200, r.text[:300]
    from app.models.audit_log import AuditLog

    audit = (await session.execute(
        AuditLog.__table__.select()
        .where(AuditLog.username == "ai:t7m2aud")
        .order_by(AuditLog.id.desc()).limit(1)
    )).first()
    assert audit is not None, "C4 apply 必须写审计"
    assert (audit.snapshot_before or {}).get("response_body") == '{"old": 1}', (
        f"审计 before 必须是旧值，实际 {audit.snapshot_before}")
    assert (audit.snapshot_after or {}).get("response_body") == '{"new": 2}'


async def test_c7_name_change_after_confirm_invalidates_token(session):
    """I-5：确认后目标改名 → 旧票 apply 必须拒绝。

    修复前名称比对空转（preview/签票不带 names → digest 绑 names=[]，
    apply 空数组跳过比对）：目标改名后旧票依然有效，用户确认卡上看到的
    名称与删除时点可以不同。修复后三端同源重查名称进 digest——改名即
    digest 变，比对真的转起来。
    """
    owner, proj = await _seed_owner(session, "t7i5name")
    conv = await _conv(session, owner, proj.id)
    v = BankVariable(project_id=proj.id, api_id=None, name="i5var",
                     value="1", scope="global", source="手动")
    session.add(v)
    await session.commit()
    await session.refresh(v)
    url = "/api/v1/ai/assistant/actions/delete"
    async with _client() as c:
        # 正常流程：preview 拿摘要 → 签票
        r = await c.post(
            f"{url}/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id]},
            headers=_bearer("t7i5name"),
        )
        assert r.status_code == 200, r.text[:300]
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "bank_variable",
                  "target_ids": [v.id], "payload_digest": digest},
            headers=_bearer("t7i5name"),
        )
        assert r.status_code == 200, r.text[:300]
        token = r.json()["token"]
        # 确认之后、执行之前，目标被人改名
        from sqlalchemy import update as _upd

        await session.execute(
            _upd(BankVariable).where(BankVariable.id == v.id)
            .values(name="renamed_var"))
        await session.commit()
        # 旧票 apply → 服务端重查名称已变 → digest 不一致 → 拒
        r = await c.post(
            f"{url}/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id],
                  "confirm_token": token},
            headers=_bearer("t7i5name"),
        )
        assert r.status_code == 400, (
            f"改名后旧票必须拒，实际 {r.status_code}: {r.text[:200]}")
    row = (await session.execute(
        BankVariable.__table__.select().where(BankVariable.id == v.id)
    )).first()
    assert row is not None, "拒绝后数据必须完好"


async def test_c7_version_change_after_confirm_invalidates_token(session):
    """验收 62 + 0095（V1 端到端）：签票后仅版本漂移 → typed 409。

    版本事实只由服务端读：preview/签票/apply 各自重读当前值，票据上下文
    绑签票时点的版本段。这里只动 ``updated_at``（名称/影响范围都不变），
    证明拒绝来自版本判据而不是名称或级联快照的旧路径。

    0095 之前：上下文摘要是整体哈希，这一层只能给通用 400（请重新确认）。
    0095 之后：签票端点把「服务端读到的版本段」落进
    ``simmock_confirm_token_bindings``；执行期用签发版本重建上下文跑
    ``check_shape`` 通过 → 纯漂移，路由按 typed ``target_version_conflict``
    映射为 409。内容/名称也变的对照仍走通用 400（见上一测试的改名场景）。
    """
    owner, proj = await _seed_owner(session, "t7vdrift")
    conv = await _conv(session, owner, proj.id)
    v = BankVariable(project_id=proj.id, api_id=None, name="vdrift_var",
                     value="1", scope="global", source="手动")
    session.add(v)
    await session.commit()
    await session.refresh(v)
    url = "/api/v1/ai/assistant/actions/delete"
    async with _client() as c:
        r = await c.post(
            f"{url}/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id]},
            headers=_bearer("t7vdrift"),
        )
        assert r.status_code == 200, r.text[:300]
        digest = r.json()["payload_digest"]
        r = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "delete",
                  "project_id": proj.id, "target_type": "bank_variable",
                  "target_ids": [v.id], "payload_digest": digest},
            headers=_bearer("t7vdrift"),
        )
        assert r.status_code == 200, r.text[:300]
        token = r.json()["token"]
        # 签票之后、执行之前：目标被改（名称与影响范围都不变，只版本变）
        from datetime import datetime, timezone

        from sqlalchemy import update as _upd

        await session.execute(
            _upd(BankVariable).where(BankVariable.id == v.id)
            .values(updated_at=datetime(2026, 2, 3, 4, 5, 6,
                                        tzinfo=timezone.utc)))
        await session.commit()
        r = await c.post(
            f"{url}/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "bank_variable", "target_ids": [v.id],
                  "confirm_token": token},
            headers=_bearer("t7vdrift"),
        )
        assert r.status_code == 409, (
            f"纯版本漂移必须 typed 409，实际 {r.status_code}: {r.text[:200]}")
        assert r.json().get("message_key") == "errors.aiAssistant.applyRejected"
    row = (await session.execute(
        BankVariable.__table__.select().where(BankVariable.id == v.id)
    )).first()
    assert row is not None, "拒绝后数据必须完好"


async def test_c7_apply_delete_project_keeps_audit_rows(session):
    """删项目的审计行不能带 project_id（FK 部署上 1452 → 删除 500）。

    路由层与模型/迁移必须同口径（审计 P0-2）：项目行已删，审计行要活下来，
    归属从 resource_name / snapshot 追溯。
    """
    owner, proj = await _seed_owner(session, "t7c7projaud")
    conv = await _conv(session, owner, proj.id)
    _payload, token = await _delete_ticket(
        session, target_type="project", target_ids=[proj.id],
        project_id=proj.id, names=[proj.name],
    )
    async with _client() as c:
        r = await c.post(
            "/api/v1/ai/assistant/actions/delete/apply",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "target_type": "project", "target_ids": [proj.id],
                  "confirm_token": token},
            headers=_bearer("t7c7projaud"),
        )
    assert r.status_code == 200, r.text[:400]
    body = r.json()
    assert body["applied"] is True and body["action_id"]

    from sqlalchemy import text as _text

    audit = (await session.execute(
        _text("SELECT project_id, action, resource_type FROM simmock_audit_logs "
              "WHERE username = 'ai:t7c7projaud'")
    )).all()
    assert audit, "删项目必须写审计"
    assert all(row[0] is None for row in audit), (
        f"审计行不能引用已删项目：{audit}")
    action = (await session.execute(
        _text("SELECT project_id, conversation_id FROM simmock_ai_actions "
              "WHERE id = :i"), {"i": body["action_id"]}
    )).one()
    assert action[0] is None and action[1] is None
