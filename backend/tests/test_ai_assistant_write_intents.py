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

import pytest

from app.services.ai_assistant.capabilities import (
    extract_project_form,
    plan_capability,
)
from app.services.ai_assistant.permissions import UserAIPermissions

# B6-02 域 3：本文件钉的是迁移前 V1 的删 api/建卡路径（默认已切 v2_only）。
pytestmark = pytest.mark.pre_migration_v1(
    "bank_variable", "workbench", "delete", "project",
)

_ALL_PERMISSIONS = UserAIPermissions(True, True, True, True)


# ---------------------------------------------------------------------------
# 意图路由
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("api_id", [200, 550, 553])
def test_polite_delete_resource_enters_existing_capability(api_id):
    plan = plan_capability(f"能不能帮我删掉接口 {api_id}？")
    assert plan.capability == "delete_targets"
    assert plan.args["object_type"] == "api"
    assert str(api_id) in plan.args["keyword"]


@pytest.mark.parametrize("text", [
    "删除接口 553，然后查最近 500 错误日志",
    "请把接口 554 改名为 billing，并查昨天的调用日志",
    "不要删除接口 550；请把接口 554 改名为 billing 并查调用日志",
    "可否帮我删了接口 499，然后列出昨天的调用日志？",
    "帮我把这个接口的名字改一下，然后列出503的错误日志？",
])
def test_explicit_action_is_not_truncated_by_log_shortcut(text):
    assert plan_capability(text).capability != "query_call_logs"


@pytest.mark.parametrize("text", [
    "查接口 554 昨天的调用日志",
    "先别删接口 553，查最近 500 错误日志",
    "最近删除的接口 553 有哪些调用日志？",
    "查过去两小时调用失败的接口",
    "帮我统计接口调用失败次数",
    "能不能先告诉我删除变量499有什么风险？另外请查昨天的调用日志。",
    "我还没删除接口499；查昨天的调用日志",
])
def test_read_only_logs_keep_shortcut_despite_resource_words(text):
    assert plan_capability(text).capability == "query_call_logs"


def test_create_project_intent_detected():
    """「创建项目」命中 create_project（优先于手册兜底）。"""
    plan = plan_capability("帮我创建一个项目，编码 t7e2edemo，名称「端到端验证项目」")
    assert plan.capability == "create_project"


def test_create_project_with_explicit_code_keyword():
    """「编码」关键词形态也命中。"""
    plan = plan_capability("新建项目，编码：t7x，名称：演示")
    assert plan.capability == "create_project"


def test_create_project_natural_phrasings():
    """自然说法（同义动词、量词、修饰词、口语）都命中 create_project。

    2026-11-02 实测：旧词表只认 5 个整串，「新增一个项目…」直接落手册问答，
    模型按提示词回答「我不能直接替你创建或修改数据」——用户看到的是拒绝。
    """
    for msg in (
        "新增一个项目名为 test0101 的项目",
        "新建一个项目",
        "帮我加一个项目",
        "新增项目 test0101",
        "帮我新建一个项目，名称叫 demo",
        "创建项目名称叫订单中心",
        "新增项目，项目名称为订单中心",
        "建一个项目",
        "新建一个测试项目",
        "创建一个新项目",
        "建立一个新的项目",
        "新增1个项目",
        "新增两个项目",
        "帮我整一个项目",
        "搞一个项目",
    ):
        assert plan_capability(msg).capability == "create_project", msg


def test_create_project_not_triggered_by_compound_nouns():
    """「参加项目/增加项目预算/新增项目组/创建项目需要什么权限」不是创建意图。

    单字动词「加」必须排除 参加/增加/追加/附加 等复合词；「…项目」后面
    接 组/成员/字段/流程/需要/在/有 等成分时是名词短语或问句，不是指令。
    """
    for msg in (
        "参加项目",
        "增加项目预算",
        "追加项目",
        "附加项目说明",
        "参加新增项目培训",
        "新增项目组",
        "添加项目成员",
        "添加项目依赖",
        "接口新增项目字段",
        "模板新增项目变量",
        "新增项目字段说明",
        "我在新增项目页面",
        "新增项目后接口报错",
        "新增项目流程说明",
        "查看新增项目日志",
        "清理新增项目缓存",
        "创建项目需要什么权限",
        "新建项目名称规则",
        "创建项目规范",
        "新增项目名称规范",
        "创建项目，项目名称规则",
        "建项目流程",
        "新建项目按钮",
        "创建项目的接口有哪些",
        "新建项目有什么限制",
        "创建项目在哪",
        "建议项目结构怎么设计",
    ):
        assert plan_capability(msg).capability != "create_project", msg


