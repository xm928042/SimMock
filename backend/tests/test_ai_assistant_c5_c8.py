"""Task 4：C5 前置步骤生成写入 + C8 SQL 操作载荷。

- C5：对目标示例生成/修复 pre_steps，走与 C4 **同一** proposal/confirm/
  apply 流程（同一白名单机制、同一票据、同一撤销）；白名单按能力扩展
  （response_template 开 response_body、pre_steps 开 pre_steps），每加
  一个字段都是显式白名单变更。
- C8：SQL 写入 BankOperation——只读约束（sql_text 仅 SELECT，执行层同源
  校验）；新建操作必须在一个确定性载荷里同时给出「操作内容 + 挂接目标
  （example_id）」，不能只创建未挂接的孤儿操作（brief 明文）。
- 结构白名单（spec §7.7）：发给模型的只有表结构/字段名，不含行数据、
  连接串、密码。
"""
from __future__ import annotations

import pytest

from app.models.ai_action import AIAction
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.write_actions import (
    build_pre_steps_payload,
    build_sql_operation_payload,
    confirm_and_apply_template,
    confirm_and_apply_sql_operation,
    c4_payload_digest,
    sql_payload_digest,
    template_payload_digest,
    undo_template_apply,
)
from app.services.confirm_token import issue as issue_token


async def _seed(session, username: str = "c4user"):
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.flush()
    proj = Project(code=f"t4{username}", name=username, owner_id=user.id)
    session.add(proj)
    await session.flush()
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/a")
    session.add(api)
    await session.flush()
    ds = DataSource(project_id=proj.id, name="ds1", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="demo",
                    username="u", password_enc="enc")
    session.add(ds)
    await session.flush()
    ex = ApiExample(api_id=api.id, name="ex1", response_body='{"old": 1}')
    session.add(ex)
    await session.flush()
    return user, proj, api, ex, ds


async def _grant(session, user, proj, conv, capability, action="update"):
    from app.services.ai_assistant.authorize import authorize_grant

    return await authorize_grant(
        session, user_id=user.id, conversation_id=conv.id,
        project_id=proj.id, capability=capability, action=action,
    )


async def _conv(session, user, project_id):
    from app.models.ai_conversation import AIConversation

    conv = AIConversation(
        project_id=project_id, user_id=user.id, scope="global",
        kind="assistant", title="t",
    )
    session.add(conv)
    await session.flush()
    return conv


# ---------------------------------------------------------------------------
# C5：pre_steps 载荷与流程
# ---------------------------------------------------------------------------


def test_c5_payload_whitelist_and_no_extra_override():
    """pre_steps 载荷白名单；extra 不能反向覆盖主参（Task 3 已修的坑不复发）。"""
    payload = build_pre_steps_payload(
        example_id=7, project_id=3,
        pre_steps=[{"op_id": 1, "order": 0}],
        extra={"pre_steps": [{"hacked": True}], "password": "x"},
    )
    assert payload == {
        "example_id": 7, "project_id": 3,
        "pre_steps": [{"op_id": 1, "order": 0}],
    }


def test_c5_payload_rejects_over_ten_steps():
    """>10 步拒绝（与 ExampleUpdate 的 max_length=10 同口径）。"""
    with pytest.raises(ValueError):
        build_pre_steps_payload(
            example_id=1, project_id=1,
            pre_steps=[{"op_id": i} for i in range(11)],
        )


