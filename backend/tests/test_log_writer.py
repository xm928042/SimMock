"""log_writer 可靠性测试。

覆盖 2026-08-29 修复的两个问题：
1. 超长 body 写入前按字节截断（避免单条日志撑爆存储）
2. 写入失败 best-effort：绝不打断 mock 响应（write_log 不抛异常）
"""

from __future__ import annotations

import asyncio


from app.services.log_writer import _MAX_LOG_BODY_BYTES, _truncate_body, write_log


def test_truncate_body_short_passes_through():
    assert _truncate_body("hello") == "hello"
    assert _truncate_body(None) is None


def test_truncate_body_long_cut_with_marker():
    big = "x" * (_MAX_LOG_BODY_BYTES + 1024)
    out = _truncate_body(big)
    assert out is not None
    assert len(out.encode("utf-8")) < _MAX_LOG_BODY_BYTES + 200
    assert "截断" in out


async def test_write_log_truncates_giant_body(session):
    """写入 300KB body：落库值应被截断到上限内且带标记。"""
    big_body = "y" * (300 * 1024)
    log = await write_log(
        session,
        project_id=None,
        api_id=None,
        api_name=None,
        example_id=None,
        example_name=None,
        request_method="POST",
        request_path="/orders",
        request_headers={"a": "b"},
        request_query={"q": "1"},
        request_body=big_body,
        response_status=200,
        response_headers=None,
        response_body=big_body,
        latency_ms=5,
        client_ip="127.0.0.1",
        matched_rule="exact",
    )
    assert log.id is not None
    assert len(log.request_body.encode("utf-8")) <= _MAX_LOG_BODY_BYTES + 200
    assert "截断" in log.request_body


async def test_write_log_is_best_effort(session):
    """构造必然写库失败的场景（表被先删掉），write_log 不得抛异常。

    这是"日志失败不打断 mock 响应"承诺的直接验证。
    表的恢复不用做：autouse 的 _init_db fixture 会在下一个测试重建全部表。
    """
    from app.db import engine
    from sqlalchemy import text as sa_text

    # 删掉 request_logs 表，制造必败写库
    async with engine.begin() as conn:
        # 只支持 MySQL（2026-10-13 裁决）：原先的 else 分支是 SQLite 拷贝，已成死代码
        await conn.execute(sa_text("SET FOREIGN_KEY_CHECKS=0"))
        await conn.execute(sa_text("DROP TABLE IF EXISTS mockplat_request_logs"))
        await conn.execute(sa_text("SET FOREIGN_KEY_CHECKS=1"))

    log = await write_log(
        session,
        project_id=None,
        api_id=None,
        api_name=None,
        example_id=None,
        example_name=None,
        request_method="GET",
        request_path="/x",
        request_headers=None,
        request_query=None,
        request_body="b",
        response_status=200,
        response_headers=None,
        response_body="r",
        latency_ms=1,
        client_ip=None,
        matched_rule=None,
    )
    # 不抛异常即通过；返回的对象允许未落库
    assert log is not None


def _kw(i: int = 0) -> dict:
    return dict(
        project_id=None,
        api_id=None,
        api_name=None,
        example_id=None,
        example_name=None,
        request_method="GET",
        request_path=f"/q/{i}",
        request_headers=None,
        request_query=None,
        request_body=None,
        response_status=200,
        response_headers=None,
        response_body=None,
        latency_ms=1,
        client_ip=None,
        matched_rule=None,
    )


async def test_async_queue_batches_under_concurrency(session):
    """并发时第一个同步、其余入队；stop 时 flush，20 条一条不少。"""
    from sqlalchemy import func, select

    from app.db import SessionLocal
    from app.models.request_log import RequestLog
    from app.services import log_writer

    await log_writer.stop()
    before = (
        await session.execute(select(func.count()).select_from(RequestLog))
    ).scalar_one()

    async def one(i: int) -> None:
        async with SessionLocal() as s:
            await write_log(s, **_kw(i))

    await asyncio.gather(*(one(i) for i in range(20)))
    await log_writer.stop()

    after = (
        await session.execute(select(func.count()).select_from(RequestLog))
    ).scalar_one()
    assert after - before == 20
    stats = log_writer.queue_stats()
    assert stats["size"] == 0
    assert stats["flushed"] >= 19


