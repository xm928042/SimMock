"""请求日志写入器。

V1 简化版：每个 mock 请求结束后立刻 insert request_logs 一条记录。
- 优点：实现简单、测试好写、单条日志立刻可查
- 缺点：写库与请求耦合，QPS 上去后会成为瓶颈

可靠性约定（2026-08-29 起）：
- 日志写入是 best-effort：任何写库失败都不能打断 mock 响应。
  第一次失败回滚后重试一次（去掉大字段）；再失败则放弃本条日志。
- 请求/响应体写入前按字节截断（默认 256KB），避免单条日志过大。

V2 改进路线（先记 TODO，不在 V1 实现）：
- 进程内 asyncio.Queue 缓冲
- 后台协程批量 flush（每 100 条 / 500ms 触发一次）
- 配合 INSERT IGNORE / executemany 提速
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.request_log import RequestLog

logger = logging.getLogger(__name__)

# 单条日志 body 字段的字节上限（写入前截断）。MySQL MEDIUMTEXT 上限 16MB，
# 这里取更保守的 256KB：日志的价值在可读性，不在全量归档。
_MAX_LOG_BODY_BYTES = 256 * 1024


def _truncate_body(value: str | None, limit: int = _MAX_LOG_BODY_BYTES) -> str | None:
    """按 UTF-8 字节数截断字符串，避免超长 body 撑爆日志列。"""
    if value is None:
        return None
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return value
    truncated = encoded[:limit].decode("utf-8", errors="ignore")
    return truncated + f"\n...[截断，原始长度 {len(encoded)} 字节]"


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
    delay_ms: int | None = None,
    steps_detail: dict[str, Any] | None = None,
) -> RequestLog:
    """插入一条 request_logs（best-effort，绝不抛异常打断 mock 响应）。

    所有字段都从 mock 路由层调用时显式传入，避免本模块再做参数推导。
    steps_detail（0037）：前后置步骤执行明细一行合记
    {"pre": [...], "post": [...]}，单步 {op_name, ms, status, error?,
    captured_vars, captured(掩码), sql_trunc?, url?}；无步骤时传 None。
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
        request_body=_truncate_body(request_body),
        response_status=response_status,
        response_headers=response_headers,
        response_body=_truncate_body(response_body),
        latency_ms=latency_ms,
        delay_ms=delay_ms or 0,
        total_ms=(latency_ms or 0) + (delay_ms or 0),
        client_ip=client_ip,
        matched_rule=matched_rule,
        steps_detail=steps_detail,
    )
    session.add(log)
    try:
        await session.commit()
    except Exception as exc:  # noqa: BLE001 —— 日志失败绝不能打断响应
        logger.warning("request_logs 写入失败，降级重试: %s", exc)
        await session.rollback()
        # 重试：去掉可能是问题源的大字段（body/headers），保留最小可追溯信息
        log.request_headers = None
        log.request_query = None
        log.request_body = None
        log.response_headers = None
        log.response_body = None
        session.add(log)
        try:
            await session.commit()
        except Exception as exc2:  # noqa: BLE001
            logger.warning("request_logs 降级写入仍失败，放弃本条日志: %s", exc2)
            await session.rollback()
            return log
    try:
        await session.refresh(log)
    except Exception:  # noqa: BLE001 —— refresh 失败不影响响应
        pass
    return log
