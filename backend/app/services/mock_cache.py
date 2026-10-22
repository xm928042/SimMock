"""Mock 热路径的进程内配置缓存（WP14）。

设计约束（challenger 审计 P0）：
- **不缓存 MatchResult**：example 由 header/query/body 动态选出，缓存整条结果会把
  A 模板返回给 B 请求。这里只缓存「项目行 / 候选 API / 某 API 的 examples」三类
  只读快照，选择逻辑每次重跑。
- **写操作立即失效**：ORM 的 after_flush 监听 Project/Api/ApiExample，任何写事务
  提交前清空缓存；多 worker 场景靠 1s 短 TTL 兜底（保存后立刻调最多旧 1s）。
- **不缓存大字段副本**：直接持有 ORM 行对象（列已加载），不复制 response_body，
  避免 MEDIUMTEXT 双份内存；条目数有上限，超出按最旧淘汰。
"""

from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.models.api import Api
from app.models.example import ApiExample
from app.models.project import Project

_TTL_S = max(0.0, int(os.getenv("MOCKAPI_MOCK_CACHE_TTL_MS", "1000")) / 1000.0)
_MAX_ENTRIES = max(0, int(os.getenv("MOCKAPI_MOCK_CACHE_ENTRIES", "256")))
_MAX_BYTES = max(0, int(os.getenv("MOCKAPI_MOCK_CACHE_BYTES", str(32 * 1024 * 1024))))
_ENABLED = _MAX_ENTRIES > 0 and _TTL_S > 0 and _MAX_BYTES > 0

_lock = threading.Lock()
_data: "OrderedDict[tuple[str, Any], tuple[float, Any, int]]" = OrderedDict()
_total_bytes = 0
_hits = 0
_misses = 0


def _get(key: tuple[str, Any]) -> Any | None:
    global _hits, _misses
    if not _ENABLED:
        return None
    now = time.monotonic()
    with _lock:
        item = _data.get(key)
        if item is None:
            _misses += 1
            return None
        expires_at, value, _size = item
        if expires_at <= now:
            _data.pop(key, None)
            global _total_bytes
            _total_bytes -= _size
            _misses += 1
            return None
        _data.move_to_end(key)
        _hits += 1
        return value


def _put(key: tuple[str, Any], value: Any, *, size: int = 0) -> None:
    if not _ENABLED or size > _MAX_BYTES:
        return
    global _total_bytes
    with _lock:
        old = _data.pop(key, None)
        if old is not None:
            _total_bytes -= old[2]
        _data[key] = (time.monotonic() + _TTL_S, value, size)
        _total_bytes += size
        _data.move_to_end(key)
        while _data and (len(_data) > _MAX_ENTRIES or _total_bytes > _MAX_BYTES):
            _, evicted = _data.popitem(last=False)
            _total_bytes -= evicted[2]


def clear() -> None:
    """测试/写路径用：清空全部缓存。"""
    global _total_bytes
    with _lock:
        _data.clear()
        _total_bytes = 0


def stats() -> dict[str, Any]:
    with _lock:
        return {
            "enabled": _ENABLED,
            "entries": len(_data),
            "max_entries": _MAX_ENTRIES,
            "max_bytes": _MAX_BYTES,
            "bytes": _total_bytes,
            "ttl_ms": int(_TTL_S * 1000),
            "hits": _hits,
            "misses": _misses,
        }


async def get_project(session: Any, code: str) -> Project | None:
    key = ("project", code)
    cached = _get(key)
    if cached is not None or key in _data:
        return cached
    from sqlalchemy import select

    value = (
        await session.execute(select(Project).where(Project.code == code))
    ).scalar_one_or_none()
    _put(key, value, size=256 if value is not None else 8)
    return value


async def get_candidates(session: Any, project_id: int, method: str) -> list[Api]:
    key = ("candidates", (project_id, method))
    cached = _get(key)
    if cached is not None or key in _data:
        return cached
    from sqlalchemy import select

    from app.services.mock_router import _MAX_MATCH_CANDIDATES

    rows = list(
        (
            await session.execute(
                select(Api)
                .where(Api.project_id == project_id, Api.method == method)
                .order_by(Api.id.asc())
                .limit(_MAX_MATCH_CANDIDATES + 1)
            )
        ).scalars().all()
    )
    _put(key, rows, size=sum(len(getattr(a, "path", "") or "") + 256 for a in rows))
    return rows


async def get_examples(session: Any, api_id: int) -> tuple[list[ApiExample], bool]:
    key = ("examples", api_id)
    cached = _get(key)
    if cached is not None or key in _data:
        return cached
    from app.services.mock_router import load_match_examples

    value = await load_match_examples(session, api_id)
    examples, _truncated = value
    size = 0
    for ex in examples:
        size += len(getattr(ex, "response_body", "") or "")
        size += len(str(getattr(ex, "response_headers", None) or ""))
        size += 512
    _put(key, value, size=size)
    return value


@event.listens_for(Session, "do_orm_execute")
def _invalidate_on_bulk(state: Any) -> None:
    """ORM 批量 update/delete 不经过 after_flush，单独兜一层。"""
    if getattr(state, "is_update", False) or getattr(state, "is_delete", False):
        clear()


@event.listens_for(Session, "after_flush")
def _invalidate_on_flush(session: Session, flush_context: Any) -> None:
    """任何 Project/Api/ApiExample 写事务都清缓存（单实例强一致）。"""
    for obj in list(session.new) + list(session.dirty) + list(session.deleted):
        if isinstance(obj, (Project, Api, ApiExample)):
            clear()
            return