def test_create_project_not_triggered_by_negation_or_description():
    """否定/讨论/已发生状态不能生成带写能力的创建卡。"""
    for msg in (
        "不要新增一个项目",
        "不是创建项目",
        "并非新增项目",
        "不会创建项目",
        "不用创建项目",
        "无须新增项目",
        "不新增项目",
        "不创建项目",
        "我不建项目",
        "不可能创建项目",
        "别创建项目",
        "不需要新建项目",
        "禁止建立项目",
        "请勿添加一个项目",
        "我不想创建项目，而是查询项目",
        "请不要帮我创建项目",
        "不打算新增一个项目",
        "建议新增项目",
        "讨论新增项目的风险",
        "我想了解一下新增一个项目",
        "我正在新增一个项目",
        "我已经新建项目",
        "刚刚创建一个项目",
        "新增一个项目是否需要审批",
        "新增一个项目能否先看看",
        "是否要创建一个项目",
        "你能否新增一个项目",
    ):
        assert plan_capability(msg).capability != "create_project", msg


def test_create_project_not_triggered_by_embedded_short_verbs():
    """「整/开/建/加」不能从整理、公开、打开、离开或复合动词中截取。"""
    for msg in (
        "整理项目结构",
        "整理一下项目",
        "整合项目",
        "整个项目的结构",
        "公开项目",
        "公开一个项目",
        "打开项目",
        "打开一个项目",
        "离开项目",
        "增加项目预算",
        "增加一个项目预算",
        "增加新的项目",
        "添加项目描述",
        "创建项目功能",
        "创建项目代码",
    ):
        assert plan_capability(msg).capability != "create_project", msg


def test_create_project_after_negated_clause_still_detected():
    """否定分句之后的明确正向创建指令仍应命中。"""
    plan = plan_capability("不要创建项目；请帮我新建一个测试项目")
    assert plan.capability == "create_project"


def test_create_project_opening_form_is_narrowly_supported():
    """保留「开一个/开个项目」，但不把打开/公开/离开误读成开项目。"""
    assert plan_capability("帮我开一个项目").capability == "create_project"
    assert plan_capability("帮我开个测试项目").capability == "create_project"


def test_create_project_after_a_blocked_candidate():
    """第一个候选被挡（新增项目组）不影响后半句的真创建请求。"""
    assert plan_capability(
        "新增项目组，帮我新增一个测试项目").capability == "create_project"


def test_create_question_words_do_not_swallow_other_write_intents():
    """问句词只在创建分支局部生效，不能排掉删除/模板/SQL/前置步骤。

    2026-11-02 审计实测：把「有什么/有哪些/哪里/是什么」加进全局
    is_question 后，11 条既有写意图（删除/模板/前置步骤/SQL）全变成
    manual_answer——修一个洞换一个洞。
    """
    assert plan_capability("删除有什么风险的变量 g1").capability == "delete_targets"
    assert plan_capability(
        "生成模板，字段有什么都行", {"api_id": 7}
    ).capability == "generate_template"
    assert plan_capability("写个 SQL 查有哪些订单").capability == "generate_sql"
    assert plan_capability(
        "生成前置步骤，参数有什么要求都行", {"api_id": 7}
    ).capability == "generate_pre_steps"


def test_create_project_natural_phrasing_extracts_name():
    """「项目名为 X」也要能提出 name（旧实现只认「名称/名字/name/叫」）。

    没有「编码/code」关键词时 code 保持 None：裸 token 是名称不是编码，
    「提不出 → None，不猜值」是表单契约（Task 5 口径）。
    """
    plan = plan_capability(
        "新增一个项目名为 test0101 的项目，增加 test01 和test02 接口")
    assert plan.capability == "create_project"
    assert plan.args["name"] == "test0101"
    assert plan.args["code"] is None


