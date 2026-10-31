"""M-3 审计修复（65a9603 的 1C+5I）：C8 数据源闸、撤销判据、审计口径、
输入校验，以及 C5 的 pre_steps 上限与 400 口径。

每条用例的 docstring 标明它对应审计报告的哪一条。反向穷举成对编写：
「该拒的拒」+「该放的放」，避免把闸门做成一律拒绝。
"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.audit_log import AuditLog
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.example import ApiExample
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def _seed(session, username: str):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"h8{username}", name=username, owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/h")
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


async def _grant(c, username, conv_id, project_id, capability, action):
    r = await c.post(
        "/api/v1/ai/assistant/actions/grant",
        json={"conversation_id": conv_id, "project_id": project_id,
              "capability": capability, "action": action},
        headers=_bearer(username),
    )
    assert r.status_code == 200, r.text[:300]
    return r


async def _preset_source(session, proj):
    """跟随源：项目级已授权、个人级无人授权（只有 owner/admin 短路）。"""
    preset = DataSourcePreset(
        name="前订单库", db_type="mysql", host="127.0.0.1", port=3306,
        database_name="demo", username="ro", is_enabled=True, last_test_ok=True,
    )
    session.add(preset)
    await session.commit()
    await session.refresh(preset)
    session.add(DataSourcePresetGrant(
        preset_id=preset.id, project_id=proj.id, is_enabled=True,
    ))
    ds = DataSource(
        project_id=proj.id, name="跟随源", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="demo", username="ro", password_enc="enc",
        preset_id=preset.id, follow_preset=True,
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    return preset, ds


SQL = "SELECT * FROM orders"


def _sql_body(proj, ds, ex, name="查订单"):
    return {"project_id": proj.id, "name": name, "datasource_id": ds.id,
            "sql_text": SQL, "bind_example_id": ex.id}


# ---------------------------------------------------------------------------
# C1（Critical）：C8 建操作必须过数据源编辑闸（项目级 + 个人级）
# ---------------------------------------------------------------------------


async def test_c8_preview_rejects_missing_datasource(session):
    """C1 同根因：不存在的 datasource_id 必须 400，不能拖到 apply 变 500。"""
    owner, proj, api, ex, ds = await _seed(session, "h8miss")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8miss", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **{
                **_sql_body(proj, ds, ex), "datasource_id": 999_999}},
            headers=_bearer("h8miss"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c8_preview_rejects_foreign_datasource(session):
    """C1 同根因：他项目的数据源必须 400（现在 200 建出运行必败的操作）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8foreign")
    owner2, proj2, api2, ex2, ds2 = await _seed(session, "h8other")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8foreign", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **{
                **_sql_body(proj, ds, ex), "datasource_id": ds2.id}},
            headers=_bearer("h8foreign"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c8_preview_requires_user_grant_on_preset_source(session):
    """C1（Critical）：非 owner 成员用预设跟随源 → 403「需要个人授权」。

    人类路径同一操作也是 403（bank.py 编辑闸）；AI 路径此前 200 并落库，
    之后公开 mock 只做项目级闸 → 未获个人授权的成员可让匿名调用者
    拿到预设库数据。
    """
    owner, proj, api, ex, _ds = await _seed(session, "h8owner")
    preset, pds = await _preset_source(session, proj)
    member = User(username="h8member", password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    session.add(ProjectMember(project_id=proj.id, user_id=member.id))
    await session.commit()
    conv = await _conv(session, member, proj.id)
    async with _client() as c:
        await _grant(c, "h8member", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **_sql_body(proj, pds, ex)},
            headers=_bearer("h8member"),
        )
        assert r.status_code == 403, r.text[:300]
        assert "个人授权" in r.text, r.text[:300]


async def test_c8_preview_allows_owner_on_preset_source(session):
    """C1 反向穷举：owner 对预设源短路放行（不能做成一律拒绝）。"""
    owner, proj, api, ex, _ds = await _seed(session, "h8ownerok")
    preset, pds = await _preset_source(session, proj)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8ownerok", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **_sql_body(proj, pds, ex)},
            headers=_bearer("h8ownerok"),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["requires_grant"] is False


# ---------------------------------------------------------------------------
# I2：pre_steps > 10 → 400（不是 500）
# ---------------------------------------------------------------------------


async def test_c5_preview_rejects_more_than_10_steps(session):
    """I2：11 条 pre_steps 在 preview 必须 400（此前未捕获 ValueError → 500）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8c5max")
    conv = await _conv(session, owner, proj.id)
    steps = [{"op_id": i, "order": i, "continue_on_error": False}
             for i in range(11)]
    async with _client() as c:
        await _grant(c, "h8c5max", conv.id, proj.id, "pre_steps", "update")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": steps},
            headers=_bearer("h8c5max"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c5_apply_rejects_more_than_10_steps(session):
    """I2：apply 同样 400（此前 500）。10 条是上限，不应被拒。"""
    owner, proj, api, ex, ds = await _seed(session, "h8c5app")
    conv = await _conv(session, owner, proj.id)
    steps = [{"op_id": i, "order": i, "continue_on_error": False}
             for i in range(11)]
    async with _client() as c:
        await _grant(c, "h8c5app", conv.id, proj.id, "pre_steps", "update")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/apply",
            json={"conversation_id": conv.id, "pre_steps": steps},
            headers=_bearer("h8c5app"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c5_ten_steps_is_allowed(session):
    """I2 反向穷举：恰好 10 条必须放行（上限是 10 不是 9）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8c5ten")
    # 归属闸（审计 C-1）之后，载荷里的 op_id 必须是本项目真实操作——
    # 旧用例用 op_id=0..9，项目里并没有这些操作，它固化的正是被修掉的洞。
    ops = [
        BankOperation(project_id=proj.id, name=f"op{i}", op_type="db_query",
                      sql_text="SELECT 1")
        for i in range(10)
    ]
    session.add_all(ops)
    await session.commit()
    for op in ops:
        await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    steps = [{"op_id": op.id, "order": i, "continue_on_error": False}
             for i, op in enumerate(ops)]
    async with _client() as c:
        await _grant(c, "h8c5ten", conv.id, proj.id, "pre_steps", "update")
        r = await c.post(
            f"/api/v1/ai/assistant/actions/examples/{ex.id}/preview",
            json={"conversation_id": conv.id, "pre_steps": steps},
            headers=_bearer("h8c5ten"),
        )
        assert r.status_code == 200, r.text[:300]


# ---------------------------------------------------------------------------
# I5：C8 挂接不得绕过 pre_steps 10 步上限
# ---------------------------------------------------------------------------


async def test_c8_create_refuses_when_pre_steps_at_limit(session):
    """I5：示例已有 10 步时再挂接 → 400（公开 mock 的串行放大上限被绕过）。

    M-2 之后 preview 也拦：只回显 id 的话用户会先看到「预览通过」，到 apply
    才 400——确认清单与执行清单在那之前是不一致的。
    """
    owner, proj, api, ex, ds = await _seed(session, "h8c8max")
    ex.pre_steps = [{"op_id": 900 + i, "order": i, "continue_on_error": False}
                    for i in range(10)]
    await session.commit()
    conv = await _conv(session, owner, proj.id)
    body = _sql_body(proj, ds, ex)
    async with _client() as c:
        await _grant(c, "h8c8max", conv.id, proj.id, "sql", "create")
        r_prev = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **body},
            headers=_bearer("h8c8max"),
        )
        assert r_prev.status_code == 400, r_prev.text[:300]
        assert "上限" in r_prev.text
        # 即使跳过 preview 直接签票去 apply，也必须在写之前拒（零写入）
        r_app = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json={"conversation_id": conv.id, "confirm_token": "x", **body},
            headers=_bearer("h8c8max"),
        )
        assert r_app.status_code == 400, r_app.text[:300]
    await session.refresh(ex)
    assert len(ex.pre_steps or []) == 10, "失败路径不得改动示例挂接"


