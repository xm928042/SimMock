"""C8 表单模式（统一入口 Task 5）：数据银行操作弹窗的 page_state 覆盖。

钉住裁决 1-11 的后端契约：不要求示例、不签 grant、只以 page_state 的
``operation_id`` 是否显式有效判 create/update；数据源与披露 id 严格回查；
hint 只进 intent；卡片字段完整且诊断字段有界；经典 C8 保持 grant/apply。

``_seed`` 复用 ``test_ai_assistant_c8_update``；``_fake_generate_sql`` 在本文件
用 ``inspect.signature`` 校验真实签名允许集，避免 ``**kw`` 吞掉误加的参数。
"""
from __future__ import annotations

import inspect
import json
import logging
from typing import Any

import pytest
from sqlalchemy import func, select

import app.services.ai_assist as ai_assist_mod
import app.services.ai_assistant.runner as runner_mod
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_conversation import AIMessage
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.conversations import create_global_conversation
from tests.test_ai_assistant_c8_update import _seed

from app.services.ai_assistant.permissions import UserAIPermissions

# B6-02 域 4：本文件钉的是迁移前 V1 的 C8 路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1("bank_operation")

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)

# R7：卡片允许 before/after/page_token 落库，但整包请求级载荷不得出现。
REQUEST_LEVEL_META_KEYS = frozenset({
    "_page_state", "_generation_hint", "generation_hint", "sample_vars",
    "selection", "readonly", "page_state", "current_sql",
})
C8_HINT_LABEL = "【补充示例 / 上下文】"
C4_HINT_LABEL = "【补充示例（仅作结构与上下文参考，不要原样返回）】"
FIXED_FORM_FAILURE_NOTICE = "生成未完成，已改为手册指引"


def _bank_page(proj, ds, op=None, **extra):
    return {"kind": "bank_op", "page_token": "btok", "project_id": proj.id,
            "datasource_id": ds.id, "operation_id": op.id if op else None,
            "api_id": None, "example_id": None, "name": "订单查询",
            "current_sql": "SELECT id FROM orders", "readonly": False, **extra}


def _fake_generate_sql(monkeypatch, *, new_sql="SELECT id, amount FROM orders", **overrides):
    """替换 service 层 generate_sql：调用参数必须能被真签名绑定。

    ``runner.py`` 是在函数内 ``from app.services.ai_assist import generate_sql``，
    因此 monkeypatch 必须落在 ``ai_assist_mod`` 上才是真实调用可见的符号。
    """
    calls: dict[str, Any] = {
        "n": 0, "current_sql": None, "intent": None, "datasource_id": None,
    }
    signature = inspect.signature(ai_assist_mod.generate_sql)
    params = signature.parameters
    assert {"session", "datasource", "intent", "current_sql", "user",
            "preferred_config_id"} <= set(params)
    # 允许集自检：把它换成假签名/塞非法 kwarg 时，本桩必须自己先红。
    signature.bind(None, None, "intent", current_sql=None, user=None)
    with pytest.raises(TypeError):
        signature.bind(None, None, "intent", unknown_kwarg=1)

    async def fake(session_, datasource, intent, **kw):
        # 误加真签名不接受的参数时必须红，不能被 **kw 吞掉后落进
        # _sql_action 的 except Exception 变成静默回落手册。
        unknown = set(kw) - set(params)
        assert not unknown, f"generate_sql() 收到未知参数：{sorted(unknown)}"
        signature.bind(session_, datasource, intent, **kw)
        calls["n"] += 1
        calls["intent"] = intent
        calls["current_sql"] = kw.get("current_sql")
        calls["datasource_id"] = getattr(datasource, "id", None)
        return {
            "sql": new_sql,
            "explain": overrides.get("explain", "补了金额列"),
            "capture_suggestions": overrides.get("capture_suggestions", []),
            "run_ok": overrides.get("run_ok", True),
            "sample_rows": overrides.get("sample_rows", []),
            "row_count": overrides.get("row_count", 0),
            "error": None,
            "attempts": overrides.get("attempts", 1),
            "row_cap": 20,
        }

    monkeypatch.setattr(ai_assist_mod, "generate_sql", fake)
    return calls


async def _grant(session, user, project, conv_id, capability, action):
    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=project.id,
        capability=capability, action=action,
    ))
    await session.commit()


def _action_keys(value: Any) -> set[str]:
    """递归收集 meta.action 里的所有 dict 键（含嵌套字段）。"""
    if isinstance(value, dict):
        keys = {str(key) for key in value}
        for item in value.values():
            keys.update(_action_keys(item))
        return keys
    if isinstance(value, (list, tuple)):
        keys: set[str] = set()
        for item in value:
            keys.update(_action_keys(item))
        return keys
    return set()


async def _persisted_action(session, conv_id: int) -> dict[str, Any]:
    """真查 assistant 消息的 meta.action（不走 identity map 的陈旧读）。"""
    session.expire_all()
    row = (await session.execute(
        select(AIMessage).where(
            AIMessage.conversation_id == conv_id, AIMessage.role == "assistant",
        ).order_by(AIMessage.id.desc()).limit(1)
    )).scalars().first()
    assert row is not None, "动作卡必须真实落库为 assistant 消息"
    meta = row.meta
    assert isinstance(meta, dict) and isinstance(meta.get("action"), dict)
    return meta["action"]


async def _persisted_meta(session, conv_id: int) -> dict[str, Any]:
    """真查 assistant 消息 meta；先用哨兵锚点证明该消息确实存在。"""
    session.expire_all()
    row = (await session.execute(
        select(AIMessage).where(
            AIMessage.conversation_id == conv_id, AIMessage.role == "assistant",
        ).order_by(AIMessage.id.desc()).limit(1)
    )).scalars().first()
    assert row is not None, "回落回合必须真实落库 assistant 消息"
    assert isinstance(row.meta, dict), "meta 必须是字典"
    assert row.content is not None, "assistant 消息正文锚点必须存在"
    return row.meta


