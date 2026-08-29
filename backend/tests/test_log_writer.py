"""log_writer 可靠性测试。

覆盖 2026-08-29 修复的两个问题：
1. 超长 body 写入前按字节截断（避免单条日志撑爆存储）
2. 写入失败 best-effort：绝不打断 mock 响应（write_log 不抛异常）
"""

from __future__ import annotations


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
        if engine.dialect.name == "mysql":
            await conn.execute(sa_text("SET FOREIGN_KEY_CHECKS=0"))
            await conn.execute(sa_text("DROP TABLE IF EXISTS mockplat_request_logs"))
            await conn.execute(sa_text("SET FOREIGN_KEY_CHECKS=1"))
        else:
            await conn.execute(sa_text("DROP TABLE IF EXISTS mockplat_request_logs"))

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
