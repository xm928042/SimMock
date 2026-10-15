"""探针断言引擎（基准 v2）。

纯 Python、零 LLM token、**不 import app.***——可独立单测。
JSONPath 子集：$.a.b[0].c、$['user-id']、$['x[0]']、$.姓名、$.a[-1]。
不支持通配 / 递归 / 过滤表达式（不引入 jsonpath-ng 依赖）。

2026-10-15 对抗验证修复（subagent 审计发现，逐条有回归测试）：
- P1-1 eq/eq_path/one_of 的布尔护栏改为**递归**（{"a":True} vs {"a":1} 原先绕过）
- P1-2 distinct 用**规范化键**而非 repr（键序不同原先被误判为「不同」）
- P1-3 断言配置错误返回干净失败，不抛异常（原先 between 缺 max 会 TypeError）
- P1-4 absent 遇到**路径语法非法**判失败（原先静默永真）
- P1-5 方括号按**匹配引号**解析，键名含 `]` 可用
"""

from __future__ import annotations

import json
import re
from typing import Any


class PathError(Exception):
    """路径不存在或写法非法。

    syntax=True 表示**写法非法**（与「合法路径但键不存在」区分开）——
    absent 断言必须据此判失败，否则写错路径会静默永真。
    """

    def __init__(self, message: str, syntax: bool = False):
        super().__init__(message)
        self.syntax = syntax


def resolve_path(doc: Any, path: str) -> Any:
    """按 JSONPath 子集取值；不存在或非法抛 PathError。"""
    if not path or not path.startswith("$"):
        raise PathError(f"path 必须以 $ 开头：{path!r}", syntax=True)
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
                raise PathError(f"空属性名：{path!r}", syntax=True)
            if not isinstance(cur, dict) or key not in cur:
                raise PathError(f"路径不存在：{path!r}（在 {key!r} 处）")
            cur = cur[key]
            i = j
        elif ch == "[":
            # P1-5：引号键按**匹配的引号**找结尾，键名里含 ] 也能取到
            if i + 1 < n and path[i + 1] in ("'", '"'):
                q = path[i + 1]
                endq = path.find(q, i + 2)
                if endq < 0:
                    raise PathError(f"引号未闭合：{path!r}", syntax=True)
                key = path[i + 2 : endq]
                if endq + 1 >= n or path[endq + 1] != "]":
                    raise PathError(f"方括号未闭合：{path!r}", syntax=True)
                if not isinstance(cur, dict) or key not in cur:
                    raise PathError(f"路径不存在：{path!r}（在 {key!r} 处）")
                cur = cur[key]
                i = endq + 2
            else:
                end = path.find("]", i)
                if end < 0:
                    raise PathError(f"方括号未闭合：{path!r}", syntax=True)
                token = path[i + 1 : end]
                # L3：int() 太宽松（'1_0'→10、'+1'→1、' 1'→1），只接受严格十进制
                if not re.fullmatch(r"-?\d+", token):
                    raise PathError(f"非法索引：{token!r}（{path!r}）", syntax=True)
                idx = int(token)
                if not isinstance(cur, list) or not (-len(cur) <= idx < len(cur)):
                    raise PathError(f"索引越界：{path!r}")
                cur = cur[idx]
                i = end + 1
        else:
            raise PathError(f"非法字符 {ch!r}：{path!r}", syntax=True)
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