def _self_referencing_sample_rows() -> list[dict[str, Any]]:
    """同一批坏样本含自引用 dict 与 list；契约是「出卡但已安全收敛」。"""
    cyclic_dict: dict[str, Any] = {"label": "dict-cycle"}
    cyclic_dict["self"] = cyclic_dict
    cyclic_list: list[Any] = ["list-cycle"]
    cyclic_list.append(cyclic_list)
    deep: Any = "deep-leaf"
    for _ in range(30):
        deep = {"next": deep}
    return [{"dict": cyclic_dict, "list": cyclic_list, "deep": deep}]


async def _grant_count(session) -> int:
    return (await session.execute(
        select(func.count()).select_from(AICapabilityGrant)
    )).scalar_one()


async def _run(session, u, conv, message, proj, *, page_state=None,
              context=None, hint=None):
    return await runner_mod.run_assistant_turn(
        session, u, conversation_id=conv.id, message=message, locale="zh-CN",
        context={"project_id": proj.id, **(context or {})},
        page_state=page_state, generation_hint=hint,
        permissions=_ALL_PERMISSIONS,
    )


# ---------------------------------------------------------------------------
# 主路径：裁决 4/5/9/10 的完整字段、双向 grant 对照、真实库表计数
# ---------------------------------------------------------------------------


async def test_c8_form_mode_create_has_no_grant_and_card_fields(
    session, monkeypatch,
):
    """表单模式 create：不签 grant 仍出 diff 卡，卡片含全量披露/路由字段。

    裁决 5：同一会话不预置 grant；真实表计数前后相等。对照用例见
    ``test_c8_classic_mode_still_requires_grant_card``。
    """
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8ps1")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    before_count = await _grant_count(session)
    page = _bank_page(proj, ds)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["apply_target"] == "bank_op"
    assert a["page_token"] == "btok"
    assert a["capability"] == "sql" and a["payload_kind"] == "sql"
    assert a["action"] == "create"
    assert a["project_id"] == proj.id
    assert a["project_name"] == proj.name
    assert a["datasource_id"] == ds.id and a["datasource_name"] == ds.name
    assert a["api_path"] is None and a["example_name"] is None
    assert a["example_id"] is None, "表单模式卡片 example_id 恒为 null（裁决 10）"
    assert a["operation_id"] is None
    # 显式披露用例另有覆盖：即便 page_state 带真实 example_id，卡片也
    # 不得回显（M1 变异锚点）。
    assert page["example_id"] is None
    assert a["name"] == "订单查询", "表单名来自 page_state，不是用户原话"
    assert a["before"] == page["current_sql"]
    assert a["after"] == "SELECT id, amount FROM orders"
    assert a["explain"] == "补了金额列" and a["run_ok"] is True
    assert a["sample_rows"] == [] and a["row_count"] == 0
    assert a["capture_suggestions"] == [] and a["attempts"] == 1
    assert calls["n"] == 1
    assert calls["datasource_id"] == ds.id
    assert calls["current_sql"] == page["current_sql"], "create 也带表单 SQL"
    assert await _grant_count(session) == before_count, "生成不得写授权行"


