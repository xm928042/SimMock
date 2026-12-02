"""JSON 模板 AST 遍历器。

对 example.response_body 先按 JSON 解析，再递归处理特殊键：

- $set    第一个键：声明局部变量
- $if     条件分支：true 时整对象保留，false 时整对象被移除
- $then / $else / $switch  与 $if 配合实现 if-else / 多分支
- $raw    原样输出（绕过模板）
- 数组首元素 "${repeat(N)}" 或 "${repeat(arr, as='x')}"：循环展开

字符串内的 ${...} 表达式：
- 整段一个表达式 → 保留原始类型
- 混合字符 → 强制转字符串拼接（render_text 行为）
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import unicodedata
from collections import OrderedDict
from functools import lru_cache
from typing import Any

from app.template.budget import begin_render, check_budget, end_render
from app.template.engine import (
    strip_invisibles,
    _MAX_OUTPUT_CHARS,
    dumps_safe,
    ensure_json_safe,
    has_only_single_placeholder,
    normalize_request_shorthand,
    render_text,
    scan_placeholders_ex,
)
from app.template.errors import (
    TemplateRenderError,
    friendly_json_error_detail,
    friendly_json_error_en,
)
from app.template.sandbox import eval_expression


# 匹配整段 "${repeat(...)}"
_REPEAT_RE = re.compile(r"^\s*\$\{\s*repeat\((.+)\)\s*\}\s*$")

# 哨兵：当 $if=false 且无 $else 时，外层应该把该节点整体移除
_REMOVE = object()

#: **可以直接作为响应值**的类型（fail-closed 白名单）。
#: 与 `engine._json_default` 支持的类型保持一致 —— 那些都有确定性的 JSON 表示；
#: 其余对象会走到 `_json_default` 的最后一环 `str(value)`（= repr，含内存地址）。

_RESERVED_KEYS = {"$set", "$if", "$then", "$else", "$switch", "$raw"}


class DuplicateKeyDict(dict):
    """`json.loads` 的 object_pairs_hook 产物：记录同一对象内重复出现的键。

        标准解析器对重复键静默「后者覆盖前者」，而校验器拿到的普通 dict 看不出
        曾经重复过 —— 于是模板里写三行同名键时，前两行是死内容却没有任何提示
        。用 dict 子类承载
        原始 pairs：`isinstance(node, dict)` 与既有逻辑零改动。

        ⚠️ **渲染引擎不用它**（`render_json` 仍用普通 `json.loads`）：「后者覆盖」
        是既定的 JSON 语义，这里只给**静态校验**（`/template/validate` 与 AI lint）
        提供"曾经重复"的证据。两处消费方共用这一个类，避免手写第二份扫描器。

        `duplicate_keys` 按出现顺序记录**每一次**重复（三次同键 → 两条），
        由消费方按路径去重，避免同一缺陷画多个重叠 marker。
    """

    __slots__ = ("duplicate_keys",)

    def __init__(self, pairs: list[tuple[str, Any]]) -> None:
        super().__init__()
        self.duplicate_keys: list[str] = []
        for key, value in pairs:
            if key in self:
                self.duplicate_keys.append(key)
            self[key] = value


#: 常见**误写**的指令名 → 正确写法。写在报错里，让用户/模型一步改对。
#:
#: `$repeat` 单独列出来的原因：**前端编辑器曾把它高亮成合法指令**、hover 还弹
#: "Mock API Platform 指令"（`tplCompletionProvider.ts` / `TemplateEditor.vue`），
#: 于是模型/用户被主动引导去写它，而引擎里根本没有这个指令 ——
#: 写出来会被**原样当普通键输出**。
_DIRECTIVE_TYPOS = {
    "$repeat": '数组循环要写成 ["${repeat(数组, as=\'x\')}", 元素...]（数组首元素是 ${repeat(...)}，不是 $repeat）',
    "$Repeat": '指令名区分大小写，正确写法见手册 §7',
    "$swtich": "拼写应为 `$switch`",
    "$iff": "拼写应为 `$if`",
    "$raww": "拼写应为 `$raw`",
}

#: `_DIRECTIVE_TYPOS` 的英文版，**逐键对应**（同一张表的两列，加键要两处都加）。
_DIRECTIVE_TYPOS_EN = {
    # ⚠️ 这些片段接在英文句号之后（见 unknown_directive 的 message_en），
    # 首字母必须大写 —— 原来是小写，渲染成
    #    "Unknown directive '$then'. the spelling is `$switch`"。
    "$repeat": (
        'To loop over an array write ["${repeat(array, as=\'x\')}", element...] '
        '(the first array element is ${repeat(...)}, not $repeat)'
    ),
    "$Repeat": "Directive names are case-sensitive; see the user manual §7 for the correct form",
    "$swtich": "The spelling is `$switch`",
    "$iff": "The spelling is `$if`",
    "$raww": "The spelling is `$raw`",
}


def _damerau(a: str, b: str) -> int:
    """短字符串的 Damerau-Levenshtein 距离（相邻换位算 1 步）。

    只用来判「这个键像不像某个指令的笔误」，字符串都很短，实现朴素即可。
    """
    la, lb = len(a), len(b)
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


#: 判「像不像指令笔误」时的**模糊**比对目标：只取长度 ≥ 4 的指令名。
#:
#: ⚠️ 为什么排除短名（`$if`）：`$if` 只有 3 个字符，任何 3 字符的 `$xx` 键与它
#: 的距离都是 1 —— 于是 **`$id`（JSON Schema 的合法键）会被误杀**。
#: 短名只认**大小写无关的精确匹配**（`$IF` 仍会拦），笔误由下面的显式表兜。
_DIRECTIVE_FUZZY_NAMES = tuple(n for n in sorted(_RESERVED_KEYS) if len(n) >= 4)

#: 指令名的**骨架**（去掉 `$`）—— 供"去掉所有非标识符字符后再比"那条规则用。
#: ⚠️ **不含 `repeat`**：它根本不是引擎指令，只是
#: 「数组首元素 `"${repeat(N)}"`」那个平台概念；把它放进模糊比对，会让
#: `$repeats` / `$repeal` / `$repent` / `$reseat` / `$reheat` / `$rebeat` / `$repleat`
#: 这 7 个**真实英文词**被当成"笔误"拦下（实测 diff 出来的全部新增误伤）。
#: `$repeat` 本身仍在显式笔误表里，`$rep` 仍被规则 (b)（前缀）接住。
_DIRECTIVE_SKELETONS = tuple(sorted(n[1:] for n in _RESERVED_KEYS))

#: 显式列出的**已知笔误**（含被教过但引擎里不存在的名字）→ 一律拦。
#: `$repeat` 单列是因为前端编辑器曾经把它高亮成指令、hover 还弹文档（已修），
#: 存量模板里可能真有；`$iff` 是短名的笔误，模糊规则覆盖不到它，只能显式列。
_DIRECTIVE_TYPO_KEYS = frozenset({
    "$repeat", "$iff", "$iif", "$thenn", "$elseе",
})



def _extra_ok(extra: str) -> bool:
    """前缀型笔误里"多出来的那几个字符"算不算笔误？

        多 1 个字符 → 算（`$ifx` / `$sett` / `$raww` / `$if.` / `$if1` 都中）
        多 2 个字符 → 只有**含非字母数字**时才算（`$if..` / `$sett_` / `$if-1`）；
          两个字母不算 —— 那正是 `$setup` / `$switcher` / `$thence` / `$setae` 这类
          **真实英文词**的形态
        更多 → 不算（`$setter` / `$settings` / `$setOnInsert` / `$switch_case` 都是真实业务键）

        为什么不用"多出来的必须是非字母"一刀切：那会放走 `$sett`（`$set` 打重复，
        多一个 `t`）—— 它是最常见的双重笔误形态，而编辑距离那条（长度≥4 的名）接不住它。
    """
    if not extra:
        return False
    if len(extra) == 1:
        return True
    if len(extra) == 2:
        return not extra.isalpha()
    return False


#: **同形字**折叠表：西里尔 / 希腊字母里与拉丁字母长得一样的那些。
#:
#: **为什么需要（白话场景）**：平台按**字母精确匹配**认指令 —— 引擎找的键就是 ASCII 的
#: `$` `i` `f`。用户从文档复制、或模型生成时若带进了同形字，键在**屏幕上一模一样**，
#: 引擎却当普通数据原样输出：
#:
#:     {"a": 1, "$іf": "false", "$then": {"secret": 1}}     ← "if" 是西里尔 і (U+0456)
#:     用户以为：条件不成立、secret 不输出
#:     实际：200，原样吐出 `"$іf": "false"` 与 `"$then": {...}`（守卫失效 + 泄漏）
#:
#: 与 `$swtich` 那类笔误是**同一类缺陷**（用户以为写了守卫、引擎静默当数据），
#: 只是"错"在肉眼看不见的字符编码上。NFKC **不会**把西里尔/希腊字母折成拉丁字母
#: （它们是不同的字母，不是兼容字符），所以要单独折。表是**有界**的常见集合。
_HOMOGLYPHS = str.maketrans({
    "а": "a", "е": "e", "о": "o", "с": "c", "і": "i", "ѕ": "s", "р": "p",
    "х": "x", "у": "y", "А": "A", "Е": "E", "О": "O", "С": "C", "І": "I",
    "Ѕ": "S", "Р": "P", "Х": "X", "У": "Y",
    "ο": "o", "ν": "v", "ρ": "p", "τ": "t", "Α": "A", "Β": "B", "Ε": "E",
    # ⚠️ 下面几个是 **实测补的**（全表扫 20 个同形字候选：12 个已拦住、
    # 6 个漏 —— 漏的都在这里）。表仍然**有界**：这是"遇到新案例就补"的做法，
    # 不追求穷举；表外的同形字（如 ω→w）仍会漏。
    "ı": "i",      # dotless i（土耳其语用，但肉眼与 i 同）
    "ι": "i",      # 希腊 iota
    "ɪ": "i",      # small capital I
    "ɩ": "i",      # 拉丁 iota
    "ᶦ": "i",      # 修饰符 small i（上标形）
    "ᶤ": "i",      # 音标 small i
    # ⚠️ **表的键必须按 NFKC 归一化**：归一化链是
    # `strip_invisibles → NFKC → translate(表)` —— NFKC 在前，所以表里的键要写它**归一化
    # 之后**的形态。`ᶤ`(U+1DA4) 经 NFKC 变成 `ɨ`(U+0268)，直接写 U+1DA4 永远不命中。
    "ɨ": "i",      # ᶤ 的 NFKC 形态
    # ⚠️ 表里原来**没有 `f` 的映射**，于是 `$iꜰ` / `$iϝ` / `$iք` 全部漏网
    # 守卫静默失效。补上（同形字表**有界**，遇到就补）。
    "ꜰ": "f", "ϝ": "f", "ք": "f",
    "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N", "Ο": "O",
    "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
})


def _norm_directive_key(key: str) -> str:
    """归一化后再比距离：NFKC（全角/兼容字符）+ 去首尾空白 + 大小写折叠。

        ⚠️ 为什么是"归一化"而不是"再加一条形状规则"：
        早先的规则 (a) 是「名字部分不是纯 ASCII 标识符 → 一定是笔误」，它把
        `$if ` / `$if.` / `$$if` / `$İf` / `$ifｅ` 全兜住了，但也把**合法业务键**
        一起拦下 —— 实测在真实磁盘上命中的有 `$$description`（setuptools 的 JSON
        schema，22 处）、`$ease-in`（CSS 值键）、`$价格`、`$a-b`、`$1`、`$`。
        归一化能兜住同一批笔误而放过它们：`$if ` → `$if`（去空白后**等于**指令名）、
        `$ifｅ` → `$ife` / `$$if` → 长度 4、距离 1（规则 d）、`$İf` → `$i̇f`（同）。
    """
    # BOM / 零宽字符**整串去掉**（不只是首尾）：`"\ufeff$if"` / `"$\ufeffif"` 这类
    # 键在肉眼看来就是 `$if`，引擎却当普通数据原样输出 —— 静默"守卫没生效"。
    #
    # ⚠️ **同形字**由下面 `.translate(_HOMOGLYPHS)` 处理（西里尔/希腊里与拉丁同形的字母）。
    # 那段表**有界**：遇到新的同形字案例就补进去（做法见表的定义处），不追求穷举。
    # 不可见字符（任意位置）用**共享判据**剥掉，不是枚举字面量 —— 见
    # `"\u200c$if"`（ZWNJ）/ `"\xad$if"`（软连字符）归一化后不以 `$` 开头 → 早退 →
    # 引擎当普通数据原样输出，三处一致地静默）。
    _key = strip_invisibles(key)
    # ⚠️ 顺序：`NFKC → strip → casefold → translate`。
    # 原来 translate 在 casefold **之前** —— 于是"自身不在表里、但 casefold 后落进表键"的
    # 字符永远折不到：`$Ɪf`（U+A7AE，`ɪ` 的**大写**）casefold 后是 `$ɪf`，可表是在
    # casefold 之前查的 → 漏网 → 引擎静默当数据、`$then` 内容被丢掉（实测 200）。
    # 表里已经收了的同形字，它自己的大写形态反而漏 —— 一次换序修掉整类。
    return (
        unicodedata.normalize("NFKC", _key).strip().casefold().translate(_HOMOGLYPHS)
    )


def _looks_like_directive_typo_uncached(key: str) -> bool:
    low = _norm_directive_key(key)
    if not low.startswith("$"):
        return False
    if key in _RESERVED_KEYS:
        return False          # 是合法指令
    if low in _DIRECTIVE_TYPO_KEYS or low in _RESERVED_KEYS:
        return True           # 显式笔误表 / 大小写·全角·空白变体（$IF / $Set / "$if "）
    # (b) 是某个指令名的**真前缀**（`$rep` → `$repeat`）→ 截断笔误
    #     目标要含 `$repeat`（它在笔误表里、不在 `_RESERVED_KEYS` 里）
    if any(
        n.startswith(low) and len(n) > len(low) and len(low) >= 4
        for n in tuple(_RESERVED_KEYS) + ("$repeat",)
    ):
        return True
    # (c) 与**长度 ≥4** 的指令名编辑距离 ≤1（`$swtich` 换位 / `$raww` / `$sett`）
    if any(_damerau(low, n) <= 1 for n in _DIRECTIVE_FUZZY_NAMES):
        return True
    # (e) **骨架**规则：把键里所有非标识符字符（含多余的 `$`、`.`、`-`、空白）去掉后
    #     再与指令名比。
    skel = re.sub(r"[^a-z0-9_]", "", unicodedata.normalize("NFKD", low))
    if skel:
        for n in _DIRECTIVE_SKELETONS:
            if skel == n:
                return True
            d = _damerau(skel, n)
            if skel.startswith(n) and _extra_ok(skel[len(n):]):
                return True
            if len(skel) >= 4 and abs(len(skel) - len(n)) <= 1 and d <= 1:
                return True
    return False


@lru_cache(maxsize=2048)
def _looks_like_directive_typo_cached(key: str) -> bool:
    return _looks_like_directive_typo_uncached(key)


def looks_like_directive_typo(key: str) -> bool:
    """这个键像不像**某个指令的笔误**？（判据的**单一真源**）

        ⚠️ 抽成公开函数是为了让**静态校验**（`lint_template` / `_walk_validate`）与
        引擎用**同一份判据** —— 否则会出现"lint 说没问题、真跑 500"这种静态判定
        不 sound 的情况。
    """
    if not isinstance(key, str):
        return False
    # 可打印非空白且非 '$' 的 ASCII 首字符，NFKC/strip/casefold/translate 后首字符仍非 '$'。
    if key and key.isascii():
        c0 = ord(key[0])
        if 0x21 <= c0 <= 0x7E and c0 != 0x24:
            return False
    if len(key) <= 128:
        return _looks_like_directive_typo_cached(key)
    return _looks_like_directive_typo_uncached(key)


def find_unknown_directives(node: Any, path: str = "") -> list[tuple[str, str]]:
    """递归找出**像指令笔误**的 `$` 键，返回 [(path, key)]。

    供静态校验使用（引擎侧走 `_reject_unknown_dollar_keys` 直接抛）。
    """
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        # ⚠️ `$raw` 的**值不参与渲染**（引擎直接原样返回），所以它子树里的 `$` 键是
        # **数据**不是指令 —— 必须跳过。否则 lint 会对引擎能跑的模板假阳性
        # （实测：`{"$raw": {"$swtich": [1]}}` 引擎 200 / validate OK /
        # lint 报 unknown_directive，三处互相矛盾，且 `$raw` 正是我们自己的错误文案
        # 教用户用的逃生口）。
        for k, v in node.items():
            if looks_like_directive_typo(k):
                found.append((f"{path}.{k}" if path else k, str(k)))
            if k == "$raw":
                # ⚠️ **只跳过 `$raw` 的值，不跳过本节点自己的键**：
                # 原来这里直接 `return found` —— 于是 `{"$raw": 1, "$sst": 2}` 的 `$sst`
                # 被漏掉，而**引擎照样 500**（`_reject_unknown_dollar_keys` 跑在 `$raw`
                # 短路之前）→ lint 与 validate 双双静默、引擎 500。
                continue
            found.extend(find_unknown_directives(v, f"{path}.{k}" if path else str(k)))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            found.extend(find_unknown_directives(v, f"{path}[{i}]"))
    return found


def _reject_unknown_dollar_keys(obj: dict[str, Any], path: str) -> None:
    """对象里**像指令笔误**的 `$` 前缀键，报错；不像的当**普通数据**放行。

        ## 为什么必须报错

        原来这类键会落进"普通字段"分支被**原样输出**，于是：

            {"$repeat": 3, "a": 1} -> '{"$repeat": 3, "a": 1}' （200，静默）
            {"$swtich": [{"$if":"true","$then":1}], "b": 2}
                                                        > '{"$swtich": [1], "b": 2}'
                                                           （内层 $if 被求值了 = **半执行**）

        名字写错不报错、给出错误的值 —— 正是这一路在消灭的那类缺陷。

        ## ⚠️ 判据是「**像不像指令笔误**」，不是「是不是 `$` 开头」

        第一版一律拒绝所有未知 `$` 键，前提写的是"没有『合法的普通 `$` 字段』这种情形"
        **那个前提是错的**。真实世界有一批约定俗成的 `$` 字段：

            MongoDB Extended JSON $oid / $date / $numberLong / $binary
            JSON Schema $schema / $ref / $id / $defs
            MongoDB 更新文档 $inc / $push / $setOnInsert
            JSON-LD $id

        一律拒绝会让「mock 一个返回 Mongo/JSON Schema 结构的接口」从 200 变 500。
        改成只拦**与某个指令足够像**的（大小写无关，Damerau 距离 ≤1 —— 覆盖
        `$swtich` 换位、`$iff` / `$raww` 多打一个字符、`$Repeat` 大小写）；
        其余当**普通数据**原样输出。

        想原样输出**任何** `$` 键也有明确出路：包进 `$raw`（引擎不遍历它的值）。
    """
    for k in obj:
        # ⚠️ **不能**在这里再加一层 `k.startswith("$")`：
        # 静态侧（`find_unknown_directives`）直接调 `looks_like_directive_typo`，
        # 而引擎这一层自己又过滤一次 —— 于是 `" $if"`（前导空格）/`"\ufeff$if"`（BOM）
        # 被引擎当普通数据放行、静态却报 unknown_directive，**两侧结论相反**。
        # "像不像笔误"这件事只由那一个函数判，这里不再前置过滤。
        if not isinstance(k, str) or k in _RESERVED_KEYS:
            continue
        if not looks_like_directive_typo(k):
            continue          # 与任何指令都不像 → 当普通数据（$oid / $schema / $ref / $id …）
        hint_zh = _DIRECTIVE_TYPOS.get(k)
        # `_zh` / `_en` 后缀是「同一动态片段的两种语言对应体」的约定，
        # 守卫 `test_english_keeps_the_same_interpolations` 依赖它判断配对。
        tail_zh = f" {hint_zh}" if hint_zh else ""
        hint_en = _DIRECTIVE_TYPOS_EN.get(k)
        tail_en = f" {hint_en}" if hint_en else ""
        raise TemplateRenderError(
            "unknown_directive",
            f"未知指令 {k!r}（像是指令名的笔误）。本平台支持的指令："
            f"{'、'.join(sorted(_RESERVED_KEYS))}。{tail_zh}"
            "确实要原样输出这个 `$` 键，把它包进 `$raw`（`$raw` 的值不参与渲染）。", message_en=(
                f"Unknown directive {k!r} (probably a typo in the directive name). "
                f"Directives supported by this platform: {', '.join(sorted(_RESERVED_KEYS))}."
                f"{tail_en}"
                " To output this `$` key as-is, wrap it in `$raw` (the value of `$raw` is not rendered)."
            ),
            path=f"{path}.{k}" if path else k,
        )


@lru_cache(maxsize=4096)
def _string_placeholder_plan(s: str) -> tuple[bool, str | None]:
    return has_only_single_placeholder(s)


def _render_string(s: str, ctx: dict[str, Any]) -> Any:
    """字符串节点求值。

    - 整段为单 ${expr} → 返回表达式结果（原始类型）
    - 否则走 render_text 拼接字符串
    """
    if "${" not in s:
        return s
    is_single, expr = (
        _string_placeholder_plan(s)
        if len(s) <= 4096
        else has_only_single_placeholder(s)
    )
    if is_single and expr is not None:
        value = eval_expression(expr, ctx)
        # ⚠️ **单占位符保留原生类型**是正确设计（`${1+1}` → 数字 2），但 callable /
        # 未知对象不是"合法原生值" —— 直接返回会让 `{"t":"${now}"}` 渲染成
        # `<function now at 0x...>`（`validate_template` 还判它"通过"）。
        # 深检查在 `engine.ensure_json_safe`（单一真源，含嵌套容器），这里只调用它。
        ensure_json_safe(value)
        return value
    return render_text(s, ctx)


def _parse_repeat_directive(s: str) -> str | None:
    """若字符串是 ``${repeat(...)}``，返回括号内表达式；否则 None。"""
    m = _REPEAT_RE.match(s)
    if m is None:
        return None
    return m.group(1).strip()


# 单次 $repeat 的展开上限：免认证端点 + 无渲染总超时的现状下，防止
# repeat(100000) 这类模板把渲染线程拖死（R0 资源护栏的一部分）。
_REPEAT_MAX_ITEMS = 10000

# JSON 结构最大嵌套深度：防恶意构造的深嵌套模板（如 [[[[...]]]]）触发
# Python RecursionError / 栈耗尽。每层 _eval_node 求值约占 2-3 个栈帧，
# 100 层 ≈ 300 帧，远低于 Python 默认递归限制（1000），安全；
# 而正常业务 mock 响应结构嵌套通常 < 20 层，100 提供充足余量不误伤合法数据。
# 如需更严可下调此常量。
_MAX_NEST_DEPTH = 100


def _eval_repeat_args(
    args_expr: str, ctx: dict[str, Any]
) -> tuple[int | None, list[Any] | None, str | None]:
    """解析 repeat(...) 参数。

    支持：
      repeat(5)
      repeat(random_int(2, 5))
      repeat(items)
      repeat(items, as='x')

    返回 (count, items, as_name)：
      - 固定次数 / 表达式次数 → (n, None, None)
      - 遍历数组 → (None, list, as_name)
      - 次数或数组长度超过 _REPEAT_MAX_ITEMS 时报 repeat_limit_exceeded
    """
    as_name: str | None = None
    expr = args_expr

    m = re.search(r",\s*as\s*=\s*['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]\s*$", expr)
    if m:
        as_name = m.group(1)
        expr = expr[: m.start()].rstrip()

    value = eval_expression(expr, ctx)
    if isinstance(value, bool):
        raise TemplateRenderError(
            "repeat_invalid_args", "repeat() 参数不能是布尔值", message_en="repeat() argument must not be a boolean"
        )
    # 容忍数字字符串（HTTP 请求体中数字常以字符串传输，如 {"num": "5"}）
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        value = int(value.strip())
    if isinstance(value, int):
        if value < 0:
            raise TemplateRenderError(
                "repeat_invalid_args", "repeat 次数不能为负数", message_en="repeat count must not be negative"
            )
        if value > _REPEAT_MAX_ITEMS:
            raise TemplateRenderError(
                "repeat_limit_exceeded",
                f"repeat 次数超过上限 {_REPEAT_MAX_ITEMS}", message_en=f"repeat count exceeds the limit of {_REPEAT_MAX_ITEMS}",
            )
        return value, None, None
    if isinstance(value, (list, tuple)):
        items = list(value)
        if len(items) > _REPEAT_MAX_ITEMS:
            raise TemplateRenderError(
                "repeat_limit_exceeded",
                f"repeat 数组长度超过上限 {_REPEAT_MAX_ITEMS}", message_en=f"repeat array length exceeds the limit of {_REPEAT_MAX_ITEMS}",
            )
        return None, items, as_name
    raise TemplateRenderError(
        "repeat_invalid_args",
        f"repeat 参数必须是整数或数组，收到 {type(value).__name__}", message_en=f"repeat expects an integer or an array, got {type(value).__name__}",
    )


def _make_loop_ctx(
    base: dict[str, Any],
    *,
    index: int,
    total: int,
    item: Any = None,
    as_name: str | None = None,
) -> dict[str, Any]:
    sub = dict(base)
    sub["index"] = index
    sub["index1"] = index + 1
    sub["total"] = total
    sub["first"] = index == 0
    sub["last"] = index == total - 1
    if as_name is not None:
        sub[as_name] = item
    return sub


def _eval_node(
    node: Any,
    ctx: dict[str, Any],
    path: str = "$",
    depth: int = 0,
    validated_objs: set[int] | None = None,
) -> Any:
    """递归求值 JSON 节点。

    depth：结构嵌套深度（每次进入子节点 +1）。超过 _MAX_NEST_DEPTH 时
    抛 nesting_limit_exceeded，防止恶意深嵌套模板触发 RecursionError / 栈耗尽。
    """
    if depth > _MAX_NEST_DEPTH:
        raise TemplateRenderError(
            "nesting_limit_exceeded",
            f"模板嵌套超过上限 {_MAX_NEST_DEPTH} 层（防递归耗尽）", message_en=f"Template nesting exceeds the limit of {_MAX_NEST_DEPTH} levels (guards against recursion exhaustion)",
            path=path,
        )
    check_budget()
    if isinstance(node, dict):
        return _eval_object(node, ctx, path, depth, validated_objs)
    if isinstance(node, list):
        return _eval_array(node, ctx, path, depth, validated_objs)
    if isinstance(node, str):
        try:
            return _render_string(node, ctx)
        except TemplateRenderError as e:
            e.path = e.path or path
            raise
    return node


def _eval_object(
    obj: dict[str, Any],
    ctx: dict[str, Any],
    path: str,
    depth: int,
    validated_objs: set[int] | None = None,
) -> Any:
    if validated_objs is None or id(obj) not in validated_objs:
        _reject_unknown_dollar_keys(obj, path)
        if validated_objs is not None:
            validated_objs.add(id(obj))
    keys = list(obj.keys())

    # $raw 优先级最高：原样返回
    if "$raw" in obj:
        return copy.deepcopy(obj["$raw"])

    # $set 必须在第一个键
    sub_ctx = ctx
    if keys and keys[0] == "$set":
        set_def = obj["$set"]
        if not isinstance(set_def, dict):
            raise TemplateRenderError(
                "set_invalid",
                "$set 的值必须是对象（变量名→表达式映射）", message_en="$set must be an object (variable name → expression mapping)",
                path=f"{path}.$set",
            )
        sub_ctx = dict(ctx)
        for var, expr_node in set_def.items():
            sub_ctx[var] = _eval_node(
                expr_node, sub_ctx, f"{path}.$set.{var}", depth + 1, validated_objs
            )
        keys = keys[1:]

    # $switch
    if "$switch" in obj:
        branches = obj["$switch"]
        if not isinstance(branches, list):
            raise TemplateRenderError(
                "switch_invalid", "$switch 必须是数组", message_en="$switch must be an array", path=f"{path}.$switch"
            )
        for i, br in enumerate(branches):
            if not isinstance(br, dict):
                continue
            if "$if" in br:
                cond = eval_expression(br["$if"], sub_ctx)
                if cond:
                    body = br.get("$then", {})
                    return _eval_node(
                        body, sub_ctx, f"{path}.$switch[{i}].$then", depth + 1, validated_objs
                    )
            elif "$else" in br:
                return _eval_node(
                    br["$else"], sub_ctx, f"{path}.$switch[{i}].$else", depth + 1, validated_objs
                )
        return _REMOVE

    # $if + 可选 $then/$else
    if "$if" in obj:
        cond = eval_expression(obj["$if"], sub_ctx)
        if cond:
            if "$then" in obj:
                return _eval_node(
                    obj["$then"], sub_ctx, f"{path}.$then", depth + 1, validated_objs
                )
            keys = [k for k in keys if k != "$if"]
        else:
            if "$else" in obj:
                return _eval_node(
                    obj["$else"], sub_ctx, f"{path}.$else", depth + 1, validated_objs
                )
            return _REMOVE

    # 普通字段：递归
    result: dict[str, Any] = {}
    for k in keys:
        if k in _RESERVED_KEYS:
            continue
        value = _eval_node(
            obj[k], sub_ctx, f"{path}.{k}", depth + 1, validated_objs
        )
        if value is _REMOVE:
            continue
        result[k] = value
    return result


def _eval_array(
    arr: list[Any],
    ctx: dict[str, Any],
    path: str,
    depth: int,
    validated_objs: set[int] | None = None,
) -> list[Any]:
    if arr and isinstance(arr[0], str):
        repeat_args = _parse_repeat_directive(arr[0])
        if repeat_args is not None:
            return _expand_repeat(arr, repeat_args, ctx, path, depth, validated_objs)

    out: list[Any] = []
    for i, item in enumerate(arr):
        value = _eval_node(item, ctx, f"{path}[{i}]", depth + 1, validated_objs)
        if value is _REMOVE:
            continue
        out.append(value)
    return out


def _expand_repeat(
    arr: list[Any],
    args_expr: str,
    ctx: dict[str, Any],
    path: str,
    depth: int,
    validated_objs: set[int] | None = None,
) -> list[Any]:
    if len(arr) < 2:
        raise TemplateRenderError(
            "repeat_missing_template",
            "${repeat(...)} 后面必须跟至少一个模板元素", message_en="${repeat(...)} must be followed by at least one template element",
            path=path,
        )
    count, items, as_name = _eval_repeat_args(args_expr, ctx)
    template_elements = arr[1:]
    result: list[Any] = []

    if count is not None:
        total = count
        for idx in range(total):
            sub_ctx = _make_loop_ctx(ctx, index=idx, total=total)
            for tpl_i, tpl in enumerate(template_elements):
                value = _eval_node(
                    tpl,
                    sub_ctx,
                    f"{path}[#{idx}.{tpl_i}]",
                    depth + 1,
                    validated_objs,
                )
                if value is not _REMOVE:
                    result.append(value)
    else:
        assert items is not None
        total = len(items)
        for idx, item in enumerate(items):
            sub_ctx = _make_loop_ctx(
                ctx, index=idx, total=total, item=item, as_name=as_name
            )
            for tpl_i, tpl in enumerate(template_elements):
                value = _eval_node(
                    tpl,
                    sub_ctx,
                    f"{path}[#{idx}.{tpl_i}]",
                    depth + 1,
                    validated_objs,
                )
                if value is not _REMOVE:
                    result.append(value)
    return result


# ⚠️ 补引号的前瞻窗口 / 工作预算常量已**删除**：
# 手写的占位符内层扫描器换成了引擎的 `scan_placeholders_ex`（同一份 span 真源），
# 它自带扫描预算（`truncated=True` → 放弃修复），不再需要这两道本地护栏。
# 原来那个手写扫描器是 O(n²) DoS 面——现在那个面没了。


def _tree_has_directive_keys(node: Any, _depth: int = 0) -> bool:
    """解析后的 JSON 树里是否出现**指令键**（`$if` / `$set` / `$raw` …）。

        为什么不能用「原文子串搜索」：
        `{"note": "see $set doc", "addr": ${faker.address()}}` 里 `$set` 只是**值**里的
        文字，子串判定却会因此关掉补引号 → 本该 200 的模板变成 500（假失败）。
        改成看**解析结果**的键，值里的 `$set` 不再误伤。
    """
    # ⚠️ 深度守卫：这段是无上限递归，而引擎自己的
    # `_eval_node` 只允许 100 层（超了报 `nesting_limit_exceeded`）。
    # 没有守卫时 ~990 层的病态模板会先撞 Python 递归上限 → RecursionError
    # 逃到 worker 层，错误码从可执行的「嵌套超过 100 层」降级成
    # `render_worker_error: RecursionError…`（英文内部文案直接进响应体）。
    # 超过 100 层直接返回 False：后面 `_eval_node` 会用同一口径报友好错误。
    if _depth > _MAX_NEST_DEPTH:
        return False
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str) and (k in _RESERVED_KEYS or looks_like_directive_typo(k)):
                return True
            if _tree_has_directive_keys(v, _depth + 1):
                return True
        return False
    if isinstance(node, list):
        return any(_tree_has_directive_keys(x, _depth + 1) for x in node)
    return False


def _quote_bare_placeholders(template_str: str) -> str:
    """把 JSON 字符串**外面**的 `${...}` 自动包成 `"${...}"`。

        场景：
            {"ZSW_ID": ${faker.address()}}
        模板本身不是合法 JSON（`${` 在引号外），`json.loads` 直接失败 →
        上层回退到**文本模式**，于是字符串结果被原样拼进去、**不带引号**：
            {"ZSW_ID": 云南省武汉市…,} ← 非法 JSON，但预览还显示"成功"

        这里在解析前把引号外的占位符补上引号，让它能按 JSON 走正规渲染，
        字符串结果自然会被 `dumps_safe` 正确转义加引号。

        规则：
        只在**字符串外**动手（字符串内的 `${}` 原样保留，由 JSON 渲染处理）；
        `${` 与匹配的 `}` 之间允许嵌套 `{}` 与引号（表达式里可能有字符串字面量）；
        找不到闭合的 `${` 原样返回（交给后面的 JSON 解析报错，不吞问题）。

        ⚠️ **本函数可能把整个 body 吞成一个字符串**：
        原文 `${'{'}"$if": "false", "$then": {...}}` 补引号后变成
        `"${'{'}\"$if\": \"false\", ..."` —— 整个 body 成了**一个 JSON 字符串**，
        于是 `"$if"` / `"$then"` 从**键位置**降级成字符串内容 → 指令**根本不执行**
        （正常写法 `$if=false` 输出 `null`，这里却输出含 `$then` 分支数据的字符串）
        → 静默错值 + 分支数据泄漏。

        ⚠️ **占位符识别必须复用引擎的 span，不能手写第二份词法器**
        原来这里**手写**了一个内层
        扫描器找占位符的结束位置，而它**只认双引号**字符串；引擎的 `_stack_pass`
        （`engine.py`）**单/双引号都认**。两套词法器对同一个占位符给出**不同的
        结束位置** → 补引号把「占位符**以外**的内容」一起吞进引号 → 整个 body
        变成 JSON 字符串 → 指令键从键位置降级成字符串内容 → 指令不执行 + 分支
        数据明文出站。

        实测分叉（19 种表达式 × 3 种尾巴，28/57 与引擎判定不一致），仅当表达式
        含**单引号**里的 `{`/`}` 时分叉：
            `${'{'}"a": 1}` 引擎 span (0,6) 补引号只包了 `${'{'}` 的一部分
            `${'a}b'}"a": 1}` 引擎 span (0,8) 补引号包到 `${'a}` 就停了
        修法：直接用 `scan_placeholders_ex` 拿引擎的 span（同一份真源），
        `$${` 转义（expr is None）不补引号（它渲染成字面 `${`，不是占位符）。

        本函数保持**纯文本变换**（不引入指令键语义）；「这种吞法要不要放弃」的
        决策放在 `render_json`（决策层）—— 见那里的 `_body_swallowed_with_directives`。
    """
    # ⚠️ **用引擎的 span**（同一份真源，见 docstring）。`scan_placeholders_ex`
    # 返回 `(spans, truncated)`：`truncated=True` 表示预算耗尽、没扫完 →
    # 这种情况下**放弃修复**（返回原文），交给上层按 json_parse_error 报错
    # （宁可报错也不猜）。
    spans, truncated = scan_placeholders_ex(template_str)
    if truncated:
        return template_str
    #: `start -> end`（只收真占位符；`$${` 转义 expr=None → 不补引号）
    real_spans = {s0: e0 for s0, e0, expr in spans if expr is not None}

    out: list[str] = []
    i = 0
    n = len(template_str)
    in_string = False
    escape = False
    while i < n:
        ch = template_str[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if i in real_spans:
            end = real_spans[i]
            # ⚠️ 引擎 span 语义（`_stack_pass`：`results.append((start, i + 1, ...))`，
            # `i` 是收尾 `}` 的位置）→ `end = i + 1` 指向 `}` **之后**那一位 →
            # 占位符本体是 `template_str[i:end]`（含收尾 `}`）。
            expr = template_str[i:end]
            # ⚠️ 先转义反斜杠再转义引号：
            # 只转引号的话，表达式里的 `\\`（如 `${"C:\\temp"}`）会被 JSON 层
            # 吃掉一层，`\t` 变成 TAB —— 用户意图丢失。
            escaped = expr.replace("\\", "\\\\").replace('"', '\\"')
            out.append('"' + escaped + '"')
            i = end
            continue
        out.append(ch)
        i += 1
    quoted = "".join(out)
    return quoted


def _body_swallowed_with_directives(quoted: str) -> bool:
    """补引号后的结果是不是「body 被吞成字符串、且那里面含指令键形态」？

        是 → 必须放弃修复（否则指令从键位置降级成字符串内容 → 指令不执行 →
        补了两处缺口（顶层非 str / 笔误键）。

        判据要看**字符串内容里有没有指令键形态**（`"$if"` / `"$then"` 这种
        带引号的键），而不是「有没有 `$if` 字样」——值里的 `$if` 文字是合法数据

        ⚠️ **吞法不只发生在顶层**：顶层是 **list**（`["{...}"]`）
        或 **dict**（`{"outer": "{...}"}`）时，被吞的字符串埋在元素/值里 →
        只看顶层字符串会整个漏掉 → 指令键降级 → 分支数据明文出站。
        所以这里**递归**进 list/dict 的元素与值。

        ⚠️ 集合要含**笔误键**
        守卫层 `looks_like_directive_typo` 认这些，引擎层判据也必须认，否则两侧
        口径不一致：这些键在**正常 JSON 位置**引擎会报 `unknown_directive`，
        吞成字符串后却变成静默原样输出（正是守卫要消灭的形态）。
    """
    try:
        parsed = json.loads(quoted)
    except Exception:  # noqa: BLE001 —— 解不开不是「吞成字符串」，交上层报错
        return False
    return _contains_directive_key_shape(parsed, _depth=0)


def _contains_directive_key_shape(node: Any, _depth: int = 0) -> bool:
    """树里有没有「被吞成字符串的指令模板」？

    判据是**结构**而不是子串（实测踩过的坑）：
    - 被吞的那一段是**一整段 JSON 文本**被当成字符串 → 它的内容**本身是
      合法 JSON**，解析后是个含指令键的容器；
    - 而合法数据（`{"note": "\"$if\" is a key name"}`）里的 `"$if"` 是用户
      自己的文本 → 它的内容**不是** JSON 文本。
    ⚠️ 用子串匹配（找 `"$if"`）分不开这两者 —— 解析后前者是
    `{"$if": "false", ...}`（JSON 文本），后者是 `"$if" is a key name`
    （普通文本）。判据必须落到「**内容是不是 JSON 文本**」上。

    - 字符串节点：内容能 `json.loads` 成容器，且里面**有指令键** → 命中；
    - list/dict：递归看元素与**值**（⚠️ 不是键 —— JSON 键不带引号；
      而键若是 `$if` 那是**正常指令**，由引擎处理，不属于「被降级」的形态）。
    """
    if _depth > 50:      # 深度守卫（同 `_tree_has_directive_keys` 的口径）
        return False
    if isinstance(node, str):
        try:
            inner = json.loads(node)
        except Exception:  # noqa: BLE001 —— 不是 JSON 文本 → 普通数据
            return False
        if isinstance(inner, (dict, list)):
            return _tree_has_directive_keys(inner)
        return False
    if isinstance(node, list):
        return any(_contains_directive_key_shape(x, _depth + 1) for x in node)
    if isinstance(node, dict):
        return any(_contains_directive_key_shape(v, _depth + 1) for v in node.values())
    return False


# ---------------------------------------------------------------------------
# JSON AST 缓存
# ---------------------------------------------------------------------------
#
# `json.loads` 对大模板是纯开销：162KB 模板每请求解析约数毫秒，而模板内容
# 在两次保存之间不变。按**规范化后的模板文本**做 key，模板一改 key 就变，
# 天然失效；只缓存解析树，不缓存求值结果（ctx 每次不同）。
#
# 安全边界：
# - 单条模板 > `_AST_CACHE_MAX_ENTRY_CHARS` 不缓存（避免大对象常驻）；
# - 总字符数/条数双上限，超限按 LRU 淘汰；
# - `_eval_node` 只读树、不修改（`$raw` 自己 deepcopy），所以可跨请求复用。


def _read_int_env(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return max(minimum, int(raw))
    except (TypeError, ValueError):
        return default


_AST_CACHE_MAX_ENTRIES = _read_int_env("SIMMOCK_JSON_AST_CACHE_ENTRIES", 128)
_AST_CACHE_MAX_CHARS = _read_int_env(
    "SIMMOCK_JSON_AST_CACHE_CHARS", 4_000_000, minimum=1
)
_AST_CACHE_MAX_ENTRY_CHARS = _read_int_env(
    "SIMMOCK_JSON_AST_CACHE_MAX_ENTRY_CHARS", 256 * 1024, minimum=1
)

_MISS = object()


class _JsonAstCache:
    """线程安全、按条数与字符数双限的 LRU。"""

    def __init__(self, max_entries: int, max_chars: int, max_entry_chars: int) -> None:
        self.max_entries = max_entries
        self.max_chars = max_chars
        self.max_entry_chars = max_entry_chars
        self._items: OrderedDict[str, tuple[Any, int]] = OrderedDict()
        self._chars = 0
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> Any:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                self._misses += 1
                return _MISS
            self._items.move_to_end(key)
            self._hits += 1
            return item[0]

    def put(self, key: str, tree: Any, *, size: int | None = None) -> None:
        if size is None:
            size = len(key)
        if self.max_entries <= 0 or size > self.max_entry_chars:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._chars -= old[1]
            self._items[key] = (tree, size)
            self._chars += size
            while self._items and (
                len(self._items) > self.max_entries or self._chars > self.max_chars
            ):
                _, (_, evicted_size) = self._items.popitem(last=False)
                self._chars -= evicted_size
                self._evictions += 1

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._chars = 0
            self._hits = self._misses = self._evictions = 0

    def info(self) -> dict[str, int]:
        with self._lock:
            return {
                "entries": len(self._items),
                "chars": self._chars,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
                "max_entries": self.max_entries,
                "max_chars": self.max_chars,
                "max_entry_chars": self.max_entry_chars,
            }


_AST_CACHE = _JsonAstCache(
    _AST_CACHE_MAX_ENTRIES, _AST_CACHE_MAX_CHARS, _AST_CACHE_MAX_ENTRY_CHARS
)
#: 静态模板（无任何 `${}` / 指令键）的输出只取决于模板本身，可直接缓存
#: 序列化结果。它把「大模板每请求 parse + eval + dumps」降成一次字典命中；
#: 动态模板仍走 AST 缓存。两者共用同一套容量上限。
_STATIC_CACHE = _JsonAstCache(
    _AST_CACHE_MAX_ENTRIES, _AST_CACHE_MAX_CHARS, _AST_CACHE_MAX_ENTRY_CHARS
)


def clear_ast_cache() -> None:
    """清空 JSON AST 缓存（测试/热更新用）。"""
    _AST_CACHE.clear()
    _STATIC_CACHE.clear()
    _looks_like_directive_typo_cached.cache_clear()
    _string_placeholder_plan.cache_clear()


def ast_cache_info() -> dict[str, int]:
    """缓存命中统计，供测试与后续 /metrics 使用。"""
    info = _AST_CACHE.info()
    static = _STATIC_CACHE.info()
    info["static_entries"] = static["entries"]
    info["static_hits"] = static["hits"]
    info["static_misses"] = static["misses"]
    return info


def _is_static_tree(node: Any, depth: int = 0) -> bool:
    """模板树是否完全静态：无指令键、字符串里无 `${...}`。"""
    if depth > 100:
        return False
    if isinstance(node, dict):
        if any(k in _RESERVED_KEYS for k in node):
            return False
        return all(_is_static_tree(v, depth + 1) for v in node.values())
    if isinstance(node, list):
        return all(_is_static_tree(v, depth + 1) for v in node)
    if isinstance(node, str):
        return "${" not in node
    return True


def render_json_with_meta(
    template_str: str, ctx: dict[str, Any]
) -> tuple[str, bool]:
    """JSON 模式渲染，返回 ``(output, is_static)``。

    ``is_static=True`` 仅当模板经过完整解析与求值且确认不含指令键和 ``${}`` 占位符。
    """
    begin_render()
    try:
        # 静态输出缓存命中会跳过 `_eval_node`，这里必须先过预算闸，
        # 否则负预算/超时测试与真实超时都会被缓存静默绕过。
        check_budget()
        template_str = normalize_request_shorthand(template_str or "")
        if not template_str:
            return "", True
        cached_output = _STATIC_CACHE.get(template_str)
        if cached_output is not _MISS:
            return cached_output, True
        tree = _AST_CACHE.get(template_str)
        if tree is _MISS:
            try:
                tree = json.loads(template_str)
            except json.JSONDecodeError as e:
                # 引号外的 `${...}`（如 `{"id": ${faker.address()}}`）会让模板不是合法 JSON。
                # 先试着给这些占位符补引号再解析；成功就按 JSON 正规渲染
                # （字符串结果才会被正确转义、加引号），失败仍按原错误抛出。
                # ⚠️ 含指令键（$if/$set/$raw/$switch…）的模板**不做补引号**：
                # 那条路径有既有守卫（`test_fallback_must_not_silently_emit_directive_keys`），
                # 补引号会让它绕过守卫直接按 AST 渲染，改变既定契约。
                # 只对「纯数据模板 + 引号外占位符」这一常见误用做修复。
                repaired = _quote_bare_placeholders(template_str)
                tree = None
                if repaired != template_str:
                    try:
                        tree = json.loads(repaired)
                    except json.JSONDecodeError:
                        tree = None
                # ⚠️ **补引号把整个 body 吞成一个字符串 → 指令键被降级 → 放弃修复**
                # `${'{'}"$if": ...` 补引号后
                # 整个 body 成了一个 JSON 字符串 → `"$if"` 从键位置变成字符串
                # 内容 → 指令**根本不执行**（正常写法 `$if=false` 输出 `null`，
                # 这里却输出含 `$then` 分支数据的字符串）→ 静默错值 + 数据泄漏。
                # 上面那句「结构里有指令键 → 放弃修复」用的是 `_tree_has_directive_keys`，
                # 它看**解析结果**——此时结果是个字符串、里面没有「键」→ 检查失效。
                # 所以这里要**额外**判一次「吞成字符串且含指令键形态」。
                if tree is not None and _body_swallowed_with_directives(repaired):
                    tree = None
                # 结构里有指令键 → **放弃修复**（交给既有守卫按原错误报），
                # 避免补引号绕过 `test_fallback_must_not_silently_emit_directive_keys`。
                # 注意这里看的是**解析结果**，不是原文子串（见 `_tree_has_directive_keys`）。
                if tree is None or _tree_has_directive_keys(tree):
                    cn_code, msg_zh = friendly_json_error_detail(e)
                    msg_en = friendly_json_error_en(e)
                    raise TemplateRenderError(
                        # 细分 code：`json_parse_error` 对应 9 种
                        # 中文，前端翻不了；详见 friendly_json_error_detail 的注释。
                        f"json_{cn_code}" if cn_code else "json_parse_error",
                        f"第 {e.lineno} 行第 {e.colno} 列：{msg_zh}", message_en=f"Line {e.lineno}, column {e.colno}: {msg_en}",
                        original=e,
                    ) from e

            _AST_CACHE.put(template_str, tree)
        validated_objs: set[int] = set()
        result = _eval_node(tree, ctx, depth=0, validated_objs=validated_objs)
        if result is _REMOVE:
            # 顶层条件不满足，按 JSON null 输出（来自指令，不是静态模板）
            return "null", False
        # 用 dumps_safe 而非 json.dumps：faker 的 profile()/pydict() 等会返回
        # 嵌套 date/Decimal 的 dict，没有 default= 会直接 TypeError 500。
        # 与 engine._to_string 共用同一个兜底实现，别在这里另写一份。
        out = dumps_safe(result)
        if len(out) > _MAX_OUTPUT_CHARS:
            raise TemplateRenderError(
                "output_too_large",
                f"渲染输出超过上限 {_MAX_OUTPUT_CHARS} 字符", message_en=f"Rendered output exceeds the limit of {_MAX_OUTPUT_CHARS} characters",
            )
        static = _is_static_tree(tree)
        if static:
            _STATIC_CACHE.put(template_str, out, size=max(len(template_str), len(out)))
        return out, static
    finally:
        end_render()


def render_json(template_str: str, ctx: dict[str, Any]) -> str:
    """JSON 模式渲染：输入 JSON 字符串，输出 JSON 字符串。"""
    out, _is_static = render_json_with_meta(template_str, ctx)
    return out
