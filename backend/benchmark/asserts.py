"""探针断言引擎（基准 v2）。

纯 Python、零 LLM token、**不 import app.***——可独立单测。
JSONPath 子集：$.a.b[0].c、$['user-id']、$.姓名、$.a[-1]。
不支持通配 / 递归 / 过滤表达式（不引入 jsonpath-ng 依赖）。
"""

from __future__ import annotations

import re
from typing import Any


class PathError(Exception):
    """路径不存在或写法非法。"""


def resolve_path(doc: Any, path: str) -> Any:
    """按 JSONPath 子集取值；不存在或非法抛 PathError。"""
    if not path or not path.startswith("$"):
        raise PathError(f"path 必须以 $ 开头：{path!r}")
    cur = doc
    i = 1
    n = len(path)
    while i < n:
        ch = path[i]
        if ch == ".":
            j = i + 1
            while j < n and path[j] not in ".[":
                j += 1
            key = path[i + 1 : j]
            if not key:
                raise PathError(f"空属性名：{path!r}")
            if not isinstance(cur, dict) or key not in cur:
                raise PathError(f"路径不存在：{path!r}（在 {key!r} 处）")
            cur = cur[key]
            i = j
        elif ch == "[":
            end = path.find("]", i)
            if end < 0:
                raise PathError(f"方括号未闭合：{path!r}")
            token = path[i + 1 : end]
            if token[:1] in ("'", '"') and token[-1:] == token[:1]:
                key = token[1:-1]
                if not isinstance(cur, dict) or key not in cur:
                    raise PathError(f"路径不存在：{path!r}（在 {key!r} 处）")
                cur = cur[key]
            else:
                try:
                    idx = int(token)
                except ValueError as e:
                    raise PathError(f"非法索引：{token!r}（{path!r}）") from e
                if not isinstance(cur, list) or not (-len(cur) <= idx < len(cur)):
                    raise PathError(f"索引越界：{path!r}")
                cur = cur[idx]
            i = end + 1
        else:
            raise PathError(f"非法字符 {ch!r}：{path!r}")
    return cur


def _json_type(v: Any) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if v is None:
        return "null"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "unknown"


_LEN_OPS = {"len_eq": lambda n, v: n == v, "len_gte": lambda n, v: n >= v,
            "len_lte": lambda n, v: n <= v}


def check_assert(doc: Any, spec: dict) -> tuple[bool, str]:
    """执行单条断言，返回 (ok, detail)。detail 在失败时说明原因。"""
    op = spec.get("op")
    if op == "distinct":
        raise ValueError("distinct 是跨探针断言，请用 check_cross_probe")
    path = spec.get("path")
    try:
        actual = resolve_path(doc, path)
        present, perr = True, ""
    except PathError as e:
        actual, present, perr = None, False, str(e)

    if op == "absent":
        return (True, "路径确实不存在") if not present else (False, f"期望不存在，实际 {actual!r}")
    if op == "exists":
        return (True, "") if present else (False, perr)
    if not present:
        return False, perr

    value = spec.get("value")
    if op == "eq":
        # Review Focus #2：True == 1 在 Python 成立，先比布尔性再比值
        if isinstance(actual, bool) != isinstance(value, bool):
            return False, f"类型不符：期望 {_json_type(value)}，实际 {_json_type(actual)}（{actual!r}）"
        return (True, "") if actual == value else (False, f"期望 {value!r}，实际 {actual!r}")
    if op == "ne":
        return (True, "") if actual != value else (False, f"不应等于 {value!r}")
    if op == "type":
        t = _json_type(actual)
        return (True, "") if t == value else (False, f"期望类型 {value}，实际 {t}（{actual!r}）")
    if op in _LEN_OPS:
        if not hasattr(actual, "__len__"):
            return False, f"值无长度：{actual!r}"
        n = len(actual)
        return (True, "") if _LEN_OPS[op](n, value) else (False, f"长度 {n} 不满足 {op} {value}")
    if op == "contains":
        if not isinstance(actual, str) or not isinstance(value, str):
            return False, f"contains 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if value in actual else (False, f"{value!r} 不在 {actual!r} 中")
    if op == "not_contains":
        if not isinstance(actual, str) or not isinstance(value, str):
            return False, f"not_contains 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if value not in actual else (False, f"{value!r} 不应出现在 {actual!r} 中")
    if op == "regex":
        if not isinstance(actual, str):
            return False, f"regex 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if re.search(value, actual) else (False, f"正则 {value!r} 未命中 {actual!r}")
    if op == "one_of":
        return (True, "") if actual in value else (False, f"{actual!r} 不在候选 {value!r} 中")
    if op == "between":
        lo, hi = spec.get("min"), spec.get("max")
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"between 只用于数字：实际 {_json_type(actual)}"
        return (True, "") if lo <= actual <= hi else (False, f"{actual!r} 不在 [{lo}, {hi}] 内")
    if op == "eq_path":
        other = spec.get("value_path")
        try:
            rhs = resolve_path(doc, other)
        except PathError as e:
            return False, f"对照路径取值失败：{e}"
        if isinstance(actual, bool) != isinstance(rhs, bool):
            return False, f"类型不符：{_json_type(actual)} vs {_json_type(rhs)}"
        return (True, "") if actual == rhs else (
            False, f"{path} 的值 {actual!r} 不等于 {other} 的值 {rhs!r}")
    if op == "num_offset":
        other = spec.get("value_path")
        offset = spec.get("offset")
        try:
            rhs = resolve_path(doc, other)
        except PathError as e:
            return False, f"对照路径取值失败：{e}"
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"num_offset 只用于数字：实际 {_json_type(actual)}"
        if isinstance(rhs, bool) or not isinstance(rhs, (int, float)):
            return False, f"num_offset 的对照值必须是数字：实际 {_json_type(rhs)}"
        return (True, "") if actual == rhs + offset else (False, f"{actual!r} != {rhs!r} + {offset}")
    raise ValueError(f"未知断言 op：{op!r}")


def check_cross_probe(outputs: dict[str, Any], spec: dict) -> tuple[bool, str]:
    """跨探针断言：distinct（指定路径的值两两不同）。"""
    if spec.get("op") != "distinct":
        raise ValueError(f"未知跨探针 op：{spec.get('op')!r}")
    names = list(spec.get("probes") or [])
    if len(names) < 2:
        # Review Focus #4：单探针时永真，必须显式报错
        raise ValueError(f"distinct 至少需要 2 个探针，实际 {len(names)}")
    path = spec["path"]
    seen: dict[str, list[str]] = {}
    for name in names:
        if name not in outputs:
            return False, f"探针 {name!r} 无输出"
        try:
            v = resolve_path(outputs[name], path)
        except PathError as e:
            return False, f"探针 {name!r} 的 {path} 取值失败：{e}"
        seen.setdefault(repr(v), []).append(name)
    dup = {k: v for k, v in seen.items() if len(v) > 1}
    if dup:
        return False, f"以下探针的 {path} 取值相同：{dup}"
    return True, ""
