"""有状态存储函数（store 族，2026-08-30 域③「有状态 Mock」第一层）。

解决「先 POST 建单写状态 → 再 GET 查单返回该单」这类跨请求依赖场景：
- store.set(key, value, ttl_seconds?)  写入（返回 value，方便内联在模板里）
- store.get(key, default?)             读取（不存在返回 default，缺省 None）
- store.delete(key)                    删除
- store.keys(prefix?)                  列出匹配前缀的 key

实现：进程内字典 + 惰性 TTL 过期。单 worker 部署下即为共享内存；
重启后清空（对 Mock 场景可接受，手册已注明）。上限保护防内存膨胀。
"""

from __future__ import annotations

import time
from typing import Any

# 上限保护：key 数量与单值序列化体积（防把进程内存打爆）
_MAX_KEYS = 10_000
_MAX_VALUE_BYTES = 256 * 1024
_DEFAULT_TTL_S = 300

_store: dict[str, tuple[Any, float | None]] = {}


def _now() -> float:
    return time.monotonic()


def _evict_expired() -> None:
    expired = [k for k, (_, exp) in _store.items() if exp is not None and exp <= _now()]
    for k in expired:
        _store.pop(k, None)


def store_set(key: str, value: Any, ttl_seconds: int | None = None) -> Any:
    """写入一个键值（键必须非空字符串；返回 value 便于内联）。"""
    if not isinstance(key, str) or not key:
        raise ValueError("store.set 的 key 必须是非空字符串")
    import json as _json

    try:
        size = len(_json.dumps(value, default=str).encode("utf-8"))
    except TypeError:
        size = _MAX_VALUE_BYTES + 1
    if size > _MAX_VALUE_BYTES:
        raise ValueError(f"store.set 的值超过 {_MAX_VALUE_BYTES // 1024}KB 上限")
    _evict_expired()
    if key not in _store and len(_store) >= _MAX_KEYS:
        raise ValueError(f"store 键数量超过上限 {_MAX_KEYS}，请先清理或使用更短 TTL")
    ttl = _DEFAULT_TTL_S if ttl_seconds is None else max(1, int(ttl_seconds))
    _store[key] = (value, _now() + ttl)
    return value


def store_get(key: str, default: Any = None) -> Any:
    """读取键值；不存在或已过期返回 default。"""
    item = _store.get(key)
    if item is None:
        return default
    value, exp = item
    if exp is not None and exp <= _now():
        _store.pop(key, None)
        return default
    return value


def store_delete(key: str) -> bool:
    """删除键；返回是否存在。"""
    return _store.pop(key, None) is not None


def store_keys(prefix: str = "") -> list[str]:
    """列出匹配前缀的存活 key（触发惰性过期清理）。"""
    _evict_expired()
    return sorted(k for k in _store if k.startswith(prefix or ""))


def export() -> dict[str, object]:
    """注册为 store.* 命名空间（与 faker 同款命名空间对象模式）。"""

    class _StoreNS:
        set = staticmethod(store_set)
        get = staticmethod(store_get)
        delete = staticmethod(store_delete)
        keys = staticmethod(store_keys)

    return {"store": _StoreNS}
