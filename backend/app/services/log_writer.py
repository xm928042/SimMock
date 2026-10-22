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


def queue_stats() -> dict[str, Any]:
    """日志队列状态（V1 同步写入，恒为 0）。

    WP13 会替换成真实的 asyncio.Queue 指标；现在先提供稳定形状，
    让 /health/ready 与前端/运维脚本不必等 WP13。
    """
    return {"ok": True, "enabled": False, "size": 0, "maxsize": 0, "dropped": 0}


#: 落库前必须脱敏的请求头（小写）：`X-Mock-Session` 是上游快照的关联键，
#: 不是鉴权 —— 但项目成员能看到调用日志，读到别人的会话值后就能带同一个头
#: 把伪造快照写进受害者的会话（审计 S-1 实测）。模板侧 `${request.headers.*}`
#: 仍用未脱敏的原值，不影响既有渲染。
_REDACT_REQUEST_HEADERS = frozenset({"x-mock-session"})
_REDACTED = "***"


def _redact_request_headers(
    headers: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """复制一份请求头并把敏感值掩码；None 原样返回。"""
    if not headers:
        return headers
    out: dict[str, Any] = {}
    for k, v in headers.items():
        out[k] = _REDACTED if str(k).lower() in _REDACT_REQUEST_HEADERS else v
    return out


def _fit(value: Any, limit: int) -> Any:
    """按**列宽**截断字符串（防 1406 Data too long → commit 失败 → rollback → 500）。

    request_logs 的 VARCHAR 列有长度上限（request_path 255 / client_ip 50 /
    api_name 200 / example_name 100 / request_method 10 / matched_rule 100），
    而 `X-Forwarded-For` 与长路径都能超过它们（第 13 轮审计 P1 实测：60 字符
    XFF 或 >255 路径 → 日志 INSERT 失败 → 成功响应变 500 且日志丢失）。
    """
    if value is None:
        return None
    s = str(value)
    return s if len(s) <= limit else s[:limit]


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
    upstream_refs: list[dict[str, Any]] | None = None,
) -> RequestLog:
    """插入一条 request_logs（best-effort，绝不抛异常打断 mock 响应）。

    所有字段都从 mock 路由层调用时显式传入，避免本模块再做参数推导。
    steps_detail（0037）：前后置步骤执行明细一行合记
    {"pre": [...], "post": [...]}，单步 {op_name, ms, status, error?,
    captured_vars, captured(掩码), sql_trunc?, url?}；无步骤时传 None。

    upstream_refs（0053）：本次响应引用到的上游快照
    [{"kind": "api"|"example", "id": 12, "snapshot_id": 5, "at": "..."}]；
    只记引用关系，不存上游响应体，也不含 session_key（见 mock.py 的调用点）。
    """
    log = RequestLog(
        project_id=project_id,
        api_id=api_id,
        api_name=_fit(api_name, 200),
        example_id=example_id,
        example_name=_fit(example_name, 100),
        request_method=_fit(request_method, 10),
        request_path=_fit(request_path, 255),
        request_headers=_redact_request_headers(request_headers),
        request_query=request_query,
        request_body=_truncate_body(request_body),
        response_status=response_status,
        response_headers=response_headers,
        response_body=_truncate_body(response_body),
        latency_ms=latency_ms,
        delay_ms=delay_ms or 0,
        total_ms=(latency_ms or 0) + (delay_ms or 0),
        client_ip=_fit(client_ip, 50),
        matched_rule=_fit(matched_rule, 100),
        steps_detail=steps_detail,
        upstream_refs=upstream_refs,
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
        # 列宽类失败（1406）重试时必须把这两列也截短/清掉，否则重试仍撞同一错误
        log.request_path = _fit(log.request_path, 255)
        log.client_ip = _fit(log.client_ip, 50)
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