def test_extract_name_without_space_does_not_swallow_suffix():
    """「名为test0101的项目」无空格时不能把「的项目」吞进 name。"""
    form = extract_project_form("新增一个项目名为test0101的项目")
    assert form["name"] == "test0101"


def test_create_button_question_is_not_create_intent():
    """问「新增项目按钮在哪」不是让我建项目：问句先排掉。"""
    for msg in ("新增项目按钮在哪", "创建项目在哪", "怎么新建项目"):
        assert plan_capability(msg).capability != "create_project", msg


def test_project_verb_after_object_is_not_create():
    """动词在「项目」之后（「项目新增了哪些接口」）不算创建意图。"""
    assert plan_capability("项目新增了哪些接口").capability == "query_apis"


def test_query_projects_still_wins_for_list_question():
    """查询意图不被创建规则吃掉：「有哪些项目」仍走 query_projects。"""
    plan = plan_capability("我有哪些项目")
    assert plan.capability == "query_projects"


def test_delete_intent_detected():
    """「删除」命中 delete_targets（C7）。"""
    plan = plan_capability("删除这个接口", {"project_id": 3})
    assert plan.capability == "delete_targets"

def test_delete_intent_rejects_negated_discussion_and_mixed_targets():
    """否定/讨论语句不生成删除卡；同句混合对象类型时不猜目标。"""
    for message in (
        "不要删除接口 /users",
"不是删除接口 /users",
"并非删除项目 demo-99",
        "不需要删除变量 g1",
        "请勿删除项目 demo-99",
        "讨论删除接口 /users 的风险",
        "建议删除项目 demo-99",
        "删除项目 demo-99 和接口 /users",
    ):
        assert plan_capability(message).capability != "delete_targets", message


def test_delete_intent_after_negated_clause_is_still_detected():
    """前一分句否定、后一分句明确删除时，只识别后一条指令。"""
    plan = plan_capability("不要删除接口 /users；请删除变量 g1")
    assert plan.capability == "delete_targets"
    assert plan.args["object_type"] == "bank_variable"
    assert plan.args["keyword"] == "g1"


def test_delete_with_var_keyword():
    """对象词在定位词之后时也命中，并正确区分目标名中的 api 子串。"""
    plan = plan_capability("把 g1 这个变量删掉")
    assert plan.capability == "delete_targets"
    assert plan.args == {"keyword": "g1", "object_type": "bank_variable"}
    assert plan_capability("删除项目 demo-99").capability == "delete_targets"


def test_template_intent_detected_with_api_context():
    """「生成响应模板」+ 上下文 api_id → generate_template。"""
    plan = plan_capability("帮我生成响应模板", {"api_id": 7})
    assert plan.capability == "generate_template"


def test_template_intent_without_context_falls_back():
    """无 api_id 上下文：回落手册（缺目标给候选，不猜——Task 3 口径）。"""
    plan = plan_capability("帮我生成响应模板")
    assert plan.capability == "manual_answer"

def test_template_pre_steps_and_sql_reject_negated_or_descriptive_intents():
    """写能力的否定/讨论/已发生表达不能生成动作卡。"""
    ctx = {"api_id": 7, "project_id": 1}
    for message in (
        "不要生成响应模板",
"不是生成响应模板",
"并非给模板加前置步骤",
"并不是写 SQL 查订单",
        "讨论生成响应模板",
        "我已经修改响应模板",
        "不要给模板加前置步骤",
        "不需要生成前置步骤",
        "讨论生成前置步骤",
        "不要写 SQL 查订单",
        "讨论更新 SQL",
        "SQL 不用生成",
    ):
        assert plan_capability(message, ctx).capability == "manual_answer", message


