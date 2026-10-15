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
    # JSON 里 `path` 写成数字/布尔是常见手误；不挡会 AttributeError 穿透
    if not isinstance(path, str):
        raise PathError(f"路径必须是字符串（配置错误）：{path!r}", syntax=True)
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
        # 不能 str(k)：数字键 1 与字符串键 "1" 会归一成同一个键，
        # 而 strict_equal 在别处是区分类型的——同一模块不该有两套类型哲学
        pairs = [((type(k).__name__, k), canon_key(x)) for k, x in v.items()]
        return ("dict", tuple(sorted(pairs, key=lambda kv: repr(kv[0]))))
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
            # 干净失败而非抛异常：与本模块「配置错误返回 (False, detail)」的契约一致
            return False, f"one_of 的 value 必须是列表（配置错误）：{value!r}"
        return (True, "") if any(strict_equal(actual, c) for c in value) else (
            False, f"{actual!r} 不在候选 {value!r} 中")
    if op == "between":
        lo, hi = spec.get("min"), spec.get("max")
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"between 只用于数字：实际 {_json_type(actual)}"
        if isinstance(lo, bool) or not isinstance(lo, (int, float)) or \
                isinstance(hi, bool) or not isinstance(hi, (int, float)):
            return False, f"between 需要数值 min/max（配置错误）：min={lo!r} max={hi!r}"
        if lo > hi:
            return False, f"between 的 min > max（配置错误）：min={lo!r} max={hi!r}"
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
        # 必须 `kf in e`：只用 `e.get(kf)` 时，**没有该键**的元素返回 None，
        # 会命中 `key_value: null` 的查询（显式 null 绕过了「缺 key_value」护栏）
        hit = [e for e in actual
               if isinstance(e, dict) and kf in e and strict_equal(e[kf], kx)]
        if not hit:
            return False, f"数组里没有 {kf}={kx!r} 的元素"
        got = hit[0].get(vf)
        return (True, "") if strict_equal(got, value) else (
            False, f"{kf}={kx!r} 的 {vf} 期望 {value!r}，实际 {got!r}")
    if op in ("eq_path", "num_offset") and _norm_path(spec.get("value_path")) == _norm_path(path):
        # 自比恒真。`$.a` 与 `$['a']` 是同一路径——字面串比较挡不住换写法。
        return False, f"{op} 的 value_path 与 path 指向同一路径（配置错误）：{path}"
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
    if op == "max_decimals":
        # intent 说「两位小数」，而 `between`/`num_kind` 都不查**小数位数**
        # （第五轮审计：`random_float(0,10000,6)` 照样过）。
        # 语义是「**至多** N 位」——JSON 数字表达不了尾随零，所以「恰好两位」
        # 无法与「一位」区分（`4575.6` 与 `4575.60` 是同一个数）。
        n = spec.get("value")
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            return False, f"max_decimals 的 value 必须是非负整数（配置错误）：{n!r}"
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"max_decimals 只用于数字：实际 {_json_type(actual)}"
        if round(float(actual), n) != float(actual):
            return False, f"{actual!r} 的小数位超过 {n} 位"
        return True, ""
    if op == "hash_of_request":
        # 「用 X 算 md5」只能**真去算**：跨探针 `distinct` 会被随机值恰好满足
        # ——随机 hex 既满足 32 位形态、又满足「换 orderId 后不同」，
        # 但它与 orderId 无关（第五轮审计）。
        cp = spec.get("ctx_path")
        algo = spec.get("algo")
        if algo not in ("md5", "sha256", "sha1"):
            return False, f"hash_of_request 的 algo 必须是 md5/sha256/sha1（配置错误）：{algo!r}"
        if not isinstance(cp, str) or not cp:
            return False, f"hash_of_request 需要 ctx_path（配置错误）：{cp!r}"
        if ctx is None:
            return False, "hash_of_request 需要请求上下文，但调用方没传（配置错误）"
        try:
            want = resolve_path(ctx, cp)
        except PathError as e:
            return False, f"hash_of_request 的 ctx_path 取值失败（配置错误）：{e}"
        import hashlib

        expect = hashlib.new(algo, str(want).encode("utf-8")).hexdigest()
        return (True, "") if strict_equal(actual, expect) else (
            False, f"{algo}({cp}={want!r}) = {expect}，实际 {actual!r}")
    if op == "num_kind":
        # 「随机整数」vs「随机小数」是**需求**差异，而 `between`/`gt` 只断值域，
        # 分不出两者（第四轮审计：这类漏判占一半）。
        kind = spec.get("value")
        if kind not in ("int", "float"):
            return False, f"num_kind 的 value 必须是 int/float（配置错误）：{kind!r}"
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"num_kind 只用于数字：实际 {_json_type(actual)}"
        is_int = isinstance(actual, int)
        if kind == "int" and not is_int:
            return False, f"期望整数，实际是小数 {actual!r}"
        if kind == "float" and is_int:
            return False, f"期望小数，实际是整数 {actual!r}"
        return True, ""
    if op == "near_now":
        # 「当前时间」类要求（第二轮审计：pay_time 写死 2000-01-01 也过）。
        # 只断言形态（正则/类型）分不出「当前时间」与「写死的合法时间串」。
        win = spec.get("within_s")
        if isinstance(win, bool) or not isinstance(win, (int, float)) or win <= 0:
            return False, f"near_now 需要正的数值 within_s（配置错误）：{win!r}"
        ts = _to_epoch(actual)
        if ts is None:
            return False, f"near_now 只用于时间值（ISO 串或 epoch）：实际 {actual!r}"
        import time as _t

        delta = abs(_t.time() - ts)
        return (True, "") if delta <= win else (
            False, f"{actual!r} 距现在 {delta:.0f}s，超出 {win}s（不是「当前时间」）")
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
        # `contains_request` 只做**字符串包含**：ctx 值必须是**非空字符串**。
        # 不挡的话：`"" in s` 恒真（与 contains 的空串护栏同一个洞，只是漏在 ctx 这侧）；
        # 数字 `1` 会在 `"order-21"` 里被子串巧合命中；容器值 `str({'a':1})` 是
        # Python repr，与正确回显的 JSON 形态不符，会**判正确实现失败**。
        # 这三种情况请改用 `eq_request`。
        if not isinstance(want, str) or not want:
            return False, (f"contains_request 的 ctx 值必须是非空字符串"
                           f"（配置错误，容器/数字请用 eq_request）：{want!r}")
        if not isinstance(actual, str):
            return False, f"contains_request 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if want in actual else (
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
            try:
                ok_i, detail_i = check_assert(elem, {**inner, "path": "$." + sub}, ctx=ctx)
            except (ValueError, TypeError) as e:
                # 内层 spec 写错不能让异常炸穿整条断言（外层自己的配置错误都干净失败）
                return False, f"all_items 的 inner 配置错误：{type(e).__name__}: {e}"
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
        if len(set(value)) != len(value):
            return False, f"{op} 的 value 有重复项（配置错误）：{value!r}"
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
        if len(set(fields)) != len(fields):
            return False, f"exact_items 的 fields 有重复项（配置错误）：{fields!r}"
        want = set(fields)
        for i, elem in enumerate(actual):
            if not isinstance(elem, dict):
                return False, f"{path}[{i}] 不是对象：{_json_type(elem)}"
            got = set(elem.keys())
            extra, missing = sorted(got - want), sorted(want - got)
            if extra or missing:
                return False, f"{path}[{i}] 字段集合不符：多出 {extra}，缺少 {missing}"
        return True, ""
    if op == "distinct_count_gte":
        # 「数组里的值要有足够多种」——比 `distinct_items`（要求**两两不同**）宽松，
        # 但比「只断形态」严得多。用于「100 条里每条随机」这类需求：
        # 100 个随机中文姓名必然有重名，`distinct_items` 会 flaky；
        # 而「全部同一个人」这种攻击会让不同值数掉到 1。
        if not isinstance(actual, list):
            return False, f"distinct_count_gte 的 path 必须指向数组：实际 {_json_type(actual)}"
        sub, least = spec.get("sub_path"), spec.get("value")
        if not isinstance(sub, str) or isinstance(least, bool) or not isinstance(least, int) or least < 2:
            return False, f"distinct_count_gte 需要 sub_path 与 >=2 的整数 value（配置错误）"
        seen = set()
        for i, elem in enumerate(actual):
            try:
                seen.add(canon_key(resolve_path(elem, "$." + sub)))
            except PathError as e:
                return False, f"{path}[{i}].{sub} 取值失败：{e}"
        if len(seen) < least:
            return False, f"{path} 的 {sub} 只有 {len(seen)} 种不同值（要求 >= {least}）——像是写死的"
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
    raw_names = spec.get("probes")
    if not isinstance(raw_names, (list, tuple)):
        # `list("ab")` 会按字符拆成 ['a','b'] 并静默工作——配置错误必须响亮
        return False, f"distinct 的 probes 必须是列表（配置错误）：{raw_names!r}"
    names = list(raw_names)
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


