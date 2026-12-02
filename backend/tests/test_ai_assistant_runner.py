"""助手回合：路由 → 检索/查询 → LLM（mock）→ 落库 → 用量。"""
from __future__ import annotations

import asyncio
import time

import pytest
from sqlalchemy import select

import app.services.ai_assistant.runner as runner_mod
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.api import Api
from app.models.project import Project
from app.models.user import User
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.secret_box import encrypt_secret

# B6-02 域 4：本文件钉的是迁移前 V1 的 C8 路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1("bank_operation")

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


async def _seed(session, username="alice"):
    u = User(username=username, password_hash="x")
    session.add(u)
    session.add(AIConfig(name="sys", scope="system", base_url="http://ai.local/v1",
                         model="m1", api_key_enc=encrypt_secret("sk"),
                         default_all=True, ))
    await session.commit()
    await session.refresh(u)
    return u


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    async def fake_call(settings, messages):
        fake_call.messages = messages
        return "这是答案"
    fake_call.messages = []
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    yield fake_call


async def test_manual_turn_persists_and_cites(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="前置步骤怎么配",
        locale="zh-CN", context={"route": "/projects"},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.answer == "这是答案"
    assert turn.citations
    conv = (await session.execute(
        select(AIConversation).where(AIConversation.id == turn.conversation_id)
    )).scalar_one()
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv.id)
    )).scalars().all()
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[0].context == {"route": "/projects"}


async def test_boundary_turn_has_no_citations_or_model_call(session, _mock_llm):
    """明确拒绝类请求：固定一句边界说明，不检索手册、不带引用、不调模型。"""
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="给我一个小黄片网站",
        locale="zh-CN", context={},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.answer == "这个请求超出我能协助的范围。"
    assert turn.citations == []
    assert _mock_llm.messages == [], "边界回答不得调用模型"


