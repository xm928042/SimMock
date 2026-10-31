"""Task 7：写能力的确定性意图路由（C6 创建 / C7 删除 / C4 模板）。

设计裁定（Ruling）：写能力意图走**确定性规则**，与 C2 导航同构——规则命中
→ 动作卡片数据由后端构造（done 帧 action 字段），不调模型；命中不了回落
手册问答。模型不产 JSON 指令（Task 7 brief 第 1 条：消息渲染 action）。

提取器（_extract_project_form）：
- code：编码/code 关键词后的 token，或裸 token（[a-zA-Z0-9_-]{3,50} 且
  非关键词）；中文「编码叫 t7e2edemo」→ t7e2edemo。
- name：「」/『』/"" 引号名，或「名称叫/叫 X」的 X。
- 提不出的字段为 None → 上层给表单状态（缺什么问什么，不猜值，Task 5 口径）。
"""
from __future__ import annotations

from app.services.ai_assistant.capabilities import (
    extract_project_form,
    plan_capability,
)


# ---------------------------------------------------------------------------
# 意图路由
# ---------------------------------------------------------------------------


def test_create_project_intent_detected():
    """「创建项目」命中 create_project（优先于手册兜底）。"""
    plan = plan_capability("帮我创建一个项目，编码 t7e2edemo，名称「端到端验证项目」")
    assert plan.capability == "create_project"


def test_create_project_with_explicit_code_keyword():
    """「编码」关键词形态也命中。"""
    plan = plan_capability("新建项目，编码：t7x，名称：演示")
    assert plan.capability == "create_project"


def test_query_projects_still_wins_for_list_question():
    """查询意图不被创建规则吃掉：「有哪些项目」仍走 query_projects。"""
    plan = plan_capability("我有哪些项目")
    assert plan.capability == "query_projects"


def test_delete_intent_detected():
    """「删除」命中 delete_targets（C7）。"""
    plan = plan_capability("删除这个接口", {"project_id": 3})
    assert plan.capability == "delete_targets"


def test_delete_with_var_keyword():
    """删除变量/项目也命中。"""
    assert plan_capability("把 g1 这个变量删掉").capability == "delete_targets"
    assert plan_capability("删除项目 demo-99").capability == "delete_targets"


def test_template_intent_detected_with_api_context():
    """「生成响应模板」+ 上下文 api_id → generate_template。"""
    plan = plan_capability("帮我生成响应模板", {"api_id": 7})
    assert plan.capability == "generate_template"


def test_template_intent_without_context_falls_back():
    """无 api_id 上下文：回落手册（缺目标给候选，不猜——Task 3 口径）。"""
    plan = plan_capability("帮我生成响应模板")
    assert plan.capability == "manual_answer"


# ---------------------------------------------------------------------------
# 表单提取器
# ---------------------------------------------------------------------------


def test_extract_form_code_and_name():
    """编码 + 引号名称同时提取。"""
    form = extract_project_form("帮我创建一个项目，编码 t7e2edemo，名称「端到端验证项目」")
    assert form["code"] == "t7e2edemo"
    assert form["name"] == "端到端验证项目"


def test_extract_form_colon_style():
    """「编码：xxx 名称：xxx」冒号形态。"""
    form = extract_project_form("新建项目，编码：t7abc，名称：演示项目")
    assert form["code"] == "t7abc"
    assert form["name"] == "演示项目"


def test_extract_form_space_style():
    """「名称 X」（空格分隔）是自然写法，必须提取到 name。

    2026-11-01 实测回归：只认「名称：/名称叫」导致 name=None，
    确认卡显示「—」、apply 校验必失败（C6 主流程走不通）。
    """
    form = extract_project_form(
        "创建一个项目，编码 ai-accept-01，名称 AI验收项目，描述 验收用临时项目")
    assert form["code"] == "ai-accept-01"
    assert form["name"] == "AI验收项目"


def test_extract_form_missing_fields_are_none():
    """提不出 → None（上层表单状态，不猜值）。"""
    form = extract_project_form("创建一个项目")
    assert form["code"] is None
    assert form["name"] is None


def test_extract_form_quoted_name_only():
    """只有引号名：name 提到、code 为 None。"""
    form = extract_project_form("创建项目「我的演示」")
    assert form["name"] == "我的演示"
    assert form["code"] is None


