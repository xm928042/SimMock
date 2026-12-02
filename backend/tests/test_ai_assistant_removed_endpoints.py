"""Task 12：旧 AI 端点下线守卫。

统一 AI 助手入口只保留 ``POST /api/v1/projects/{id}/ai/assistant/stream``；
旧的模板助手 / SQL 助手三个 URL 必须真的不存在（404），而不是被 401/422
之类的依赖抢先拒绝——后者会让「端点已删」看起来像「鉴权失败」。

⚠️ 必须带上真实的项目与鉴权再断言 404：路由仍存在时，空 body 会先撞
Pydantic 422；项目不存在则会先撞 404 —— 后者会让本测试在删除前也「通过」，
是典型的自我确认（见 memory: 一个样本堵不住一类）。
"""

from __future__ import annotations

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as c:
        yield c


async def _seed(session) -> Project:
    user = User(
        username="removed-endpoints",
        password_hash=hash_password("p"),
        is_admin=True,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    project = Project(code="removedep", name="removedep", owner_id=user.id)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project


async def test_removed_ai_endpoints_return_404(client, session):
    project = await _seed(session)
    headers = {
        "Authorization": f"Bearer {create_access_token('removed-endpoints')}",
    }
    for suffix in ("template-assist", "template-assist/stream", "sql-assist"):
        url = f"/api/v1/projects/{project.id}/ai/{suffix}"
        res = await client.post(url, headers=headers, json={})
        assert res.status_code == 404, (url, res.status_code, res.text[:200])