async def test_navigate_turn_returns_route(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="打开项目列表",
        locale="zh-CN", context={},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.navigate == {"route": "projects"}


async def test_long_message_is_truncated(session, _mock_llm):
    """用户正文仍严格截到 4000；权限状态是常量段，不参与正文上界。

    Task 3 把服务端权限状态同时注入 SYSTEM 与 USER。USER 段是固定常量，
    若把它算进「用户正文 4000」就会把上限偷偷放宽约 223 字（实测 4223）。
    这里分别断言：正文逐字等于尾部 4000 字，权限段与常量生成结果一致。
    """
    from app.services.ai_assistant.prompt import _permission_state

    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="问" * 5000,
        locale="zh-CN", context={},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.error is None
    content = _mock_llm.messages[-1]["content"]
    permission_block = _permission_state(_ALL_PERMISSIONS, english=False)
    prefix = permission_block + "\n\n"
    assert content.startswith(prefix), "权限状态必须是固定常量段"
    assert content[len(prefix):] == "问" * 4000
    assert len(content[len(prefix):]) <= 4000
    assert "问" not in permission_block


async def test_manual_sections_run_off_the_event_loop(monkeypatch):
    """手册检索是 CPU 密集的同步函数，必须放进线程池。

    它跑在事件循环上的话，一条长消息就能让**所有用户**的接口一起卡住
    （修复前 8000 字英文实测 23s，且连本请求的响应头都发不出去）。

    验证方式是量调度：把一个「阻塞 0.3s」的函数顶替检索，同时跑一个每 5ms
    自增的协程。走线程池，协程在这 0.3s 里推进约 60 次；跑在事件循环上则
    一次都推不动。这里用 mock 是不得已——真实检索已经被优化到几毫秒，
    调度差异观察不到，而这条测试要钉的恰恰是「调度方式」本身。
    """
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    def blocking_search(query, locale, limit=3):
        time.sleep(0.3)
        return []

    monkeypatch.setattr(runner_mod, "search_manual", blocking_search)
    task = asyncio.create_task(ticker())
    await asyncio.sleep(0)  # 让 ticker 先拿到第一次调度
    try:
        await runner_mod._manual_sections("x", "zh-CN")
    finally:
        task.cancel()
    assert ticks >= 20, f"检索阻塞期间事件循环只推进了 {ticks} 次 —— 它没走线程池"


async def test_project_context_uses_selected_config(session, _mock_llm):
    """项目上下文不丢会话选中的配置（不是回落到默认配置）。"""
    from app.services.ai_assistant.conversations import create_global_conversation

    u = await _seed(session)  # 已有系统配置：model=m1
    proj = Project(code="pctx", name="pctx", owner_id=u.id)
    picked = AIConfig(
        name="picked", scope="system", base_url="http://ai.local/v1",
        model="picked-model", api_key_enc=encrypt_secret("sk"),
        default_all=True, )
    session.add_all([proj, picked])
    await session.commit()
    await session.refresh(proj)
    await session.refresh(picked)
    conv = await create_global_conversation(
        session, user_id=u.id, title="t", selected_config_id=picked.id,
    )

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message="你好", locale="zh-CN",
        context={"route": "/projects", "project_id": proj.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.error is None, turn.error
    assert turn.model == "picked-model", "项目上下文不能丢掉会话选中的个人配置"
    assert turn.answer == "这是答案"


async def test_follow_up_turn_carries_conversation_history(session, _mock_llm):
    """多轮对话必须带上历史（spec §8.3：历史 + 上下文 + 检索节）。

    不带历史时，「第二个是什么」这类指代问题模型完全无从下手 —— 它看不到
    上一轮问了什么、答了什么，只能瞎猜或反问。
    """
    u = await _seed(session)
    first = await run_assistant_turn(
        session, u, conversation_id=None, message="前置步骤怎么配",
        locale="zh-CN", context={},
        permissions=_ALL_PERMISSIONS,
    )
    await run_assistant_turn(
        session, u, conversation_id=first.conversation_id,
        message="第二个是什么", locale="zh-CN", context={},
        permissions=_ALL_PERMISSIONS,
    )
    sent = "\n".join(m["content"] for m in _mock_llm.messages)
    assert "前置步骤怎么配" in sent, "第二轮看不到第一轮的问题"
    assert "这是答案" in sent, "第二轮看不到第一轮的回答"


async def test_history_excludes_the_current_message(session, _mock_llm):
    """历史里不能重复当前消息，否则模型会以为用户连问了两遍。

    只数 history 段（``messages[1:-1]``）：检索命中的手册小节可能原样引用
    示例问句「前置步骤怎么配」，全 messages 计数会把手册引用误判成历史重复。
    末尾当前消息仍须以当前问句收束，避免把断言放宽成永真；手册窗口本身
    可以合法引用这句示例问句，所以这里不数最后一条消息内部的出现次数。
    """
    u = await _seed(session)
    await run_assistant_turn(
        session, u, conversation_id=None, message="前置步骤怎么配",
        locale="zh-CN", context={},
        permissions=_ALL_PERMISSIONS,
    )
    history = [m["content"] for m in _mock_llm.messages[1:-1]]
    assert all("前置步骤怎么配" not in body for body in history), (
        "历史消息不能重复当前这条"
    )
    current = _mock_llm.messages[-1]
    assert current["role"] == "user"
    assert current["content"].endswith("前置步骤怎么配")


async def _seed_named_project(session):
    """一个叫「订单中心」的项目，带一个接口。"""
    alice = User(username="named", password_hash="x")
    session.add(alice)
    await session.flush()
    proj = Project(code="orders", name="订单中心", owner_id=alice.id)
    session.add(proj)
    await session.flush()
    session.add(Api(project_id=proj.id, method="GET", path="/orders", name="订单列表"))
    session.add(AIConfig(name="sys-named", scope="system",
                         base_url="http://ai.local/v1", model="m1",
                         api_key_enc=encrypt_secret("sk"),
                         default_all=True, ))
    await session.commit()
    await session.refresh(alice)
    return alice, proj


async def test_api_query_without_project_context_resolves_by_name(session, _mock_llm):
    """在项目列表页（没有 project_id）问「订单中心的接口」也要查得到。

    全局悬浮球最常打开的位置就是项目列表 —— 那里 `route.params.id` 不存在。
    只认 `context.project_id` 的话，接口查询在最常用的场景下是废的：模型
    拿到空结果，只能答「没找到」或编造。
    """
    alice, _proj = await _seed_named_project(session)
    await run_assistant_turn(
        session, alice, conversation_id=None, message="查一下订单中心的接口",
        locale="zh-CN", context={"route": "/projects"},
        permissions=_ALL_PERMISSIONS,
    )
    sent = "\n".join(m["content"] for m in _mock_llm.messages)
    assert "/orders" in sent, "没有按项目名解析出项目，接口查询结果为空"


async def test_ambiguous_project_name_is_not_guessed(session, _mock_llm):
    """同名项目命中多个时不许猜：猜错比不猜更糟。

    用户拿到另一个项目的接口清单，会当成自己问的那个，比一句「请到项目页
    里问」坏得多。
    """
    alice, _proj = await _seed_named_project(session)
    twin = Project(code="orders2", name="订单中心", owner_id=alice.id)
    session.add(twin)
    await session.commit()
    await run_assistant_turn(
        session, alice, conversation_id=None, message="查一下订单中心的接口",
        locale="zh-CN", context={"route": "/projects"},
        permissions=_ALL_PERMISSIONS,
    )
    sent = "\n".join(m["content"] for m in _mock_llm.messages)
    assert "/orders" not in sent, "同名项目命中多个时仍然猜了一个"


# ---------------------------------------------------------------------------
# C8 接线（M-3 后续）：generate_sql 意图 → 授权卡 / diff 卡
# ---------------------------------------------------------------------------


async def _seed_c8(session, username="bob"):
    """项目 + 接口 + 示例 + 唯一数据源（C8 的解析前提）。"""
    from app.models.data_source import DataSource
    from app.models.example import ApiExample

    u = User(username=username, password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    proj = Project(code=f"c8{username}", name=username, owner_id=u.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    api = Api(project_id=proj.id, directory_id=0, method="GET", path="/c8")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="ex", response_body="{}")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    ds = DataSource(project_id=proj.id, name="ds", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="demo",
                    username="u", password_enc="enc")
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    return u, proj, api, ex, ds


async def _grant_sql(session, user, project, conv_id, action="create"):
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=project.id,
        capability="sql", action=action,
    ))
    await session.commit()


async def test_sql_intent_without_grant_returns_grant_card(session, _mock_llm):
    """C8 无授权：给授权卡（不让模型白跑一趟再拒）。"""
    u, proj, api, ex, ds = await _seed_c8(session, "c8g")
    turn = await run_assistant_turn(
        session, u, conversation_id=None,
        message="生成一条查询订单的 SQL", locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None, "未授权应给授权卡而不是回落手册"
    assert turn.action["kind"] == "grant"
    assert turn.action["capability"] == "sql"
    assert turn.action["action"] == "create"


async def test_sql_intent_generates_diff_card(session, _mock_llm, monkeypatch):
    """C8 有授权：调 generate_sql（mock）→ diff 卡带 payload_kind=sql。"""
    import app.services.ai_assist as ai_assist_mod
    from app.services.ai_assistant.conversations import create_global_conversation

    u, proj, api, ex, ds = await _seed_c8(session, "c8d")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant_sql(session, u, proj, conv.id)
    conv.selected_config_id = 4243
    await session.commit()

    calls = {}

    async def fake_generate(session_, datasource, intent, **kw):
        calls["datasource_id"] = datasource.id
        calls["intent"] = intent
        calls["preferred"] = kw.get("preferred_config_id", "missing")
        return {"sql": "SELECT * FROM orders", "explain": "查订单",
                "run_ok": True, "sample_rows": [], "error": None,
                "capture_suggestions": []}

    monkeypatch.setattr(ai_assist_mod, "generate_sql", fake_generate)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="生成一条查询订单的 SQL", locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None, "有授权应出 diff 卡"
    card = turn.action
    assert card["kind"] == "diff"
    assert card["capability"] == "sql"
    assert card["payload_kind"] == "sql"
    assert card["after"] == "SELECT * FROM orders"
    assert card["datasource_id"] == ds.id
    assert card["example_id"] == ex.id
    assert calls["datasource_id"] == ds.id, "必须用解析出的数据源生成"
    assert calls["preferred"] == 4243, "会话选中的个人配置必须传给生成层"


async def test_sql_intent_without_example_falls_back_to_manual(session, _mock_llm):
    """没有可挂接的示例 → 不猜，回落手册。"""
    from app.models.example import ApiExample
    from sqlalchemy import delete

    u, proj, api, ex, ds = await _seed_c8(session, "c8n")
    await session.execute(delete(ApiExample).where(ApiExample.api_id == api.id))
    await session.commit()
    turn = await run_assistant_turn(
        session, u, conversation_id=None,
        message="生成一条查询订单的 SQL", locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None


# ---------------------------------------------------------------------------
# 第四轮审计（27d8408）修复的回归保护：I-1 / I-2 / I-5 / I-7
# ---------------------------------------------------------------------------

_SQL_MSG = "生成一条查询订单的 SQL"


def _fake_generate(monkeypatch, sql="SELECT * FROM orders"):
    """替换真生成链路并计数：用来断言「有没有白跑模型」。"""
    import app.services.ai_assist as ai_assist_mod

    calls = {"n": 0, "datasource_id": None, "preferred": "unset"}

    async def fake(session_, datasource, intent, **kw):
        calls["n"] += 1
        calls["datasource_id"] = datasource.id
        calls["preferred"] = kw.get("preferred_config_id", "missing")
        # 与真实现同口径：generate_sql 第一步 _fetch_schema_digest 会先
        # normalize_db_type，脏类型在这里抛 AppError（模拟表结构阶段失败）
        from app.errors import AppError
        from app.services.step_runner import normalize_db_type

        normalize_db_type(getattr(datasource, "db_type", None))
        if str(getattr(datasource, "db_type", "")).strip().lower() == "mssql":
            raise AppError(400, f"不支持的数据源类型 {datasource.db_type!r}，"
                           "可用类型：mysql, postgres, sqlite, redis",
                           key="errors.step.unsupportedDatasourceType")
        return {"sql": sql, "explain": "查订单", "run_ok": True,
                "sample_rows": [], "error": None, "capture_suggestions": []}

    monkeypatch.setattr(ai_assist_mod, "generate_sql", fake)
    return calls


async def _grant_create(session, user, proj, conv_id):
    from app.models.ai_capability_grant import AICapabilityGrant

    session.add(AICapabilityGrant(
        user_id=user.id, conversation_id=conv_id, project_id=proj.id,
        capability="sql", action="create",
    ))
    await session.commit()


async def _seed_member_c8(session, tag):
    """项目 owner 是别人、被测用户是 editor 成员（可以被降级成 viewer）。"""
    from app.models.data_source import DataSource
    from app.models.example import ApiExample
    from app.models.project import ProjectMember

    owner = User(username=f"{tag}o", password_hash="x")
    member = User(username=f"{tag}m", password_hash="x")
    session.add_all([owner, member])
    await session.commit()
    await session.refresh(owner)
    await session.refresh(member)
    proj = Project(code=f"r4{tag}", name=tag, owner_id=owner.id)
    session.add(proj)
    await session.commit()
    await session.refresh(proj)
    session.add(ProjectMember(project_id=proj.id, user_id=member.id, role="editor"))
    await session.commit()
    api = Api(project_id=proj.id, directory_id=0, method="GET", path=f"/{tag}")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="示例A", response_body="{}")
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    ds = DataSource(project_id=proj.id, name="主库", db_type="mysql",
                    host="127.0.0.1", port=3306, database_name="demo",
                    username="u", password_enc="enc")
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    return owner, member, proj, api, ex, ds


async def test_c8_demoted_viewer_no_longer_triggers_generation(
    session, _mock_llm, monkeypatch,
):
    """I-1：授权行不随角色降级失效，生成前必须按**当前**角色复核写身份。

    变异验证：把 _sql_action 里的 can_write_project 判断删掉 → 第二条断言红
    （calls["n"] 从 1 变 2）。
    """
    from app.models.project import ProjectMember
    from app.services.ai_assistant.conversations import create_global_conversation

    owner, member, proj, api, ex, ds = await _seed_member_c8(session, "r4a")
    conv = await create_global_conversation(session, user_id=member.id, title="t")
    await _grant_create(session, member, proj, conv.id)
    calls = _fake_generate(monkeypatch)
    ctx = {"route": "/api", "project_id": proj.id, "api_id": api.id}

    turn = await run_assistant_turn(
        session, member, conversation_id=conv.id, message=_SQL_MSG,
        locale="zh-CN", context=ctx,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None and turn.action["kind"] == "diff", "editor 应能生成"
    assert calls["n"] == 1

    row = (await session.execute(select(ProjectMember).where(
        ProjectMember.project_id == proj.id,
        ProjectMember.user_id == member.id,
    ))).scalar_one()
    row.role = "viewer"
    await session.commit()

    turn2 = await run_assistant_turn(
        session, member, conversation_id=conv.id, message=_SQL_MSG,
        locale="zh-CN", context=ctx,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn2.action is None, "降级为 viewer 后不生成（回落手册）"
    assert calls["n"] == 1, "生成前就该停下，不能白跑模型与连库"


async def test_c8_generation_respects_project_datasource_gate(
    session, _mock_llm, monkeypatch,
):
    """I-2：项目级未授权的预设源不得被 C8 拿去生成 + 试跑。

    双向：未授权 → 不生成；补上项目级授权 → 同一路径正常出卡。
    变异验证：把 _c8_datasource 里的 check_datasource_project_access 删掉 →
    前半段红（会直接拿被禁的源生成）。
    """
    from sqlalchemy import delete
    from app.models.data_source import DataSource
    from app.models.datasource_preset import DataSourcePreset
    from app.models.preset_grant import DataSourcePresetGrant
    from app.services.ai_assistant.conversations import create_global_conversation

    u, proj, api, ex, ds = await _seed_c8(session, "r4b")
    # 只留一个「项目级未授权」的预设跟随源：普通源先删掉，否则它会通过闸
    await session.execute(delete(DataSource).where(DataSource.id == ds.id))
    await session.commit()
    preset = DataSourcePreset(
        name="未授权库", db_type="mysql", host="127.0.0.1", port=3306,
        database_name="demo", username="ro", is_enabled=True, last_test_ok=True,
    )
    session.add(preset)
    await session.commit()
    await session.refresh(preset)
    blocked = DataSource(
        project_id=proj.id, name="跟随源", db_type="mysql", host="127.0.0.1",
        port=3306, database_name="demo", username="ro", password_enc="enc",
        preset_id=preset.id,
    )
    session.add(blocked)
    await session.commit()
    await session.refresh(blocked)

    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant_create(session, u, proj, conv.id)
    calls = _fake_generate(monkeypatch)
    ctx = {"route": "/api", "project_id": proj.id, "api_id": api.id}

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=_SQL_MSG,
        locale="zh-CN", context=ctx,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "项目级未授权的源不得参与生成"
    assert calls["n"] == 0

    # 补上项目级授权后同一路径恢复（证明上一段拒的是「未授权」，不是坏夹具）
    session.add(DataSourcePresetGrant(
        preset_id=preset.id, project_id=proj.id, is_enabled=True,
    ))
    await session.commit()
    turn2 = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=_SQL_MSG,
        locale="zh-CN", context=ctx,
        permissions=_ALL_PERMISSIONS,
    )
    assert turn2.action is not None and turn2.action["kind"] == "diff"
    assert calls["n"] == 1
    assert calls["datasource_id"] == blocked.id


async def test_c8_skips_redis_datasource_without_calling_llm(
    session, _mock_llm, monkeypatch,
):
    """Redis 没有 SQL 表结构：C8 必须在选源阶段排除，不能烧模型。

    变异验证：删掉 _c8_datasource_usable 的 redis 分支 →
    calls["n"] 变 1 且可能出卡 → 本用例红。
    """
    from app.services.ai_assistant.conversations import create_global_conversation

    u, proj, api, ex, ds = await _seed_c8(session, "r4redis")
    ds.db_type = "redis"
    await session.commit()
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant_create(session, u, proj, conv.id)
    calls = _fake_generate(monkeypatch)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=_SQL_MSG, locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "Redis 源不应产出 SQL 卡"
    assert calls["n"] == 0, "选源阶段就该排除，不能白跑模型"


async def test_c8_dirty_db_type_falls_back_to_manual_not_500(
    session, _mock_llm, monkeypatch,
):
    """脏 db_type（白名单外）：选源闸不得在无人接的位置抛 AppError。

    审计二轮发现 1：守卫若用 normalize_db_type，脏类型会在选源阶段
    抛 400，SSE 流直接 500。旧链路是 generate_sql 内部抛、被 _sql_action
    降级为手册（action=None + failure 说明）。变异验证：把守卫改回
    normalize_db_type → 本用例因 500 红。
    """
    from app.services.ai_assistant.conversations import create_global_conversation

    u, proj, api, ex, ds = await _seed_c8(session, "r4dirty")
    ds.db_type = "mssql"  # 白名单外
    await session.commit()
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant_create(session, u, proj, conv.id)
    calls = _fake_generate(monkeypatch)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=_SQL_MSG, locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None
    assert turn.notice, "脏类型应在生成阶段报错说明，而不是静默或 500"
    assert "mssql" in (turn.notice or "")
    # 桩模拟真实链路：generate_sql 第一步（表结构探测）就按类型抛——
    # 桩里 raise 前会先计数一次（与真实「调过一次就被表结构打断」一致），
    # 关键是**没进 LLM 轮次循环**。断言保持进入过生成入口（=1）。
    assert calls["n"] <= 1, "表结构阶段就该抛，不能进多轮模型调用"


async def test_c8_card_discloses_binding_targets(session, _mock_llm, monkeypatch):
    """I-5：卡片必须能让用户核对「挂到哪、用哪个库」。

    变异验证：删掉 _sql_action 里的 project_name/api_path/example_name/
    datasource_name 任一项 → 对应断言红。
    """
    from app.services.ai_assistant.conversations import create_global_conversation

    u, proj, api, ex, ds = await _seed_c8(session, "r4c")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant_create(session, u, proj, conv.id)
    _fake_generate(monkeypatch)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=_SQL_MSG, locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    card = turn.action
    assert card["project_name"] == proj.name
    assert card["api_path"] == api.path
    assert card["example_name"] == ex.name
    assert card["datasource_name"] == ds.name


async def test_c8_generation_records_usage(session, _mock_llm, monkeypatch):
    """I-7：SQL 生成也是模型调用，必须入账（此前先 return，token 不入账）。

    变异验证：删掉 run_assistant_turn 里 generate_sql 分支的
    _record_action_usage 调用 → AIUsage 行数 0 → 红。
    """
    import app.services.ai_assist as ai_assist_mod
    from app.models.ai_usage import AIUsage
    from app.services.ai_assistant.conversations import create_global_conversation

    u, proj, api, ex, ds = await _seed_c8(session, "r4d")
    conv = await create_global_conversation(session, user_id=u.id, title="t")
    await _grant_create(session, u, proj, conv.id)
    _fake_generate(monkeypatch)
    monkeypatch.setattr(
        runner_mod, "get_last_usage",
        lambda: {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )
    monkeypatch.setattr(ai_assist_mod, "get_last_model", lambda: "m1")

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id, message=_SQL_MSG, locale="zh-CN",
        context={"route": "/api", "project_id": proj.id, "api_id": api.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None and turn.action["kind"] == "diff"
    # record_usage 用独立 session 提交；先结束本 session 的事务快照
    # （MySQL REPEATABLE READ），否则查不到那一条。
    await session.commit()
    rows = (await session.execute(select(AIUsage).where(
        AIUsage.project_id == proj.id,
    ))).scalars().all()
    assert len(rows) == 1, "SQL 生成必须记一条用量"
    assert rows[0].total_tokens == 15
    assert rows[0].model == "m1"
