"""ID 生成相关函数。"""

from __future__ import annotations

import threading
import time
import uuid

_lock = threading.Lock()
_counter: dict[str, int] = {}


def uuid_v4() -> str:
    """标准 UUID v4 字符串（带破折号）。

    模板里以 uuid_v4() 调用，与函数库元数据 / 用户手册命名一致。
    """
    return str(uuid.uuid4())


def uuid_short() -> str:
    """8 字符短 UUID（取 uuid4 hex 前 8 位）。"""
    return uuid.uuid4().hex[:8]


# 极简 snowflake：41 位时间戳(ms) + 23 位本地计数器
# 仅用于 mock，无需跨机器唯一。
_snowflake_counter = 0
_snowflake_lock = threading.Lock()
_EPOCH_MS = 1_700_000_000_000  # 大概 2023 年某天，避免数字太大


def snowflake() -> int:
    """生成一个 64 位整数 ID。

    结构：[41 位 ms 相对时间][23 位进程内自增]，单实例内严格递增。
    """
    global _snowflake_counter
    with _snowflake_lock:
        _snowflake_counter = (_snowflake_counter + 1) & 0x7FFFFF  # 23 bit
        ts = int(time.time() * 1000) - _EPOCH_MS
        return (ts << 23) | _snowflake_counter


def incr(key: str = "default") -> int:
    """进程内全局自增计数器，初始值 0，每次返回新的值（从 1 开始）。"""
    with _lock:
        _counter[key] = _counter.get(key, 0) + 1
        return _counter[key]


def _reset_counters() -> None:
    """仅供测试用：清空 incr 计数器。"""
    with _lock:
        _counter.clear()


def export() -> dict[str, object]:
    return {
        "uuid_v4": uuid_v4,
        "uuid_short": uuid_short,
        "snowflake": snowflake,
        "incr": incr,
    }
