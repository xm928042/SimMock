"""M-3 接线：C5（pre_steps）与 C8（SQL 操作）的端点级测试。

审计 M-3：build_pre_steps_payload / confirm_and_apply_sql_operation 等
服务层函数在 routers/ 零调用——能力只在测试里绿、产品里不可达。本文件
钉端点接线后的完整链路：

- C5：preview（pre_steps 载荷）→ 签票 → apply → 真写入 pre_steps → 撤销恢复
- C8：preview（create/update）→ 签票 → apply → 建操作并挂接 / 改 SQL → 撤销
- 互斥校验：response_body 与 pre_steps 同时给 → 400（不猜）
- 授权门：无 grant → requires_grant；签票/apply 无 grant 拒
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.ai_action import AIAction
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.models.user_ai_permissions import UserAIPermission
from app.security import create_access_token, hash_password

# B6-02 域 4：本文件钉的是迁移前 V1 的 C8 路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1("bank_operation", "steps")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"t8{username}", name=username, owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/tpl")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex1", response_body='{"old": 1}')
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    ds = DataSource(project_id=proj.id, name="ds1", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="demo",
                    username="u", password_enc="enc")
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    session.add(UserAIPermission(
        user_id=u.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    ))
    await session.commit()
    return u, proj, api, ex, ds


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


async def _grant(c, username, conv_id, project_id, capability, action):
    r = await c.post(
        "/api/v1/ai/assistant/actions/grant",
        json={"conversation_id": conv_id, "project_id": project_id,
              "capability": capability, "action": action},
        headers=_bearer(username),
    )
    assert r.status_code == 200, r.text[:300]
    return r


PRE_STEPS = [{"op_id": 1, "order": 0, "continue_on_error": False}]


# ---------------------------------------------------------------------------
# C5：pre_steps 端点全链路
# ---------------------------------------------------------------------------


async def test_c5_preview_confirm_apply_and_undo(session):
    """C5 接线：preview(pre_steps) → 签票 → apply → 真写入 → 撤销恢复。"""
    owner, proj, api, ex, ds = await _seed(session, "t8c5")
    # 归属闸（审计 C-1）之后，载荷里的 op_id 必须是本项目真实存在的操作——
    # 旧用例写死 op_id=1，项目里并没有这条操作，它固化的正是被修掉的那个洞。
    op = BankOperation(project_id=proj.id, name="查订单", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    pre_steps = [{"op_id": op.id, "order": 0, "continue_on_error": False}]
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "t8c5", conv.id, proj.id, "pre_steps", "update")

        r_prev = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": pre_steps},
            headers=_bearer("t8c5"),
        )
        assert r_prev.status_code == 200, r_prev.text[:300]
        prev = r_prev.json()
        assert prev["requires_grant"] is False
        assert prev.get("payload_digest"), "preview 必须下发载荷摘要"
        assert prev["target"]["example_id"] == ex.id

        r_tok = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "pre_steps": pre_steps,
                  "payload_digest": prev["payload_digest"]},
            headers=_bearer("t8c5"),
        )
        assert r_tok.status_code == 200, r_tok.text[:300]
        token = r_tok.json()["token"]

        r_app = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "pre_steps": pre_steps,
                  "confirm_token": token},
            headers=_bearer("t8c5"),
        )
        assert r_app.status_code == 200, r_app.text[:300]
        assert r_app.json()["applied"] is True
        action_id = r_app.json()["action_id"]

    await session.refresh(ex)
    assert ex.pre_steps == pre_steps, "C5 写入必须落到示例 pre_steps"
    action = await session.get(AIAction, action_id)
    assert action is not None and action.capability == "pre_steps", (
        f"capability 必须按载荷路由为 pre_steps，实际 {action.capability}"
    )

    # 撤销：pre_steps 恢复原值（None）
    async with _client() as c:
        r_undo = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("t8c5"),
        )
        assert r_undo.status_code == 200, r_undo.text[:300]
        assert r_undo.json()["undone"] is True
    await session.refresh(ex)
    assert not ex.pre_steps, "撤销必须恢复 pre_steps 原值"


async def test_c5_preview_without_grant_requires_grant(session):
    """C5 无 pre_steps 授权 → requires_grant（与 C4 同口径，能力分开授权）。"""
    owner, proj, api, ex, ds = await _seed(session, "t8c5g")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        # 只给 response_template 授权——不能改 pre_steps
        await _grant(c, "t8c5g", conv.id, proj.id,
                     "response_template", "update")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": PRE_STEPS},
            headers=_bearer("t8c5g"),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["requires_grant"] is True


async def test_c5_and_c4_payload_mutually_exclusive(session):
    """response_body 与 pre_steps 同时给 → 400（不猜，显式拒绝）。"""
    owner, proj, api, ex, ds = await _seed(session, "t8mix")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "t8mix", conv.id, proj.id, "pre_steps", "update")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "response_body": '{"a":1}',
                  "pre_steps": PRE_STEPS},
            headers=_bearer("t8mix"),
        )
        assert r.status_code == 400, r.text[:300]


# ---------------------------------------------------------------------------
# C8：SQL 操作端点全链路
# ---------------------------------------------------------------------------


async def test_c8_create_preview_confirm_apply_and_undo(session):
    """C8 接线：preview(create) → 签票 → apply → 建操作+挂接 → 撤销。"""
    owner, proj, api, ex, ds = await _seed(session, "t8c8")
    conv = await _conv(session, owner, proj.id)
    body = {"project_id": proj.id, "name": "查订单",
            "datasource_id": ds.id, "sql_text": "SELECT * FROM orders"}
    async with _client() as c:
        await _grant(c, "t8c8", conv.id, proj.id, "sql", "create")
        r_prev = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "bind_example_id": ex.id,
                  **body},
            headers=_bearer("t8c8"),
        )
        assert r_prev.status_code == 200, r_prev.text[:300]
        prev = r_prev.json()
        assert prev["requires_grant"] is False
        assert prev.get("payload_digest")
        assert prev.get("creating") is True

        r_tok = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "sql",
                  "bind_example_id": ex.id, "payload_digest":
                  prev["payload_digest"], **body},
            headers=_bearer("t8c8"),
        )
        assert r_tok.status_code == 200, r_tok.text[:300]
        token = r_tok.json()["token"]

        r_app = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json={"conversation_id": conv.id, "bind_example_id": ex.id,
                  "confirm_token": token, **body},
            headers=_bearer("t8c8"),
        )
        assert r_app.status_code == 200, r_app.text[:300]
        assert r_app.json()["applied"] is True
        action_id = r_app.json()["action_id"]

    op = await session.get(BankOperation, r_app.json()["operation_id"])
    assert op is not None, "C8 create 必须真的建操作"
    assert op.project_id == proj.id and "ORDERS" in (op.sql_text or "").upper()
    assert op.op_type == "db_query", (
        f"op_type 必须是合法枚举 db_query（M-1），实际 {op.op_type}"
    )
    await session.refresh(ex)
    assert any(s.get("op_id") == op.id for s in (ex.pre_steps or [])), (
        "新建操作必须挂接到目标示例（不允许孤儿）"
    )
    action = await session.get(AIAction, action_id)
    assert action is not None and action.capability == "sql"

    # 撤销：删操作 + 摘挂接
    async with _client() as c:
        r_undo = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("t8c8"),
        )
        assert r_undo.status_code == 200, r_undo.text[:300]
        assert r_undo.json()["undone"] is True
    # undo 走的是 app 的另一个 session：测试 session 的 identity map 里
    # 还缓存着 op 对象——不 expire 的话 get() 直接返回旧对象（假红）。
    # expire 后访问 op.id 会触发同步加载（MissingGreenlet），先存 id。
    op_id = op.id
    session.expire_all()
    assert await session.get(BankOperation, op_id) is None, "撤销必须删掉新建操作"
    await session.refresh(ex)
    assert not any(s.get("op_id") == op_id for s in (ex.pre_steps or [])), (
        "撤销必须摘掉示例上的挂接"
    )


async def test_c8_update_preview_returns_before_sql(session):
    """C8 update：preview 返回 before（旧 SQL）供 diff 展示。"""
    owner, proj, api, ex, ds = await _seed(session, "t8c8u")
    op = BankOperation(project_id=proj.id, name="旧操作", op_type="db_query",
                       datasource_id=ds.id,
                       sql_text="SELECT id FROM old_t")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "t8c8u", conv.id, proj.id, "sql", "update")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "operation_id": op.id,
                  "project_id": proj.id, "name": op.name,
                  "datasource_id": ds.id,
                  "sql_text": "SELECT id, name FROM old_t"},
            headers=_bearer("t8c8u"),
        )
        assert r.status_code == 200, r.text[:300]
        prev = r.json()
        assert prev.get("before") == "SELECT id FROM old_t"
        assert prev.get("creating") is False


async def test_c8_preview_rejects_write_sql(session):
    """C8 只读约束（I-3 真闸门）：写 SQL 在 preview 就拒（400）。"""
    owner, proj, api, ex, ds = await _seed(session, "t8c8w")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "t8c8w", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "bind_example_id": ex.id,
                  "project_id": proj.id, "name": "坏",
                  "datasource_id": ds.id,
                  "sql_text": "DELETE FROM orders"},
            headers=_bearer("t8c8w"),
        )
        assert r.status_code == 400, r.text[:300]


# ---------------------------------------------------------------------------
# 写入侧归属闸（审计 C-1 / C-2，2026-10-30）
# ---------------------------------------------------------------------------
# 生成侧的白名单只保护「模型产出」那一份载荷；preview / 签票 / apply
# 三处收的是**客户端 HTTP body** 里的 pre_steps。此前它们只查步数上限，
# 于是项目 A 的成员可以直接 POST 一个项目 B 的操作 id：
#   - 三道门全过（RBAC 查 A、授权查 A、票据绑定的是这份已含跨项目 id 的载荷）；
#   - 落库后 A 的公开 mock 执行前置步骤时按 (id, project_id=A) 查不到 → 500。
# 一个项目成员能让另一个项目的模板永久 500，而他从没有过 B 的任何权限。
#
# 修法与 C8 的 assert_c8_datasource 同口径：合并「不存在」与「不属于本项目」
# 为同一个 400 文案——分开报会变成跨项目 id 的存在性 oracle。

async def _seed_foreign_operation(session, tag: str):
    """在**另一个用户的另一个项目**里建一条操作，返回其 id。"""
    other = User(username=f"{tag}o", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()
    await session.refresh(other)
    op_proj = Project(code=f"{tag}op", name=f"{tag}-other", owner_id=other.id)
    session.add(op_proj)
    await session.commit()
    await session.refresh(op_proj)
    op = BankOperation(
        project_id=op_proj.id, name="别人的查询", op_type="db_query",
        sql_text="SELECT secret FROM other",
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


async def test_c5_preview_rejects_foreign_operation_id(session):
    """跨项目的 op_id → preview 400（不是 200 也不是 500）。"""
    owner, proj, api, ex, ds = await _seed(session, "c5f1")
    foreign = await _seed_foreign_operation(session, "c5f1")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "c5f1", conv.id, proj.id, "pre_steps", "update")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id,
                  "pre_steps": [{"op_id": foreign.id}]},
            headers=_bearer("c5f1"),
        )
    assert r.status_code == 400, r.text[:300]
    assert "op_id" in r.text or "操作" in r.text, r.text[:300]


async def test_c5_preview_rejects_missing_operation_id(session):
    """不存在的 op_id 与跨项目同一个答复——不泄露存在性。"""
    owner, proj, api, ex, ds = await _seed(session, "c5f2")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "c5f2", conv.id, proj.id, "pre_steps", "update")
        r_missing = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id,
                  "pre_steps": [{"op_id": 987654}]},
            headers=_bearer("c5f2"),
        )
    assert r_missing.status_code == 400, r_missing.text[:300]


async def test_c5_apply_rechecks_operation_ownership(session):
    """生成后、apply 前操作被删：apply 必须拒（C-2 的 race 面）。

    卡片生成时 op 存在，用户确认前被删——写入侧每次都要回查，
    不能只在 preview 查一次（preview 与 apply 是两个请求）。
    """
    owner, proj, api, ex, ds = await _seed(session, "c5f3")
    op = BankOperation(
        project_id=proj.id, name="查订单", op_type="db_query",
        sql_text="SELECT 1",
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    steps = [{"op_id": op.id}]
    async with _client() as c:
        await _grant(c, "c5f3", conv.id, proj.id, "pre_steps", "update")
        r_prev = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": steps},
            headers=_bearer("c5f3"),
        )
        assert r_prev.status_code == 200, r_prev.text[:300]
        digest = r_prev.json()["payload_digest"]
        r_tok = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "template",
                  "example_id": ex.id, "pre_steps": steps,
                  "payload_digest": digest},
            headers=_bearer("c5f3"),
        )
        assert r_tok.status_code == 200, r_tok.text[:300]
        token = r_tok.json()["token"]

        # 用户确认前，另一个成员删掉了这条操作
        await session.delete(op)
        await session.commit()

        r_apply = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"example_id": ex.id, "conversation_id": conv.id,
                  "pre_steps": steps, "confirm_token": token},
            headers=_bearer("c5f3"),
        )
    assert r_apply.status_code == 400, r_apply.text[:300]


async def test_c5_preview_rejects_malformed_op_id(session):
    """op_id 非正整数 → 400（形状闸）。

    没有这道闸时，`{"op_id": "1"}` / `{"op_id": 0}` / `{"op_id": null}` 会
    静默落进 JSON 列，直到公开 mock 执行前置步骤才 500——错误离现场太远。
    """
    owner, proj, api, ex, ds = await _seed(session, "c5f4")
    # 建一条**真实**操作：这样「归属闸」会放行，形状闸是唯一防线。
    # （没有这条时，非法 op_id 会被归属闸的集合比较顺带拦住，形状闸
    #  失效也看不出来——第一版变异正是这样假绿的。）
    op = BankOperation(project_id=proj.id, name="查订单", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "c5f4", conv.id, proj.id, "pre_steps", "update")
        # float(op.id) == op.id 在 Python 里成立，归属闸的 set 比较会放行
        for bad in ({"op_id": "1"}, {"op_id": 0}, {"op_id": True},
                    {"op_id": None}, {"op_id": 1.5},
                    {"op_id": float(op.id)}):
            r = await c.post(
                f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
                json={"conversation_id": conv.id, "pre_steps": [bad]},
                headers=_bearer("c5f4"),
            )
            assert r.status_code == 400, (bad, r.text[:200])
        # 元素根本不是对象：Pydantic schema 先拦（422），同样是拒绝
        r_schema = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": ["not-an-object"]},
            headers=_bearer("c5f4"),
        )
        assert r_schema.status_code in (400, 422), r_schema.text[:200]