def test_extract_form_code_not_confused_with_common_words():
    """普通英文词不是编码：编码关键词缺席时，code 只认「编码/code：token」形态
    或独立短 token——「项目」一词不产生误提取。"""
    form = extract_project_form("创建项目叫订单中心")
    # 「订单中心」是 name（叫 X 形态），code 为 None
    assert form["name"] == "订单中心"
    assert form["code"] is None


# ---------------------------------------------------------------------------
# C7 删除目标定位（Task 8 接线）：唯一匹配给 delete 卡，零/多个不猜
# ---------------------------------------------------------------------------


def test_extract_delete_keyword_strips_verb_and_object():
    """「删除变量 t7delvar」→ 关键词 t7delvar（剥掉动词与对象词）。"""
    from app.services.ai_assistant.capabilities import extract_delete_keyword

    assert extract_delete_keyword("删除变量 t7delvar") == "t7delvar"
    assert extract_delete_keyword("把 g1 这个变量删掉") == "g1"
    assert extract_delete_keyword("删除项目 demo-99") == "demo-99"
    assert extract_delete_keyword("删除这个接口") == ""


def test_delete_targets_zero_or_multi_match_never_guesses():
    """定位只认唯一匹配（D15 不猜）：零个/多个匹配都返回空（回手册）。"""
    from app.services.ai_assistant.capabilities import extract_delete_keyword

    # 「删除这个接口」关键词为空 → 上层无定位词 → 不给卡
    assert extract_delete_keyword("删除这个接口") == ""


def test_delete_plan_carries_object_type():
    """delete_targets 计划带对象类型（bank_variable/project/api），供定位收窄。"""
    plan = plan_capability("删除变量 t7delvar")
    assert plan.capability == "delete_targets"
    assert plan.args["object_type"] == "bank_variable"
    assert plan.args["keyword"] == "t7delvar"
    plan2 = plan_capability("删除项目 demo-99")
    assert plan2.args["object_type"] == "project"
    plan3 = plan_capability("删除接口 /users")
    assert plan3.args["object_type"] == "api"


# ---------------------------------------------------------------------------
# runner._delete_action：关键词定位 → delete 卡（Task 8 C7 接线，带 DB）
# ---------------------------------------------------------------------------


async def test_delete_action_unique_match_builds_card(session):
    """唯一匹配 → delete 卡带目标；前端拿它走 preview→签票→apply。"""
    from app.models.bank_variable import BankVariable
    from app.models.project import Project
    from app.models.user import User
    from app.models.ai_conversation import AIConversation
    from app.services.ai_assistant.runner import run_assistant_turn

    u = User(username="t7dela", password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="t7dela", name="t7dela", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(u)
    await session.refresh(p)
    v = BankVariable(project_id=p.id, api_id=None, name="delme",
                     value="1", scope="global", source="手动")
    session.add(v)
    await session.commit()
    conv = AIConversation(project_id=p.id, user_id=u.id, scope="global",
                          kind="assistant", title="t")
    session.add(conv)
    await session.commit()
    await session.refresh(conv)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="删除变量 delme", locale="zh-CN",
        context={"project_id": p.id},
    )
    assert turn.action is not None, "唯一匹配应给 delete 卡而非回落手册"
    assert turn.action["kind"] == "delete"
    assert turn.action["target_type"] == "bank_variable"
    assert turn.action["targets"] == [
        {"id": v.id, "type": "bank_variable", "name": "delme"},
    ]


async def test_delete_action_ambiguous_or_missing_falls_back(session):
    """零匹配/多匹配不猜（D15）：action 为 None 回手册，不执行任何删除。"""
    from app.models.bank_variable import BankVariable
    from app.models.project import Project
    from app.models.user import User
    from app.models.ai_conversation import AIConversation
    from app.services.ai_assistant.runner import run_assistant_turn

    u = User(username="t7delb", password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="t7delb", name="t7delb", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(u)
    await session.refresh(p)
    # 两个同名变量（不同 api 归属，绕开 uq project+api+name）→ 多匹配
    from app.models.api import Api as _Api

    api = _Api(project_id=p.id, directory_id=0, method="GET", path="/d")
    session.add(api)
    await session.flush()
    session.add_all([
        BankVariable(project_id=p.id, api_id=None, name="dup", value="1",
                     scope="global", source="手动"),
        BankVariable(project_id=p.id, api_id=api.id, name="dup", value="2",
                     scope="interface", source="手动"),
    ])
    await session.commit()
    conv = AIConversation(project_id=p.id, user_id=u.id, scope="global",
                          kind="assistant", title="t")
    session.add(conv)
    await session.commit()
    await session.refresh(conv)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="删除变量 dup", locale="zh-CN",
        context={"project_id": p.id},
    )
    assert turn.action is None, "多匹配不得给卡（不猜删哪个）"
    # 零匹配
    turn2 = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="删除变量 nosuch", locale="zh-CN",
        context={"project_id": p.id},
    )
    assert turn2.action is None, "零匹配也不得给卡"


