"""请求日志写入器（WP13：低延迟异步批量 + 低峰同步写穿）。

设计目标：mock 响应不等待日志 INSERT。高 QPS 下日志是第一个瓶颈，
V1 每请求同步 insert 会把 DB 延迟直接叠到响应上。

策略（自适应，不是无条件异步）：
- **低峰/单请求**：队列为空且没有并发写时，仍然同步写穿。这样「调用完立刻
  在日志页看到」的体感不变，也兼容既有测试与依赖返回值的调用方。
- **并发/高峰**：第一个请求同步写，其余请求把日志放进进程内 asyncio.Queue，
  后台协程每 500ms 或每 100 条批量 executemany 落库。
- **可靠性**：队列满则丢弃并计数（best-effort，绝不阻塞 mock）；后台批量失败
  时逐条降级重试（去掉大字段）；进程退出时 flush 剩余队列。
- 多 worker 各写各的队列，不需要跨进程协调；日志行本身无唯一约束。

环境变量：
- MOCKAPI_LOG_ASYNC=0 关闭异步（全部同步，便于排障）
- MOCKAPI_LOG_ASYNC_BATCH=100
- MOCKAPI_LOG_ASYNC_INTERVAL_MS=500
- MOCKAPI_LOG_QUEUE_MAX=1000
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.models.request_log import RequestLog

logger = logging.getLogger(__name__)

# 单条日志 body 字段的字节上限（写入前截断）。MySQL MEDIUMTEXT 上限 16MB，
# 这里取更保守的 256KB：日志的价值在可读性，不在全量归档。
_MAX_LOG_BODY_BYTES = 256 * 1024


def _env_int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


_ASYNC_ENABLED = os.environ.get("MOCKAPI_LOG_ASYNC", "1").strip().lower() not in {
    "0", "false", "no", "off",
}
_BATCH_SIZE = _env_int("MOCKAPI_LOG_ASYNC_BATCH", 100, 1, 5000)
_FLUSH_INTERVAL_S = _env_int("MOCKAPI_LOG_ASYNC_INTERVAL_MS", 500, 50, 60_000) / 1000
_QUEUE_MAX = _env_int("MOCKAPI_LOG_QUEUE_MAX", 1000, 1, 100_000)

_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_QUEUE_MAX)
_queue_loop: asyncio.AbstractEventLoop | None = None
_worker: asyncio.Task | None = None
_flush_active = False
_sync_inflight = 0
_dropped = 0
_flushed = 0
_failed = 0


def _bind_loop() -> None:
    """测试/多 loop 场景下把队列与 worker 绑到当前 loop。

    生产进程只有一个 loop，这段是 no-op。pytest 每个用例一个新 loop；
    asyncio.Queue 的 waiter 会绑在创建时的 loop 上，跨 loop 复用会出现
    `Event loop is closed`。队列里未落库的条目在切 loop 时丢弃（best-effort）。
    """
    global _queue, _worker, _queue_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _queue_loop is not loop:
        _queue = asyncio.Queue(maxsize=_QUEUE_MAX)
        _worker = None
        _queue_loop = loop


def queue_stats() -> dict[str, Any]:
    """日志队列状态，供 /health/ready 与运维脚本使用。"""
    return {
        "ok": True,
        "enabled": _ASYNC_ENABLED,
        "size": _queue.qsize(),
        "maxsize": _QUEUE_MAX,
        "batch": _BATCH_SIZE,
        "interval_ms": int(_FLUSH_INTERVAL_S * 1000),
        "dropped": _dropped,
        "flushed": _flushed,
        "failed": _failed,
        "worker_running": _worker is not None and not _worker.done(),
    }


#: 落库前必须脱敏的请求头（小写）：`X-Mock-Session` 是上游快照的关联键，
#: 不是鉴权 —— 但项目成员能看到调用日志，读到别人的会话值后就能带同一个头
#: 把伪造快照写进受害者的会话（审计 S-1 实测）。模板侧 `${request.headers.*}`
#: 仍用未脱敏的原值，不影响既有渲染。
#:
#: 调用日志对 viewer 与公开项目访客可读，因此标准鉴权头也必须掩码；否则
#: 任何人读一条日志就能拿到调用方的 Authorization/Cookie。响应侧同理，
#: `Set-Cookie` 不应通过日志二次分发。
_REDACT_REQUEST_HEADERS = frozenset({
    "x-mock-session",
    "authorization",
    "proxy-authorization",
    "cookie",
    "x-api-key",
    "x-auth-token",
})
_REDACT_RESPONSE_HEADERS = frozenset({"set-cookie"})
_REDACTED = "***"

# 头/查询/JSON 字段名里的敏感词。头名有固定清单，但用户自定义头、查询参数
# 与 JSON body 的键不可枚举，必须按词根兜底（`access_token`、`client_secret`、
# `db_password` 等）。只匹配完整词根，避免把 `monkey`、`keyboard` 误伤。
_SENSITIVE_FIELD_RE = re.compile(
    r"(?:^|[-_.])(?:authorization|cookie|token|secret|password|passwd|pwd|"
    r"api[-_]?key|apikey|credential|private[-_]?key|session)(?:$|[-_.])",
    re.IGNORECASE,
)


def _sensitive_name(name: Any) -> bool:
    text = str(name)
    lowered = text.lower()
    if lowered in _REDACT_REQUEST_HEADERS or _SENSITIVE_FIELD_RE.search(lowered):
        return True
    # camelCase（refreshToken/apiKey）拆成 snake_case 再匹配；只按小写匹配
    # 会漏掉这类前端/JS 生态常见命名。
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text).lower()
    return bool(_SENSITIVE_FIELD_RE.search(snake))


def _redact_value(value: Any) -> Any:
    """递归脱敏 JSON 值：命中敏感键的整棵子树替换为 ***。"""
    if isinstance(value, dict):
        return {
            k: (_REDACTED if _sensitive_name(k) else _redact_value(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    return value


def redact_query(query: dict[str, Any] | None) -> dict[str, Any] | None:
    """查询参数同样可能带 `?token=` / `?api_key=`，落库前按敏感键掩码。"""
    if not query:
        return query
    return {
        k: (_REDACTED if _sensitive_name(k) else v) for k, v in query.items()
    }


def redact_body(body: str | None, headers: dict[str, Any] | None) -> str | None:
    """按 Content-Type 脱敏请求/响应体。

    JSON 走结构解析（保留字段名、只换敏感值）；form 表单按键掩码；
    其它类型（纯文本、XML、二进制）无法可靠识别字段，原样保留。
    解析失败不抛异常：日志详情不能因为一条脏 body 打不开。
    """
    if not body:
        return body
    ctype = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "content-type":
            ctype = str(v).lower()
            break
    # 不只看 Content-Type：客户端可以不声明/伪造 text/plain 逃避脱敏。
    # 形似 JSON 的 body 一律尝试结构化掩码，解析失败再原样返回。
    if "json" in ctype or body.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(body)
        except Exception:
            return body
        redacted = _redact_value(parsed)
        if redacted == parsed:
            return body
        try:
            return json.dumps(redacted, ensure_ascii=False)
        except Exception:
            return body
    if "application/x-www-form-urlencoded" in ctype:
        try:
            pairs = parse_qsl(body, keep_blank_values=True)
        except Exception:
            return body
        return urlencode([
            (k, _REDACTED if _sensitive_name(k) else v) for k, v in pairs
        ])
    return body


def _redact_headers(
    headers: dict[str, Any] | None, names: frozenset[str]
) -> dict[str, Any] | None:
    """复制一份头并把敏感值掩码；None 原样返回。"""
    if not headers:
        return headers
    out: dict[str, Any] = {}
    for k, v in headers.items():
        out[k] = (
            _REDACTED if str(k).lower() in names or _sensitive_name(k) else v
        )
    return out


def redact_request_headers(headers: dict[str, Any] | None) -> dict[str, Any] | None:
    """读路径也掩码：历史日志可能是脱敏上线前写入的。"""
    return _redact_headers(headers, _REDACT_REQUEST_HEADERS)


def redact_response_headers(headers: dict[str, Any] | None) -> dict[str, Any] | None:
    """读路径也掩码响应头（Set-Cookie）。"""
    return _redact_headers(headers, _REDACT_RESPONSE_HEADERS)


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


def _build_payload(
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
    delay_ms: int | None,
    steps_detail: dict[str, Any] | None,
    upstream_refs: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "api_id": api_id,
        "api_name": _fit(api_name, 200),
        "example_id": example_id,
        "example_name": _fit(example_name, 100),
        "request_method": _fit(request_method, 10),
        "request_path": _fit(request_path, 255),
        "request_headers": _redact_headers(request_headers, _REDACT_REQUEST_HEADERS),
        "request_query": redact_query(request_query),
        "request_body": _truncate_body(redact_body(request_body, request_headers)),
        "response_status": response_status,
        "response_headers": _redact_headers(response_headers, _REDACT_RESPONSE_HEADERS),
        "response_body": _truncate_body(redact_body(response_body, response_headers)),
        "latency_ms": latency_ms,
        "delay_ms": delay_ms or 0,
        "total_ms": (latency_ms or 0) + (delay_ms or 0),
        "client_ip": _fit(client_ip, 50),
        "matched_rule": _fit(matched_rule, 100),
        "steps_detail": steps_detail,
        "upstream_refs": upstream_refs,
    }


def _to_model(payload: dict[str, Any]) -> RequestLog:
    return RequestLog(**payload)


def _strip_large_fields(log: RequestLog) -> None:
    """重试前去掉可能是问题源的大字段，保留最小可追溯信息。"""
    log.request_headers = None
    log.request_query = None
    log.request_body = None
    log.response_headers = None
    log.response_body = None
    log.request_path = _fit(log.request_path, 255)
    log.client_ip = _fit(log.client_ip, 50)


async def _write_sync(session: AsyncSession, payload: dict[str, Any]) -> RequestLog:
    """同步写一条（调用方 session，commit）。失败重试一次后放弃。"""
    log = _to_model(payload)
    session.add(log)
    try:
        await session.commit()
    except Exception as exc:  # noqa: BLE001 —— 日志失败绝不能打断响应
        logger.warning("request_logs 写入失败，降级重试: %s", exc)
        await session.rollback()
        _strip_large_fields(log)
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


async def _flush_batch() -> None:
    """把队列里最多 batch 条日志批量落库；失败逐条降级。"""
    global _flush_active, _flushed, _failed
    if _queue.empty():
        return
    items: list[dict[str, Any]] = []
    while len(items) < _BATCH_SIZE and not _queue.empty():
        try:
            items.append(_queue.get_nowait())
        except asyncio.QueueEmpty:  # pragma: no cover —— 竞态兜底
            break
    if not items:
        return
    _flush_active = True
    try:
        async with SessionLocal() as session:
            session.add_all([_to_model(p) for p in items])
            try:
                await session.commit()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "request_logs 批量写入失败（%d 条），逐条降级: %s", len(items), exc
                )
                await session.rollback()
                for payload in items:
                    try:
                        async with SessionLocal() as one:
                            saved = await _write_sync(one, payload)
                        if saved.id is None:
                            _failed += 1
                        else:
                            _flushed += 1
                    except Exception:  # noqa: BLE001
                        _failed += 1
            else:
                _flushed += len(items)
    except Exception:  # noqa: BLE001 —— 连接都建不起来时整批失败
        logger.exception("request_logs 批量 flush 无法建立连接，丢弃 %d 条", len(items))
        _failed += len(items)
    finally:
        _flush_active = False


async def _worker_loop() -> None:
    while True:
        try:
            await asyncio.sleep(_FLUSH_INTERVAL_S)
            # 队列积压超过一批时连续 flush，避免 500ms 只能排空一批。
            while _queue.qsize() >= _BATCH_SIZE:
                await _flush_batch()
            await _flush_batch()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— 后台失败不能拖垮进程
            logger.exception("request_logs 后台 flush 失败，下个周期重试")


def _ensure_worker() -> None:
    global _worker
    if not _ASYNC_ENABLED:
        return
    _bind_loop()
    if not _ASYNC_ENABLED:
        return
    if _worker is not None and not _worker.done():
        return
    try:
        _worker = asyncio.create_task(_worker_loop(), name="request-log-flush")
    except RuntimeError:  # 没有运行中的 loop（理论上 write_log 不会走到）
        _worker = None


async def start() -> None:
    """启动后台 flush 协程（lifespan 调用；测试可直接 await）。"""
    _bind_loop()
    _ensure_worker()


async def stop() -> None:
    """停协程并 flush 剩余队列；DB 不可用时只记录，不阻塞退出。"""
    global _worker
    _bind_loop()
    task, _worker = _worker, None
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    try:
        while not _queue.empty():
            await _flush_batch()
    except Exception:  # noqa: BLE001
        logger.exception("退出前 flush request_logs 失败")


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
    """写一条 request_logs（best-effort，绝不抛异常打断 mock 响应）。

    低峰同步写穿（返回值带 id，调用方/测试可立即查）；并发或高峰入队，
    后台批量落库，返回的对象仅用于兼容调用签名（id 可能为 None）。
    """
    global _dropped, _sync_inflight
    _bind_loop()
    payload = _build_payload(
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
        delay_ms=delay_ms,
        steps_detail=steps_detail,
        upstream_refs=upstream_refs,
    )

    if not _ASYNC_ENABLED:
        return await _write_sync(session, payload)

    # 低峰/无并发：同步写穿，保留「调用完立刻可查」的语义。
    # 注意不要把 worker 启在这里：纯同步的测试/低峰进程不需要常驻 task。
    if _sync_inflight == 0 and _queue.empty() and not _flush_active:
        _sync_inflight += 1
        try:
            return await _write_sync(session, payload)
        finally:
            _sync_inflight -= 1

    _ensure_worker()
    try:
        _queue.put_nowait(payload)
    except asyncio.QueueFull:
        _dropped += 1
        if _dropped == 1 or _dropped % 1000 == 0:
            logger.warning(
                "request_logs 队列已满（%d），丢弃日志累计 %d 条",
                _QUEUE_MAX, _dropped,
            )
    return _to_model(payload)
