"""时间相关函数。

设计：
- now()       返回 datetime（aware，UTC）
- now_ms()    返回当前毫秒时间戳 int
- now_iso()   返回 ISO8601 字符串（含时区）
- date_format(ts, fmt) 接受 datetime / int(s) / int(ms) / str(iso) 都行
- date_parse(s, fmt)   按指定格式解析
- date_add(ts, days=0, hours=0, minutes=0, seconds=0)  返回新的 datetime
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Union

# 时间参数的可接受类型：datetime / int(秒) / int(毫秒) / str(isoformat)
TimeLike = Union[datetime, int, float, str]


def now() -> datetime:
    """当前 UTC 时间。"""
    return datetime.now(timezone.utc)


def now_ms() -> int:
    """当前毫秒时间戳。"""
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def now_iso() -> str:
    """当前 ISO8601 字符串（含时区）。"""
    return datetime.now(timezone.utc).isoformat()


def _to_datetime(value: TimeLike) -> datetime:
    """把多种形态的时间值转成 aware datetime。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        # 区分秒与毫秒：> 10^11 时按毫秒处理（合理覆盖 2001 年以后）
        ts = float(value)
        if abs(ts) > 1e11:
            ts = ts / 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    if isinstance(value, str):
        # 容忍 'Z' 结尾
        normalized = value.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized)
    raise TypeError(f"无法把 {type(value).__name__} 转成 datetime")


def date_format(value: TimeLike, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """格式化时间值为字符串。"""
    return _to_datetime(value).strftime(fmt)


def date_parse(value: str, fmt: str = "%Y-%m-%d %H:%M:%S") -> datetime:
    """按指定格式解析时间字符串，返回 UTC aware datetime。"""
    dt = datetime.strptime(value, fmt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def date_add(
    value: TimeLike,
    days: int = 0,
    hours: int = 0,
    minutes: int = 0,
    seconds: int = 0,
) -> datetime:
    """对时间进行加减运算（任意字段可为负）。"""
    base = _to_datetime(value)
    return base + timedelta(
        days=days, hours=hours, minutes=minutes, seconds=seconds
    )


def export() -> dict[str, object]:
    return {
        "now": now,
        "now_ms": now_ms,
        "now_iso": now_iso,
        "date_format": date_format,
        "date_parse": date_parse,
        "date_add": date_add,
    }
