"""父进程侧内容寻址的静态响应模板渲染缓存（P0-1）。

设计约束与安全边界：
- **绝不在父进程解析或求值模板**：首次请求仍必须进入可强杀的隔离渲染子进程
  （``render_isolated``）走完 JSON 解析、指令键/笔误校验、深度与输出上限、
  规范化序列化；仅当子进程确认 ``is_static=True`` 且成功返回时，父进程才把
  ``(is_json_mode, raw_body) -> output`` 写入本缓存。
- **内容寻址**：缓存 key 为 ``(is_json_mode, raw_body)``。只要模板正文或响应
  格式变化，key 自然未命中，无需额外失效逻辑；且绝不缓存 ``MatchResult``，
  不同请求条件匹配不同示例时不会串响应。
- **有界内存**：同时受条目数、单条字节上限与总字节上限约束，超限按 LRU 淘汰。
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Any


def _read_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return default


_MAX_ENTRIES = _read_int_env("SIMMOCK_STATIC_RENDER_CACHE_ENTRIES", 256)
_MAX_BYTES = _read_int_env("SIMMOCK_STATIC_RENDER_CACHE_BYTES", 32 * 1024 * 1024)
_MAX_ENTRY_BYTES = _read_int_env(
    "SIMMOCK_STATIC_RENDER_CACHE_MAX_ENTRY_BYTES", 256 * 1024
)

_lock = threading.Lock()
_items: "OrderedDict[tuple[bool, str], tuple[str, int]]" = OrderedDict()
_total_bytes = 0
_hits = 0
_misses = 0
_evictions = 0


def _enabled() -> bool:
    return _MAX_ENTRIES > 0 and _MAX_BYTES > 0 and _MAX_ENTRY_BYTES > 0


def get(is_json_mode: bool, raw_body: str) -> str | None:
    """命中返回缓存的渲染输出；未命中或已禁用返回 None。"""
    global _hits, _misses
    if not _enabled():
        return None
    key = (bool(is_json_mode), raw_body)
    with _lock:
        item = _items.get(key)
        if item is None:
            _misses += 1
            return None
        _items.move_to_end(key)
        _hits += 1
        return item[0]


def put(is_json_mode: bool, raw_body: str, output: str) -> None:
    """存入已由隔离渲染子进程验证为静态的模板输出。"""
    global _total_bytes, _evictions
    if not _enabled():
        return
    in_bytes = len(raw_body.encode("utf-8", errors="replace"))
    out_bytes = len(output.encode("utf-8", errors="replace"))
    if in_bytes > _MAX_ENTRY_BYTES or out_bytes > _MAX_ENTRY_BYTES:
        return
    entry_bytes = in_bytes + out_bytes
    if entry_bytes > _MAX_BYTES:
        return
    key = (bool(is_json_mode), raw_body)
    with _lock:
        old = _items.pop(key, None)
        if old is not None:
            _total_bytes -= old[1]
        _items[key] = (output, entry_bytes)
        _total_bytes += entry_bytes
        while _items and (len(_items) > _MAX_ENTRIES or _total_bytes > _MAX_BYTES):
            _, (_, evicted_bytes) = _items.popitem(last=False)
            _total_bytes -= evicted_bytes
            _evictions += 1


def clear() -> None:
    """清空缓存与统计计数（测试/排障用）。"""
    global _total_bytes, _hits, _misses, _evictions
    with _lock:
        _items.clear()
        _total_bytes = 0
        _hits = 0
        _misses = 0
        _evictions = 0


def stats() -> dict[str, Any]:
    """只读缓存状态，供指标与诊断接口使用。"""
    with _lock:
        return {
            "enabled": _enabled(),
            "entries": len(_items),
            "bytes": _total_bytes,
            "max_entries": _MAX_ENTRIES,
            "max_bytes": _MAX_BYTES,
            "max_entry_bytes": _MAX_ENTRY_BYTES,
            "hits": _hits,
            "misses": _misses,
            "evictions": _evictions,
        }
