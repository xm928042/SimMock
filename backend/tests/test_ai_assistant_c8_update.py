"""C8 update：改**已有**数据银行 SQL 操作（不是新建）。

为什么单独一组：C8 此前只会产出 create 卡。用户说「把查订单的 SQL 改成
只查 id」时，助手若给一张 create 卡，用户点确认得到的是**第二条**操作，
原来那条没动——典型的「确认 A 实际执行 B」。

本文件钉五件事：
1. 意图区分 create / update（「改成/修改」才走 update）；
2. 定位：ctx.operation_id 优先，其次按名称唯一匹配；零个/多个都不猜；
3. operation_id 必须属于**当前可见项目**（跨项目 id 猜测不成立）；
4. 生成必须基于现有 SQL（current_sql 传入），不是从零造；
5. 授权键跟着动作走：sql/update，不是 sql/create。
"""
from __future__ import annotations

import pytest

from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.conversations import create_global_conversation
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import run_assistant_turn

# B6-02 域 4：本文件钉的是迁移前 V1 的 C8 路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1("bank_operation")

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


async def _seed(session, username: str, op_name: str = "查订单"):
    u = User(username=username, password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"c8u{username}", name=f"proj-{username}", owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/c8u")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body='{"a":1}')
    session.add(ex)
    ds = DataSource(
        project_id=proj.id, name="ds1", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="u", password_enc="enc",
    )
    session.add(ds)
    await session.commit()
    op = BankOperation(
        project_id=proj.id, name=op_name, op_type="db_query",
        datasource_id=ds.id,
        sql_text="SELECT id FROM orders",
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return u, proj, api, ex, ds, op


async def _grant(session, user, project, conv_id, capability, action):
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=project.id,
        capability=capability, action=action,
    ))
    await session.commit()


def _fake_generate_sql(monkeypatch, new_sql: str = "SELECT id, amount FROM orders"):
    import app.services.ai_assist as ai_assist_mod

    calls: dict = {"n": 0, "current_sql": None, "intent": None}

    async def fake(session_, datasource, intent, **kw):
        calls["n"] += 1
        calls["intent"] = intent
        calls["current_sql"] = kw.get("current_sql")
        return {
            "sql": new_sql, "explain": "补了金额列", "capture_suggestions": [],
            "run_ok": True, "sample_rows": [], "row_count": 0,
            "error": None, "attempts": 1, "row_cap": 20,
        }

    monkeypatch.setattr(ai_assist_mod, "generate_sql", fake)
    return calls


def _ctx(proj, api, **extra):
    return {"route": "/bank", "project_id": proj.id, "api_id": api.id, **extra}


def test_c8_update_intent_only_for_modify_words():
    """意图：只有「改成/修改/调整」这类词才走 update。

    变异锚点：把 update 提示词表清空 → 第一条红（「把 SQL 改成…」会走 create）。
    """
    from app.services.ai_assistant.capabilities import plan_capability

    ctx = {"project_id": 1, "api_id": 2}
    for text in ("把查询订单的 SQL 改成只查 id", "修改一下这个 SQL",
                 "调整 SQL 让它只返回一列"):
        plan = plan_capability(text, ctx)
        assert plan.capability == "generate_sql", (text, plan)
        assert plan.args.get("sql_mode") == "update", (text, plan)
    # 新建语义不能误判成 update
    for text in ("生成 SQL 查订单", "写个 SQL 查最近订单"):
        plan = plan_capability(text, ctx)
        assert plan.capability == "generate_sql", (text, plan)
        assert plan.args.get("sql_mode") != "update", (text, plan)
    # 问句仍走手册
    assert plan_capability(
        "SQL 怎么改成只查一列", ctx).capability == "manual_answer"


