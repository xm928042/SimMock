"""/v2/plan 对调用日志诊断的 0 步预路由。

只读诊断不能进 V2 规划器：模型会把「帮我排查接口调用异常」规划成写任务，
未配置模型时还会先撞「请先配置模型」，与 /stream 的无模型事实回答口径分裂。
"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.ai_conversation import AIMessage
from app.models.ai_workflow import AIWorkflowTask
from app.models.user import User
from app.security import create_access_token
from app.services.ai_assistant.permissions import set_permissions


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session, username: str) -> User:
    user = User(username=username, password_hash="x")
    session.add(user)
    await session.commit()
    await session.refresh(user)
    await set_permissions(
        session, user.id, allow_create=True, allow_update=True,
        allow_delete=True, allow_datasource_query=True,
    )
    return user


async def test_v2_plan_short_circuits_call_log_diagnosis_without_model(session):
    await _user(session, "logbp")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "帮我排查接口调用异常",
                "locale": "zh-CN",
                # 故意带一个不存在的项目上下文：预路由必须在解析模型配置
                # 之前短路，不能因上下文/模型缺失被挡住。
                "context": {"route": "/projects", "project_id": 999999},
            },
            headers=_bearer("logbp"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is None
    assert data["plan"] == {}
    assert data["conversation_id"] is not None
    # 预路由不落用户消息、不建任务（与生成类预路由同口径）。
    assert (await session.execute(select(AIMessage))).scalars().all() == []
    assert (await session.execute(select(AIWorkflowTask))).scalars().all() == []


async def test_v2_plan_does_not_swallow_api_list_query(session):
    await _user(session, "logbp2")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "查一下订单中心的接口", "locale": "zh-CN"},
            headers=_bearer("logbp2"),
        )
    # 没有可用模型时规划器路径会 400；关键是它**没有**被日志预路由短路成 200。
    assert response.status_code == 400, response.text[:500]


async def test_v2_plan_short_circuits_global_ranking_question(session):
    """全局排行问题与 /stream 同口径：预路由短路，不要求模型（P2-6）。"""
    await _user(session, "logbp3")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "最近哪个项目调用接口数量最多",
                "locale": "zh-CN",
                "context": {"route": "/projects", "project_id": 999999},
            },
            headers=_bearer("logbp3"),
        )
    assert response.status_code == 200, response.text[:500]
    data = response.json()
    assert data["task"] is None
    assert data["plan"] == {}


async def test_v2_plan_does_not_short_circuit_tightened_near_miss(session):
    """「最近…失败了怎么办」是功能问题，不是日志查询：预路由不得吞（P1-6）。"""
    await _user(session, "logbp4")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={"message": "最近新建项目失败了怎么办", "locale": "zh-CN"},
            headers=_bearer("logbp4"),
        )
    assert response.status_code == 400, response.text[:500]


async def test_v2_global_logs_ignore_inaccessible_top_level_project(session):
    """全局日志问题不因顶层 project_id 无权先 403（与 /stream 同口径，P2-4）。"""
    await _user(session, "logbp5")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        response = await client.post(
            "/api/v1/ai/assistant/v2/plan",
            json={
                "message": "最近哪个项目调用接口数量最多",
                "locale": "zh-CN",
                "project_id": 999999,
            },
            headers=_bearer("logbp5"),
        )
    assert response.status_code == 200, response.text[:500]
    assert response.json()["task"] is None