async def test_delete_action_converges_to_visible_projects(session):
    """I-6：定位先收敛到用户可见/拥有的项目，不泄露他人资产存在性。

    修复前的两个面：
    - project 类型：select(Project).where(code==kw) 全库查——别人项目的
      id/name 被组装成 delete 卡渲染给攻击者（C-2 放行时还泄露结构）；
    - bank_variable/api：ctx.project_id 前端随手传未校验——传别人项目 id
      可探测「该项目里是否存在名为 X 的变量」（唯一命中出卡回显名称）。
    """
    from app.models.bank_variable import BankVariable
    from app.models.ai_conversation import AIConversation
    from app.models.project import Project
    from app.models.user import User
    from app.services.ai_assistant.runner import run_assistant_turn

    victim = User(username="t7i6victim", password_hash="x")
    session.add(victim)
    await session.commit()
    await session.refresh(victim)
    proj_v = Project(code="t7i6secret", name="机密项目", owner_id=victim.id)
    session.add(proj_v)
    await session.commit()
    await session.refresh(proj_v)
    v = BankVariable(project_id=proj_v.id, api_id=None, name="i6secretvar",
                     value="1", scope="global", source="手动")
    session.add(v)
    await session.commit()

    attacker = User(username="t7i6evil", password_hash="x")
    session.add(attacker)
    await session.commit()
    await session.refresh(attacker)
    proj_a = Project(code="t7i6evil", name="攻击者项目", owner_id=attacker.id)
    session.add(proj_a)
    await session.commit()
    await session.refresh(proj_a)
    conv = AIConversation(project_id=None, user_id=attacker.id,
                          scope="global", kind="assistant", title="t")
    session.add(conv)
    await session.commit()
    await session.refresh(conv)

    # 1) project 类型：别人项目 code 全库唯一 → 修复前出卡泄露 id/name
    turn = await run_assistant_turn(
        session, attacker, conversation_id=conv.id,
        message="删除项目 t7i6secret", locale="zh-CN", context={},
    )
    assert turn.action is None, (
        f"别人项目不得出 delete 卡，实际 {turn.action}")

    # 2) bank_variable：传别人 project_id → 不得探测到变量存在
    turn2 = await run_assistant_turn(
        session, attacker, conversation_id=conv.id,
        message="删除变量 i6secretvar", locale="zh-CN",
        context={"project_id": proj_v.id},
    )
    assert turn2.action is None, (
        f"传他人 project_id 不得探测到变量，实际 {turn2.action}")


async def test_delete_project_card_carries_target_project_id(session):
    """project 类型的 delete 卡回填目标项目 id 作 project_id。

    无项目上下文（全局页）说「删除项目 X」：定位不需要 project_id，但
    preview/apply 端点拿 payload.project_id 做 load_project_or_404 + owner
    校验——卡上不带 id，前端 project_id ?? 0 会打出 404 死路。
    """
    from app.models.ai_conversation import AIConversation
    from app.models.project import Project
    from app.models.user import User
    from app.services.ai_assistant.runner import run_assistant_turn

    u = User(username="t7i6proj", password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="t7i6proj", name="回填项目", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    conv = AIConversation(project_id=None, user_id=u.id, scope="global",
                          kind="assistant", title="t")
    session.add(conv)
    await session.commit()
    await session.refresh(conv)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="删除项目 t7i6proj", locale="zh-CN", context={},
    )
    assert turn.action is not None
    assert turn.action["project_id"] == p.id, (
        f"project 卡必须回填目标项目 id，实际 {turn.action['project_id']}")
    assert turn.action["targets"][0]["id"] == p.id
