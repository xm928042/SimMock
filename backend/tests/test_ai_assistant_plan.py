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
    ("前置步骤怎么配", "manual_answer"),
    ("响应模板里怎么取 body", "manual_answer"),
])
def test_plan_capability(msg, expected):
    assert plan_capability(msg, {}).capability == expected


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