# ---------------------------------------------------------------------------
# I3：C8 撤销必须拒绝覆盖人改过的内容（与 C4/C5 同口径）
# ---------------------------------------------------------------------------


async def test_c8_undo_refuses_when_sql_modified_after_apply(session):
    """I3：AI 改 A→B 后人工改成 C，undo 必须拒绝（不能覆盖成 A）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8undo")
    op = BankOperation(project_id=proj.id, name="旧操作", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT id FROM old_t")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    body = {"project_id": proj.id, "name": op.name, "datasource_id": ds.id,
            "sql_text": "SELECT id, name FROM old_t", "operation_id": op.id}
    async with _client() as c:
        await _grant(c, "h8undo", conv.id, proj.id, "sql", "update")
        r_prev = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **body},
            headers=_bearer("h8undo"),
        )
        assert r_prev.status_code == 200, r_prev.text[:300]
        r_tok = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "sql",
                  "payload_digest": r_prev.json()["payload_digest"], **body},
            headers=_bearer("h8undo"),
        )
        assert r_tok.status_code == 200, r_tok.text[:300]
        r_app = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json={"conversation_id": conv.id,
                  "confirm_token": r_tok.json()["token"], **body},
            headers=_bearer("h8undo"),
        )
        assert r_app.status_code == 200, r_app.text[:300]
        action_id = r_app.json()["action_id"]

    # 人手改成 C
    op.sql_text = "SELECT human_edit"
    await session.commit()

    async with _client() as c:
        r_undo = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("h8undo"),
        )
        assert r_undo.status_code == 409, r_undo.text[:300]
    await session.refresh(op)
    assert op.sql_text == "SELECT human_edit", "撤销被拒时不得改动人的修改"


async def test_c8_undo_restores_when_untouched(session):
    """I3 反向穷举：没人改过时 undo 必须成功并恢复原 SQL。"""
    owner, proj, api, ex, ds = await _seed(session, "h8undook")
    op = BankOperation(project_id=proj.id, name="旧操作", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT id FROM old_t")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    body = {"project_id": proj.id, "name": op.name, "datasource_id": ds.id,
            "sql_text": "SELECT id, name FROM old_t", "operation_id": op.id}
    async with _client() as c:
        await _grant(c, "h8undook", conv.id, proj.id, "sql", "update")
        r_prev = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **body},
            headers=_bearer("h8undook"),
        )
        r_tok = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "sql",
                  "payload_digest": r_prev.json()["payload_digest"], **body},
            headers=_bearer("h8undook"),
        )
        r_app = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json={"conversation_id": conv.id,
                  "confirm_token": r_tok.json()["token"], **body},
            headers=_bearer("h8undook"),
        )
        assert r_app.status_code == 200, r_app.text[:300]
        action_id = r_app.json()["action_id"]
        r_undo = await c.post(
            f"/api/v1/ai/assistant/actions/{action_id}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("h8undook"),
        )
        assert r_undo.status_code == 200, r_undo.text[:300]
    await session.refresh(op)
    assert op.sql_text == "SELECT id FROM old_t"


# ---------------------------------------------------------------------------
# I4：审计口径（action / resource_type / resource_name 取服务端真值）
# ---------------------------------------------------------------------------


async def _run_create(session, c, username, conv, proj, ds, ex, name="查订单"):
    body = _sql_body(proj, ds, ex, name=name)
    await _grant(c, username, conv.id, proj.id, "sql", "create")
    r_prev = await c.post(
        "/api/v1/ai/assistant/actions/sql/preview",
        json={"conversation_id": conv.id, **body}, headers=_bearer(username),
    )
    assert r_prev.status_code == 200, r_prev.text[:300]
    r_tok = await c.post(
        "/api/v1/ai/assistant/actions/confirm-token",
        json={"conversation_id": conv.id, "kind": "sql",
              "payload_digest": r_prev.json()["payload_digest"], **body},
        headers=_bearer(username),
    )
    assert r_tok.status_code == 200, r_tok.text[:300]
    r_app = await c.post(
        "/api/v1/ai/assistant/actions/sql/apply",
        json={"conversation_id": conv.id,
              "confirm_token": r_tok.json()["token"], **body},
        headers=_bearer(username),
    )
    assert r_app.status_code == 200, r_app.text[:300]
    return r_app.json()


async def test_c8_create_audit_action_is_create(session):
    """I4：create 的 apply 审计必须记 action=create（此前记成 update）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8audit")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        out = await _run_create(session, c, "h8audit", conv, proj, ds, ex)
    rows = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "bank_operation",
            AuditLog.resource_id == out["operation_id"],
        )
    )).scalars().all()
    assert len(rows) == 1, f"应只有一条审计，实际 {len(rows)}"
    assert rows[0].action == "create", (
        f"create 必须记 create，实际 {rows[0].action}"
    )
    assert rows[0].snapshot_before in (None, {}), (
        f"create 的 before 必须为空，实际 {rows[0].snapshot_before}"
    )