def strict_equal(a: Any, b: Any) -> bool:
    """递归严格相等：布尔与数字**不**相等（True != 1），其余按 Python 语义。

    P1-1：顶层类型护栏挡不住容器——{"a": True} == {"a": 1} 在 Python 里成立，
    所以必须递归比较。
    """
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            return False
        return all(strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def canon_key(v: Any) -> Any:
    """值的规范化键（用于 distinct）。

    P1-2：用 repr 会把「键序不同」误判为不同，且 1 与 1.0 会被判成不同。
    规范化后：字典按键序无关比较，数字按数值比较，布尔与数字分开。
    """
    if isinstance(v, bool):
        return ("bool", v)
    if isinstance(v, (int, float)):
        # 不能 float(v)：≥2^53 的整数会丢精度，把**不同**的大整数判成同一个键
        # （雪花 ID / 纳秒时间戳必踩）→ distinct 对正确输出报失败。
        # 直接用原值即可：Python 里 hash(1)==hash(1.0) 且 1==1.0，
        # 所以 1 与 1.0 仍然同键；布尔已在上面的分支单独处理。
        return ("num", v)
    if isinstance(v, str):
        return ("str", v)
    if v is None:
        return ("null",)
    if isinstance(v, list):
        return ("list", tuple(canon_key(x) for x in v))
    if isinstance(v, dict):
        return ("dict", tuple(sorted((str(k), canon_key(x)) for k, x in v.items())))
    return ("other", repr(v))


_LEN_OPS = {"len_eq": lambda n, v: n == v, "len_gte": lambda n, v: n >= v,
            "len_lte": lambda n, v: n <= v}

# 数值比较（审计 A1 根因 2/3）：抓写死的占位常量（如时间戳写 0）与差一边界。
# 布尔被显式挡在外面——Python 里 True == 1，不挡会让 `gt` 在布尔上悄悄通过。
_CMP_OPS = {"gt": lambda a, v: a > v, "gte": lambda a, v: a >= v,
            "lt": lambda a, v: a < v, "lte": lambda a, v: a <= v}


def check_assert(doc: Any, spec: dict, ctx: Any = None) -> tuple[bool, str]:
    """执行单条断言，返回 (ok, detail)。detail 在失败时说明原因。

    断言配置本身写错（缺 min/max/offset、value 类型不对）返回**干净的失败**，
    不抛异常——异常会让校准测试变成 ERROR、让 gen_refs 无法区分「模型没生成好」
    与「断言配置崩了」（P1-3）。

    `ctx` 是**请求上下文**（probe 的 `context`）。只有 `eq_request` /
    `contains_request` 用它——它们把「回显/拼接请求里的值」直接写成断言，
    从而让「按探针值查表」的模板无法蒙过（第二轮审计根因 2）。
    """
    op = spec.get("op")
    if op == "distinct":
        raise ValueError("distinct 是跨探针断言，请用 check_cross_probe")
    path = spec.get("path")
    try:
        actual = resolve_path(doc, path)
        present, perr, psyntax = True, "", False
    except PathError as e:
        actual, present, perr, psyntax = None, False, str(e), e.syntax

    # L2/L1（2026-10-15 第二轮对抗验证）：以下两类是**配置错误**，
    # 不是「断言不满足」。它们会静默永真/恒假，让整条用例形同虚设。
    if not present and not isinstance(doc, (dict, list)) and path != "$":
        return False, f"路径 {path!r} 在标量/文本文档上无意义（配置错误）"
    if op in ("contains", "not_contains", "regex") and spec.get("value") == "":
        return False, f"{op} 的 value 不能为空串（配置错误）"

    if op == "absent":
        # P1-4：路径**语法非法**是配置错误，不能算「确实不存在」
        if psyntax:
            return False, f"absent 的路径写法非法（配置错误）：{perr}"
        return (True, "路径确实不存在") if not present else (False, f"期望不存在，实际 {actual!r}")
    if op == "exists":
        if psyntax:
            return False, f"exists 的路径写法非法（配置错误）：{perr}"
        return (True, "") if present else (False, perr)
    if not present:
        return False, perr

    value = spec.get("value")
    if op in ("eq", "ne") and "value" not in spec:
        # 静默变空断言（第二轮单元级审计 P0）：`spec.get("value")` 取到 None，
        # `ne` 于是对任何非 null 值恒真；`eq` 在 actual 恰为 None 时也通过。
        # 这类洞由「复制粘贴 / 忘了填」触发，不需要极端输入。
        return False, f"{op} 缺少 value（配置错误）"
    if op == "eq":
        return (True, "") if strict_equal(actual, value) else (
            False, f"期望 {value!r}，实际 {actual!r}"
                   + ("" if _json_type(actual) == _json_type(value)
                      else f"（类型 {_json_type(actual)} vs {_json_type(value)}）"))
    if op == "ne":
        return (True, "") if not strict_equal(actual, value) else (False, f"不应等于 {value!r}")
    if op == "type":
        t = _json_type(actual)
        return (True, "") if t == value else (False, f"期望类型 {value}，实际 {t}（{actual!r}）")
    if op in _LEN_OPS:
        if not hasattr(actual, "__len__"):
            return False, f"值无长度：{actual!r}"
        if isinstance(value, bool) or not isinstance(value, int):
            return False, f"{op} 的 value 必须是整数（配置错误）：{value!r}"
        if value < 0:
            # 长度不可能为负：`len_gte: -1` 对任何有长度的值恒真，`len_eq: -1` 恒假
            return False, f"{op} 的 value 不能为负（配置错误）：{value}"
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
        if not isinstance(value, str):
            # 否则 re.search(None, ...) 抛 TypeError，与本模块「配置错误干净失败」的契约冲突
            return False, f"regex 的 value 必须是字符串（配置错误）：{value!r}"
        try:
            hit = re.search(value, actual) is not None
        except re.error as e:
            return False, f"regex 的 value 不是合法正则（配置错误）：{value!r}（{e}）"
        return (True, "") if hit else (False, f"正则 {value!r} 未命中 {actual!r}")
    if op == "one_of":
        # P2-1：value 必须是列表，否则会静默降级成子串/键成员匹配
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"one_of 的 value 必须是列表（配置错误）：{value!r}")
        return (True, "") if any(strict_equal(actual, c) for c in value) else (
            False, f"{actual!r} 不在候选 {value!r} 中")
    if op == "between":
        lo, hi = spec.get("min"), spec.get("max")
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"between 只用于数字：实际 {_json_type(actual)}"
        if isinstance(lo, bool) or not isinstance(lo, (int, float)) or \
                isinstance(hi, bool) or not isinstance(hi, (int, float)):
            return False, f"between 需要数值 min/max（配置错误）：min={lo!r} max={hi!r}"
        return (True, "") if lo <= actual <= hi else (False, f"{actual!r} 不在 [{lo}, {hi}] 内")
    if op == "lookup_eq":
        # 按 key 字段在数组里定位元素，再断另一个字段的值。
        # 用于「配对关系」类需求（如 城市→区号）：one_of 只能断集合，断不了配对。
        kf, kx = spec.get("key_field"), spec.get("key_value")
        vf = spec.get("value_field")
        if not (isinstance(kf, str) and isinstance(vf, str)):
            return False, "lookup_eq 需要 key_field / value_field（配置错误）"
        # 缺 key_value → `e.get(kf)` 对**没有该键**的元素也返回 None，命中并放行；
        # 缺 value → 元素没有 value_field 时 got 也是 None，两个错误正好抵消成永真。
        if "key_value" not in spec:
            return False, "lookup_eq 缺少 key_value（配置错误）"
        if "value" not in spec:
            return False, "lookup_eq 缺少 value（配置错误）"
        if not isinstance(actual, list):
            return False, f"lookup_eq 的 path 必须指向数组：实际 {_json_type(actual)}"
        hit = [e for e in actual if isinstance(e, dict) and strict_equal(e.get(kf), kx)]
        if not hit:
            return False, f"数组里没有 {kf}={kx!r} 的元素"
        got = hit[0].get(vf)
        return (True, "") if strict_equal(got, value) else (
            False, f"{kf}={kx!r} 的 {vf} 期望 {value!r}，实际 {got!r}")
    if op == "eq_path":
        other = spec.get("value_path")
        if other == path:
            # 自比恒真（第二轮单元级审计 P0）——复制粘贴时把 value_path 填成同一路径
            return False, f"eq_path 的 value_path 与 path 相同（配置错误）：{path}"
        try:
            rhs = resolve_path(doc, other)
        except PathError as e:
            return False, f"对照路径取值失败：{e}"
        return (True, "") if strict_equal(actual, rhs) else (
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
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            return False, f"num_offset 需要数值 offset（配置错误）：{offset!r}"
        return (True, "") if actual == rhs + offset else (False, f"{actual!r} != {rhs!r} + {offset}")
    if op in ("eq_request", "contains_request"):
        cp = spec.get("ctx_path")
        if not isinstance(cp, str) or not cp:
            return False, f"{op} 需要 ctx_path（配置错误）：{cp!r}"
        if ctx is None:
            # 静默通过会让断言形同虚设——必须响亮失败
            return False, f"{op} 需要请求上下文，但调用方没传（配置错误）"
        try:
            want = resolve_path(ctx, cp)
        except PathError as e:
            return False, f"{op} 的 ctx_path 取值失败（配置错误）：{e}"
        if op == "eq_request":
            return (True, "") if strict_equal(actual, want) else (
                False, f"期望回显请求里的 {cp} = {want!r}，实际 {actual!r}")
        if not isinstance(actual, str):
            return False, f"contains_request 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if str(want) in actual else (
            False, f"{actual!r} 里不含请求的 {cp} = {want!r}（像是写死的）")
    if op == "all_items":
        # 根因 1（审计 A1）：只断 [0] 与 [N-1] 时，中间元素可以整个是空对象。
        # 这条把「首尾采样」换成「全元素覆盖」，且**不需要知道任何具体值**。
        if not isinstance(actual, list):
            return False, f"all_items 的 path 必须指向数组：实际 {_json_type(actual)}"
        if not actual:
            # 「每个元素都满足」在空数组上**永真**——那正是最阴的一类假信号
            return False, f"数组为空，all_items 无意义：{path}"
        sub, inner = spec.get("sub_path"), spec.get("inner")
        if not isinstance(sub, str) or not isinstance(inner, dict):
            return False, "all_items 需要 sub_path 与 inner（配置错误）"
        for i, elem in enumerate(actual):
            ok_i, detail_i = check_assert(elem, {**inner, "path": "$." + sub}, ctx=ctx)
            if not ok_i:
                return False, f"{path}[{i}].{sub} 不满足：{detail_i}"
        return True, ""
    if op in _CMP_OPS:
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"{op} 只用于数字：实际 {_json_type(actual)}"
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False, f"{op} 的 value 必须是数字（配置错误）：{value!r}"
        return (True, "") if _CMP_OPS[op](actual, value) else (
            False, f"{actual!r} 不满足 {op} {value!r}")
    if op in ("keys_subset", "keys_eq"):
        # 根因 4：intent 里的「不要 X / 不要信封」行为断言看不见，
        # 只能靠顶层键集合来钉。
        if not isinstance(actual, dict):
            return False, f"{op} 只用于对象：实际 {_json_type(actual)}"
        if not isinstance(value, (list, tuple)) or not all(isinstance(k, str) for k in value):
            return False, f"{op} 的 value 必须是字符串列表（配置错误）：{value!r}"
        got, want = set(actual.keys()), set(value)
        extra, missing = sorted(got - want), sorted(want - got)
        if op == "keys_subset":
            return (True, "") if not extra else (
                False, f"多出不该有的键：{extra}（实际键 {sorted(got)}）")
        return (True, "") if not extra and not missing else (
            False, f"键集合不符：多出 {extra}，缺少 {missing}")
    if op == "exact_items":
        # 根因 5（第二轮审计，实测复现）：`all_items` 只查指定 `sub_path`，
        # 于是「每个元素多带一个 junk 字段」在所有用例上都通过。
        # 这条要求每个元素的键集合**恰好**等于 fields。
        if not isinstance(actual, list):
            return False, f"exact_items 的 path 必须指向数组：实际 {_json_type(actual)}"
        if not actual:
            return False, f"数组为空，exact_items 无意义：{path}"
        fields = spec.get("fields")
        if not isinstance(fields, (list, tuple)) or not fields or \
                not all(isinstance(f, str) for f in fields):
            return False, f"exact_items 需要非空字符串列表 fields（配置错误）：{fields!r}"
        want = set(fields)
        for i, elem in enumerate(actual):
            if not isinstance(elem, dict):
                return False, f"{path}[{i}] 不是对象：{_json_type(elem)}"
            got = set(elem.keys())
            extra, missing = sorted(got - want), sorted(want - got)
            if extra or missing:
                return False, f"{path}[{i}] 字段集合不符：多出 {extra}，缺少 {missing}"
        return True, ""
    if op == "distinct_items":
        # 数组元素之间两两不同。补 all_items 的盲区：5 条订单全是同一个**合法**常量
        # 对象时，all_items 逐条都过（审计 A1 的 complex-02 攻击）。
        if not isinstance(actual, list):
            return False, f"distinct_items 的 path 必须指向数组：实际 {_json_type(actual)}"
        if len(actual) < 2:
            # 单元素的「两两不同」永真——显式失败，不给假信号
            return False, f"数组少于 2 个元素，distinct_items 无意义：{path}"
        sub = spec.get("sub_path")
        if not isinstance(sub, str):
            return False, "distinct_items 需要 sub_path（配置错误）"
        seen: dict[Any, int] = {}
        for i, elem in enumerate(actual):
            try:
                v = resolve_path(elem, "$." + sub)
            except PathError as e:
                return False, f"{path}[{i}].{sub} 取值失败：{e}"
            k = canon_key(v)
            if k in seen:
                return False, f"{path}[{seen[k]}].{sub} 与 [{i}].{sub} 取值相同（{v!r}）"
            seen[k] = i
        return True, ""
    raise ValueError(f"未知断言 op：{op!r}")


