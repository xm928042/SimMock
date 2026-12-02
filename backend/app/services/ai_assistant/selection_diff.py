"""选区外变更检测。

C4 生成整份模板后，服务端对 before/after 做结构级比较：
JSON 模板：双侧 ``json.loads`` 后深比较（缩进/空格/键序不算变更），
  选区按 before 原文中选中文本首次出现的位置映射到 JSON 路径；
非 JSON（HTML/纯文本）：``difflib.SequenceMatcher`` 行级 diff，
  排除选区行区间内的改动；
选区文本在 before 中找不到 → ``[{"unlocated": True}]``（诚实降级，
  前端显示「无法定位选区」，不弹二次确认也不静默）；
selection 为 None → 全量报差异（没有选区即没有「选区内」豁免）。

返回 list[dict]：每项 ``{"path": str, "before": str, "after": str}``
（值摘要截 120 字符），或 ``[{"unlocated": True}]``。永不抛异常
检测是提示性功能，检测器自身崩溃不该炸掉 diff 卡。
"""

from __future__ import annotations

import difflib
import json
from typing import Any

_VALUE_LIMIT = 120


def _clip(value: Any) -> str:
    """值摘要：截 120 字符（spec：值截 120）。"""
    text = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, default=str)
    return text if len(text) <= _VALUE_LIMIT else text[: _VALUE_LIMIT - 1] + "…"


def _json_leaves(obj: Any, prefix: str = "") -> dict[str, Any]:
    """把解析后的 JSON 展平成 {路径: 标量值}。

    数组用 [i] 下标，对象用 .key；标量（含 None/bool）为叶。
    路径风格与前端常读的 jsonpath 近似（$.data.msg 的省略根写法）。
    """
    leaves: dict[str, Any] = {}
    if isinstance(obj, dict):
        for key, val in obj.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            leaves.update(_json_leaves(val, child))
    elif isinstance(obj, list):
        for idx, val in enumerate(obj):
            leaves.update(_json_leaves(val, f"{prefix}[{idx}]"))
    else:
        leaves[prefix or "$"] = obj
    return leaves


def _first_offset(haystack: str, needle: str) -> int | None:
    idx = haystack.find(needle)
    return idx if idx >= 0 else None


def _json_diff(before: str, after: str, selection: dict[str, Any] | None) -> list[dict[str, Any]]:
    try:
        before_obj = json.loads(before)
        after_obj = json.loads(after)
    except (ValueError, TypeError):
        return _text_diff(before, after, selection)

    sel_text = selection.get("text") if isinstance(selection, dict) else None
    inside_prefixes: set[str] | None = None
    if isinstance(sel_text, str) and sel_text:
        offset = _first_offset(before, sel_text)
        if offset is None:
            # 选区在 before 里定位不到：诚实降级，不做半吊子比较
            return [{"unlocated": True}]
        # 选区映射：before 解析树中，「文本表示含选中文本」的叶子路径。
        # 用序列化表示做包含判断——值是字符串时直接比对原值；嵌套结构
        # （选区横跨多层）时把选区覆盖到的所有叶都豁免（宽松判定，
        # 宁可少报不误报：漏报由完整 diff 兜底，误报会骚扰用户）。
        inside_prefixes = set()
        for path, val in _json_leaves(before_obj).items():
            # 字符串叶也用 json.dumps 渲染：编辑器里选中的是 JSON 原文，
            # 字符串值带引号（"hello"），裸渲染比对不上。
            rendered = json.dumps(val, ensure_ascii=False, default=str)
            if sel_text in rendered:
                inside_prefixes.add(path)

    before_leaves = _json_leaves(before_obj)
    after_leaves = _json_leaves(after_obj)
    changes: list[dict[str, Any]] = []
    for path in sorted(set(before_leaves) | set(after_leaves)):
        old, new = before_leaves.get(path), after_leaves.get(path)
        if old == new:
            continue
        if inside_prefixes is not None and any(
            path == p or path.startswith(p + ".") or path.startswith(p + "[")
            for p in inside_prefixes
        ):
            continue  # 选区内（或其子树内）的改动不算选区外变更
        changes.append({"path": path, "before": _clip(old), "after": _clip(new)})
    return changes


def _selection_line_span(before: str, selection: dict[str, Any] | None) -> tuple[int, int] | None:
    """选区文本 → before 的行区间 [start_line, end_line]（0 基，含端）。

    优先用原文偏移（selection.start/end 是编辑器字符偏移），对不上时
    回落到文本查找。都失败返回 None（调用方按 unlocated 处理）。
    """
    if not isinstance(selection, dict):
        return None
    text = before
    start = selection.get("start")
    end = selection.get("end")
    sel_text = selection.get("text")
    lo = None
    if type(start) is int and type(end) is int and 0 <= start < end <= len(text):
        lo, hi = start, end
    if isinstance(sel_text, str) and sel_text:
        idx = text.find(sel_text)
        if idx >= 0:
            lo, hi = idx, idx + len(sel_text)
    if lo is None:
        return None
    start_line = text.count("\n", 0, lo)
    end_line = text.count("\n", 0, hi)
    return start_line, end_line


def _text_diff(before: str, after: str, selection: dict[str, Any] | None) -> list[dict[str, Any]]:
    """非 JSON：行级 diff，排除选区行区间。"""
    before_lines = before.splitlines()
    after_lines = after.splitlines()
    span = _selection_line_span(before, selection)
    if isinstance(selection, dict) and span is None:
        sel_text = selection.get("text")
        if isinstance(sel_text, str) and sel_text and sel_text not in before:
            return [{"unlocated": True}]
    changes: list[dict[str, Any]] = []
    sm = difflib.SequenceMatcher(None, before_lines, after_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        # 块可能跨选区边界（变异验证实测：两处改动被 SequenceMatcher
        # 合并成一个 opcode 时，块级排除会把选区外改动漏进摘要里）。
        # 按行拆开逐行归类：选区行区间内的行不计。
        for di in range(max(i2 - i1, j2 - j1)):
            bi, ai = i1 + di, j1 + di
            in_sel = span is not None and span[0] <= bi <= span[1]
            b_text = before_lines[bi] if bi < i2 else "(无)"
            a_text = after_lines[ai] if ai < j2 else "(无)"
            if in_sel or b_text == a_text:
                continue
            changes.append({
                "path": f"line {bi + 1}",
                "before": _clip(b_text),
                "after": _clip(a_text),
            })
    return changes


def outside_changes(
    before: str, after: str, selection: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """选区外变更检测单一入口。

        JSON 模板走结构比较；其余（含非法 JSON）走行级文本 diff。
        返回选区外变更列表，或 ``[{"unlocated": True}]``。
    """
    if not isinstance(before, str) or not isinstance(after, str):
        return []
    if before == after:
        return []
    stripped = before.strip()
    looks_like_json = stripped.startswith(("{", "[")) and stripped.endswith(("}", "]"))
    if looks_like_json:
        return _json_diff(before, after, selection)
    return _text_diff(before, after, selection)