async def test_c8_undo_audit_resource_type_is_bank_operation(session):
    """I4：SQL 撤销的审计不能再记 example（会被 /audit/restore 当示例还原）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8auditu")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        out = await _run_create(session, c, "h8auditu", conv, proj, ds, ex)
        r_undo = await c.post(
            f"/api/v1/ai/assistant/actions/{out['action_id']}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("h8auditu"),
        )
        assert r_undo.status_code == 200, r_undo.text[:300]
    rows = (await session.execute(
        select(AuditLog).where(AuditLog.action == "delete")
    )).scalars().all()
    assert len(rows) == 1, f"撤销应留一条 delete 审计，实际 {len(rows)}"
    assert rows[0].resource_type == "bank_operation", (
        f"应为 bank_operation，实际 {rows[0].resource_type}"
    )
    assert rows[0].resource_id == out["operation_id"]
    assert rows[0].resource_name == "查订单", (
        f"名称必须取服务端真值，实际 {rows[0].resource_name!r}"
    )


# ---------------------------------------------------------------------------
# I6：输入校验与人类路径同源
# ---------------------------------------------------------------------------


async def test_c8_preview_rejects_overlong_name(session):
    """I6：301 字符名（超 String(100)）必须 422/400，不能落 500。"""
    owner, proj, api, ex, ds = await _seed(session, "h8long")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8long", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id,
                  **_sql_body(proj, ds, ex, name="x" * 301)},
            headers=_bearer("h8long"),
        )
        assert r.status_code in (400, 422), r.text[:300]


async def test_c8_preview_rejects_empty_name(session):
    """I6：空名人类路径拒绝（min_length=1），AI 路径也必须拒。"""
    owner, proj, api, ex, ds = await _seed(session, "h8empty")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8empty", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id,
                  **_sql_body(proj, ds, ex, name="")},
            headers=_bearer("h8empty"),
        )
        assert r.status_code in (400, 422), r.text[:300]


async def test_c8_create_sets_max_rows_1000(session):
    """I6：AI 建的操作 max_rows 必须与人类默认一致（1000，不是模型默认 100）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8rows")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        out = await _run_create(session, c, "h8rows", conv, proj, ds, ex)
    op = await session.get(BankOperation, out["operation_id"])
    assert op is not None and op.max_rows == 1000, (
        f"max_rows 应为 1000，实际 {getattr(op, 'max_rows', None)}"
    )