def check_cross_probe(outputs: dict[str, Any], spec: dict) -> tuple[bool, str]:
    """跨探针断言：distinct（指定路径的值两两不同）。"""
    if spec.get("op") != "distinct":
        raise ValueError(f"未知跨探针 op：{spec.get('op')!r}")
    names = list(spec.get("probes") or [])
    if len(names) < 2:
        # Review Focus #4：单探针时永真，必须显式报错
        raise ValueError(f"distinct 至少需要 2 个探针，实际 {len(names)}")
    if len(set(names)) != len(names):
        # 同名探针绕过上面的护栏：拿同一个探针跟自己比必然相同，
        # 把**配置错误**报成「断言失败」——归因会指错方向
        return False, f"distinct 的探针名重复（配置错误）：{names}"
    if "path" not in spec:
        return False, "distinct 缺少 path（配置错误）"
    path = spec["path"]
    seen: dict[Any, list[str]] = {}
    for name in names:
        if name not in outputs:
            return False, f"探针 {name!r} 无输出"
        try:
            v = resolve_path(outputs[name], path)
        except PathError as e:
            return False, f"探针 {name!r} 的 {path} 取值失败：{e}"
        seen.setdefault(canon_key(v), []).append(name)
    dup = {k: v for k, v in seen.items() if len(v) > 1}
    if dup:
        return False, f"以下探针的 {path} 取值相同：{dup}"
    return True, ""


