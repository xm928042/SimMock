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

from app.utils.datetimes import local_tz

# 时间参数的可接受类型：datetime / int(秒) / int(毫秒) / str(isoformat)
TimeLike = Union[datetime, int, float, str]


def now() -> datetime:
    """当前**本机时区**时间。

    2026-10-12 产品口径变更：模板函数的时间输出一律用本机时区（原来是 UTC）。
    理由：用户在本机配模板、在本机看 mock 响应，UTC 会让 `${now()}` 比本机
    时钟少 8 小时，而模板作者要的就是"现在几点"。存储仍保持 UTC，这里只影响
    "函数吐出什么"。
    """
    return datetime.now(local_tz())


def now_ms() -> int:
    """当前毫秒时间戳（epoch ms 无时区属性，不受口径变更影响）。"""
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def now_iso() -> str:
    """当前 ISO8601 字符串（带本机时区偏移，如 2026-10-12T14:55:30+08:00）。"""
    return datetime.now(local_tz()).isoformat()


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
        dt = datetime.fromisoformat(normalized)
        # naive 串按**本机时区**解释：手写的字符串、捕获进来的变量值，用户
        # 心里的时间都是本机时间。贴 UTC 会让 date_format 之类少 8 小时
        # （与 date_parse 同一口径，2026-10-12 统一）。
        return dt if dt.tzinfo else dt.replace(tzinfo=local_tz())
    raise TypeError(f"无法把 {type(value).__name__} 转成 datetime")


def date_format(value: TimeLike, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """格式化时间值为字符串。"""
    return _to_datetime(value).strftime(fmt)


def date_parse(text: str, fmt: str = "%Y-%m-%d %H:%M:%S") -> datetime:
    """按指定格式解析时间字符串，返回**本机时区** aware datetime。

    参数名是手册教的 `text`（`date_parse(text, fmt=...)`），不是内部的 `value`。
    """
    dt = datetime.strptime(text, fmt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz())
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