async def test_c8_classic_mode_still_requires_grant_card(session, monkeypatch):
    """裁决 5 双向对照：等价经典 C8（无 page_state）仍走 grant 且不调模型。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psclassic")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    turn = await _run(
        session, u, conv, "生成 SQL 查最近订单", proj,
        context={"api_id": api.id, "example_id": ex.id},
    )
    a = turn.action
    assert a is not None and a["kind"] == "grant", a
    assert a["capability"] == "sql" and a["action"] == "create"
    assert a["example_id"] == ex.id, "经典 C8 保留真实示例 id"
    assert "apply_target" not in a, "经典 C8 卡片字段不变"
    assert calls["n"] == 0, "未授权不得白跑模型"


async def test_c8_classic_mode_still_creates_diff_card_after_grant(
    session, monkeypatch,
):
    """经典 C8 grant/apply 路径不变：授权后仍出原始字段的 diff 卡。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psclassic2")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant(session, u, proj, conv.id, "sql", "create")
    turn = await _run(
        session, u, conv, "生成 SQL 查订单", proj,
        context={"api_id": api.id},
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["example_id"] == ex.id
    assert a["api_path"] == api.path and a["example_name"] == ex.name
    assert a["before"] is None
    assert "apply_target" not in a and "sample_rows" not in a
    assert calls["n"] == 1 and calls["current_sql"] is None


async def test_c8_form_mode_update_uses_form_sql_and_operation_id(
    session, monkeypatch,
):
    """显式有效 operation_id → update：before 取表单 SQL，不取 DB 基线。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8ps2")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, current_sql="SELECT id, status FROM orders")
    turn = await _run(session, u, conv, "再优化一下", proj, page_state=page)
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["action"] == "update"
    assert a["operation_id"] == op.id
    assert a["before"] == page["current_sql"]
    assert a["name"] == "订单查询"
    assert a["example_id"] is None
    assert calls["n"] == 1
    assert calls["current_sql"] == page["current_sql"], "不能用 DB 里的旧 SQL"
    assert calls["datasource_id"] == ds.id


async def test_c8_form_mode_update_falls_back_to_db_sql_when_form_empty(
    session, monkeypatch,
):
    """update 且表单 SQL 为空：before 退回操作原 SQL（裁决 Interfaces）。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8ps2b")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, current_sql="")
    turn = await _run(session, u, conv, "再优化一下", proj, page_state=page)
    a = turn.action
    assert a is not None and a["before"] == "SELECT id FROM orders", a
    assert calls["current_sql"] == "SELECT id FROM orders"


async def test_c8_form_mode_ignores_plan_sql_mode_residue(session, monkeypatch):
    """裁决 9：plan.args['sql_mode'] 是路由副产物，不得当 create/update 权威。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psmode")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    # 真跑路径：基础预路由把「把 SQL 改一下」判成 update，但页面无
    # operation_id → 卡片必须是 create（裁决 9）。
    page = _bank_page(proj, ds)
    turn = await _run(session, u, conv, "把 SQL 改一下", proj, page_state=page)
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["action"] == "create" and a["operation_id"] is None
    assert calls["n"] == 1

    # 直接调用：注入与页面相反的 plan.args（模拟预路由残留），仍不许改判。
    # 真跑路径里 capabilities.py 已按 page_state 覆盖 sql_mode，单靠它
    # 不能证伪「实现读 plan」，因此这里用假 plan 做可红对照。
    from app.services.ai_assistant.capabilities import Plan
    from app.services.ai_assistant.runner import _sql_action

    ctx = {"project_id": proj.id, "_page_state": page}
    for residue in ("update", "create"):
        outcome = await _sql_action(
            session, u, conv,
            Plan("generate_sql", {"sql_mode": residue}),
            "把 SQL 改一下", ctx,
        )
        assert outcome.action is not None
        assert outcome.action["action"] == "create", (
            f"plan.sql_mode={residue!r} 不得成为权威"
        )
    assert calls["n"] == 3


# ---------------------------------------------------------------------------
# 失败关闭：显式 id 一律严格回查，不按名称回落、不降级成新建
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_id", [999999, 0, -1, True, "3", 1.5])
async def test_c8_explicit_invalid_operation_id_fails_closed(
    session, monkeypatch, bad_id,
):
    """显式 operation_id 无效（含坏类型）→ None，不回落 create、不调模型。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, f"c8ps3_{bad_id}")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, operation_id=bad_id)
    turn = await _run(session, u, conv, "再优化一下", proj, page_state=page)
    assert turn.action is None, f"bad_id={bad_id!r} 必须失败关闭"
    assert calls["n"] == 0


async def test_c8_operation_from_other_project_fails_closed(session, monkeypatch):
    """显式 operation_id 属于别的项目：失败关闭，不回落到同名操作。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8ps3foreign")
    other = User(username="c8ps3x", password_hash="x")
    session.add(other)
    await session.commit()
    await session.refresh(other)
    other_proj = Project(code="c8ps3other", name="other", owner_id=other.id)
    session.add(other_proj)
    await session.commit()
    await session.refresh(other_proj)
    foreign = BankOperation(
        project_id=other_proj.id, name="订单查询", op_type="db_query",
        datasource_id=ds.id, sql_text="SELECT secret FROM other",
    )
    session.add(foreign)
    await session.commit()
    await session.refresh(foreign)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, operation_id=foreign.id)
    turn = await _run(session, u, conv, "再优化一下", proj, page_state=page)
    assert turn.action is None
    assert calls["n"] == 0


@pytest.mark.parametrize("bad_id", [999999, 0, -1, True, "2", 1.5])
async def test_c8_invalid_datasource_fails_closed(session, monkeypatch, bad_id):
    """显式 datasource_id 不存在或坏类型：失败关闭、不调模型。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, f"c8ps4_{bad_id}")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, datasource_id=bad_id)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None, f"bad_id={bad_id!r} 必须失败关闭"
    assert calls["n"] == 0


async def test_c8_foreign_datasource_fails_closed(session, monkeypatch):
    """显式 datasource_id 属于别的项目：失败关闭（裁决 1 归属严格）。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8ps4foreign")
    other = User(username="c8ps4x", password_hash="x")
    session.add(other)
    await session.commit()
    await session.refresh(other)
    other_proj = Project(code="c8ps4other", name="other", owner_id=other.id)
    session.add(other_proj)
    await session.commit()
    await session.refresh(other_proj)
    foreign = DataSource(
        project_id=other_proj.id, name="foreign", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="u", password_enc="enc",
    )
    session.add(foreign)
    await session.commit()
    await session.refresh(foreign)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, datasource_id=foreign.id)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None
    assert calls["n"] == 0


async def test_c8_readonly_page_fails_closed(session, monkeypatch):
    """readonly=True：不调 generate_sql、不产生卡片（即使消息明确要生成）。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8ps5ro")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, readonly=True)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None
    assert calls["n"] == 0


async def test_c8_unauthorized_project_datasource_fails_closed(
    session, monkeypatch,
):
    """裁决 5 第二个真实用例：项目级未准入的预设跟随源 → 失败关闭。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8ps5deny")
    preset = DataSourcePreset(
        name="未授权预设", db_type="mysql", host="127.0.0.1", port=3306,
        database_name="demo", username="ro", is_enabled=True, last_test_ok=True,
    )
    session.add(preset)
    await session.commit()
    await session.refresh(preset)
    denied = DataSource(
        project_id=proj.id, name="未授权跟随源", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo", username="ro",
        password_enc="enc", preset_id=preset.id,
    )
    session.add(denied)
    await session.commit()
    await session.refresh(denied)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, datasource_id=denied.id)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None
    assert calls["n"] == 0


async def test_c8_multiple_usable_datasources_without_explicit_id_fails_closed(
    session, monkeypatch,
):
    """create 且 datasource_id 缺省：项目内不唯一可用源时不猜。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psmulti")
    second = DataSource(
        project_id=proj.id, name="ds2", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="u", password_enc="enc",
    )
    session.add(second)
    await session.commit()
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, datasource_id=None)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None
    assert calls["n"] == 0


