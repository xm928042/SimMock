"""正则安全体检：拒绝可能导致指数级回溯（ReDoS）的模式。

为什么必须做（实测，非理论）：CPython 的 ``re`` 对 ``(a+)+$`` 配
``"a"*100 + "!"`` 超过 20 秒未返回 —— **101 个字符就够挂死一个 worker
线程**。而 ``re2``（线性时间引擎）在本项目环境里装不上
（``import re2`` → ModuleNotFoundError，已实测），所以模式静态体检是
唯一的第一道防线，不是可选优化。

为什么不用长度上限兜底：8KB 仍是危险阈值的 80 倍，**长度不是有效的判据**。
真正有效的是**模式结构** —— 嵌套量词与重叠回溯。

代价必须说清：这条正则会被存进 ``capture_rules`` JSON 列，然后在
**真实业务执行路径**上跑（mock 渲染时的前后置步骤），不是只在试运行跑。
所以一次绕过体检的正则 = 一次持久化 DoS，重启才解。

调用点有两处，都在跑正则**之前**：
  - ``capture_values``（step_runner）—— 试运行与真实 mock 渲染都走这里
  - ``test_jsonpath``（bank 路由）—— 保存前验证

================================================================================
为什么用私有 API ``re._parser``（2026-09-29 审计要求）
================================================================================
CPython **没有公开的正则 AST API**：``re.Pattern`` 只暴露匹配结果，解析树
（``SubPattern`` / ``MAX_REPEAT`` / ``SUBPATTERN`` …）全在 ``re._parser`` 这个
**私有模块**里，官方不承诺跨版本稳定。本项目选择它，理由是：

1. **文本正则判据已被实测绕过**。只靠 ``\\([^()]*[+*][^()]*\\)\\s*[+*]`` 这类
   文本模式，漏掉了**有界重复嵌套**整整一族：

       (a{1,10})+$     11 字符 → 旧体检通过 → 26 字符值耗时 4.247s
       (a{0,100})+$    12 字符 → 旧体检通过 → 31 字符值 >8s 未返回

   根因是 ``{}`` 量词里套 ``*``/``+`` 时，文本判据的 ``[^()]*`` 匹配不到
   ``{0,100}`` 里的"量词语义"（它只是个字符序列）。**只有解析树知道
   ``{0,100}`` 是一个 MAX_REPEAT 节点。**
2. ``_parser`` 的节点常量（``MAX_REPEAT`` / ``MIN_REPEAT`` /
   ``POSSESSIVE_REPEAT``）在 ``re._constants`` 里同样稳定，3.11 起只是从
   ``sre_*`` 改名到 ``re._*``，**语义没变**。
3. 因此本模块做了 import 容错：取不到解析器时**回落到原有文本判据**
   （判据变弱但不失效，也不会让整个模块 import 失败）。

**已知取舍（刻意为之）**：本判据**宁可误伤也不放过** —— 任何"量词的子树里
还有量词"一律拒绝，包括 ``^(?:\\d{1,3}\\.){3}\\d{1,3}$`` 这类**有界**嵌套
（IP 正则的常见写法）。原因：任何"乘积够小就放行"的细化都会被
``(a{1,1000}){1,1000}`` 这类**上界大到足以挂死**的写法绕过，而有界性的
安全阈值本身没有可证明的下界。红框文案会明确告诉用户怎么简化。
"""

from __future__ import annotations

import re

# 单条正则的长度上限
MAX_PATTERN_LEN = 8_000
# 被匹配值的长度上限（兜底）
MAX_VALUE_LEN = 8_000

# 有界重复里 n 的上限：{2000,} 虽然是线性的，但会产生巨量展开
MAX_REPEAT_N = 1000

# 有界嵌套量词的重复次数乘积上限（见 _bounded_quant_product_ok）。
# 4096 的依据：IP 正则 {1,3}×{3} 的乘积是 27，留两个数量级余量；
# 又远低于实测的挂死阈值（无界的 (a+)+$ 配 101 字符就 >20s）。
MAX_NESTED_PRODUCT = 4096



def _load_parser():
    """取 CPython 的正则解析器。取不到就返回 ``(None, None)``，调用方回落文本判据。"""
    # 3.11+ ：sre_parse / sre_constants 改名到 re._parser / re._constants
    try:
        from re import _constants as consts
        from re import _parser as parser

        return parser, consts
    except ImportError:  # pragma: no cover —— 老解释器路径
        pass
    try:  # pragma: no cover —— 老解释器路径（<3.11）
        import sre_constants as consts  # type: ignore[no-redef]
        import sre_parse as parser  # type: ignore[no-redef]

        return parser, consts
    except ImportError:  # pragma: no cover —— 解析器完全不可用
        return None, None


