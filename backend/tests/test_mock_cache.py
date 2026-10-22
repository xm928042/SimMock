"""WP14：Mock 配置缓存命中与写失效。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from app.main import app
from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services import mock_cache


@pytest.fixture(autouse=True)
def _clear_cache():
    mock_cache.clear()
    yield
    mock_cache.clear()


async def _seed(session, code: str = "cache-demo"):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    api = Api(project_id=p.id, method="GET", path="/users", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(
        api_id=api.id, is_default=True, status_code=200,
        response_body='{"v":1}',
    )
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    return p, api, ex


@pytest.mark.asyncio
async def test_project_candidates_examples_cache_hit(session):
    p, api, _ = await _seed(session)
    assert await mock_cache.get_project(session, "cache-demo") is p
    assert await mock_cache.get_project(session, "cache-demo") is p
    c1 = await mock_cache.get_candidates(session, p.id, "GET")
    c2 = await mock_cache.get_candidates(session, p.id, "GET")
    assert c1 is c2 and c1[0].id == api.id
    e1 = await mock_cache.get_examples(session, api.id)
    e2 = await mock_cache.get_examples(session, api.id)
    assert e1 is e2 and e1[0][0].response_body == '{"v":1}'
    assert mock_cache.stats()["hits"] >= 3


@pytest.mark.asyncio
async def test_orm_write_invalidates_cache(session):
    p, _, ex = await _seed(session)
    assert (await mock_cache.get_project(session, "cache-demo")).name == "cache-demo"
    p.name = "renamed"
    ex.response_body = '{"v":2}'
    await session.commit()

    got = await mock_cache.get_project(session, "cache-demo")
    assert got.name == "renamed"
    examples, _ = await mock_cache.get_examples(session, ex.api_id)
    assert examples[0].response_body == '{"v":2}'


@pytest.mark.asyncio
async def test_mock_request_reflects_saved_example(session):
    _, api, ex = await _seed(session, "cache-live")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/mock/cache-live/users")
        assert r.status_code == 200 and r.json() == {"v": 1}

        ex.response_body = '{"v":2}'
        await session.commit()

        r = await c.get("/mock/cache-live/users")
        assert r.status_code == 200 and r.json() == {"v": 2}


@pytest.mark.asyncio
async def test_bulk_update_invalidates_cache(session):
    _, api, _ = await _seed(session, "cache-bulk")
    assert (await mock_cache.get_examples(session, api.id))[0][0].response_body == '{"v":1}'
    await session.execute(
        update(ApiExample).where(ApiExample.api_id == api.id).values(response_body='{"v":3}')
    )
    await session.commit()
    examples, _ = await mock_cache.get_examples(session, api.id)
    assert examples[0].response_body == '{"v":3}'
