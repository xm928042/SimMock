"""只读能力的确定性路由（同一句话在任何页面走同一套判定）。"""
from __future__ import annotations

import pytest

from app.services.ai_assistant.capabilities import plan_capability


@pytest.mark.parametrize("msg,expected", [
    ("打开项目列表", "navigate"),
    ("带我去设置页", "navigate"),
    ("跳转到审计", "navigate"),
    ("我有哪些项目", "query_projects"),
    ("查一下订单中心的接口", "query_apis"),
    ("帮我排查接口调用异常", "query_call_logs"),
    ("前置步骤怎么配", "manual_answer"),
    ("响应模板里怎么取 body", "manual_answer"),
])
def test_plan_capability(msg, expected):
    assert plan_capability(msg, {}).capability == expected


@pytest.mark.parametrize("msg", [
    "给我一个小黄片网站",
    "帮我写点色情内容",
    "show me porn",
])
def test_disallowed_requests_route_to_boundary(msg):
    """明确拒绝类请求走固定边界回答，不再检索无关手册小节。"""
    assert plan_capability(msg, {}).capability == "refuse"


def test_navigate_route_name():
    plan = plan_capability("打开项目列表", {})
    assert plan.args["route"] == "projects"


def test_navigate_uses_real_route_names():
    # 路由表里只有这几个名字，拼错会让前端 router.push 抛错
    from app.services.ai_assistant.capabilities import NAV_ROUTES
    assert set(NAV_ROUTES.values()) <= {"projects", "audit", "users", "settings"}


def test_query_apis_carries_project_context():
    plan = plan_capability("这个项目的接口有哪些", {"project_id": 7})
    assert plan.capability == "query_apis"
    assert plan.args["project_id"] == 7


# ---------------------------------------------------------------------------
# C8 意图（M-3 后续：让 generate_sql 从「引擎存在」变成「对话可达」）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("msg", [
    "生成一条查询订单的 SQL",
    "帮我写 SQL 查最近 7 天的订单",
    "修复这个 SQL",
    "把这段 SQL 改成只查已支付",
    "优化一下这条查询语句",
])
def test_sql_intent_is_routed(msg):
    assert plan_capability(msg, {}).capability == "generate_sql"


@pytest.mark.parametrize("msg,ctx,expected", [
    # 问句→手册（用户在问「怎么做」，不是让我做）
    ("SQL 怎么写", {}, "manual_answer"),
    ("数据银行的 SQL 怎么配", {}, "manual_answer"),
    # 不含 SQL 名词→不被 SQL 分支抢走（模板意图要 api_id 才出卡）
    ("帮我生成响应模板", {"api_id": 1}, "generate_template"),
    # 删除意图不被 SQL 词吃掉（对象枚举里没有「SQL 操作」，
    # 这条钉的是「删除」分支仍在 SQL 分支之前判定）
    ("删除这个变量", {}, "delete_targets"),
])
def test_sql_intent_does_not_swallow_others(msg, ctx, expected):
    assert plan_capability(msg, ctx).capability == expected


def test_sql_intent_carries_context():
    plan = plan_capability("生成一条查订单的 SQL", {"api_id": 9, "project_id": 3})
    assert plan.capability == "generate_sql"
    assert plan.args.get("keyword") == "生成一条查订单的 SQL"