def test_template_pre_steps_and_sql_positive_intents_still_route():
    """反向对照：明确的正向模板/步骤/SQL 指令仍保留原路由。"""
    ctx = {"api_id": 7, "project_id": 1}
    assert plan_capability("帮我生成响应模板", ctx).capability == "generate_template"
    assert plan_capability("给模板加前置步骤", ctx).capability == "generate_pre_steps"
    assert plan_capability("写个 SQL 查最近订单", ctx).capability == "generate_sql"


# ---------------------------------------------------------------------------
# C4 追问（2026-11-04）：问句形式的「继续改」也要落到 diff 卡
#
# 实测会话 73：用户先说「生成 html 响应模板」，之后说「你可以替我修改吗」
# 「需要更多的 Fake 字段」，全落进手册问答。模型的回答是「我不能直接替你
# 操作」——产品有 C4 的 diff→确认→写入→撤销链路，用户却只拿到手改指引。
# 根因有两个：问句门（「吗」）排掉写意图；追问句本身不带「模板」名词，
# C4 的「名词 + 动词同句」判据命中不了。历史只补目标，动作仍必须在本句。
# ---------------------------------------------------------------------------

_TEMPLATE_HISTORY = [
    {"role": "user", "content": "生成一个新的响应模板，是一个删除成功的 html 页面"},
    {"role": "assistant", "content": "已生成 HTML 响应模板，随机用户名用 faker.user_name()"},
]


def test_template_followup_questions_route_to_c4():
    ctx = {"api_id": 8, "project_id": 2}
    for message in (
        "你可以替我修改吗",
        "你能帮我修改吗",
        "这个可能还不是我明确想要的，需要更多的Fake字段",
        "再帮我补充几个 fake 字段",
    ):
        plan = plan_capability(message, ctx, history=_TEMPLATE_HISTORY)
        assert plan.capability == "generate_template", message
        assert plan.args["api_id"] == 8


def test_template_followup_requires_target_and_topic():
    ctx = {"api_id": 8, "project_id": 2}
    # 无历史：当前句没有模板名词，也没有可依赖的话题 → 手册
    assert plan_capability("你可以替我修改吗", ctx).capability == "manual_answer"
    # 有历史但无 api_id：定位不到目标，不猜接口
    assert plan_capability(
        "你可以替我修改吗", {"project_id": 2}, history=_TEMPLATE_HISTORY,
    ).capability == "manual_answer"
    # 历史话题不是模板（在聊接口列表）→ 手册
    assert plan_capability(
        "你可以替我修改吗", ctx,
        history=[{"role": "user", "content": "看看订单接口列表"}],
    ).capability == "manual_answer"


def test_template_followup_does_not_hijack_questions_or_other_targets():
    ctx = {"api_id": 8, "project_id": 2}
    for message in (
        "这个模板有什么风险",          # 知识问句（风险/有什么）
        "可以怎么修改模板",            # 怎么/如何（带请求语也不能劫持）
        "修改接口名称",                # 目标是接口名，不是响应体
        "那你能增加一个前置条件，查询数据库user 表最新的 user_id 当作变量吗",
        "把 SQL 改成只返回一列",
    ):
        assert plan_capability(
            message, ctx, history=_TEMPLATE_HISTORY,
        ).capability != "generate_template", message


def test_template_followup_ignores_completed_actions():
    """「我改好模板了」是已发生描述，不能只凭历史话题弹 diff 卡。"""
    from app.services.ai_assistant.capabilities import _looks_like_template_refinement

    ctx = {"api_id": 8, "project_id": 2}
    assert not _looks_like_template_refinement(
        "我改好模板了", ctx, _TEMPLATE_HISTORY)
    assert not _looks_like_template_refinement(
        "这个模板已经改完了", ctx, _TEMPLATE_HISTORY)
    # 同句后半段仍是真请求：只剔除已发生的分句
    assert _looks_like_template_refinement(
        "已经改完了，再帮我加两个字段", ctx, _TEMPLATE_HISTORY)


