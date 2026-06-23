"""工具函数：JSON / 集合 / 兜底。"""

from __future__ import annotations

import json
from typing import Any, Iterable


def json_dumps(obj: Any, ensure_ascii: bool = False) -> str:
    """对象 → JSON 字符串（默认不转义中文）。"""
    return json.dumps(obj, ensure_ascii=ensure_ascii)


def json_parse(text: str) -> Any:
    """JSON 字符串 → 对象。"""
    return json.loads(text)


def default(value: Any, fallback: Any) -> Any:
    """value 为 None / 空字符串 / 空容器 时返回 fallback，否则返回 value。"""
    if value is None:
        return fallback
    if isinstance(value, (str, list, dict, tuple, set)) and len(value) == 0:
        return fallback
    return value


# 暴露给模板的 len / range / sum / max / min 都用 Python 内置即可，
# 注入它们是为了允许直接在 ${...} 里调用而不必访问"_"开头属性。
def _len(x: Any) -> int:
    return len(x)


def _range(*args: int) -> list[int]:
    """模板里 range 直接返回列表（避免出现 generator 渲染问题）。"""
    return list(range(*args))


def _sum(it: Iterable[float]) -> float:
    return sum(it)


def _max(it: Iterable[Any]):
    return max(it)


def _min(it: Iterable[Any]):
    return min(it)


def export() -> dict[str, object]:
    return {
        "json_dumps": json_dumps,
        "json_parse": json_parse,
        "default": default,
        "len": _len,
        "range": _range,
        "sum": _sum,
        "max": _max,
        "min": _min,
    }