async def test_c8_update_rejects_name_change(session):
    """I6：update 只改 SQL——传了与库中不同的 name 必须显式 400（不静默忽略）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8rename")
    op = BankOperation(project_id=proj.id, name="旧名", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT id FROM old_t")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8rename", conv.id, proj.id, "sql", "update")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "operation_id": op.id, "name": "新名字",
                  "datasource_id": ds.id, "sql_text": "SELECT id FROM old_t"},
            headers=_bearer("h8rename"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c8_update_accepts_matching_name(session):
    """I6 反向穷举：回传与库中一致的 name/datasource 必须放行（正常流程）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8renameok")
    op = BankOperation(project_id=proj.id, name="旧名", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT id FROM old_t")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8renameok", conv.id, proj.id, "sql", "update")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "operation_id": op.id, "name": op.name,
                  "datasource_id": ds.id, "sql_text": "SELECT id, x FROM old_t"},
            headers=_bearer("h8renameok"),
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json()["before"] == "SELECT id FROM old_t"


async def test_c8_update_rejects_non_sql_operation(session):
    """I6 同类（自查发现）：update 目标必须是 db_query。

    C8 是「SQL 操作」能力；命中一条 http_request 操作时，人类 PUT 会按
    op_type 校验字段，AI 路径此前会把 sql_text 直接写进 HTTP 操作，
    留下 op_type=http_request 却带 sql_text 的脏行。
    """
    owner, proj, api, ex, ds = await _seed(session, "h8type")
    op = BankOperation(project_id=proj.id, name="HTTP 操作",
                       op_type="http_request", http_method="GET",
                       http_url="https://example.com/x", max_rows=1000)
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8type", conv.id, proj.id, "sql", "update")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "operation_id": op.id, "name": op.name,
                  "sql_text": "SELECT 1"},
            headers=_bearer("h8type"),
        )
        assert r.status_code == 400, r.text[:300]
    await session.refresh(op)
    assert op.sql_text is None, "被拒的 update 不得写入 sql_text"


# ---------------------------------------------------------------------------
# 第三轮审计 Important 1：create 撤销的「人改」判据不能只看 SQL
# ---------------------------------------------------------------------------


