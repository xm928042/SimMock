"""契约校验断言求值（WP9）。

支持 source=status/header/body，op=eq/contains/regex/exists。
body.path 只支持 JSONPath 子集：`$`、`$.a.b`、`$.a[0].b`、`$['a-b']`；
不引入 jsonpath 依赖，解析失败按「路径不存在」返回。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

_MISSING = object()


@lru_cache(maxsize=256)
def _compile_regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _split_path(path: str) -> list[str | int] | None:
    if not path:
        return []
    if not path.startswith("$"):
        return None
    i = 1
    parts: list[str | int] = []
    while i < len(path):
        ch = path[i]
        if ch == ".":
            i += 1
            start = i
            while i < len(path) and path[i] not in ".[":
                i += 1
            if i == start:
                return None
            parts.append(path[start:i])
        elif ch == "[":
            end = path.find("]", i)
            if end < 0:
                return None
            token = path[i + 1:end].strip()
            if not token:
                return None
            if token[0] in "'\"" and token[-1] == token[0]:
                parts.append(token[1:-1])
            else:
                try:
                    parts.append(int(token))
                except ValueError:
                    return None
            i = end + 1
        else:
            return None
    return parts


def resolve_json_path(doc: Any, path: str) -> Any:
    """返回路径值；不存在返回内部哨兵（调用方用 found 判断）。"""
    parts = _split_path(path)
    if parts is None:
        return _MISSING
    cur = doc
    for part in parts:
        if isinstance(part, int):
            if not isinstance(cur, list) or part < 0 or part >= len(cur):
                return _MISSING
            cur = cur[part]
        else:
            if not isinstance(cur, dict) or part not in cur:
                return _MISSING
            cur = cur[part]
    return cur


def _render(value: Any) -> str:
    if value is _MISSING:
        return "<missing>"
    try:
        return json.dumps(value, ensure_ascii=False)[:300]
    except Exception:  # noqa: BLE001
        return str(value)[:300]


def _check_one(item: dict[str, Any], status: int, headers: dict[str, str], body_text: str) -> dict[str, Any]:
    source = item.get("source")
    op = item.get("op")
    path = item.get("path") or ""
    expected = item.get("expected")
    found = True
    actual: Any
    if source == "status":
        actual = status
    elif source == "header":
        lower = {str(k).lower(): v for k, v in headers.items()}
        actual = lower.get(path.lower(), _MISSING)
        found = actual is not _MISSING
    else:
        if path:
            try:
                doc = json.loads(body_text)
            except Exception:  # noqa: BLE001
                doc = _MISSING
            actual = _MISSING if doc is _MISSING else resolve_json_path(doc, path)
        else:
            actual = body_text
        found = actual is not _MISSING

    passed = False
    message = ""
    try:
        if op == "exists":
            passed = found and actual is not None
            if not passed:
                message = f"路径 {path or source} 不存在"
        elif not found:
            passed = False
            message = f"路径 {path or source} 不存在"
        elif op == "eq":
            # 前端输入框给的是字符串，status/数字字段按字符串等价比较；
            # 布尔仍按严格值，避免 "false" 被当成真。
            if isinstance(actual, bool) or isinstance(expected, bool):
                passed = actual is expected or actual == expected
            else:
                passed = actual == expected or str(actual) == str(expected)
        elif op == "contains":
            passed = isinstance(expected, str) and expected in str(actual)
        elif op == "regex":
            passed = isinstance(expected, str) and bool(_compile_regex(expected).search(str(actual)))
    except re.error as exc:
        message = f"正则非法：{exc}"
    if not passed and not message:
        message = f"期望 {_render(expected)}，实际 {_render(actual)}"
    return {
        "source": source,
        "path": path,
        "op": op,
        "expected": expected,
        "actual": None if actual is _MISSING else actual,
        "passed": passed,
        "message": "" if passed else message,
    }


def run_assertions(
    assertions: list[dict[str, Any]] | None,
    *,
    status: int,
    headers: dict[str, str],
    body_text: str,
) -> list[dict[str, Any]]:
    if not assertions:
        return []
    return [_check_one(item, status, headers, body_text) for item in assertions]
