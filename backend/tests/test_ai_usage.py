"""WP8：AI 用量归一、成本计算与项目聚合。"""

from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.ai_config import AIConfig
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.ai_usage import normalize_usage, record_usage, usage_summary


@pytest.mark.asyncio
async def test_last_usage_is_context_isolated():
    """并发请求的 usage 不能互相串账（R2 P1）。"""
    from app.services import ai_assist

    async def worker(n: int) -> int:
        ai_assist._last_usage.set({"prompt_tokens": n})
        await asyncio.sleep(0)
        return ai_assist.get_last_usage()["prompt_tokens"]

    assert await asyncio.gather(*(worker(i) for i in range(20))) == list(range(20))


def test_normalize_usage_openai_and_anthropic():
    assert normalize_usage({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}) == (10, 5, 15)
    assert normalize_usage({"input_tokens": 7, "output_tokens": 3}) == (7, 3, 10)
    assert normalize_usage(None) == (0, 0, 0)
    assert normalize_usage({"prompt_tokens": -1}) == (0, 0, 0)


async def _seed(session):
    u = User(username="ai-u", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="ai-p", name="ai-p", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    cfg = AIConfig(
        scope="project", project_id=p.id, name="cfg", base_url="https://1.1.1.1",
        model="m1", timeout_s=30, input_price_per_1m=1.5, output_price_per_1m=2.0,
    )
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    return u, p, cfg


@pytest.mark.asyncio
async def test_record_and_summary_with_cost(session):
    u, p, cfg = await _seed(session)
    row = await record_usage(
        session, project_id=p.id, user_id=u.id, model="m1",
        usage={"prompt_tokens": 1_000_000, "completion_tokens": 500_000}, cfg=cfg,
    )
    assert row is not None and row.total_tokens == 1_500_000
    assert float(row.cost_usd) == pytest.approx(2.5)
    summary = await usage_summary(session, p.id)
    assert summary["calls"] == 1 and summary["total_tokens"] == 1_500_000
    assert summary["by_model"][0]["cost_usd"] == pytest.approx(2.5)


@pytest.mark.asyncio
async def test_usage_endpoint(session):
    u, p, cfg = await _seed(session)
    await record_usage(
        session, project_id=p.id, user_id=u.id, model="m1",
        usage={"input_tokens": 10, "output_tokens": 5}, cfg=cfg,
    )
    token = create_access_token(u.username)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/ai/usage?days=7",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["days"] == 7 and body["calls"] == 1 and body["total_tokens"] == 15
