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
    p1 = await mock_cache.get_project(session, "cache-demo")
    p2 = await mock_cache.get_project(session, "cache-demo")
    assert p1 is p2 and p1 is not None and p1.id == p.id and p1.code == p.code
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



@pytest.mark.asyncio
async def test_bank_vars_cache_deep_isolation_and_invalidation(session, monkeypatch):
    """get_bank_vars：命中缓存、返回深拷贝隔离、ORM 写/写回写穿后立即失效。"""
    from app.models.bank_variable import BankVariable
    from app.services import bank_vars
    from app.services.project_var_writeback import upsert_project_writes

    proj, api, _ = await _seed(session, "cache-bvars")
    bv = BankVariable(
        project_id=proj.id,
        scope="global",
        api_id=None,
        name="cfg",
        value='{"nested":[1,2]}',
    )
    session.add(bv)
    await session.commit()
    mock_cache.clear()

    orig_load = bank_vars.load_bank_vars
    calls = 0

    async def spy_load(sess, pid, aid):
        nonlocal calls
        calls += 1
        return await orig_load(sess, pid, aid)

    monkeypatch.setattr(bank_vars, "load_bank_vars", spy_load)

    g1, i1 = await mock_cache.get_bank_vars(session, proj.id, api.id)
    assert calls == 1 and g1 == {"cfg": {"nested": [1, 2]}} and i1 == {}

    # 篡改返回字典及其嵌套容器，不得污染缓存副本
    g1["injected"] = "oops"
    g1["cfg"]["nested"].append(999)

    g2, _ = await mock_cache.get_bank_vars(session, proj.id, api.id)
    assert calls == 1
    assert "injected" not in g2
    assert g2 == {"cfg": {"nested": [1, 2]}}

    # 1. ORM 修改立即触发 after_flush 失效
    bv.value = '{"nested":[3]}'
    await session.commit()
    g3, _ = await mock_cache.get_bank_vars(session, proj.id, api.id)
    assert calls == 2
    assert g3 == {"cfg": {"nested": [3]}}

    # 2. upsert_project_writes 写回后触发缓存清空
    await upsert_project_writes(
        session,
        proj.id,
        {"cfg": {"value": "after-wb", "scope": "global"}},
    )
    g4, _ = await mock_cache.get_bank_vars(session, proj.id, api.id)
    assert calls == 3
    assert g4 == {"cfg": "after-wb"}



@pytest.mark.asyncio
async def test_rollback_and_expired_orm_evicted_without_detached_error(session):
    """F-01 / BE-01 回归：detached 快照免疫跨会话 rollback 过期，且手工过期或回滚均不抛 DetachedInstanceError。"""
    from app.db import SessionLocal

    p, api, _ex = await _seed(session, "cache-rb")
    api_id = api.id
    cached_p = await mock_cache.get_project(session, "cache-rb")
    cached_c = await mock_cache.get_candidates(session, p.id, "GET")
    cached_e, _ = await mock_cache.get_examples(session, api_id)
    assert cached_p is not None and cached_c and cached_e

    # 1. 手动 expire 原 session 内实例不影响 detached 快照；若直接将 expired ORM 放回缓存也必须逐出重载
    session.expire(p)
    assert cached_p.code == "cache-rb"
    mock_cache._put(("project", "cache-rb"), p, size=64)
    reloaded_p = await mock_cache.get_project(session, "cache-rb")
    assert reloaded_p is not None and reloaded_p.code == "cache-rb" and reloaded_p is not p

    # 2. 跨会话 rollback() 不影响已取出的 detached 快照引用，同时 after_soft_rollback 清空加载会话缓存
    await session.rollback()
    assert cached_p.code == "cache-rb"
    assert cached_c[0].path == "/users"
    assert cached_e[0].response_body == '{"v":1}'
    assert mock_cache.stats()["entries"] == 0
    async with SessionLocal() as s2:
        fresh_p = await mock_cache.get_project(s2, "cache-rb")
        fresh_e, _ = await mock_cache.get_examples(s2, api_id)
        assert fresh_p is not None and fresh_p.name == "cache-rb"
        assert fresh_e and fresh_e[0].response_body == '{"v":1}'


@pytest.mark.asyncio
async def test_session_snapshot_epoch_prevents_stale_backfill(session):
    """BE-08 回归：REPEATABLE READ 事务期间其它会话已写提交并推进 epoch，旧快照会话不得回填全局缓存。"""
    from app.db import SessionLocal

    p, api, ex = await _seed(session, "cache-epoch")
    ex_id = ex.id
    api_id = api.id
    mock_cache.clear()

    async with SessionLocal() as s_stale:
        # s_stale 先读 project（开启 REPEATABLE READ 快照，此时 response_body 仍是 '{"v":1}'）
        got_p = await mock_cache.get_project(s_stale, "cache-epoch")
        assert got_p is not None

        # 并发写事务更新 example 并提交，清空缓存并推进 _epoch
        async with SessionLocal() as s_writer:
            await s_writer.execute(
                update(ApiExample)
                .where(ApiExample.id == ex_id)
                .values(response_body='{"v":99}')
            )
            await s_writer.commit()

        # s_stale 继续读 examples：在 s_stale 快照里可能是旧值，但因 snapshot epoch 已落后，绝不能写入缓存
        _ = await mock_cache.get_examples(s_stale, api_id)

    async with SessionLocal() as s_fresh:
        fresh_examples, _ = await mock_cache.get_examples(s_fresh, api_id)
        assert fresh_examples[0].response_body == '{"v":99}'


@pytest.mark.asyncio
async def test_nested_savepoint_rollback_preserves_outer_epoch(session):
    """A1 回归：嵌套 begin_nested() 回滚不得清掉外层 REPEATABLE READ 快照代际。"""
    from app.db import SessionLocal

    _p, api, ex = await _seed(session, "cache-nested")
    ex_id = ex.id
    api_id = api.id
    mock_cache.clear()

    async with SessionLocal() as s_stale:
        assert await mock_cache.get_project(s_stale, "cache-nested") is not None

        async with SessionLocal() as s_writer:
            await s_writer.execute(
                update(ApiExample)
                .where(ApiExample.id == ex_id)
                .values(response_body='{"v":88}')
            )
            await s_writer.commit()

        # 内层 savepoint 回滚后，外层 REPEATABLE READ 快照依然是旧快照
        try:
            async with s_stale.begin_nested():
                raise RuntimeError("savepoint abort")
        except RuntimeError:
            pass

        # 读 examples 时，_mock_cache_read_epoch 必须仍是当初的旧 epoch，不能把旧值回填缓存
        _ = await mock_cache.get_examples(s_stale, api_id)

    async with SessionLocal() as s_fresh:
        fresh_examples, _ = await mock_cache.get_examples(s_fresh, api_id)
        assert fresh_examples[0].response_body == '{"v":88}'