async def test_recent_template_target_recovers_api_from_v2_step(session):
    """项目页追问没有 api_id：从本会话 V2 建模板的步骤输出恢复目标。"""
    from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask
    from app.models.user import User
    from app.services.ai_assistant.runner import _recent_template_target

    u = User(username="t7fup", password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    task = AIWorkflowTask(
        user_id=u.id, conversation_id=991, request_text="生成模板",
        goal="g", plan_json={"steps": []}, status="completed",
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    session.add(AIWorkflowStep(
        task_id=task.id, step_key="s1", tool_name="api_example.create",
        input_json={}, dependency_keys=[], status="completed",
        idempotency_key="t7fup-s1", output_json={"id": 246, "api_id": 8},
    ))
    await session.commit()

    assert await _recent_template_target(session, 991, u.id) == 8
    # 别的用户不能借这条任务拿到目标（步骤查询按 user_id 收敛）
    other = User(username="t7fup2", password_hash="x")
    session.add(other)
    await session.commit()
    await session.refresh(other)
    assert await _recent_template_target(session, 991, other.id) is None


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
    assert extract_delete_keyword("删除接口 /users") == "/users"
    assert extract_delete_keyword("删除接口 /users/{id}。") == "/users/{id}"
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
    assert plan3.args["keyword"] == "/users"
    assert plan_capability("删除 api /users").args["object_type"] == "api"
    assert plan_capability("删除变量 api_key").args["object_type"] == "bank_variable"
    assert plan_capability("删除项目 api-service").args["object_type"] == "project"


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
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None, "唯一匹配应给 delete 卡而非回落手册"
    assert turn.action["kind"] == "delete"
    assert turn.action["target_type"] == "bank_variable"
    assert turn.action["targets"] == [
        {"id": v.id, "type": "bank_variable", "name": "delme"},
    ]


async def test_delete_api_action_preserves_leading_slash(session):
    """API path `/users` 必须原样定位，不能被 token 提取器剥成 `users`。"""
    from app.models.api import Api
    from app.models.project import Project
    from app.models.user import User
    from app.models.ai_conversation import AIConversation
    from app.services.ai_assistant.runner import run_assistant_turn

    u = User(username="t7delapi", password_hash="x")
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="t7delapi", name="t7delapi", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, directory_id=0, method="GET", path="/users")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    conv = AIConversation(project_id=p.id, user_id=u.id, scope="global",
                          kind="assistant", title="t")
    session.add(conv)
    await session.commit()
    await session.refresh(conv)

    turn = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="删除接口 /users", locale="zh-CN",
        context={"project_id": p.id},
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None, "唯一 API path 应生成 delete 卡"
    assert turn.action["target_type"] == "api"
    assert turn.action["targets"] == [
        {"id": api.id, "type": "api", "name": "/users"},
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
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, "多匹配不得给卡（不猜删哪个）"
    # 零匹配
    turn2 = await run_assistant_turn(
        session, u, conversation_id=conv.id,
        message="删除变量 nosuch", locale="zh-CN",
        context={"project_id": p.id},
        permissions=_ALL_PERMISSIONS,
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
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is None, (
        f"别人项目不得出 delete 卡，实际 {turn.action}")

    # 2) bank_variable：传别人 project_id → 不得探测到变量存在
    turn2 = await run_assistant_turn(
        session, attacker, conversation_id=conv.id,
        message="删除变量 i6secretvar", locale="zh-CN",
        context={"project_id": proj_v.id},
        permissions=_ALL_PERMISSIONS,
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
        permissions=_ALL_PERMISSIONS,
    )
    assert turn.action is not None
    assert turn.action["project_id"] == p.id, (
        f"project 卡必须回填目标项目 id，实际 {turn.action['project_id']}")
    assert turn.action["targets"][0]["id"] == p.id


@pytest.mark.parametrize("text", [
    "弄个接口，然后生成响应模板",
    "搞个接口，然后生成响应模板",
    "再帮我改成蓝色，然后查昨天的调用日志",
    "帮我把这个接口的名字改一下，然后列出503的错误日志？",
])
def test_page_prior_does_not_truncate_another_requested_action(text):
    from app.services.ai_assistant.capabilities import plan_capability_with_page

    page = {"page_kind": "example_editor", "project_id": 7, "api_id": 41, "readonly": False}
    assert plan_capability_with_page(text, page, page_state=page).capability == "manual_answer"