_SRE_PARSER, _SRE_CONSTANTS = _load_parser()

# MAXREPEAT 的整数值：{n,m} 的 args[2] 若是 int 就表示显式上界，
# 若是这个值（或等值的 NamedIntConstant）就表示 {n,} 无界。
_MAXREPEAT = (
    int(_SRE_CONSTANTS.MAXREPEAT)
    if _SRE_CONSTANTS is not None and _SRE_CONSTANTS.MAXREPEAT is not None
    else (1 << 32)
)

# 顶层重叠交替：(a|a)+ (a|ab)+ 这类同样会指数回溯。
# 判据：顶层 +/* 量词里出现未锚定的交替分支。
# **刻意不含**嵌套量词分支 —— 那一族已由上面的 AST 判据覆盖（更准、无误伤），
# 这里只留"交替重叠"这一条文本判据作为 AST 不可用时的回落。
_ALT_UNDER_QUANT = re.compile(r"\((?:[^()|]+\|){1,}[^()|]+\)\s*[+*]")
# 有界重复的起始值：{1000} / {1000,} / {1000,5000}
_REPEAT_BOUND = re.compile(r"\{(\d+)(?:,\d*)?\}")


class RegexRejected(ValueError):
    """正则未通过体检。

    ``reason`` 是可直接展示给用户的中文短句，不含任何英文异常类名 ——
    规格 §8 的硬性条款。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _iter_ops(node, _consts):
    """深度优先遍历解析树，产出 ``(opcode, 是否已在某个量词子树内)``。

    ``SubPattern`` 在 3.11+ 有 ``.data``（3.11 之前是裸 list），两种都兼容。
    """
    quant = {
        _consts.MAX_REPEAT,
        _consts.MIN_REPEAT,
        # 占有量词 3.11+ 才有：语义上不回溯，判为量词只会更严，不会更松
        getattr(_consts, "POSSESSIVE_REPEAT", _consts.MAX_REPEAT),
    }
    # 3.11+ 的 opcode 是 int 子类（_NamedIntConstant）；老版本是裸 int
    def _is_op(x) -> bool:
        return (
            isinstance(x, tuple)
            and len(x) == 2
            and isinstance(x[0], int)
            and not isinstance(x[0], bool)
        )

    def walk(item, in_quant):
        if _is_op(item):
            op, avo = item
            yield op, in_quant
            yield from walk(avo, in_quant or (op in quant))
            return
        # SubPattern / list / tuple
        data = getattr(item, "data", item)
        if not isinstance(data, (list, tuple)):
            return
        for child in data:
            yield from walk(child, in_quant)

    yield from walk(node, False)


def _has_nested_quantifier(pattern: str) -> bool:
    """量词节点的子树里若再含量词节点 → 判为嵌套量词。

    覆盖 ``(a+)+``、``(a{0,100})+``、``(a{1,10})+$``、``(a*)*``、``([a-z]+)*x``
    这一整族（**含有界重复嵌套**，即旧文本判据的漏网区）。

    模式本身非法（``(``）时返回 False —— 非法不是"危险"，交给调用方的
    ``re.compile`` 报"正则非法"，两条文案各自清晰，不互相遮蔽。
    """
    if _SRE_PARSER is None or _SRE_CONSTANTS is None:  # pragma: no cover
        return False
    try:
        tree = _SRE_PARSER.parse(pattern, 0)
    except (re.error, RecursionError, MemoryError, OverflowError, ValueError):
        return False
    try:
        for op, in_quant in _iter_ops(tree, _SRE_CONSTANTS):
            if in_quant and op in (
                _SRE_CONSTANTS.MAX_REPEAT,
                _SRE_CONSTANTS.MIN_REPEAT,
                getattr(
                    _SRE_CONSTANTS,
                    "POSSESSIVE_REPEAT",
                    _SRE_CONSTANTS.MAX_REPEAT,
                ),
            ):
                return True
    except (RecursionError, AttributeError, TypeError, ValueError):  # pragma: no cover
        # 解析器结构变了就当没检出，绝不能因体检本身把请求打成 500
        return False
    return False


def _repeat_ops():
    c = _SRE_CONSTANTS
    return (
        c.MAX_REPEAT,
        c.MIN_REPEAT,
        getattr(c, "POSSESSIVE_REPEAT", c.MAX_REPEAT),
    )


def _is_repeat(op) -> bool:
    return op in _repeat_ops()


def _unbounded(hi) -> bool:
    return (not isinstance(hi, int)) or isinstance(hi, bool) or hi >= _MAXREPEAT


def _contains_any_repeat(item) -> bool:
    """子树里有没有**任何**重复（`+` / `*` / `?` / `{n,m}`）。"""
    if isinstance(item, tuple) and len(item) == 2:
        op, avo = item
        if _is_repeat(op):
            return True
        return _contains_any_repeat(avo)
    data = getattr(item, "data", item)
    if not isinstance(data, (list, tuple)):
        return False
    return any(_contains_any_repeat(c) for c in data)


def _has_duplicate_branch(item) -> bool:
    """有没有**结构完全相同**的交替分支（`(a|a)+`）。

    定长重复体通常线性；但两个分支完全一样时每个字符都有两种匹配方式 →
    指数回溯（`(a|a)+` 实测 16.6s）。`(a|a|b)+` 会被 CPython 解析器去重成 `[ab]`，
    实测 0.000s，放行是对的。
    """
    if isinstance(item, tuple) and len(item) == 2:
        op, avo = item
        if op == _SRE_CONSTANTS.BRANCH:
            try:
                branches = avo[1]
            except (IndexError, TypeError):
                return True
            seen = []
            for b in branches:
                data = getattr(b, "data", b)
                if data in seen:
                    return True
                seen.append(data)
            return any(_has_duplicate_branch(b) for b in branches)
        return _has_duplicate_branch(avo)
    data = getattr(item, "data", item)
    if not isinstance(data, (list, tuple)):
        return False
    return any(_has_duplicate_branch(c) for c in data)


def _first_chars(item, _consts, flags: int):
    r"""一个节点的**首字符集合**（无法确定时返回 None）。

    `flags` 是**当前生效**的 flags（含 `(?i)` / `(?i:...)`）：IGNORECASE 下把字面量
    与有限字符类 **casefold** 后再返回 —— 否则 `(?i)(?:ab|Ab)+` 的首字符 {a}/{A}
    会被判"不相交"而放行（第 22 轮 P0-3，57 字符 >8s）。
    类别（`\w`）、取反类、`.`、可空重复一律返回 None（= 无法证明不相交）。
    """
    ignorecase = bool(flags & re.IGNORECASE)

    def _fold(chars: set[str]) -> set[str] | None:
        if not ignorecase:
            return chars
        out: set[str] = set()
        for c in chars:
            folded = c.casefold()
            if len(folded) != 1:
                # casefold **变长**（`ß` → `ss`、`İ` → 两码点）：首字符判据在长度变化时
                # 语义不再严格成立 —— 无法证明不相交就返回 None（上层按"不可判定"拒绝）。
                # 不依赖任何估算，代价只是 `ß`/`İ` 这类极少数 pattern 被 400。
                return None
            out.add(folded)
        return out

    if isinstance(item, tuple) and len(item) == 2:
        op, avo = item
        if op == _consts.LITERAL:
            return _fold({chr(avo)})  # 可能返回 None（casefold 变长）
        if op == _consts.IN:
            # 3.11+ 的 IN args 是 **items 列表**（否定是列表里的 (NEGATE, None)），
            # 不是 (negate, items) —— 第 22 轮 P2-1：按老结构解包会抛异常，
            # 被上层吞成"不安全"，把所有字符类开头的分支都误杀。
            items = avo
            if any(
                isinstance(it, tuple) and it and it[0] == _consts.NEGATE
                for it in items
            ):
                return None
            out: set[str] = set()
            for it in items:
                if not (isinstance(it, tuple) and len(it) == 2):
                    return None
                if it[0] == _consts.LITERAL:
                    out.add(chr(it[1]))
                elif it[0] == _consts.RANGE:
                    lo, hi = it[1]
                    if hi - lo > 200:
                        return None
                    out.update(chr(c) for c in range(lo, hi + 1))
                else:
                    return None
            folded = _fold(out)
            return folded
        if op == _consts.SUBPATTERN:
            _, add, dele, sub = avo
            return _first_chars(sub, _consts, (flags | add) & ~dele)
        if op == _consts.BRANCH:
            sets = [_first_chars(b, _consts, flags) for b in avo[1]]
            if any(x is None for x in sets):
                return None
            return set().union(*sets)
        if _is_repeat(op) and len(avo) >= 3:
            lo, _hi, body = avo[0], avo[1], avo[2]
            if isinstance(lo, int) and lo >= 1:
                return _first_chars(body, _consts, flags)
            return None
        return None
    data = getattr(item, "data", item)
    if not isinstance(data, (list, tuple)) or not data:
        return None
    return _first_chars(data[0], _consts, flags)


def _branches_disjoint(item, flags: int) -> bool:
    """body 里每个交替节点的分支首字符是否**两两不相交**（可判定时）。

    `(a|b)+` 可以（首字符 a/b 不相交，匹配确定）；`(a{2}|aa)+` 不行 ——
    两个分支**语言相同**、首字符都是 a，实测 >20s。`(v1|v2)+` **会被放行**：
    CPython 解析器把它因子化成 `v` + `(1|2)`，首字符不相交，实测 32K 输入 0.34ms。
    """
    if isinstance(item, tuple) and len(item) == 2:
        op, avo = item
        if op == _SRE_CONSTANTS.BRANCH:
            try:
                branches = avo[1]
            except (IndexError, TypeError):
                return False
            sets = [_first_chars(b, _SRE_CONSTANTS, flags) for b in branches]
            if any(s is None for s in sets):
                return False
            for i in range(len(sets)):
                for j in range(i + 1, len(sets)):
                    if sets[i] & sets[j]:
                        return False
            return all(_branches_disjoint(b, flags) for b in branches)
        if op == _SRE_CONSTANTS.SUBPATTERN:
            _, add, dele, sub = avo
            return _branches_disjoint(sub, (flags | add) & ~dele)
        return _branches_disjoint(avo, flags)
    data = getattr(item, "data", item)
    if not isinstance(data, (list, tuple)):
        return True
    return all(_branches_disjoint(c, flags) for c in data)


def _unsafe_nesting(pattern: str) -> bool:
    r"""嵌套量词判据（AST）。返回 True 表示有灾难性回溯风险。

    ## 为什么是这条**结构上可证明**的规则（第 22 轮，止损后）

    ReDoS 静态判据连续四版被审计用构造输入打穿：分隔符启发式（r19）、定长 body（r20）、
    乘积预算（r20）、变体数上界（r21）—— 每次都是"估算模型缺了一个维度"
    （宽度 / 代价复合 / flags 语义）。第 22 轮的三个 P0 证明变体数模型仍不可 sound：
    `(?:(?:a?){16}){2}` 内层代价不乘外层、零宽 body 把 1000 次内层代价当 1 次、
    `(?i)(?:ab|Ab)+` 击穿首字符不相交。

    **估算模型不可 sound，于是放弃估算**，只用两条不依赖估算的结构规则：

    1. **重复里不许再套重复**（`+`/`*`/`{n,m}` 的子树里出现任何重复 → 拒绝），
       唯一例外：外层是**可选**（max == 1，如 `(?:...)?`）—— 至多一轮，线性。
    2. 每个重复体的交替分支必须**可判定**：首字符集在**当前 flags 下 casefold 后**
       两两不相交、且无结构重复分支（`(?i)(?:ab|Ab)+` 因此被拒）。
    3. `{n}` 的下界/上界过大（> `MAX_REPEAT_N`）→ 拒绝（AST 判，不用文本正则 ——
       那会把 `[a{2000}]` 字符类误判成量词）。

    代价（实测 63 条常见业务正则）：**22 条被拒（34.9%）**，包括 IP
    `(?:\d{1,3}\.){3}\d{1,3}`、kebab-case `[a-z0-9]+(?:-[a-z0-9]+)*`、CSV、
    JSON 字符串、域名标签。它们都能改写成无嵌套形式（IP → `\d+\.\d+\.\d+\.\d+`），
    文案会给出提示。换来的是：41 条真实危险语料 **0 漏判**（其中 3 类可在 8KB 内挂死
    免认证事件循环）。**误杀是响亮的 400，漏判是静默的冻结。**
    """
    if _SRE_PARSER is None or _SRE_CONSTANTS is None:  # pragma: no cover
        return False
    try:
        tree = _SRE_PARSER.parse(pattern, 0)
    except (re.error, RecursionError, MemoryError, OverflowError, ValueError):
        return False
    root_flags = getattr(getattr(tree, "state", None), "flags", 0)

    def walk(item, flags: int) -> bool:
        try:
            if isinstance(item, tuple) and len(item) == 2 \
                    and isinstance(item[0], int) and not isinstance(item[0], bool):
                op, avo = item
                if op == _SRE_CONSTANTS.SUBPATTERN:
                    _, add, dele, sub = avo
                    return walk(sub, (flags | add) & ~dele)
                if _is_repeat(op) and len(avo) >= 3:
                    lo, hi, body = avo[0], avo[1], avo[2]
                    if isinstance(lo, int) and not isinstance(lo, bool) \
                            and lo > MAX_REPEAT_N:
                        return True
                    optional = (
                        isinstance(hi, int) and not isinstance(hi, bool) and hi == 1
                    )
                    if not _unbounded(hi) and hi > MAX_REPEAT_N:
                        return True
                    if not optional:
                        if _contains_any_repeat(body):
                            return True
                        if _has_duplicate_branch(body):
                            return True
                        if not _branches_disjoint(body, flags):
                            return True
                    return walk(body, flags)
                return walk(avo, flags)
            data = getattr(item, "data", item)
            if not isinstance(data, (list, tuple)):
                return False
            return any(walk(child, flags) for child in data)
        except (RecursionError, AttributeError, TypeError, ValueError):
            return True

    return walk(tree, root_flags)


def _bounded_quant_product_ok(pattern: str) -> bool:
    """有界嵌套的例外：全部量词都有上界，且重复次数的乘积在预算内则放行。

    为什么需要这个例外：``^(?:\\d{1,3}\\.){3}\\d{1,3}$``（抠 IP 段）是
    「从字段值里抠出一段」最核心的形态之一，无脑拒绝等于把功能砍一半。
    而 ``[A-Za-z_][A-Za-z0-9_]*`` 这类已经自然放行（``*`` 的子树里没有量词），
    有界的 IP 写法却因为 ``{1,3}`` 里有 ``{3}`` 而被误伤。

    为什么乘积上限**不是**可以无限细化的安全阀：``(a{1,1000}){1,1000}`` 的
    乘积是 10^6，一次匹配的候选分支上界就是百万级 —— 所以预算必须小。
    4096 这个数字的依据：IP 正则 ``{1,3}×{3}`` 的乘积是 27，留了两个数量级余量，
    又远低于实测的挂死阈值（101 字符的 ``(a+)+$`` 就 >20s，那是**无界**的）。

    判据（刻意保守）：
      1. 必须**每一层**量词都有显式上界（``MAX_REPEAT`` 且 ``m < MAXREPEAT``）
      2. 重复次数乘积 ≤ ``MAX_NESTED_PRODUCT``
    """
    if _SRE_PARSER is None or _SRE_CONSTANTS is None:  # pragma: no cover
        return False
    try:
        tree = _SRE_PARSER.parse(pattern, 0)
    except (re.error, RecursionError, MemoryError, OverflowError, ValueError):
        return False

    product = 1
    seen_quant = False

    def walk(item) -> bool:
        nonlocal product, seen_quant
        # 内部出错就当作不安全（拒绝），绝不因体检本身把请求打成 500
        try:
            if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], int) \
                    and not isinstance(item[0], bool):
                op, avo = item
                if op in (
                    _SRE_CONSTANTS.MAX_REPEAT,
                    _SRE_CONSTANTS.MIN_REPEAT,
                    getattr(
                        _SRE_CONSTANTS, "POSSESSIVE_REPEAT", _SRE_CONSTANTS.MAX_REPEAT
                    ),
                ):
                    # MAX_REPEAT 的 args 结构是 (min, max, 重复体 SubPattern)。
                    # max 为 int → 显式上界（{1,3} → 3）；为 MAXREPEAT → 无界
                    # （a+ / {n,}）。3.11+ 的 max 是 NamedIntConstant，
                    # 3.13 仍是 int，两者都能用 isinstance(int) 判。
                    if len(avo) < 2:
                        return False
                    hi = avo[1]
                    if not isinstance(hi, int) or isinstance(hi, bool) or hi >= _MAXREPEAT:
                        return False
                    seen_quant = True
                    product *= min(int(hi), MAX_REPEAT_N)
                    if product > MAX_NESTED_PRODUCT:
                        return False
                    return walk(avo[2])
                return walk(avo)
            data = getattr(item, "data", item)
            if not isinstance(data, (list, tuple)):
                return True
            for child in data:
                if not walk(child):
                    return False
            return True
        except (RecursionError, AttributeError, TypeError, ValueError):
            return False

    return walk(tree) and seen_quant


def ensure_safe_regex(pattern: str) -> None:
    """通过则返回 None，不通过抛 :class:`RegexRejected`。

    判据刻意保守 —— 宁可误伤也不放过（第 22 轮改为**结构可证明**规则）：
      1. 长度超限；
      2. **重复里不许再套重复**（唯一例外：外层是可选 `?`）；
      3. 每个重复体的交替分支首字符在**当前 flags 下 casefold 后**两两不相交；
      4. 显式重复次数 ≤ ``MAX_REPEAT_N``。
    代价：IP / kebab-case / CSV / JSON 字符串等"嵌套但安全"的写法会被 400，
    文案给出无嵌套改写方向。详见 ``_unsafe_nesting`` 的 docstring。
    """
    if pattern is None:
        raise RegexRejected("正则不能为空")
    if len(pattern) > MAX_PATTERN_LEN:
        raise RegexRejected(
            f"正则长度 {len(pattern)} 超过 {MAX_PATTERN_LEN} 字符上限"
        )
    if _SRE_PARSER is not None:
        # AST 精确判据（第 19 轮审计 P1-1）：不再"一见嵌套就拒"，而是看重复体宽度。
        if _unsafe_nesting(pattern):
            raise RegexRejected(
                "正则的嵌套量词（重复里再套重复）或过大的重复次数可能导致长时间卡顿；"
                "请改写成无嵌套形式（例如 IP 用 \\d+\\.\\d+\\.\\d+\\.\\d+），"
                "或减小重复次数"
            )
    else:  # pragma: no cover —— 拿不到解析器时回落旧文本判据
        if _has_nested_quantifier(pattern) and not _bounded_quant_product_ok(pattern):
            raise RegexRejected("正则有嵌套量词，可能导致长时间卡顿，请简化")
        if _ALT_UNDER_QUANT.search(pattern):
            raise RegexRejected("正则的重复分支有重叠，可能导致长时间卡顿，请简化")
    if _SRE_PARSER is None:  # pragma: no cover —— 只有拿不到解析器时才用文本判据
        # ⚠️ 文本判据会把 `[a{2000}]` 这种**字符类**误判成量词（第 21 轮 P3-2）；
        # 有 AST 时重复次数的上界在 `_unsafe_nesting` 里按 MAX_REPEAT 节点判。
        for m in _REPEAT_BOUND.finditer(pattern):
            if int(m.group(1)) > MAX_REPEAT_N:
                raise RegexRejected(
                    f"正则的重复次数上限 {m.group(1)} 过大（最多 {MAX_REPEAT_N}）"
                )


def ensure_compilable_regex(pattern: str) -> None:
    """通过则返回 None，不通过抛 :class:`RegexRejected`（reason 为中文）。

    与 :func:`ensure_safe_regex` 的分工是**承重的**，不许合并：
    体检只判「会不会卡死」，语法不合法不是它的判据
    （``test_invalid_syntax_reports_illegal_not_dangerous`` 钉住了这一点：
    把语法错误说成「有嵌套量词，请简化」会把用户引到完全错误的方向）。
    但**持久化入口必须两道都过**，因为语法不合法的正则在草稿路径上是
    「落库之后」才炸的（``preview_operation`` 先 ``execute_operation`` 提交，
    再 ``capture_values``）—— 实测链路：第一次 200 计数、第二次 400
    「正则非法」，而**库里已经多了一行**。

    原因文案**不抄 re 引擎原文**（"unterminated character set at position 0"
    这类是英文引擎内部话术，规格 §8 要求 vendor-neutral），只给「位置 + 检查方向」：
    位置是数字（引擎给的），可操作；引擎话术不可操作且换个 Python 版本就变。
    """
    try:
        re.compile(pattern)
    except re.error as e:
        pos = getattr(e, "pos", None)
        where = f"（第 {pos + 1} 个字符附近）" if isinstance(pos, int) else ""
        raise RegexRejected(
            f"正则语法有误{where}，请检查括号、方括号、量词与分组名是否写对"
        ) from None
    except RecursionError:
        # 括号套 500 层（约 1000 字符，**在 8000 长度上限之内**）会让
        # re.compile 自己爆栈 —— 它不是 re.error。schema 层不兜住就是 500 逃逸。
        raise RegexRejected(
            "正则嵌套层数过深，无法编译，请简化后重试"
        ) from None