async def test_c8_undo_create_refuses_after_rename(session):
    """Important 1：create 后人只改名（SQL 未动），undo 必须拒。

    此前 create 分支只比 sql_text，改名后 undo 返回 200 并把整行删掉，
    人的改名被静默销毁——与「与 C4/C5 同口径」的自述不符。
    """
    owner, proj, api, ex, ds = await _seed(session, "h8ren")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        out = await _run_create(session, c, "h8ren", conv, proj, ds, ex)
    op = await session.get(BankOperation, out["operation_id"])
    op.name = "人工改名"
    await session.commit()

    async with _client() as c:
        r_undo = await c.post(
            f"/api/v1/ai/assistant/actions/{out['action_id']}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("h8ren"),
        )
        assert r_undo.status_code == 409, r_undo.text[:300]
    session.expire_all()
    assert await session.get(BankOperation, out["operation_id"]) is not None, (
        "撤销被拒时不得删除操作行"
    )


async def test_c8_undo_create_still_works_when_untouched(session):
    """Important 1 反向穷举：没人碰过时 create 撤销照常成功（不能做成一律拒）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8renok")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        out = await _run_create(session, c, "h8renok", conv, proj, ds, ex)
        r_undo = await c.post(
            f"/api/v1/ai/assistant/actions/{out['action_id']}/undo",
            json={"conversation_id": conv.id},
            headers=_bearer("h8renok"),
        )
        assert r_undo.status_code == 200, r_undo.text[:300]
    session.expire_all()
    assert await session.get(BankOperation, out["operation_id"]) is None


# ---------------------------------------------------------------------------
# 第三轮审计 Important 2：apply 层安全闸必须有能杀死它的用例
# ---------------------------------------------------------------------------


def _payload_and_token(proj, ds, ex, sql=SQL):
    from app.services.ai_assistant.write_actions import (
        build_sql_operation_payload,
        sql_payload_digest,
    )
    from app.services.confirm_token import issue as issue_token

    payload = build_sql_operation_payload(
        project_id=proj.id, name="查订单", datasource_id=ds.id, sql_text=sql,
        bind_example_id=ex.id, operation_id=None, creating=True,
    )
    token = issue_token(
        sql_payload_digest(payload, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    return payload, token


async def _member_with_grant(session, proj, username):
    """普通成员 + sql:create 授权（个人数据源授权由调用方决定给不给）。"""
    from app.models.ai_capability_grant import AICapabilityGrant

    member = User(username=username, password_hash=hash_password("p"))
    session.add(member)
    await session.commit()
    await session.refresh(member)
    session.add(ProjectMember(project_id=proj.id, user_id=member.id))
    await session.commit()
    conv = await _conv(session, member, proj.id)
    session.add(AICapabilityGrant(
        user_id=member.id, conversation_id=conv.id, project_id=proj.id,
        capability="sql", action="create",
    ))
    await session.commit()
    return member, conv


async def test_c8_service_layer_rejects_preset_source_without_grant(session):
    """Important 2：绕过 preview 直接调服务层，闸仍生效（杀死服务层闸的用例）。

    删掉 write_actions 里的 assert_c8_datasource 调用 → 本用例必须红。
    """
    import pytest

    from app.errors import AppError
    from app.services.ai_assistant.write_actions import (
        confirm_and_apply_sql_operation,
    )

    owner, proj, api, ex, _ds = await _seed(session, "h8svc")
    preset, pds = await _preset_source(session, proj)
    member, conv = await _member_with_grant(session, proj, "h8svcm")
    payload, token = _payload_and_token(proj, pds, ex)
    with pytest.raises(AppError) as ei:
        await confirm_and_apply_sql_operation(
            session, user=member, conversation_id=conv.id,
            project_id=proj.id, payload=payload, token=token,
        )
    assert ei.value.status == 403, f"期望 403，实际 {ei.value.status}: {ei.value.message}"
    # 零写入：被拒的 apply 不得建出操作行
    rows = (await session.execute(
        select(BankOperation).where(BankOperation.project_id == proj.id)
    )).scalars().all()
    assert not rows, f"被拒的 apply 不得建操作，实际建了 {len(rows)} 条"


async def test_c8_service_layer_allows_member_with_user_grant(session):
    """Important 2 反向穷举：有个人授权的普通成员必须放行。

    把闸做成「非 owner 一律拒」→ 本用例必须红。
    """
    from app.models.datasource_user_grant import DataSourceUserGrant
    from app.services.ai_assistant.write_actions import (
        confirm_and_apply_sql_operation,
    )

    owner, proj, api, ex, _ds = await _seed(session, "h8svcok")
    preset, pds = await _preset_source(session, proj)
    member, conv = await _member_with_grant(session, proj, "h8svcokm")
    session.add(DataSourceUserGrant(
        preset_id=preset.id, project_id=proj.id, user_id=member.id,
    ))
    await session.commit()
    payload, token = _payload_and_token(proj, pds, ex)
    ok, err, _aid = await confirm_and_apply_sql_operation(
        session, user=member, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err


async def test_c8_create_allows_ninth_step_then_reaches_limit(session):
    """Important 2 反向穷举：9 步可挂（变 10），边界不是「9 就拒」。"""
    owner, proj, api, ex, ds = await _seed(session, "h8nine")
    ex.pre_steps = [{"op_id": 800 + i, "order": i, "continue_on_error": False}
                    for i in range(9)]
    await session.commit()
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _run_create(session, c, "h8nine", conv, proj, ds, ex)
    await session.refresh(ex)
    assert len(ex.pre_steps or []) == 10


async def test_c8_update_rejects_datasource_change(session):
    """Important 2 补充：update 声明与库中不同的 datasource 必须 400。"""
    owner, proj, api, ex, ds = await _seed(session, "h8dschg")
    other = DataSource(project_id=proj.id, name="ds2", db_type="mysql",
                       host="127.0.0.1", port=3306, database_name="demo",
                       username="u", password_enc="enc")
    session.add(other)
    await session.commit()
    await session.refresh(other)
    op = BankOperation(project_id=proj.id, name="旧名", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT id FROM old_t")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8dschg", conv.id, proj.id, "sql", "update")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "operation_id": op.id, "name": op.name,
                  "datasource_id": other.id, "sql_text": "SELECT id FROM old_t"},
            headers=_bearer("h8dschg"),
        )
        assert r.status_code == 400, r.text[:300]


async def test_c8_apply_update_audit_row(session):
    """Important 2 补充：update 的 apply 审计必须记 update + 库中真名。"""
    owner, proj, api, ex, ds = await _seed(session, "h8audup")
    op = BankOperation(project_id=proj.id, name="库中名", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT id FROM old_t")
    session.add(op)
    await session.commit()
    await session.refresh(op)
    conv = await _conv(session, owner, proj.id)
    body = {"project_id": proj.id, "name": op.name, "datasource_id": ds.id,
            "sql_text": "SELECT id, x FROM old_t", "operation_id": op.id}
    async with _client() as c:
        await _grant(c, "h8audup", conv.id, proj.id, "sql", "update")
        r_prev = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **body},
            headers=_bearer("h8audup"),
        )
        assert r_prev.status_code == 200, r_prev.text[:300]
        r_tok = await c.post(
            "/api/v1/ai/assistant/actions/confirm-token",
            json={"conversation_id": conv.id, "kind": "sql",
                  "payload_digest": r_prev.json()["payload_digest"], **body},
            headers=_bearer("h8audup"),
        )
        r_app = await c.post(
            "/api/v1/ai/assistant/actions/sql/apply",
            json={"conversation_id": conv.id,
                  "confirm_token": r_tok.json()["token"], **body},
            headers=_bearer("h8audup"),
        )
        assert r_app.status_code == 200, r_app.text[:300]
    rows = (await session.execute(
        select(AuditLog).where(
            AuditLog.resource_type == "bank_operation",
            AuditLog.resource_id == op.id,
        )
    )).scalars().all()
    assert len(rows) == 1, f"apply 应留一条审计，实际 {len(rows)}"
    assert rows[0].action == "update"
    assert rows[0].resource_name == "库中名", (
        f"名称必须取库中真值，实际 {rows[0].resource_name!r}"
    )
    assert (rows[0].snapshot_before or {}).get("sql_text") == "SELECT id FROM old_t"


async def test_c8_create_requires_name_field(session):
    """Important 2 补充：create 缺 name 字段 → 400（不是 500/静默）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8noname")
    conv = await _conv(session, owner, proj.id)
    async with _client() as c:
        await _grant(c, "h8noname", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, "project_id": proj.id,
                  "datasource_id": ds.id, "sql_text": SQL,
                  "bind_example_id": ex.id},
            headers=_bearer("h8noname"),
        )
        assert r.status_code == 400, r.text[:300]


