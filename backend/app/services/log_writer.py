"""请求日志写入器。

V1 简化版：每个 mock 请求结束后立刻 insert request_logs 一条记录。
- 优点：实现简单、测试好写、单条日志立刻可查
- 缺点：写库与请求耦合，QPS 上去后会成为瓶颈

V2 改进路线（先记 TODO，不在 V1 实现）：
- 进程内 asyncio.Queue 缓冲
- 后台协程批量 flush（每 100 条 / 500ms 触发一次）
- 配合 INSERT IGNORE / executemany 提速
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.request_log import RequestLog


async def write_log(
    session: AsyncSession,
    *,
    project_id: int | None,
    api_id: int | None,
    api_name: str | None,
    example_id: int | None,
    example_name: str | None,
    request_method: str,
    request_path: str,
    request_headers: dict[str, Any] | None,
    request_query: dict[str, Any] | None,
    request_body: str | None,
    response_status: int,
    response_headers: dict[str, Any] | None,
    response_body: str | None,
    latency_ms: int,
    client_ip: str | None,
    matched_rule: str | None,
) -> RequestLog:
    """直接插入一条 request_logs。

    所有字段都从 mock 路由层调用时显式传入，避免本模块再做参数推导。
    """
    log = RequestLog(
        project_id=project_id,
        api_id=api_id,
        api_name=api_name,
        example_id=example_id,
        example_name=example_name,
        request_method=request_method,
        request_path=request_path,
        request_headers=request_headers,
        request_query=request_query,
        request_body=request_body,
        response_status=response_status,
        response_headers=response_headers,
        response_body=response_body,
        latency_ms=latency_ms,
        client_ip=client_ip,
        matched_rule=matched_rule,
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    return log
