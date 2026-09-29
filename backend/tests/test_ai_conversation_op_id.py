"""AI 会话与操作资产的关联（op_id）。

为什么需要：规格要求「再次点 ✦ 展示该操作的上一次执行记录」，
但 AIConversation 原本只有 project_id + kind，取不到"这个操作上次用了哪个会话"。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


def auth(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _mk_user_project(session, username: str, code: str):
    u = User(username=username, password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _mk_ds(session, project):
    ds = DataSource(
        project_id=project.id, name="opid 库", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="x", username="u",
        password_enc=encrypt_secret("p"),
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    return ds


async def _mk_op(session, project, ds, name="op"):
    op = BankOperation(
        project_id=project.id, name=name, op_type="db_query",
        datasource_id=ds.id, sql_text="SELECT 1",
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


async def _mk_conv(session, project, kind="sql", title="t", op_id=None):
    conv = AIConversation(
        project_id=project.id, kind=kind, title=title, op_id=op_id,
    )
    session.add(conv)
    await session.commit()
    await session.refresh(conv)
    return conv


async def _drop_fk(session, table: str) -> str:
    """把指定表上**指向会话表**的外键约束拆掉，返回被拆的约束名。

    为什么需要：conftest 用 `Base.metadata.create_all` 建测试库，模型上的
    ForeignKey / ondelete 是会真建出约束的。而 `mockapi_schema.sql` 明写
    「本脚本不创建外键约束」—— 生产的默认库 `mockapi` 属于后者。两者行为
    分叉，不拆 FK 就测不出「应用层级联有没有真的自己干活」。
    """
    from sqlalchemy import text as _t

    name = (await session.execute(_t(
        "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
        "AND REFERENCED_TABLE_NAME = 'mockplat_ai_conversations'",
    ), {"t": table})).scalar()
    assert name, f"{table} 上没有指向 mockplat_ai_conversations 的 FK，测试前提变了"
    await session.execute(_t(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"))
    await session.commit()
    return name


async def _mk_msgs(session, conv, contents=("q", "a")) -> list[int]:
    ids = []
    for i, content in enumerate(contents):
        m = AIMessage(
            conversation_id=conv.id, role="user" if i % 2 == 0 else "assistant",
            content=content,
        )
        session.add(m)
        await session.commit()
        await session.refresh(m)
        ids.append(m.id)
    return ids


@pytest.fixture
async def member():
    return "alice"


@pytest.fixture
async def project(session):
    _, p = await _mk_user_project(session, "alice", "opidproj")
    return p


@pytest.fixture
async def project_a(project):
    return project


@pytest.fixture
async def project_b(session):
    _, p = await _mk_user_project(session, "bob", "opidproj_b")
    return p


@pytest.fixture
async def datasource(session, project):
    return await _mk_ds(session, project)


@pytest.fixture
async def bank_op(session, project, datasource):
    return await _mk_op(session, project, datasource, name="op")


@pytest.fixture
async def other_op(session, project, datasource):
    return await _mk_op(session, project, datasource, name="other-op")


@pytest.fixture
async def conversation(session, project):
    return await _mk_conv(session, project)


@pytest.fixture
async def conversation_b(session, project_b):
    return await _mk_conv(session, project_b)


@pytest.fixture
async def other_project_op(session, project_b):
    ds = await _mk_ds(session, project_b)
    return await _mk_op(session, project_b, ds, name="b-op")


async def _fake_generate_sql(session, ds, intent, max_attempts=3,
                             history=None, **kwargs):
    """与真实 generate_sql 同形（sql/explain/capture_suggestions/run_ok/
    sample_rows/row_count/error/attempts），免真实 LLM。"""
    return {
        "sql": "SELECT 1 AS ok",
        "explain": "stub",
        "capture_suggestions": [],
        "run_ok": True,
        "sample_rows": [{"ok": 1}],
        "row_count": 1,
        "error": None,
        "attempts": 1,
    }


@pytest.mark.asyncio
async def test_sql_conversation_records_op_id(
    session, project, bank_op, member, monkeypatch,
):
    """生成 SQL 时透传 op_id 并落库（generate_sql 已桩掉，不依赖真实 LLM）。"""
    monkeypatch.setattr(
        "app.services.ai_assist.generate_sql", _fake_generate_sql)
    async with _client() as client:
        r = await client.post(
            f"/api/v1/projects/{project.id}/ai/sql-assist",
            json={"intent": "查 1 条", "datasource_id": bank_op.datasource_id,
                  "op_id": bank_op.id},
            headers=auth(member),
        )
        assert r.status_code == 200, r.text
        # 不管生成成功与否，会话必须被创建且带 op_id
        convs = (await client.get(
            f"/api/v1/projects/{project.id}/ai/conversations?kind=sql&op_id={bank_op.id}",
            headers=auth(member))).json()
        assert len(convs) >= 1
        assert all(c["id"] > 0 for c in convs)
    # DB 侧复核：该操作名下确有带 op_id 的会话行
    from sqlalchemy import select

    rows = (await session.execute(
        select(AIConversation).where(
            AIConversation.project_id == project.id,
            AIConversation.op_id == bank_op.id,
        ))).scalars().all()
    assert len(rows) >= 1


@pytest.mark.asyncio
async def test_list_conversations_filters_by_op_id(
    session, project, bank_op, other_op, member,
):
    """op_id 过滤：只列该操作的会话（与 kind 共存，AND 关系）。"""
    await _mk_conv(session, project, title="bind-a", op_id=bank_op.id)
    await _mk_conv(session, project, title="bind-b", op_id=other_op.id)
    await _mk_conv(session, project, title="nobind")
    async with _client() as client:
        all_r = await client.get(
            f"/api/v1/projects/{project.id}/ai/conversations?kind=sql",
            headers=auth(member))
        assert all_r.status_code == 200, all_r.text
        all_convs = all_r.json()
        assert len(all_convs) >= 3
        f_r = await client.get(
            f"/api/v1/projects/{project.id}/ai/conversations?kind=sql&op_id={bank_op.id}",
            headers=auth(member))
        assert f_r.status_code == 200, f_r.text
        filtered = f_r.json()
        assert 1 <= len(filtered) <= len(all_convs)
        assert all(c["title"] != "bind-b" for c in filtered)
        assert any(c["title"] == "bind-a" for c in filtered)
        assert all(c["op_id"] == bank_op.id for c in filtered)


@pytest.mark.asyncio
async def test_sql_assist_rejects_cross_project_op_id(
    session, project, bank_op, member, other_project_op, monkeypatch,
):
    """sql-assist 的 op_id 同样做归属校验：跨项目 op → 404，且不创建会话。

    否则 PATCH 的双重校验经此入口被架空（IDOR 同一风险换入口）。
    """
    monkeypatch.setattr(
        "app.services.ai_assist.generate_sql", _fake_generate_sql)
    async with _client() as client:
        r = await client.post(
            f"/api/v1/projects/{project.id}/ai/sql-assist",
            json={"intent": "查 1 条", "datasource_id": bank_op.datasource_id,
                  "op_id": other_project_op.id},
            headers=auth(member),
        )
    assert r.status_code == 404, r.text
    from sqlalchemy import select

    n = len((await session.execute(
        select(AIConversation).where(
            AIConversation.project_id == project.id,
            AIConversation.kind == "sql",
        ))).scalars().all())
    assert n == 0


@pytest.mark.asyncio
async def test_sql_assist_rejects_nonexistent_op_id(
    session, project, bank_op, member, monkeypatch,
):
    """sql-assist 传不存在的 op_id → 404，不落脏数据。"""
    monkeypatch.setattr(
        "app.services.ai_assist.generate_sql", _fake_generate_sql)
    async with _client() as client:
        r = await client.post(
            f"/api/v1/projects/{project.id}/ai/sql-assist",
            json={"intent": "查 1 条", "datasource_id": bank_op.datasource_id,
                  "op_id": 999999},
            headers=auth(member),
        )
    assert r.status_code == 404, r.text
    from sqlalchemy import select

    n = len((await session.execute(
        select(AIConversation).where(
            AIConversation.project_id == project.id,
            AIConversation.kind == "sql",
        ))).scalars().all())
    assert n == 0


@pytest.mark.asyncio
async def test_list_conversations_without_op_id_keeps_old_behavior(
    project, member,
):
    """不传 op_id 时行为与存量一致（返回项目全部 sql 会话）。"""
    async with _client() as client:
        r = await client.get(
            f"/api/v1/projects/{project.id}/ai/conversations?kind=sql",
            headers=auth(member))
    assert r.status_code == 200
    assert isinstance(r.json(), list)


@pytest.mark.asyncio
async def test_bind_conversation_to_op(project, member, bank_op, conversation):
    """绑定接口：会话与操作必须同项目。"""
    async with _client() as client:
        r = await client.patch(
            f"/api/v1/projects/{project.id}/ai/conversations/{conversation.id}",
            json={"op_id": bank_op.id}, headers=auth(member))
    assert r.status_code == 200
    assert r.json()["op_id"] == bank_op.id


@pytest.mark.asyncio
async def test_bind_rejects_cross_project_op(
    project, member, conversation, other_project_op,
):
    """IDOR：不能把会话挂到别的项目的操作上。

    AIConversation 与 BankOperation 之间没有 ORM relationship，纯 FK 挡不住，
    必须显式查 project_id。
    """
    async with _client() as client:
        r = await client.patch(
            f"/api/v1/projects/{project.id}/ai/conversations/{conversation.id}",
            json={"op_id": other_project_op.id}, headers=auth(member))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_bind_rejects_cross_project_conversation(
    project_a, project_b, member, conversation_b,
):
    """IDOR：不能改别的项目的会话。"""
    async with _client() as client:
        r = await client.patch(
            f"/api/v1/projects/{project_a.id}/ai/conversations/{conversation_b.id}",
            json={"op_id": 1}, headers=auth(member))
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 边界用例（DoD 测试工程师矩阵之外）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bind_null_op_id_is_noop(project, member, conversation):
    """op_id=null 绑定 = 不变更，不 500。"""
    async with _client() as client:
        r = await client.patch(
            f"/api/v1/projects/{project.id}/ai/conversations/{conversation.id}",
            json={"op_id": None}, headers=auth(member))
    assert r.status_code == 200, r.text
    assert r.json()["op_id"] is None


@pytest.mark.asyncio
async def test_bind_nonexistent_op_404(project, member, conversation):
    """绑定不存在的操作 → 404（不是 500 外键逃逸）。"""
    async with _client() as client:
        r = await client.patch(
            f"/api/v1/projects/{project.id}/ai/conversations/{conversation.id}",
            json={"op_id": 999999}, headers=auth(member))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_bind_nonexistent_conversation_404(project, member, bank_op):
    """绑定不存在的会话 → 404。"""
    async with _client() as client:
        r = await client.patch(
            f"/api/v1/projects/{project.id}/ai/conversations/999999",
            json={"op_id": bank_op.id}, headers=auth(member))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_op_id_filter_anded_with_kind(session, project, bank_op, member):
    """op_id 与 kind 是 AND：sql 会话绑 op 后，kind=template+op_id 查不到它。"""
    await _mk_conv(session, project, kind="sql", title="s", op_id=bank_op.id)
    async with _client() as client:
        r = await client.get(
            f"/api/v1/projects/{project.id}/ai/conversations?kind=template&op_id={bank_op.id}",
            headers=auth(member))
    assert r.status_code == 200, r.text
    assert r.json() == []


@pytest.mark.asyncio
async def test_sql_assist_without_op_id_leaves_null(
    session, project, bank_op, member, monkeypatch,
):
    """不传 op_id 的 sql-assist：会话 op_id 为 NULL，仍出现在不过滤列表里。"""
    monkeypatch.setattr(
        "app.services.ai_assist.generate_sql", _fake_generate_sql)
    async with _client() as client:
        r = await client.post(
            f"/api/v1/projects/{project.id}/ai/sql-assist",
            json={"intent": "查 1 条", "datasource_id": bank_op.datasource_id},
            headers=auth(member),
        )
        assert r.status_code == 200, r.text
        cid = r.json()["conversation_id"]
        all_convs = (await client.get(
            f"/api/v1/projects/{project.id}/ai/conversations?kind=sql",
            headers=auth(member))).json()
        assert any(c["id"] == cid for c in all_convs)
    from sqlalchemy import select

    conv = (await session.execute(
        select(AIConversation).where(AIConversation.id == cid)
    )).scalar_one()
    assert conv.op_id is None


@pytest.mark.asyncio
async def test_bind_then_list_by_op_id_roundtrip(
    session, project, member, bank_op, conversation,
):
    """绑定后按 op_id 能查到（面板「上一次执行记录」链路闭环）。"""
    async with _client() as client:
        r = await client.patch(
            f"/api/v1/projects/{project.id}/ai/conversations/{conversation.id}",
            json={"op_id": bank_op.id}, headers=auth(member))
        assert r.status_code == 200, r.text
        got = (await client.get(
            f"/api/v1/projects/{project.id}/ai/conversations?kind=sql&op_id={bank_op.id}",
            headers=auth(member))).json()
        assert any(c["id"] == conversation.id for c in got)


@pytest.mark.asyncio
async def test_delete_operation_cascades_bound_conversations(
    session, project, member, bank_op,
):
    """删操作连带删绑定到它的会话（应用层级联）。

    schema.sql 建的库无 FK，模型 ondelete="CASCADE" 不生效；不显式删会残留
    op_id 指向已删操作的孤儿会话（list 不 JOIN 过滤，永久可见）。
    op_id 为 NULL 的会话不受影响。
    """
    bound = await _mk_conv(session, project, title="bound", op_id=bank_op.id)
    free = await _mk_conv(session, project, title="free")
    async with _client() as client:
        r = await client.delete(
            f"/api/v1/projects/{project.id}/bank-operations/{bank_op.id}",
            headers=auth(member))
        assert r.status_code == 204, r.text
    from sqlalchemy import select

    remaining = {c.title for c in (await session.execute(
        select(AIConversation).where(
            AIConversation.project_id == project.id)
    )).scalars().all()}
    assert "bound" not in remaining
    assert "free" in remaining


@pytest.mark.asyncio
async def test_delete_operation_cascades_conversation_messages(
    session, project, member, bank_op,
):
    """删操作连带删**消息**（不只是会话）——应用层显式清，钉住孤儿消息不再增长。

    背景（2026-09-29 审查实证）：`mockapi_schema.sql` 第 4 行明写「本脚本不
    创建外键约束」，而 backend/.env 的默认库 `mockapi` 正是该脚本建出来的 ——
    那类库里 AIMessage 的 `ondelete="CASCADE"` 形同虚设。原先的级联只写了
    `delete(AIConversation)`，实测库中已攒下 conversation_id 指向已删会话的
    孤儿消息（无界增长，且换库/导出会带着一起走）。

    **先把 FK 拆掉再测**：测试库由 `Base.metadata.create_all` 建，**带** FK
    （conftest 的 `SET FOREIGN_KEY_CHECKS=0` 只在 drop/create 期间关检查，
    建出来的表照样带约束）。不拆的话 DB 级联会替应用层把消息删掉，这条断言
    就是「测了一个不存在的缺陷」—— 恒绿，回归时也拦不住任何东西。
    conftest 每个测试都 drop+create 全部表，拆掉的 FK 不会外溢到别的测试。

    断言的形状就是用户后果：建操作 → 建绑定会话 + 塞消息 → 删操作，
    会话与消息**都**得消失；op_id 为 NULL 的会话（历史）连同它的消息要留下。
    """
    await _drop_fk(session, "mockplat_ai_messages")
    bound = await _mk_conv(session, project, title="bound", op_id=bank_op.id)
    free = await _mk_conv(session, project, title="free")
    bound_msgs = await _mk_msgs(session, bound, ("问 1 条", "SELECT 1"))
    free_msgs = await _mk_msgs(session, free, ("历史提问", "SELECT 2"))
    async with _client() as client:
        r = await client.delete(
            f"/api/v1/projects/{project.id}/bank-operations/{bank_op.id}",
            headers=auth(member))
        assert r.status_code == 204, r.text
    from sqlalchemy import select

    # 会话没了
    conv_ids = set((await session.execute(
        select(AIConversation.id).where(AIConversation.project_id == project.id)
    )).scalars().all())
    assert bound.id not in conv_ids
    assert free.id in conv_ids
    # 消息跟着没了（这是本条断言的承重点）
    msg_ids = set((await session.execute(select(AIMessage.id))).scalars().all())
    assert not (msg_ids & set(bound_msgs)), "绑定会话的消息被删操作连带清掉了"
    assert set(free_msgs) <= msg_ids, "op_id 为 NULL 的历史会话的消息必须保留"
    # 全库再无指向已删会话的孤儿消息（等价于「不残留 conversation_id 悬空的行」）
    for mid in msg_ids:
        cid = (await session.execute(
            select(AIMessage.conversation_id).where(AIMessage.id == mid)
        )).scalar_one()
        assert cid in conv_ids, f"出现孤儿消息 id={mid} → 会话 {cid} 已不存在"


@pytest.mark.asyncio
async def test_delete_operation_cascade_is_idempotent_on_messages(
    session, project, member, bank_op,
):
    """会话没有消息时删操作仍 204（in_([]) 的空集分支不能 500）。"""
    await _mk_conv(session, project, title="empty", op_id=bank_op.id)
    async with _client() as client:
        r = await client.delete(
            f"/api/v1/projects/{project.id}/bank-operations/{bank_op.id}",
            headers=auth(member))
    assert r.status_code == 204, r.text
