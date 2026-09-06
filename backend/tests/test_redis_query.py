"""redis 只读查询测试（TDD）。

fakeredis 跑单测（无外部依赖）；真 redis（127.0.0.1:6379，需预置 mock:* 数据）
跑集成验证，无服务时自动跳过。
"""
from __future__ import annotations

import pytest

from app.errors import AppError
from app.services.step_runner import normalize_db_type, run_redis_query


class _FakeDS:
    id = 1
    host = "127.0.0.1"
    port = 6379
    database_name = "0"
    password_enc = ""


def _needs_redis():
    import socket
    try:
        s = socket.create_connection(("127.0.0.1", 6379), timeout=1)
        s.close()
    except OSError:
        pytest.skip("无本地 redis 服务")


def test_normalize_accepts_redis():
    assert normalize_db_type("redis") == "redis"
    assert normalize_db_type("REDIS ") == "redis"


@pytest.mark.asyncio
async def test_redis_readonly_whitelist_blocks_write():
    for bad in ["SET x 1", "DEL x", "FLUSHALL", "EVAL return 1 0", "CONFIG GET x"]:
        try:
            await run_redis_query(_FakeDS(), bad, 1000, 10)
        except AppError as e:
            assert "只读" in e.message, bad
            continue
        raise AssertionError(f"not blocked: {bad!r}")
    # 空命令同样拒绝（文案不同，语义一致）
    try:
        await run_redis_query(_FakeDS(), "", 1000, 10)
    except AppError:
        pass
    else:
        raise AssertionError("empty command not blocked")


@pytest.mark.asyncio
async def test_redis_fakeredis_get_hgetall():
    fakeredis = pytest.importorskip("fakeredis")
    from fakeredis.aioredis import FakeRedis
    fake = FakeRedis(decode_responses=True)
    await fake.set("u:1", "hello")
    await fake.hset("cfg", mapping={"a": "1"})

    # run_redis_query 内部用 redis.asyncio.Redis 构造，patch 掉直连 fake
    import redis.asyncio as aioredis
    real_cls = aioredis.Redis
    aioredis.Redis = lambda **k: fake  # type: ignore
    try:
        r1 = await run_redis_query(_FakeDS(), "GET u:1", 2000, 10)
        assert r1["rows"] == [{"value": "hello"}], r1
        r2 = await run_redis_query(_FakeDS(), "HGETALL cfg", 2000, 10)
        assert r2["rows"] == [{"a": "1"}], r2
        print("PROBE fakeredis-get-hgetall: True")
    finally:
        aioredis.Redis = real_cls


@pytest.mark.asyncio
async def test_redis_live_integration():
    """真环境验证：需本地 redis 有 mock:* 预置数据（见 seeding 命令）。"""
    _needs_redis()
    r1 = await run_redis_query(_FakeDS(), "GET mock:user:1", 2000, 10)
    assert r1["rows"] and "Ada" in str(r1["rows"]), r1
    r2 = await run_redis_query(_FakeDS(), "HGETALL mock:cfg", 2000, 10)
    assert r2["rows"] == [{"theme": "dark", "lang": "zh-CN"}], r2
    r3 = await run_redis_query(_FakeDS(), "LRANGE mock:queue 0 -1", 2000, 10)
    assert [x["value"] for x in r3["rows"]] == ["a", "b", "c"], r3
    r4 = await run_redis_query(_FakeDS(), "TTL mock:user:1", 2000, 10)
    assert r4["row_count"] == 1
    r5 = await run_redis_query(_FakeDS(), "GET mock:no-such-key", 2000, 10)
    assert r5["rows"] == [] and r5["row_count"] == 0
    print("PROBE redis-live: True")