async def test_c8_update_without_explicit_datasource_uses_bound_source(
    session, monkeypatch,
):
    """update 且 datasource_id 缺省：用操作绑定源，仍过 _c8_datasource_usable。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psbound")
    # 项目里另有一个可用源，验证 update 不会走「唯一可用源」的 create 规则。
    second = DataSource(
        project_id=proj.id, name="ds2", db_type="mysql",
        host="127.0.0.1", port=3306, database_name="demo",
        username="u", password_enc="enc",
    )
    session.add(second)
    await session.commit()
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, op, datasource_id=None)
    turn = await _run(session, u, conv, "再优化一下", proj, page_state=page)
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["datasource_id"] == ds.id
    assert calls["datasource_id"] == ds.id


# ---------------------------------------------------------------------------
# 裁决 1/10：api_id / example_id 只用于披露，严格归属，卡片恒不回显 id
# ---------------------------------------------------------------------------


async def test_c8_explicit_api_and_example_disclose_names_but_keep_null_id(
    session, monkeypatch,
):
    """显式 api/example 有效：披露名称与路径，卡片 example_id 仍为 null。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psdisclose")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, api_id=api.id, example_id=ex.id)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["api_path"] == api.path and a["example_name"] == ex.name
    assert a["example_id"] is None, "真实示例 id 绝不回显进卡片"
    assert calls["n"] == 1


@pytest.mark.parametrize("case", [
    ("badapi", {"api_id": 999999}),
    ("badex", {"example_id": 999999}),
    ("badboth", {"api_id": 999999, "example_id": 999999}),
    ("noapi", {"example_id": "sibling"}),
], ids=["bad-api", "bad-example", "bad-both", "example-without-api"])
async def test_c8_explicit_bad_disclosure_ids_fail_closed(
    session, monkeypatch, case,
):
    """显式 api/example 无效或缺少 api 归属：失败关闭，不调用 _c8_target_example。"""
    tag, override = case
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, f"c8psbad{tag}")
    if override.get("example_id") == "sibling":
        sibling = Api(
            project_id=proj.id, directory_id=0, method="GET", path="/sibling")
        session.add(sibling)
        await session.commit()
        await session.refresh(sibling)
        sibling_ex = ApiExample(
            api_id=sibling.id, name="sibling-ex", response_body="{}")
        session.add(sibling_ex)
        await session.commit()
        await session.refresh(sibling_ex)
        override = {"example_id": sibling_ex.id}
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, **override)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None, f"override={override} 必须失败关闭"
    assert calls["n"] == 0


