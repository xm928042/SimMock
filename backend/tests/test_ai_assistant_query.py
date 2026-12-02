"""项目 / 接口的只读查询（RBAC 过滤 + LIKE 转义）。"""
from __future__ import annotations

from app.models.api import Api
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.query import query_apis, query_projects


async def _seed(session):
    alice = User(username="alice", password_hash="x")
    bob = User(username="bob", password_hash="x")
    session.add_all([alice, bob])
    await session.flush()
    p1 = Project(code="orders", name="订单中心", owner_id=alice.id)
    p2 = Project(code="joined", name="参与的项目", owner_id=bob.id)
    p3 = Project(code="hidden", name="看不见的项目", owner_id=bob.id)
    session.add_all([p1, p2, p3])
    await session.flush()
    session.add(ProjectMember(project_id=p2.id, user_id=alice.id, role="member"))
    session.add(Api(project_id=p1.id, method="GET", path="/orders", name="订单列表"))
    session.add(Api(project_id=p2.id, method="GET", path="/joined", name="参与的接口"))
    session.add(Api(project_id=p3.id, method="GET", path="/hidden", name="看不见的接口"))
    await session.commit()
    return alice, p1, p2, p3


async def test_query_projects_only_visible(session):
    alice, p1, p2, p3 = await _seed(session)
    rows = await query_projects(session, alice, "项目")
    assert {r["code"] for r in rows} == {"orders", "joined"}   # hidden 被 RBAC 挡掉


async def test_query_apis_hides_non_member_project(session):
    alice, p1, p2, p3 = await _seed(session)
    assert await query_apis(session, alice, p3.id, "接口") == []


async def test_query_projects_keyword(session):
    alice, p1, p2, p3 = await _seed(session)
    rows = await query_projects(session, alice, "订单")
    assert [r["code"] for r in rows] == ["orders"]


async def test_query_apis_requires_membership(session):
    alice, p1, p2, p3 = await _seed(session)
    rows = await query_apis(session, alice, p2.id, "接口")
    assert [r["path"] for r in rows] == ["/joined"]


async def test_wildcard_is_escaped(session):
    alice, p1, p2, p3 = await _seed(session)
    assert await query_projects(session, alice, "%") == []
    assert await query_apis(session, alice, p1.id, "%") == []