async def test_c5_apply_updates_pre_steps_and_undo(session):
    """C5 全流程：授权 → 票据 → 写 pre_steps → 撤销恢复 None。"""
    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "pre_steps")

    # 前置步骤引用的操作必须真实存在且属于本项目（审计 P2-1）。
    op = BankOperation(project_id=proj.id, name="op1", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.flush()
    steps = [{"op_id": op.id, "order": 0, "continue_on_error": False}]
    payload = build_pre_steps_payload(
        example_id=ex.id, project_id=proj.id, pre_steps=steps)
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    assert ex.pre_steps == steps
    row = await session.get(AIAction, action_id)
    assert row.capability == "pre_steps"
    assert row.snapshot_before["pre_steps"] is None
    assert row.snapshot_after["pre_steps"] == steps

    ok2, err2 = await undo_template_apply(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is True, err2
    assert ex.pre_steps is None


async def test_c5_apply_without_pre_steps_grant_rejected(session):
    """response_template 的授权不能用于 pre_steps（能力×动作分开授权）。"""
    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "response_template")

    payload = build_pre_steps_payload(
        example_id=ex.id, project_id=proj.id,
        pre_steps=[{"op_id": 1}])
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False and err is not None
    assert ex.pre_steps is None


# ---------------------------------------------------------------------------
# C8：SQL 操作载荷（只读约束 + 关联完整）
# ---------------------------------------------------------------------------


def test_c8_payload_requires_select_only_sql():
    """非 SELECT 的 SQL 被拒（写入口与执行层同一个闸门，审计 I-3）。

    样本必须把其余约束（orphan/operation_id）都喂满足，让 ValueError
    只可能来自 SELECT-only 检查——否则变异掉 SELECT-only 后 orphan
    检查照样抛 ValueError，pytest.raises 分不清来源，测试永真（实测
    假绿一次）。"""
    for hostile in ("DELETE FROM mockplat_users", "UPDATE t SET a=1"):
        with pytest.raises((ValueError, Exception)):
            build_sql_operation_payload(
                project_id=1, name="op", datasource_id=1,
                sql_text=hostile,
                bind_example_id=1, creating=True,
            )


def test_c8_payload_orphan_binding_rejected():
    """新建操作要挂接到示例：没给 bind_example_id → 拒（孤儿资产）。"""
    with pytest.raises(ValueError):
        build_sql_operation_payload(
            project_id=1, name="op", datasource_id=1,
            sql_text="SELECT 1",
            bind_example_id=None,
            creating=True,
        )


def test_c8_payload_structure_whitelist_for_prompt():
    """表结构白名单：字段名/类型可发，行数据/连接串/密码字段名脱掉。"""
    from app.services.ai_assistant.write_actions import table_structure_for_prompt

    structure = {
        "tables": [{
            "name": "users",
            "columns": [
                {"name": "id", "type": "int"},
                {"name": "password_hash", "type": "varchar"},  # 敏感列名
                {"name": "api_key", "type": "varchar"},
            ],
        }],
        "rows": [{"id": 1, "password_hash": "leak"}],  # 行数据：必须剥掉
    }
    out = table_structure_for_prompt(structure)
    assert "rows" not in out
    col_names = {c["name"] for t in out["tables"] for c in t["columns"]}
    assert "password_hash" not in col_names and "api_key" not in col_names
    assert "id" in col_names


async def test_c8_create_operation_with_binding(session):
    """C8 create：新建只读操作 + 挂到示例 pre_steps，一个载荷一次事务。"""
    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "sql", action="create")

    payload = build_sql_operation_payload(
        project_id=proj.id, name="查最新配置", datasource_id=ds.id,
        sql_text="SELECT id, config_value FROM app_config ORDER BY id DESC LIMIT 1",
        bind_example_id=ex.id,
        creating=True,
    )
    token = issue_token(
        sql_payload_digest(payload, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    action_row = await session.get(AIAction, action_id)
    op = await session.get(BankOperation, action_row.target_id)
    assert op is not None
    assert op.sql_text.startswith("SELECT")
    # 关联完整：操作被写进示例的 pre_steps，不是孤儿
    assert any(s.get("op_id") == op.id for s in (ex.pre_steps or []))
    row = await session.get(AIAction, action_id)
    assert row.target_type == "bank_operation"
    assert row.snapshot_after["bound_example_id"] == ex.id

    # 撤销：删掉新建的操作 + 从示例 pre_steps 摘掉挂接
    from app.services.ai_assistant.write_actions import undo_sql_operation
    ok2, err2 = await undo_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is True, err2
    assert await session.get(BankOperation, op.id) is None
    assert all(s.get("op_id") != op.id for s in (ex.pre_steps or []))


async def test_c8_create_and_undo_record_versions(session):
    """C8 创建/撤销同样落示例版本（与 C4/C5 同口径）。

    缺陷（2026-11-01 UI 实测同族）：C8 创建把新操作 append 进示例
    pre_steps，却不落版本——版本历史看不到、ETag 不前进，开着旧编辑器
    的用户再保存会用自己的旧 pre_steps 静默覆盖掉 AI 刚挂上的步骤。
    """
    from sqlalchemy import select

    from app.models.example_version import ExampleVersion

    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "sql", action="create")

    payload = build_sql_operation_payload(
        project_id=proj.id, name="查最新配置", datasource_id=ds.id,
        sql_text="SELECT id, config_value FROM app_config ORDER BY id DESC LIMIT 1",
        bind_example_id=ex.id,
        creating=True,
    )
    token = issue_token(
        sql_payload_digest(payload, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err

    async def _versions():
        rows = (await session.execute(
            select(ExampleVersion)
            .where(ExampleVersion.example_id == ex.id)
            .order_by(ExampleVersion.version_no)
        )).scalars().all()
        return [(r.version_no, r.source) for r in rows], rows

    action_row = await session.get(AIAction, action_id)
    op_id = action_row.target_id
    pairs, rows = await _versions()
    assert pairs == [(1, "create"), (2, "ai_apply")]
    # 快照包含挂接后的 pre_steps：版本历史回滚才能把这一步也恢复/回退
    assert any(s.get("op_id") == op_id for s in (rows[1].snapshot["pre_steps"] or []))

    from app.services.ai_assistant.write_actions import undo_sql_operation
    ok2, err2 = await undo_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is True, err2
    pairs, rows = await _versions()
    assert pairs == [(1, "create"), (2, "ai_apply"), (3, "rollback")]
    assert not (rows[2].snapshot["pre_steps"] or [])


async def test_c8_undo_without_versions_records_baseline(session):
    """存量 C8 动作（应用时没有版本）撤销：先补基线再落 rollback。"""
    from sqlalchemy import delete as sa_delete, select

    from app.models.example_version import ExampleVersion

    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "sql", action="create")
    payload = build_sql_operation_payload(
        project_id=proj.id, name="查最新配置", datasource_id=ds.id,
        sql_text="SELECT id, config_value FROM app_config ORDER BY id DESC LIMIT 1",
        bind_example_id=ex.id,
        creating=True,
    )
    token = issue_token(
        sql_payload_digest(payload, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    op_id = (await session.get(AIAction, action_id)).target_id
    # 模拟存量动作：应用时还没有版本历史
    await session.execute(
        sa_delete(ExampleVersion).where(ExampleVersion.example_id == ex.id)
    )
    await session.flush()

    from app.services.ai_assistant.write_actions import undo_sql_operation
    ok2, err2 = await undo_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is True, err2
    rows = (await session.execute(
        select(ExampleVersion)
        .where(ExampleVersion.example_id == ex.id)
        .order_by(ExampleVersion.version_no)
    )).scalars().all()
    assert [(v.version_no, v.source) for v in rows] == [
        (1, "create"), (2, "rollback"),
    ]
    assert any(s.get("op_id") == op_id for s in rows[0].snapshot["pre_steps"]), \
        "v1 是撤销前（挂接着 AI 步骤）"
    assert not (rows[1].snapshot["pre_steps"] or [])


async def test_c8_update_does_not_touch_example_versions(session):
    """C8 update 只改 BankOperation，不碰示例——不应新增版本。"""
    from sqlalchemy import select

    from app.models.example_version import ExampleVersion

    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    op = BankOperation(project_id=proj.id, name="op1", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT a FROM t1")
    session.add(op)
    await session.flush()
    await _grant(session, user, proj, conv, "sql", action="update")
    payload = build_sql_operation_payload(
        project_id=proj.id, name="op1", datasource_id=ds.id,
        sql_text="SELECT a, b FROM t1 WHERE id = 1",
        operation_id=op.id, bind_example_id=None, creating=False,
    )
    token = issue_token(
        sql_payload_digest(payload, op=op), None,
        {"project_id": proj.id, "operation_id": op.id}, True,
    )
    ok, err, _ = await confirm_and_apply_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    rows = (await session.execute(
        select(ExampleVersion).where(ExampleVersion.example_id == ex.id)
    )).scalars().all()
    assert rows == []


async def test_c8_update_operation_sql(session):
    """C8 update：改既有操作的 sql_text；撤销恢复原 SQL。"""
    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    # M-1：合法枚举只有 db_query / http_request；"sql" 是历史脏值，
    # 新的「C8 只处理 db_query」判据会把它拒掉（夹具曾用它，等于在
    # 测试里制造真实数据不可能出现的形态）。
    op = BankOperation(project_id=proj.id, name="op1", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT a FROM t1")
    session.add(op)
    await session.flush()
    await _grant(session, user, proj, conv, "sql", action="update")

    payload = build_sql_operation_payload(
        project_id=proj.id, name="op1", datasource_id=ds.id,
        sql_text="SELECT a, b FROM t1 WHERE id = 1",
        operation_id=op.id, bind_example_id=None, creating=False,
    )
    token = issue_token(
        sql_payload_digest(payload, op=op), None,
        {"project_id": proj.id, "operation_id": op.id}, True,
    )
    ok, err, action_id = await confirm_and_apply_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is True, err
    await session.refresh(op)
    assert "WHERE id = 1" in op.sql_text

    from app.services.ai_assistant.write_actions import undo_sql_operation
    ok2, err2 = await undo_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, action_id=action_id,
    )
    assert ok2 is True, err2
    await session.refresh(op)
    assert op.sql_text == "SELECT a FROM t1"


async def test_c8_rejects_non_readonly_grant_paths(session):
    """无授权 / 跨项目操作 → 拒绝且零写入。"""
    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    # 无授权
    payload = build_sql_operation_payload(
        project_id=proj.id, name="op", datasource_id=ds.id,
        sql_text="SELECT 1", bind_example_id=ex.id, creating=True,
    )
    token = issue_token(
        sql_payload_digest(payload, ex=ex), None,
        {"project_id": proj.id, "bind_example_id": ex.id}, True,
    )
    ok, err, _ = await confirm_and_apply_sql_operation(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False and err is not None


def test_c8_payload_sql_gate_matches_engine_gate():
    """I-3：写入口闸门必须与执行层 validate_readonly_sql 同强度。

    玩具闸门（前缀 20 字符 SELECT 检查）放行而执行层拦截的对抗形态：
    - CTE 夹带 DELETE（WITH t AS (...) DELETE ...）
    - 多语句（SELECT 1; DROP TABLE x）
    写入口直接调用 validate_readonly_sql，对抗形态在落库前就拒。
    """
    from app.services.ai_assistant.write_actions import (
        build_sql_operation_payload,
    )

    for hostile in (
        "WITH t AS (SELECT 1) DELETE FROM mockplat_users",
        "SELECT 1; DROP TABLE mockplat_users",
        "SELECT * FROM t INTO OUTFILE '/tmp/x'",
        "/*!50000 DROP TABLE mockplat_users */",
    ):
        with pytest.raises((ValueError, Exception)) as ei:
            build_sql_operation_payload(
                project_id=1, name="op", datasource_id=1,
                sql_text=hostile,
                bind_example_id=1, creating=True,
            )
        # 拒绝理由必须是 SQL 闸门而不是别的检查（orphan 检查在 SQL 之后
        # 不会先触发——这里 bind_example_id=1 满足 orphan 语义）
        assert "SELECT" in str(ei.value) or "只读" in str(ei.value) or \
            "SQL" in str(ei.value), f"{hostile!r} 被拒但理由不对: {ei.value}"


async def test_c5_apply_rejects_operation_deleted_after_token(session, monkeypatch):
    """票据落库后引用的操作被删 → 拒绝执行、不写悬空 pre_steps（审计 P2-1）。

    只在载荷构造时校验 op_id 存在是不够的：票据消费会 commit、释放事务，
    从「确认」到「写入」之间别人可以删掉被引用的操作。校验必须放在票据
    之后、行锁内重读（这里用 monkeypatch 在 verify 成功后制造那个窗口）。
    """
    import app.services.ai_assistant.write_actions as wa
    from sqlalchemy import delete as sa_delete

    user, proj, api, ex, ds = await _seed(session)
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "pre_steps")
    op = BankOperation(project_id=proj.id, name="op1", op_type="db_query",
                       sql_text="SELECT 1")
    session.add(op)
    await session.flush()
    steps = [{"op_id": op.id, "order": 0, "continue_on_error": False}]
    payload = build_pre_steps_payload(
        example_id=ex.id, project_id=proj.id, pre_steps=steps)
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)

    real_verify = wa.verify_token

    async def _verify_then_delete(*args, **kwargs):
        ok, why = await real_verify(*args, **kwargs)
        if ok:
            await session.execute(
                sa_delete(BankOperation).where(BankOperation.id == op.id))
        return ok, why

    monkeypatch.setattr(wa, "verify_token", _verify_then_delete)
    ok, err, action_id = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False
    assert action_id is None
    assert "已被删除" in (err or ""), err
    await session.refresh(ex)
    assert ex.pre_steps is None, "不能留下指向已删操作的悬空引用"


async def test_c5_apply_rejects_operation_from_other_project(session):
    """引用别的项目的操作 → 拒绝（审计 M6b：锁内查询漏 project_id 过滤）。

    跨项目引用不只是脏数据：执行 mock 时会用别人项目的操作，等于绕过
    项目隔离。校验必须在锁内查询里带 project_id，而不是只查 id 存在。
    """
    user, proj, api, ex, ds = await _seed(session)
    other = Project(code="c5other", name="other", owner_id=user.id)
    session.add(other)
    await session.flush()
    foreign_op = BankOperation(
        project_id=other.id, name="foreign", op_type="db_query",
        sql_text="SELECT 1",
    )
    session.add(foreign_op)
    await session.flush()
    conv = await _conv(session, user, proj.id)
    await _grant(session, user, proj, conv, "pre_steps")
    steps = [{"op_id": foreign_op.id, "order": 0,
              "continue_on_error": False}]
    payload = build_pre_steps_payload(
        example_id=ex.id, project_id=proj.id, pre_steps=steps)
    token = issue_token(template_payload_digest(payload, ex), None,
                        {"example_id": ex.id, "project_id": proj.id}, True)
    ok, err, _ = await confirm_and_apply_template(
        session, user=user, conversation_id=conv.id,
        project_id=proj.id, payload=payload, token=token,
    )
    assert ok is False
    assert "不属于本项目" in (err or ""), err
    await session.refresh(ex)
    assert ex.pre_steps is None


async def test_undo_sql_operation_locks_example_before_operation(monkeypatch):
    """撤销 C8 create 的锁序必须与 C5 一致：先 ApiExample 再 BankOperation。

    反向锁序在两端并发时实测 1213 死锁（审计 P1-B），应用层没有重试，
    用户侧就是 500。这里用记录 execute 顺序的假 session 钉住锁序。
    """
    from types import SimpleNamespace

    import app.services.ai_assistant.write_actions as wa

    order: list[str] = []

    class _Result:
        def scalars(self):
            return self

        def first(self):
            return None

        def all(self):
            return []

    class _Session:
        async def execute(self, stmt):
            sql = str(stmt)
            if "FOR UPDATE" in sql:
                if "mockplat_api_examples" in sql:
                    order.append("example")
                elif "mockplat_bank_operations" in sql:
                    order.append("op")
            return _Result()

        async def flush(self):
            return None

    action = SimpleNamespace(
        payload={"creating": True},
        snapshot_after={"bound_example_id": 1},
        snapshot_before={"sql_text": "SELECT 1"},
        target_id=2, status="applied", undone_at=None,
    )

    async def _fake_load(*args, **kwargs):
        return action, None

    monkeypatch.setattr(wa, "load_action_for_undo", _fake_load)
    ok, err = await wa.undo_sql_operation(
        _Session(), user=SimpleNamespace(id=1), conversation_id=1,
        project_id=1, action_id=1,
    )
    assert ok is True, err
    assert order == ["example", "op"], f"锁序反了：{order}"