def _template_strings(template: str) -> str | None:
    """把模板 JSON 里所有**字符串值**拼起来（含键名）；非 JSON 返回 None。

    与 `_template_directive_keys` 同一个理由：原始文本里 `\u4e2d\u6587` 不等于
    「中文」，但解析后相等——判定面必须一致。
    """
    try:
        doc = json.loads(template)
    except Exception:  # noqa: BLE001
        return None
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(k, str):
                    out.append(k)
                walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, str):
            out.append(node)

    walk(doc)
    return "\n".join(out)


def _norm_path(p: Any) -> Any:
    """归一化路径写法，用于「自比」检测：`$['a']` 与 `$.a` 是同一路径。"""
    if not isinstance(p, str):
        return p
    return re.sub(r"\['([A-Za-z_][A-Za-z0-9_]*)'\]", r".\1", p).strip()


def _to_epoch(v: Any) -> float | None:
    """把 ISO-8601 串 / epoch 秒 / epoch 毫秒 归一成秒。认不出来返回 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        # 毫秒量级（>1e11）自动降级成秒
        return v / 1000.0 if abs(v) > 1e11 else float(v)
    if not isinstance(v, str):
        return None
    txt = v.strip().replace("Z", "+00:00")
    try:
        from datetime import datetime

        return datetime.fromisoformat(txt).timestamp()
    except Exception:  # noqa: BLE001
        return None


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
                # 死分支要排除：`$if "False"` 的 `$then` 永不求值，
                # 里面的 `$switch` 不该算「使用了 $switch」。
                # ⚠️ 只识别**字面**常量条件；运行期条件仍需执行期追踪（已知限制）。
                #
                # ⚠️ 2026-10-16 第八轮审计：剪枝原先只做**一边**——`$if` 恒假剪
                # `$then`，但 `$if` 恒真时那个恒假的 `$else` 从来没被剪过。
                # 攻击者把真实逻辑写成 `$if` 链、把 `$switch`/`$set` 藏进
                # `{"$if": "1 == 1", ..., "$else": {...}}` 就能白拿结构断言。
                # `_const_falsy` 本来就能同时算出恒真与恒假，只是没用在另一侧。
                if k == "$then" and _literal_truth(node.get("$if")) is False:
                    continue
                if k == "$else" and _literal_truth(node.get("$if")) is True:
                    continue
                if k == "$switch" and isinstance(v, list):
                    for arm in _live_switch_arms(v):
                        walk(arm)
                    continue
                walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(doc)
    return found


#: 字面恒假的条件表达式（模板里的 `$if` 值是**表达式字符串**）
_LITERAL_FALSY = {"false", "0", "none", "''", '""', "[]", "{}", ""}


#: Jinja / Python 的字面量关键字（**仅这些标识符**才允许出现在常量表达式里）
_CONST_LITERALS = {"true": "True", "false": "False", "none": "None",
                   "True": "True", "False": "False", "None": "None"}
_CONST_KEYWORDS = {"not", "and", "or"}

#: 纯常量表达式允许出现的字符（**显式白名单**）。
#: 不能用「不含字母」来判——`_` 不是字母，`__builtins__` 会漏过。
_CONST_EXPR_CHARS = set("0123456789+-*/%()[]{}<>=!&|^~,.'\" \t")


def _const_falsy(cond: str) -> bool | None:
    """纯常量表达式求值：恒假返回 True，恒真返回 False，**无法静态判定返回 None**。

    ⚠️ **必须用引擎自己的求值器，不能用 Python `eval`**（2026-10-16 第十轮审计）：
    模板的 `$if` 由 **Jinja2** 求值，而 Python 与 Jinja 的语义**不一致**——
    最典型的是 `**` 的结合性相反（Jinja 左结合 / Python 右结合）：

        `0**0**0`  Jinja=1(真)  Python=0(假)   ← 用 Python 会判成「恒假」→ **剪错分支**
        `2**3**2 == 512`  Jinja=False  Python=True

    审计穷举 93012 条候选，980 条分歧**全部**来自 `**`。用 `_SAFE_ENV`（引擎同一个
    沙箱环境）求值后，语义**按构造**与引擎一致，`**`/`~` 之类的差异全部消失，
    也不再需要「含 `**` 就不判」这种把洞留在那里的权宜之计。

    **安全**：先过一道**标识符闸门**——只允许字面量关键字（`true`/`false`/`none`/
    `not`/`and`/`or`），出现任何其它标识符（`request.query.x`、`len(...)`、
    `__import__`）立即返回 None，不引入数据访问面。沙箱本身另有一层防护。
    """
    text = cond.strip()
    if not text or len(text) > 120:
        return None
    # 剥掉数字字面量（含 `0b0`/`0o7`/`0xFF` 前缀）——它们的字母不是标识符
    rest = re.sub(r"0[bBoOxX][0-9a-fA-F_]+|\d[\d_]*\.?[\d_]*(?:[eE][-+]?\d+)?", "", text)
    ids = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", rest)
    if not all(i in _CONST_LITERALS or i in _CONST_KEYWORDS for i in ids):
        return None
    if not set(re.sub(r"[A-Za-z_][A-Za-z0-9_]*", "", rest)) <= _CONST_EXPR_CHARS:
        return None
    try:
        from app.template.sandbox import _SAFE_ENV

        val = _SAFE_ENV.compile_expression(text, undefined_to_none=False)()
        return not bool(val)
    except Exception:  # noqa: BLE001 —— 求值不了就当作无法判定
        return None


def _live_switch_arms(arms: list) -> list:
    """`$switch` 的**活分支**：按顺序求值，第一个条件为真者胜出。

    2026-10-16 第十一轮审计：死分支剪枝原先只看 `$if` 自身的字面真假，漏了
    **「前面已经有恒真分支」** 这一整类——`[{"$if": "true", "$then": …}, {"$else": …}]`
    里第二个分支**永远走不到**，但里面的 `$switch`/`${var}` 照样被当成活的。
    """
    out, matched = [], False
    for arm in arms:
        if matched:
            continue                      # 前面已有恒真分支 → 后面全是死的
        if not isinstance(arm, dict):
            out.append(arm)
            continue
        t = _literal_truth(arm.get("$if")) if "$if" in arm else None
        if t is False:
            continue                      # 恒假分支
        out.append(arm)
        if t is True:
            matched = True
    return out


#: 字面恒真的条件表达式
_LITERAL_TRUTHY = {"true", "1"}


def _literal_truth(cond: Any) -> bool | None:
    """字面常量条件的真假：True/False，**无法静态判定返回 None**（运行期条件）。

    `None` 这一档是**安全边界**：只有字符全在白名单里、不含任何标识符的表达式
    才敢判；`default(request.query.x, '') == 'pro'` 一律返回 None，
    它的两个分支都是活的，谁都不能剪。
    """
    if cond is True:
        return True
    if cond is False or cond is None:
        return False
    if isinstance(cond, (int, float)) and not isinstance(cond, bool):
        return cond != 0
    if isinstance(cond, str):
        text = cond.strip().lower()
        if text in _LITERAL_FALSY:
            return False
        if text in _LITERAL_TRUTHY:
            return True
        # `_const_falsy` 的极性是「True=恒假」，这里要的是「真假」——取反
        c = _const_falsy(cond)
        return None if c is None else (not c)
    return None


def _is_literal_falsy(cond: Any) -> bool:
    return _literal_truth(cond) is False


def _template_set_vars(template: str) -> tuple[list[str], str]:
    """收集模板里 `$set` 声明的变量名，以及所有**表达式文本**（`$if` 条件 + `${…}`）。

    `$set` 的"有没有"和"用没用"是两件事（2026-10-16 第九轮审计）：
    `{"$set": {"unused_marker": "0"}, …把逻辑全部内联…}` 能让
    `template_contains "$set"` 通过，而 intent 要的是「先把 count 存成 n」——
    `$set` 从未被读过。实测 nested-06 / nested-09 都这样被骗过。
    """
    try:
        doc = json.loads(template)
    except Exception:  # noqa: BLE001 —— text 模板
        return [], ""
    names: list[str] = []
    exprs: list[str] = []

    def collect(o: Any) -> None:
        if isinstance(o, str):
            exprs.append(o)
            exprs.extend(re.findall(r"\$\{(.*?)\}", o))
        elif isinstance(o, dict):
            for kk, vv in o.items():
                collect(kk)
                collect(vv)
        elif isinstance(o, list):
            for x in o:
                collect(x)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "$set" and isinstance(v, dict):
                    names.extend(str(x) for x in v)
                    # ⚠️ 必须**递归进 `$set` 的容器值**：读取点落在 `$set` 自己的
                    # 数组/字典值或键名里时，原先只扫字符串值会漏掉 → **误杀**
                    # 真正声明并读取了变量的模板（第十轮审计 FN-3）。
                    # ⚠️ 只收集 `$set` 的**值**，不能连键名一起收——键名就是变量
                    # 自己的声明，收了它每个变量都会「自我满足」（第十轮审计复跑发现）。
                    for ev in v.values():
                        collect(ev)
                    continue
                # ⚠️ 死分支里的「读取」不算读取（第十轮审计 F2）：把变量名塞进
                # `{"$if": "false", "$then": {"x": "${discounted}"}}` 就能伪装成被读过，
                # 4.3 的修复在对抗条件下等于没修。剪枝逻辑与 `_template_directive_keys` 对齐。
                if k == "$then" and _literal_truth(node.get("$if")) is False:
                    continue
                if k == "$else" and _literal_truth(node.get("$if")) is True:
                    continue
                # ⚠️ `$raw` 的值**原样输出、不求值**（`json_ast.py` 直接 deepcopy），
                # 所以里面的 `${n}` 是**假读取**（第十一轮审计 FP-3）。不进去。
                if k == "$raw":
                    continue
                if k == "$switch" and isinstance(v, list):
                    for arm in _live_switch_arms(v):
                        walk(arm)
                    continue
                if k == "$if" and isinstance(v, str):
                    exprs.append(v)
                # 键名里也可能有读取点（第十轮审计 FN-3 的 D 类）——但**只有本身是
                # 表达式模板的键名**才算（`"${n}"`）。第十一轮审计 FP-4：把**任何**
                # 非 `$` 键名都收进来，会让 `"n": "0"` 这个普通输出字段把
                # `$set: {n: "0"}` 伪装成「被读过」。
                if isinstance(k, str) and not k.startswith("$") and "${" in k:
                    exprs.append(k)
                walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, str):
            exprs.extend(re.findall(r"\$\{(.*?)\}", node))

    walk(doc)
    return names, "\n".join(exprs)


def _unused_set_vars(template: str) -> list[str]:
    """`$set` 声明了但从未在表达式里被读到的变量名。"""
    names, exprs = _template_set_vars(template)
    return [n for n in names if not re.search(rf"\b{re.escape(n)}\b", exprs)]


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
        return False, f"未知模板断言 op（配置错误）：{op!r}"

    if value.startswith("$"):
        keys = _template_directive_keys(template)
        if keys is None:
            # text 模板没有 `$` 指令。
            # `contains` → 用例写错（要求一个不存在的东西），响亮失败；
            # `absent`  → 它**满足**「不许用 $switch」，判通过。
            if op == "template_absent":
                return True, ""
            return False, (f"{op} 要求 `{value}`，但模板不是 JSON"
                           f"（text 模式没有 `$` 指令）——用例配置错误")
        present = value in keys
    else:
        # 非 `$` 值：模板能解析成 JSON 就在**解析后的字符串**里找，
        # 否则原始文本里的 `\u4e2d\u6587` 会让「必须包含中文」假失败
        hay = _template_strings(template)
        present = (value in hay) if hay is not None else (value in template)

    if op == "template_contains":
        if not present:
            return False, f"模板里没有 {value!r}，但需求要求使用它"
        if value == "$set":
            # 「声明了」≠「用了」。惰性 `$set`（存一个从不被读的常量）能骗过
            # 纯存在性检查，而 intent 要的是「先把 X 存成 n」。
            unused = _unused_set_vars(template)
            if unused:
                return False, (f"`$set` 声明了但从未被读取的变量：{unused}"
                               f"——需求要求用它，不是摆一个空壳")
        return True, ""
    return (True, "") if not present else (
        False, f"模板里不该出现 {value!r}")