async def test_c8_update_unauthorized_grant_card_uses_update_action(
    session, monkeypatch,
):
    """未授权：grant 卡写的是 update，不是 create（授权键必须与动作一致）。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8u1")
    conv = await create_global_conversation(session, user_id=u.id, title="t")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="把查询订单的 SQL 改成只查 id", locale="zh-CN",
        context=_ctx(proj, api, operation_id=op.id),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "grant", a
    assert a["capability"] == "sql"
    assert a["action"] == "update", "改已有操作要 update 授权，不能拿 create 的票"
    assert calls["n"] == 0, "未授权不得白跑模型（还会真连库试运行）"


async def test_c8_update_diff_card_targets_existing_operation(
    session, monkeypatch,
):
    """已授权：diff 卡指向**已有**操作（operation_id 非空），before=现有 SQL。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8u2")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="把查询订单的 SQL 改成只查 id", locale="zh-CN",
        context=_ctx(proj, api, operation_id=op.id),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["payload_kind"] == "sql"
    assert a["action"] == "update"
    assert a["operation_id"] == op.id, "必须指回已有操作，否则确认后是新建一条"
    assert a["before"] == "SELECT id FROM orders"
    assert a["after"] == "SELECT id, amount FROM orders"
    assert calls["n"] == 1
    assert calls["current_sql"] == "SELECT id FROM orders", (
        "生成必须基于现有 SQL 改进，不是从零造一条"
    )


async def test_c8_update_locates_by_unique_name_when_ctx_missing(
    session, monkeypatch,
):
    """ctx 没有 operation_id：按消息里的名称唯一匹配。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8u3", op_name="订单查询")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="把订单查询的 SQL 改成只查 id", locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["operation_id"] == op.id
    assert calls["n"] == 1


async def test_c8_update_ambiguous_name_does_not_guess(session, monkeypatch):
    """两个操作都叫「订单查询」：零个或多个匹配都不猜，回落手册。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8u4", op_name="订单查询")
    session.add(BankOperation(
        project_id=proj.id, name="订单查询", op_type="db_query",
        datasource_id=ds.id, sql_text="SELECT 1",
    ))
    await session.commit()
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="把订单查询的 SQL 改成只查 id", locale="zh-CN",
        context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "同名多个不猜"
    assert calls["n"] == 0


async def test_c8_update_rejects_operation_from_other_project(
    session, monkeypatch,
):
    """ctx.operation_id 指向别人的项目：拒绝（不可信的 context 必须回查归属）。

    变异锚点：删掉 project_id 归属过滤 → 本用例红（拿他人 op 的 SQL 当 before）。
    """
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8u5")
    # 另一个用户的项目 + 操作
    other = User(username="c8u5x", password_hash="x")
    session.add(other)
    await session.commit()
    await session.refresh(other)
    other_proj = Project(code="c8u5other", name="other", owner_id=other.id)
    session.add(other_proj)
    await session.commit()
    await session.refresh(other_proj)
    other_op = BankOperation(
        project_id=other_proj.id, name="查订单", op_type="db_query",
        sql_text="SELECT secret FROM other",
    )
    session.add(other_op)
    await session.commit()
    await session.refresh(other_op)

    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "update")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="把查询订单的 SQL 改成只查 id", locale="zh-CN",
        context=_ctx(proj, api, operation_id=other_op.id),
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "他人项目的操作 id 不得成为目标"
    assert calls["n"] == 0


async def test_c8_create_path_unchanged(session, monkeypatch):
    """新建语义仍走 create（不因 update 分支接线而回归）。"""
    calls = _fake_generate_sql(monkeypatch, new_sql="SELECT 1")
    u, proj, api, ex, ds, op = await _seed(session, "c8u6")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "create")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="生成 SQL 查订单", locale="zh-CN", context=_ctx(proj, api),
        permissions=_ALL_PERMISSIONS,
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["action"] == "create"
    assert a["operation_id"] is None
    assert a["before"] is None
    assert calls["current_sql"] is None, "新建不该带旧 SQL"
    assert calls["n"] == 1