async def test_c8_example_from_other_api_fails_closed(session, monkeypatch):
    """显式 example_id 属于同项目另一接口：失败关闭，不回落默认示例。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psforeignex")
    sibling = Api(
        project_id=proj.id, directory_id=0, method="GET", path="/sibling")
    session.add(sibling)
    await session.commit()
    await session.refresh(sibling)
    sibling_ex = ApiExample(
        api_id=sibling.id, name="sibling-ex", response_body="{}")
    session.add(sibling_ex)
    await session.commit()
    await session.refresh(sibling_ex)
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(
        proj, ds, api_id=api.id, example_id=sibling_ex.id)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None
    assert calls["n"] == 0


# ---------------------------------------------------------------------------
# 裁决 7：hint 只拼一次进 intent，C8 专用标签；不写 current_sql / 不落库
# ---------------------------------------------------------------------------


async def test_c8_generation_hint_goes_only_into_intent(session, monkeypatch):
    """hint 用 C8 标签只拼一次；current_sql 仍是表单值；不进 meta/context。"""
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8pshint")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    conv_id = conv.id
    page = _bank_page(proj, ds)
    hint = "参考样本：最近 7 天的订单"
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page, hint=hint)
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert calls["intent"].count(C8_HINT_LABEL) == 1
    assert calls["intent"].count(hint) == 1
    assert C4_HINT_LABEL not in calls["intent"]
    assert calls["intent"].endswith(C8_HINT_LABEL + "\n" + hint)
    assert calls["current_sql"] == page["current_sql"], "hint 不得混入 SQL"
    assert a["before"] == page["current_sql"]
    action = await _persisted_action(session, conv_id)
    assert action == turn.action
    assert "before" in action and "page_token" in action, "R7 允许卡片字段落库"
    assert _action_keys(action) & REQUEST_LEVEL_META_KEYS == set()
    assert hint not in json.dumps(action, ensure_ascii=False)
    user_ctx = (await session.execute(
        select(AIMessage.context).where(
            AIMessage.conversation_id == conv_id, AIMessage.role == "user",
        )
    )).scalar_one_or_none()
    assert user_ctx is None or hint not in json.dumps(
        user_ctx, ensure_ascii=False), "hint 不得写入消息 context"


# ---------------------------------------------------------------------------
# 裁决 8：边界字段有界归一，不写第二份变量名合法性判据
# ---------------------------------------------------------------------------


async def test_c8_card_bounds_sample_rows_and_suggestions(session, monkeypatch):
    """20 行上限、递归字符串 ≤500、建议 ≤3 条、非法变量名仍保留、坏结构项丢弃。"""
    long_text = "L" * 700
    raw_rows = [
        {"id": i, "text": f"row-{i}-" + long_text,
         "nested": {"deep": ["v" * 600, {"k": "K" * 600}]}}
        for i in range(25)
    ]
    raw_suggestions = [
        {"var": "good", "path": "$.rows[0].id"},
        {"var": "  名称无效 !!  ", "path": "  $.rows[0].bad  "},
        {"var": "格式无效", "path": "not-a-jsonpath"},
        {"var": "x" * 700, "path": "p" * 700},
        {"var": "fourth-but-valid", "path": "$.rows[0].fourth"},
        {"var": "", "path": "$.rows[0].empty"},
        "not-a-dict",
        {"var": 7, "path": "$.rows[0].num"},
        {"var": "missing-path"},
    ]
    calls = _fake_generate_sql(
        monkeypatch, sample_rows=raw_rows, capture_suggestions=raw_suggestions,
        row_count="25", attempts="3",
    )
    u, proj, api, ex, ds, op = await _seed(session, "c8psbounds")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=_bank_page(proj, ds))
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    rows = a["sample_rows"]
    assert len(rows) == 20, "样本行最多 20"
    assert rows[0]["text"] == ("row-0-" + long_text)[:500]
    assert rows[0]["nested"]["deep"][0] == "v" * 500
    assert rows[0]["nested"]["deep"][1]["k"] == "K" * 500
    assert rows[19]["id"] == 19, "按源顺序截断，重复同一行不能假绿"
    suggestions = a["capture_suggestions"]
    assert len(suggestions) == 3, "建议最多 3 条（结构归一后按源顺序）"
    assert suggestions[0] == {"var": "good", "path": "$.rows[0].id"}
    assert suggestions[1] == {
        "var": "名称无效 !!", "path": "$.rows[0].bad",
    }, "trim 后保留非法变量名，合法性标注由前端单一负责"
    assert suggestions[2] == {
        "var": "格式无效", "path": "not-a-jsonpath",
    }, "不按 $.rows 前缀筛掉格式无效行"
    assert a["row_count"] == 25 and type(a["row_count"]) is int
    assert a["attempts"] == 3 and type(a["attempts"]) is int
    assert calls["n"] == 1
    # 卡片随 meta.action 落库；驱动的非 JSON 原生值必须可序列化。
    assert json.dumps(a, ensure_ascii=False)


async def test_c8_sample_rows_non_json_values_are_stringified(
    session, monkeypatch,
):
    """边界：Decimal/datetime/bytes 递归压成有界字符串，不让落库 500。"""
    from datetime import datetime
    from decimal import Decimal

    calls = _fake_generate_sql(monkeypatch, sample_rows=[{
        "amount": Decimal("1.25"), "when": datetime(2026, 1, 2, 3, 4, 5),
        "blob": b"x" * 600, "ok": True, "n": 7, "nil": None,
    }])
    u, proj, api, ex, ds, op = await _seed(session, "c8psnative")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=_bank_page(proj, ds))
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    row = a["sample_rows"][0]
    assert row["amount"] == "1.25"
    assert row["when"] == "2026-01-02 03:04:05"
    assert row["blob"] == str(b"x" * 600)[:500]
    assert row["ok"] is True and row["n"] == 7 and row["nil"] is None
    assert json.dumps(a, ensure_ascii=False)
    assert calls["n"] == 1


@pytest.mark.parametrize(
    ("fn", "value", "expected"),
    [
        (lambda value: runner_mod._bounded_sample_rows(value), None, []),
        (lambda value: runner_mod._bounded_sample_rows(value), "not-a-list", []),
        (lambda value: runner_mod._bounded_sample_rows(value),
         [{"a": None}], [{"a": None}]),
        (lambda value: runner_mod._bounded_capture_suggestions(value), None, []),
        (lambda value: runner_mod._bounded_capture_suggestions(value),
         "not-a-list", []),
        (lambda value: runner_mod._bounded_capture_suggestions(value),
         [{"var": "  ", "path": "$.x"}], []),
        (lambda value: runner_mod._card_int(value), None, 0),
        (lambda value: runner_mod._card_int(value), "bad", 0),
        (lambda value: runner_mod._card_int(value), "-2", -2),
        (lambda value: runner_mod._card_int(value), 3.9, 3),
    ],
)
def test_c8_bound_helpers_tolerate_bad_shapes(fn, value, expected):
    """纯函数兜底：坏形态不炸卡；异常字符串归一成 0。"""
    assert fn(value) == expected


# ---------------------------------------------------------------------------
# 生成失败与权限门
# ---------------------------------------------------------------------------


async def test_c8_form_mode_generation_failure_accounts_and_falls_back(
    session, monkeypatch,
):
    """generate_sql 抛异常：失败关闭回落手册且带 failure（审计 I-5 同口径）。"""
    async def boom(*args, **kw):
        raise RuntimeError("模型链路故障")

    monkeypatch.setattr(ai_assist_mod, "generate_sql", boom)
    u, proj, api, ex, ds, op = await _seed(session, "c8psfail")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=_bank_page(proj, ds))
    assert turn.action is None
    assert turn.notice is not None, "模型调过但失败要给降级说明"


@pytest.mark.parametrize("case", [
    ("badtype", {"project_id": "1"}),
    ("missing", {"project_id": None}),
    ("foreign", {"project_id": 999999}),
])
async def test_c8_form_mode_bad_page_project_id_fails_closed(
    session, monkeypatch, case,
):
    """坏页面 project_id（坏类型/缺失/他人项目）不回落到 ctx 的项目。"""
    tag, override = case
    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, f"c8psproj{tag}")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    page = _bank_page(proj, ds, **override)
    turn = await _run(session, u, conv, "生成 SQL 查最近订单", proj,
                      page_state=page)
    assert turn.action is None, f"{tag} 必须失败关闭"
    assert calls["n"] == 0


async def test_c8_form_mode_requires_write_permission(session, monkeypatch):
    """viewer 成员：can_write_project 拒绝生成（不签 grant 不等于绕过写门）。"""
    from app.models.project import ProjectMember

    calls = _fake_generate_sql(monkeypatch)
    u, proj, api, ex, ds, op = await _seed(session, "c8psviewer")
    viewer = User(username="c8psviewerm", password_hash="x")
    session.add(viewer)
    await session.commit()
    await session.refresh(viewer)
    session.add(ProjectMember(project_id=proj.id, user_id=viewer.id, role="viewer"))
    await session.commit()
    conv = await create_global_conversation(
        session, user_id=viewer.id, title="t")
    turn = await _run(session, viewer, conv, "生成 SQL 查最近订单", proj,
                      page_state=_bank_page(proj, ds))
    assert turn.action is None
    assert calls["n"] == 0


# ---------------------------------------------------------------------------
# T2 fix round 2：请求级载荷异常泄漏 + 坏诊断值逃逸 500
# ---------------------------------------------------------------------------


class _BadInt:
    """自定义 __int__ 抛非 int() 常规异常，模拟驱动/模型的坏诊断值。"""

    def __int__(self):
        raise RuntimeError("bad int")

    def __repr__(self):
        return "<BadInt>"


def _sample_container_depth(value: Any) -> int:
    """只用于已收敛卡片：量 dict/list 的最大嵌套层数。"""
    if isinstance(value, dict):
        return 1 + max((_sample_container_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_sample_container_depth(v) for v in value), default=0)
    return 0


async def test_c8_form_mode_failure_does_not_leak_request_payload_to_log_or_meta(
    session, ai_env, monkeypatch, caplog,
):
    """真跑回合：表单模式异常原文、hint、current_sql 都不进日志/notice/meta。"""
    hint = "T5FIX2_HINT_MARKER 最近 7 天订单"
    sql_text = "SELECT 'T5FIX2_SQL_MARKER' FROM orders"
    hint_marker = "T5FIX2_HINT_MARKER"
    sql_marker = "T5FIX2_SQL_MARKER"
    raw_exc = f"生成链路失败 {hint} {sql_text}"

    async def boom(*_args, **_kw):
        raise RuntimeError(raw_exc)

    async def fake_call(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(ai_assist_mod, "generate_sql", boom)
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    u, proj, api, ex, ds, op = await _seed(session, "c8psfixf01")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    conv_id = conv.id
    page = _bank_page(proj, ds, current_sql=sql_text)
    with caplog.at_level(logging.WARNING, logger="app.services.ai_assistant.runner"):
        turn = await _run(
            session, u, conv, "生成 SQL 查最近订单", proj,
            page_state=page, hint=hint,
        )

    log = "\n".join(
        r.getMessage() for r in caplog.records
        if r.name == "app.services.ai_assistant.runner"
    )
    # 反向锚点：回落日志与 notice 都必须真实存在，避免 not-in 断言恒真。
    assert log, "生成失败必须留下回落日志"
    assert "C8 表单模式生成失败" in log, log
    assert "RuntimeError" in log, "日志只保留异常类型"
    assert turn.notice == FIXED_FORM_FAILURE_NOTICE, turn.notice
    assert turn.answer == "手册答案" and turn.action is None

    meta = await _persisted_meta(session, conv_id)
    assert meta.get("notice") == FIXED_FORM_FAILURE_NOTICE, meta
    meta_text = json.dumps(meta, ensure_ascii=False)
    assert FIXED_FORM_FAILURE_NOTICE in meta_text, "真实 meta 必须有 notice 锚点"
    for text in (log, turn.notice, meta_text):
        assert raw_exc not in text, text
        assert hint not in text and sql_text not in text, text
        assert hint_marker not in text and sql_marker not in text, text


@pytest.mark.parametrize("mode", ["return_error", "real_chain"])
async def test_c8_form_mode_all_failure_exits_use_fixed_notice_without_leaking(
    session, ai_env, monkeypatch, caplog, mode,
):
    """R32：抛异常 / 返回 error / 真解析失败三条出口都不回显请求级载荷。"""
    import uuid

    from app.services.ai_assistant.conversations import (
        create_global_conversation,
    )
    from tests.test_ai_assistant_c8_update import _seed

    hint = "R32_HINT_" + uuid.uuid4().hex[:8]
    sql_mark = "R32_SQL_" + uuid.uuid4().hex[:8]
    raw = f"生成失败 {hint} {sql_mark}"
    real_generate_sql = ai_assist_mod.generate_sql

    async def fake_schema(*_args, **_kw):
        return "table orders(id int)"

    async def bad_llm(_settings, messages):
        assert hint in messages[-1]["content"]
        assert sql_mark in messages[-1]["content"]
        return raw

    async def manual_answer(_settings, _messages):
        return "手册答案"

    async def bad_return(*_args, **_kw):
        return {"sql": "", "error": raw, "attempts": 1}

    monkeypatch.setattr(ai_assist_mod, "_fetch_schema_digest", fake_schema)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", bad_llm)
    if mode == "return_error":
        monkeypatch.setattr(ai_assist_mod, "generate_sql", bad_return)
    else:
        assert "async def generate_sql" in inspect.getsource(
            ai_assist_mod.generate_sql
        ), "真链路用例必须绑定仓库实现，不能继承前序桩"
        monkeypatch.setattr(ai_assist_mod, "generate_sql", real_generate_sql)
    monkeypatch.setattr(runner_mod, "_call_llm", manual_answer)
    u, proj, api, ex, ds, op = await _seed(
        session, "r32" + uuid.uuid4().hex[:8],
    )
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    with caplog.at_level(
        logging.WARNING, logger="app.services.ai_assistant.runner",
    ):
        turn = await _run(
            session, u, conv, "生成 SQL 查最近订单", proj,
            page_state=_bank_page(
                proj, ds, current_sql="SELECT " + sql_mark,
            ),
            hint=hint,
        )
    log = "\n".join(
        r.getMessage() for r in caplog.records
        if r.name == "app.services.ai_assistant.runner"
    )
    from app.log_safe import request_sensitive_tokens_active

    meta = await _persisted_meta(session, conv.id)
    meta_text = json.dumps(meta, ensure_ascii=False)
    assert not request_sensitive_tokens_active(), (
        "本轮请求级掩码不得泄漏到下一次请求"
    )
    assert turn.action is None and turn.answer == "手册答案"
    assert "C8 表单模式生成失败" in log, "失败必须留下固定回落日志"
    assert turn.notice == FIXED_FORM_FAILURE_NOTICE, turn.notice
    assert meta.get("notice") == FIXED_FORM_FAILURE_NOTICE, meta
    assert FIXED_FORM_FAILURE_NOTICE in meta_text, "真实 meta 必须带固定锚点"
    for label, value in (("notice", turn.notice), ("meta", meta_text),
                         ("runner_log", log)):
        assert hint not in value, (mode, label, value[:600])
        assert sql_mark not in value, (mode, label, value[:600])


async def test_c8_form_mode_failure_does_not_leak_request_payload_to_upstream_log(
    session, ai_env, monkeypatch, caplog,
):
    """真 generate_sql：模型回显 hint/current_sql 时全链路日志也不含原文。"""
    import uuid

    from app.services.ai_assistant.conversations import (
        create_global_conversation,
    )
    from tests.test_ai_assistant_c8_update import _seed

    hint = "R32_HINT_" + uuid.uuid4().hex[:8]
    sql_mark = "R32_SQL_" + uuid.uuid4().hex[:8]

    async def fake_schema(*_args, **_kw):
        return "table orders(id int)"

    llm_calls = {"n": 0}

    async def bad_llm(_settings, messages):
        llm_calls["n"] += 1
        assert hint in messages[-1]["content"]
        assert sql_mark in messages[-1]["content"]
        assert "[request-level-redacted]" not in messages[-1]["content"], (
            "首轮 prompt 应含请求级原文；回喂轮必须已掩码"
        )
        return "无法解析 " + hint + " " + sql_mark

    async def manual_answer(_settings, _messages):
        return "手册答案"

    monkeypatch.setattr(ai_assist_mod, "_fetch_schema_digest", fake_schema)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", bad_llm)
    assert "async def generate_sql" in inspect.getsource(
        ai_assist_mod.generate_sql
    ), "真链路用例必须绑定仓库实现，不能继承前序桩"
    monkeypatch.setattr(runner_mod, "_call_llm", manual_answer)
    u, proj, api, ex, ds, op = await _seed(
        session, "r32log" + uuid.uuid4().hex[:6],
    )
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    with caplog.at_level(logging.WARNING):
        turn = await _run(
            session, u, conv, "生成 SQL 查最近订单", proj,
            page_state=_bank_page(
                proj, ds, current_sql="SELECT " + sql_mark,
            ),
            hint=hint,
        )
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert llm_calls["n"] == 1, "首轮失败后必须立即停止，不把请求级原文回喂给模型"
    assert "AI SQL 回复无法解析" in log, "真链路日志锚点不能丢"
    assert hint not in log and sql_mark not in log, log[:1000]
    assert turn.notice == FIXED_FORM_FAILURE_NOTICE, turn.notice
    meta = await _persisted_meta(session, conv.id)
    assert meta.get("notice") == FIXED_FORM_FAILURE_NOTICE, meta


async def test_c8_generate_sql_error_masks_request_level_echo(
    session, ai_env, monkeypatch,
):
    """R32：generate_sql 返回给调用方的 error 也不得带页面缓冲区词元。"""
    import uuid

    from app.log_safe import (
        clear_request_sensitive_tokens, set_request_sensitive_tokens,
    )
    from tests.test_ai_assistant_c8_update import _seed

    hint = "R32_HINT_" + uuid.uuid4().hex[:8]
    sql_mark = "R32_SQL_" + uuid.uuid4().hex[:8]

    async def fake_schema(*_args, **_kw):
        return "table orders(id int)"

    async def bad_llm(_settings, messages):
        assert hint in messages[-1]["content"]
        assert sql_mark in messages[-1]["content"]
        return "无法解析 " + hint + " " + sql_mark

    monkeypatch.setattr(ai_assist_mod, "_fetch_schema_digest", fake_schema)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", bad_llm)
    u, proj, api, ex, ds, op = await _seed(
        session, "r32err" + uuid.uuid4().hex[:6],
    )
    set_request_sensitive_tokens([hint, sql_mark], tokenize=True)
    try:
        result = await ai_assist_mod.generate_sql(
            session, ds, intent=hint, user=u,
            current_sql="SELECT " + sql_mark,
            preferred_config_id=None, max_attempts=1,
        )
    finally:
        clear_request_sensitive_tokens()
    assert result["sql"] == ""
    assert result["error"] and "回复预览" in result["error"]
    assert "[request-level-redacted]" in result["error"]
    for marker in (hint, sql_mark):
        assert marker not in result["error"], result["error"]


async def test_c8_generate_sql_error_masks_upstream_echo(
    session, ai_env, monkeypatch,
):
    """R32：上游错误回显 hint/SQL 时，返回给调用方的 error 同样不得泄漏。"""
    import uuid

    from app.log_safe import (
        clear_request_sensitive_tokens, set_request_sensitive_tokens,
    )
    from tests.test_ai_assistant_c8_update import _seed

    hint = "R32_UPSTREAM_HINT_" + uuid.uuid4().hex[:8]
    sql_mark = "R32_UPSTREAM_SQL_" + uuid.uuid4().hex[:8]

    async def fake_schema(*_args, **_kw):
        return "table orders(id int)"

    async def upstream_echo(_settings, messages):
        raise ai_assist_mod.AIUpstreamError(
            503, f"上游回显 {hint} {sql_mark}",
        )

    monkeypatch.setattr(ai_assist_mod, "_fetch_schema_digest", fake_schema)
    monkeypatch.setattr(ai_assist_mod, "_call_llm", upstream_echo)
    u, proj, api, ex, ds, op = await _seed(
        session, "r32up" + uuid.uuid4().hex[:6],
    )
    set_request_sensitive_tokens([hint, sql_mark], tokenize=True)
    try:
        result = await ai_assist_mod.generate_sql(
            session, ds, intent=hint, user=u,
            current_sql="SELECT " + sql_mark,
            preferred_config_id=None, max_attempts=1,
        )
    finally:
        clear_request_sensitive_tokens()
    assert result["sql"] == ""
    assert "[request-level-redacted]" in result["error"], result["error"]
    for marker in (hint, sql_mark):
        assert marker not in result["error"], result["error"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT order_id FROM orders WHERE created_at > '2024-01-01'",
        "SELECT order_id FROM orders WHERE created_at > '2024-01-01' AND status = 'paid'",
    ],
)
def test_c8_form_mode_fenced_sql_success_preserves_sql(sql, caplog):
    """R33：请求级片段登记不得把合法 fenced SQL 兜底候选打码。"""
    import logging

    from app.log_safe import (
        clear_request_sensitive_tokens, set_request_sensitive_tokens,
    )

    current_sql = "SELECT order_id FROM orders WHERE created_at > '2024-01-01'"
    hint = "R33_HINT_abcdef"
    set_request_sensitive_tokens([current_sql, hint], tokenize=True)
    try:
        with caplog.at_level(logging.INFO, logger="app.services.ai_assist"):
            parsed = ai_assist_mod._extract_sql_payload(f"```sql\n{sql}\n```")
    finally:
        clear_request_sensitive_tokens()
    assert parsed["sql"] == sql
    assert "[request-level-redacted]" not in parsed["sql"]
    assert "order_id" in parsed["sql"] and "created_at" in parsed["sql"]
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "AI SQL 信封兜底 fallback 采用(not_json)" in log
    assert hint not in log
    assert "order_id" not in log, "日志出口仍须掩码，不能因成功路径回显原文"


def test_c8_bounded_sample_rows_converges_cycles_and_depth():
    """纯函数：自引用 dict/list 与超深嵌套不抛异常，且收敛成可 JSON 值。"""
    bounded = runner_mod._bounded_sample_rows(_self_referencing_sample_rows())
    assert len(bounded) == 1
    row = bounded[0]
    assert row["dict"]["self"] == "", "自引用 dict 必须在环处收敛"
    assert row["list"][1] == "", "自引用 list 必须在环处收敛"
    assert _sample_container_depth(row) <= 8, "递归深度必须有硬上限"
    leaf = row["deep"]
    while isinstance(leaf, dict) and "next" in leaf:
        leaf = leaf["next"]
    assert leaf == "", "超深路径必须用有界占位收敛"
    assert json.dumps(bounded, ensure_ascii=False)


def test_c8_card_int_tolerates_any_exception():
    """纯函数：坏 __int__ 的非标准异常也收敛成 0，不逃逸到卡片构造期。"""
    assert runner_mod._card_int(_BadInt()) == 0
    assert runner_mod._card_attempts(_BadInt()) == 0


async def test_c8_form_mode_self_referencing_sample_rows_are_safely_bounded(
    session, monkeypatch,
):
    """契约：出卡但已安全收敛；样本可随真实 AIMessage.meta.action JSON 落库。"""
    calls = _fake_generate_sql(
        monkeypatch, sample_rows=_self_referencing_sample_rows(),
    )
    u, proj, api, ex, ds, op = await _seed(session, "c8psfixcycle")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    conv_id = conv.id
    turn = await _run(
        session, u, conv, "生成 SQL 查最近订单", proj,
        page_state=_bank_page(proj, ds),
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    rows = a["sample_rows"]
    assert len(rows) == 1 and rows[0]["dict"]["self"] == ""
    assert rows[0]["list"][1] == ""
    assert _sample_container_depth(rows[0]) <= 8
    assert json.dumps(a, ensure_ascii=False)
    persisted = await _persisted_action(session, conv_id)
    assert persisted == a, "收敛后的卡片必须真实落库"
    assert json.dumps(persisted, ensure_ascii=False)
    assert calls["n"] == 1


async def test_c8_form_mode_bad_int_coerces_to_zero(session, monkeypatch):
    """端到端：row_count/attempts 的坏 __int__ 不炸卡，字段收敛成整数 0。"""
    calls = _fake_generate_sql(
        monkeypatch, row_count=_BadInt(), attempts=_BadInt(),
    )
    u, proj, api, ex, ds, op = await _seed(session, "c8psfixbadint")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    conv_id = conv.id
    turn = await _run(
        session, u, conv, "生成 SQL 查最近订单", proj,
        page_state=_bank_page(proj, ds),
    )
    a = turn.action
    assert a is not None and a["kind"] == "diff", a
    assert a["row_count"] == 0 and type(a["row_count"]) is int
    assert a["attempts"] == 0 and type(a["attempts"]) is int
    assert json.dumps(a, ensure_ascii=False)
    persisted = await _persisted_action(session, conv_id)
    assert persisted["row_count"] == 0 and persisted["attempts"] == 0
    assert calls["n"] == 1