# ---------------------------------------------------------------------------
# 第四轮审计（27d8408）：M-2 挂接目标预检 / I-6 面板配置按项目解析
# ---------------------------------------------------------------------------


async def test_c8_preview_rejects_foreign_bind_example(session):
    """M-2：跨项目的 bind_example_id 在 preview 就 400。

    修复前 preview 只回显 id（200），用户看到「预览通过」，到 apply 才 400
    ——确认清单与执行清单在那之前是不一致的。变异锚点：把 preview 的
    else 分支整段删掉 → 本用例红（200）。
    """
    owner, proj, api, ex, ds = await _seed(session, "h8m2a")
    other, proj2, api2, ex2, ds2 = await _seed(session, "h8m2b")
    conv = await _conv(session, owner, proj.id)
    body = _sql_body(proj, ds, ex)
    body["bind_example_id"] = ex2.id  # 别人的示例
    async with _client() as c:
        await _grant(c, "h8m2a", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **body},
            headers=_bearer("h8m2a"),
        )
        assert r.status_code == 400, r.text[:300]
        assert "不属于当前项目" in r.text


async def test_c8_preview_rejects_unknown_bind_example(session):
    """M-2 反向：不存在的示例 id 同样在 preview 拦下（不是只拦跨项目）。"""
    owner, proj, api, ex, ds = await _seed(session, "h8m2c")
    conv = await _conv(session, owner, proj.id)
    body = _sql_body(proj, ds, ex)
    body["bind_example_id"] = 999_999
    async with _client() as c:
        await _grant(c, "h8m2c", conv.id, proj.id, "sql", "create")
        r = await c.post(
            "/api/v1/ai/assistant/actions/sql/preview",
            json={"conversation_id": conv.id, **body},
            headers=_bearer("h8m2c"),
        )
        assert r.status_code == 400, r.text[:300]
        assert "不存在" in r.text


