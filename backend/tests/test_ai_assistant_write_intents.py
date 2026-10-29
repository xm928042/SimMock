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