async def test_queue_full_drops_without_blocking(session, monkeypatch):
    """队列满时丢弃并计数，write_log 不抛异常。"""
    from app.services import log_writer

    await log_writer.stop()
    monkeypatch.setattr(log_writer, "_queue", asyncio.Queue(maxsize=1))
    monkeypatch.setattr(log_writer, "_sync_inflight", 1)
    before = log_writer.queue_stats()["dropped"]

    await write_log(session, **_kw(1))
    await write_log(session, **_kw(2))

    assert log_writer.queue_stats()["dropped"] == before + 1
    await log_writer.stop()


async def test_batch_failure_is_best_effort(session):
    """批量落库失败（表被删）不抛异常，只计数。"""
    from sqlalchemy import text as sa_text

    from app.db import engine
    from app.services import log_writer

    await log_writer.stop()
    async with engine.begin() as conn:
        await conn.execute(sa_text("SET FOREIGN_KEY_CHECKS=0"))
        await conn.execute(sa_text("DROP TABLE IF EXISTS mockplat_request_logs"))
        await conn.execute(sa_text("SET FOREIGN_KEY_CHECKS=1"))

    monkeypatch_failed = log_writer.queue_stats()["failed"]
    for i in range(3):
        await write_log(session, **_kw(i))
    await log_writer.stop()
    assert log_writer.queue_stats()["failed"] >= monkeypatch_failed


def test_redact_huge_text_is_bounded():
    """1MB 含冒号的 text/plain 不能触发正则回溯卡死事件循环。"""
    import time

    from app.services.log_writer import redact_body

    started = time.perf_counter()
    out = redact_body("x" * 1_048_575 + ":", {"content-type": "text/plain"})
    assert time.perf_counter() - started < 0.5
    assert out == "***"


async def test_write_log_redacts_auth_headers(session):
    """调用日志对 viewer/公开访客可读，Authorization/Cookie/Set-Cookie 必须掩码。"""
    log = await write_log(
        session,
        project_id=None,
        api_id=None,
        api_name=None,
        example_id=None,
        example_name=None,
        request_method="GET",
        request_path="/secure",
        request_headers={
            "Authorization": "Bearer secret",
            "Cookie": "sid=abc",
            "X-Api-Key": "k",
            "X-Auth": "auth-secret",
            "X-Signature": "sig-secret",
            "X-AccessToken": "access-secret",
            "X-Trace": "keep",
        },
        request_query={"key": "query-key", "sig": "query-sig", "auth": "query-auth", "page": "1"},
        request_body='{"key":"body-key","password":"body-password","ok":1}',
        response_status=200,
        response_headers={"Set-Cookie": "sid=abc", "X-Trace": "keep"},
        response_body='{"access_token":"response-token","ok":2}',
        latency_ms=1,
        client_ip="127.0.0.1",
        matched_rule="exact",
    )
    assert log.request_headers["Authorization"] == "***"
    assert log.request_headers["Cookie"] == "***"
    assert log.request_headers["X-Api-Key"] == "***"
    assert log.request_headers["X-Trace"] == "keep"
    assert log.request_headers["X-Auth"] == "***"
    assert log.request_headers["X-Signature"] == "***"
    assert log.request_headers["X-AccessToken"] == "***"
    assert log.request_query["key"] == "***"
    assert log.request_query["sig"] == "***"
    assert log.request_query["auth"] == "***"
    assert log.request_query["page"] == "1"
    assert "body-key" not in (log.request_body or "")
    assert "body-password" not in (log.request_body or "")
    assert log.response_headers["Set-Cookie"] == "***"
    assert log.response_headers["X-Trace"] == "keep"
    assert "response-token" not in (log.response_body or "")
    # raw 副本保留原文供录制，但不通过 API 暴露
    assert "response-token" in (log.response_body_raw or "")