async def test_assistant_config_reads_project_scope_when_asked(session):
    """I-6：面板配置要能按项目解析。

    只有项目级配置时，不带 project_id 的 /config 必然 configured=false，
    面板据此禁用发送；但同一用户同一项目的 C8 生成其实能工作（项目作用域）。
    变异锚点：把 project_id 参数丢掉、恒传 None → 第二条断言红。
    """
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    owner, proj, api, ex, ds = await _seed(session, "h8i6")
    session.add(AIConfig(
        name="proj-ai", scope="project", project_id=proj.id,
        base_url="http://ai.local/v1", model="pm1",
        api_key_enc=encrypt_secret("sk"), is_enabled=True, priority=1,
    ))
    await session.commit()
    async with _client() as c:
        r0 = await c.get(
            "/api/v1/ai/assistant/config", headers=_bearer("h8i6"),
        )
        assert r0.status_code == 200, r0.text[:300]
        assert r0.json()["configured"] is False, r0.text[:200]
        r1 = await c.get(
            "/api/v1/ai/assistant/config", params={"project_id": proj.id},
            headers=_bearer("h8i6"),
        )
        assert r1.status_code == 200, r1.text[:300]
        assert r1.json()["configured"] is True, r1.text[:200]
        assert r1.json()["model"] == "pm1"


async def test_assistant_config_ignores_invisible_project(session):
    """I-6 反向：传别人的 project_id 不得解析出那个项目的配置（不泄露存在性）。"""
    from app.models.ai_config import AIConfig
    from app.services.secret_box import encrypt_secret

    owner, proj, api, ex, ds = await _seed(session, "h8i6d")
    outsider, proj2, api2, ex2, ds2 = await _seed(session, "h8i6e")
    session.add(AIConfig(
        name="secret-ai", scope="project", project_id=proj2.id,
        base_url="http://ai.local/v1", model="secret-model",
        api_key_enc=encrypt_secret("sk"), is_enabled=True, priority=1,
    ))
    await session.commit()
    async with _client() as c:
        r = await c.get(
            "/api/v1/ai/assistant/config", params={"project_id": proj2.id},
            headers=_bearer("h8i6d"),
        )
        assert r.status_code == 200, r.text[:300]
        body = r.json()
        assert body["configured"] is False, body
        assert body.get("model") != "secret-model", body