def _template_directive_keys(template: str) -> set[str] | None:
    """解析模板 JSON，收集所有 `$` 指令键。**非 JSON（text 模式）返回 None。**

    为什么必须解析而不是子串匹配（2026-10-15 第二轮审计实测）：
    `value in template` 会被一个**死字符串**绕过——模板可以完全不用 `$switch`，
    只在别处塞个 `"note": "$switch"` 就满足「必须使用 $switch」。
    反向的 `template_absent` 也能被 `"\\u0024switch"` 绕过：
    字面量里没有 `$switch`，但 JSON 解析后**就是** `$switch`，且引擎真的会执行它。
    """
    try:
        doc = json.loads(template)
    except Exception:  # noqa: BLE001 —— text 模板不是 JSON
        return None
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(k, str) and k.startswith("$"):
                    found.add(k)
                walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(doc)
    return found


def check_template_assert(template: str, spec: dict) -> tuple[bool, str]:
    """模板级**结构**断言：看模板文本/结构，不看渲染产物。

    只用于 intent 明说「必须用 `$switch` / `$set`」这类**行为判定原理上看不见**
    的要求（审计 A1 根因 4）——`$if` 链能产生完全相同的输出。

    `$` 开头的需求按**解析后的指令键**判（不是子串）；其余按子串。
    """
    op = spec.get("op")
    value = spec.get("value")
    # 空串/纯空白 `in` 任何字符串都成立 → 永真，是最阴的一类假信号
    if not isinstance(value, str) or not value.strip():
        return False, f"{op} 的 value 必须是非空字符串（配置错误）：{value!r}"
    if op not in ("template_contains", "template_absent"):
        raise ValueError(f"未知模板断言 op：{op!r}")

    if value.startswith("$"):
        keys = _template_directive_keys(template)
        if keys is None:
            # text 模板没有 `$` 指令——要求它含 `$switch` 是用例写错。
            # 响亮失败，绝不退回子串静默放行（那正是被绕过的形态）。
            return False, (f"{op} 要求 `{value}`，但模板不是 JSON"
                           f"（text 模式没有 `$` 指令）——用例配置错误")
        present = value in keys
    else:
        present = value in template

    if op == "template_contains":
        return (True, "") if present else (
            False, f"模板里没有 {value!r}，但需求要求使用它")
    return (True, "") if not present else (
        False, f"模板里不该出现 {value!r}")
