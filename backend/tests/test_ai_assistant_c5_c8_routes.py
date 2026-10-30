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

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.ai_action import AIAction
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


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
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "t8c5", conv.id, proj.id, "pre_steps", "update")

        r_prev = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": PRE_STEPS},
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
                  "example_id": ex.id, "pre_steps": PRE_STEPS,
                  "payload_digest": prev["payload_digest"]},
            headers=_bearer("t8c5"),
        )
        assert r_tok.status_code == 200, r_tok.text[:300]
        token = r_tok.json()["token"]

        r_app = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "pre_steps": PRE_STEPS,
                  "confirm_token": token},
            headers=_bearer("t8c5"),
        )
        assert r_app.status_code == 200, r_app.text[:300]
        assert r_app.json()["applied"] is True
        action_id = r_app.json()["action_id"]

    await session.refresh(ex)
    assert ex.pre_steps == PRE_STEPS, "C5 写入必须落到示例 pre_steps"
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
