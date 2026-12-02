"""模板渲染顶层入口。

目前实现：
- render_text(template, ctx)：文本模式
  - 识别 `${expr}` 表达式插值
  - `$${` 输出字面量 `${`（转义）
  - 当字符串里只有单个 ${...} 且无其他字符 → 保留原始类型转字符串（数字/对象用 json.dumps）
  - 否则强制转字符串拼接

JSON 模式见 app.template.json_ast，本模块只暴露文本模式。

渲染超时：M3 暂不引入线程/信号方案，
靠每个内置函数自带的超时控制（如 http_get(timeout=3)）来防止单次调用阻塞。
如未来需要总超时，可用 asyncio.wait_for 包一层 async render。
"""

from __future__ import annotations

import datetime
import decimal
import json
import logging
import re
import unicodedata
import uuid

import dateutil.tz
from typing import Any

from app.template.budget import begin_render, check_budget, end_render
from app.template.errors import (
    TemplateRenderError,
    en_of,
    undefined_hint,
)
from app.template.sandbox import eval_expression
from jinja2.exceptions import SecurityError, UndefinedError
from jinja2.runtime import Undefined

logger = logging.getLogger(__name__)

# request..field（双点号漏容器名）：两个模型家族（ark/GLM）实测的系统性
# 输出偏置，few-shot/lint/点对点回喂三轮全部无效（27+ 轮记录）。
# 用户批准引擎级归一化：仅在 ${} 表达式内部将
# request..field → request.json.field（27+ 轮失败 100% 为 body 字段场景）；
# 字面文本永不触碰。归一化失败最坏情况 = 维持原渲染错误，不会更差。
_REQUEST_DOUBLE_DOT_RE = re.compile(r"\brequest\.\.([A-Za-z_][A-Za-z0-9_]*)")
_PLACEHOLDER_RE = re.compile(r"(?<!\$)\$\{[^{}]*\}")

# 单次文本渲染输出上限（字符数）：R2 红队 D2。合法 mock 响应体是 KB 级；
# 1MB 给足余量，同时把 'x'*1e8（100MB）这类响应挡在预算内。
_MAX_OUTPUT_CHARS = 1_000_000


def normalize_request_shorthand(template: str) -> str:
    """渲染前归一化 ${} 表达式内的 request..field → request.json.field。"""
    if "request.." not in template:
        return template
    count = 0

    def _fix(m: "re.Match[str]") -> str:
        nonlocal count
        fixed, n = _REQUEST_DOUBLE_DOT_RE.subn(r"request.json.\g<1>", m.group(0))
        count += n
        return fixed

    out = _PLACEHOLDER_RE.sub(_fix, template)
    if count:
        logger.info("模板归一化：修正 request.. 双点号 %s 处（引擎层兜底）", count)
    return out


class RenderTimeout(TemplateRenderError):
    """渲染超时；预留接口，M3 V1 暂未触发。"""

    def __init__(self, message: str = "模板渲染超时"):
        super().__init__("render_timeout", message)


# 占位符扫描：手写状态机，支持表达式里出现配对 { }（字典字面量、嵌套调用等）。
# - $${ → 字面量 ${
# - ${ ... } → 表达式；内部花括号必须配对，并允许跨越 } 字符
# - 不进入字符串里（'...' / "..."）扫描花括号，避免字符串里的 } 误终止表达式


#: JSON 序列化兜底：把 date/datetime/Decimal 等「JSON 没有原生类型」的
#: 对象转成字符串。
#:
#: ## 为什么需要它
#:
#: faker 从 30 个方法开放到 290 个之后，**大量方法返回非 JSON 原生类型**：
#: `date()` → `datetime.date`、`pydecimal()` → `Decimal`、`profile()` → 嵌套
#: date/Decimal 的 dict。原来的 `json.dumps(value)` 没有 `default=`，于是
#: `${faker.profile()}` 直接抛
#: `TypeError: Object of type Decimal is not JSON serializable`（实测）——
#: 这是引擎级 bug，不是 faker 的问题：**任何**在 dict/list 里塞了
#: date/Decimal 的表达式都会中招。
#:
#: ## 为什么转字符串而不是转原生类型
#:
#: date → ISO 字符串是 JSON 生态的既有约定，调用方一眼能认；
#: 转成时间戳数字会让人猜时区。Decimal → str 而不是 float：`0.1` 变
#: `0.1000000000000000055511151231257827` 是 float 的经典精度陷阱，
#: 原始十进制字符串才是无损的。
#:
#: 兜底链的最后一环是 `str()`：保证**任何**对象都不会让整次渲染 500。
def _json_default(value: Any) -> Any:
    """`json.dumps(default=...)`：非 JSON 原生类型的统一出口。"""
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        # 总秒数（带小数）：timedelta 没有无损的字符串表示，转成 ISO8601
        # 会被解析成日期而不是时长，秒数更符合「随机时间间隔」的用途
        return value.total_seconds()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dateutil.tz.tzfile):
        # `faker.pytimezone()` 返回它；`str()` 是 `tzfile('/usr/share/zoneinfo/…')`
        # 稳定、无内存地址。
        return str(value)
    # 嵌套在容器里的未定义变量走到了**序列化边界**。
    #
    # 为什么单独拦它：`${nope_var}` 这种**顶层**未定义
    # 由 `eval_expression` 主动触发 `str()` 就报错了；但 `${[nope_var]}` /
    # `{"v":"${[request.json.nope]}"}` 这类**嵌在容器里**的，`eval_expression`
    # 返回的是一个 list（`isinstance(result, Undefined)` 为假），要到序列化时才炸。
    # 文本模式在 `render_text` 里有 `except UndefinedError` 兜底，**JSON 模式没有** ——
    # 于是裸 `UndefinedError` 逃出请求处理函数（`mock.py` 只 catch `TemplateRenderError`），
    # 响应退化成 internal_error 通用体，**且 write_log 不执行**（那次请求在调用日志里
    # 查不到）。`dumps_safe` 是两个调用方共用的单一出口，在这里拦住才是一次性修好。
    if isinstance(value, Undefined):
        name = getattr(value, "_undefined_name", None)
        raise TemplateRenderError(
            "undefined_variable",
            f"模板里引用了不存在的变量「{name}」。"
            f"它嵌在数组/对象里，求值那一步不会报错，要到序列化时才发现——"
            f"请检查名字拼写，或用 default() 兜底。",
            message_en=(
                f"The template references a variable that does not exist: {name}. "
                "It is nested inside an array/object, so evaluation does not raise; "
                "the problem only surfaces at serialization time. "
                "Check the spelling, or use default() as a fallback."
            ),
        )
    # 最后一环：未知对象退化成 repr 文本，绝不抛异常
    return str(value)


#: 单占位符（JSON 模式返回原生值）允许的类型 —— 与 `_json_default` 的出口**必须同步**。
#: 未列出的类型一律拒：白名单失效方向是"合法的被拒"（可见），黑名单失效方向是
#: "repr 泄漏进响应体"（不可见）。
_JSON_SAFE_TYPES = (
    type(None), bool, int, float, str, list, tuple, dict,
    datetime.date, datetime.time, datetime.timedelta,
    decimal.Decimal, bytes, bytearray, set, frozenset, uuid.UUID,
    dateutil.tz.tzfile,
)

#: 深检查的节点预算：超过就 fail-closed（这种规模的输出本来也会撞 1e6 字符上限）。
_JSON_SAFE_NODE_BUDGET = 200_000


def _method_not_called_error() -> TemplateRenderError:
    """函数/方法没加括号的**单一文案**（`_to_string` 与 `ensure_json_safe` 共用）。"""
    return TemplateRenderError(
        "method_not_called",
        "表达式里引用了一个函数但没有调用它（直接渲染会得到内存地址，不是值）；"
        "请在名字后加括号，例如 `${now()}`。",
        message_en=(
            "A function is referenced in the expression but is not called "
            "(rendering it directly yields a memory address, not a value); "
            "add parentheses after the name, for example `${now()}`."
        ),
    )


def ensure_json_safe(value: Any, *, _budget: list[int] | None = None) -> None:
    """单占位符返回原生值前的**深检查**：callable / 未知对象在任何深度都拒。

        为什么必须深检查：`${[now]}` 的顶层是 list（类型安全），
        但 `_json_default` 会把里面的函数 `str()` 成 `<function now at 0x...>`
        内存地址照样进响应体。顶层 `isinstance` 检查挡不住。

        `Undefined` 留给 `_json_default` 抛它自己的 `undefined_variable`（文案更准）。
    """
    if _budget is None:
        _budget = [_JSON_SAFE_NODE_BUDGET]
    _budget[0] -= 1
    if _budget[0] < 0:
        raise TemplateRenderError(
            "unsupported_value",
            "表达式求值得到一个**过大的容器**，无法安全检查；请缩小范围后再渲染。",
            message_en=(
                "Expression evaluation produced an **oversized container** that cannot be "
                "checked safely; narrow the scope and render again."
            ),
        )
    if isinstance(value, Undefined):
        return
    if callable(value):
        # `_MethodNeedsCall`（faker 成员漏括号）能区分"是方法漏括号"与"名字不存在"，
        # 让它自己抛（`_refuse`）；其余 callable 用通用文案。
        refuse = getattr(value, "_refuse", None)
        if callable(refuse):
            refuse()
        raise _method_not_called_error()
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            ensure_json_safe(item, _budget=_budget)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, (str, int, float, bool)) and k is not None:
                raise TemplateRenderError(
                    "unsupported_value",
                    f"对象的键是 {type(k).__name__}，不能作为 JSON 键。",
                    message_en=f"An object key has type {type(k).__name__}, which cannot be used as a JSON key.",
                )
            ensure_json_safe(v, _budget=_budget)
        return
    if isinstance(value, _JSON_SAFE_TYPES):
        return
    raise TemplateRenderError(
        "unsupported_value",
        f"表达式求值得到一个**对象**（{type(value).__name__}），"
        "不能直接作为响应值 —— 直接渲染会把它的 repr（含内存地址）写进响应体。"
        "请取它的具体字段，例如 `${request.json.x}` 而不是 `${request}`。",
        message_en=(
            f"Expression evaluation produced an **object** ({type(value).__name__}) that "
            "cannot be used directly as a response value — rendering it would write its repr "
            "(including the memory address) into the response body. Read one of its fields "
            "instead, for example `${request.json.x}` rather than `${request}`."
        ),
    )


def dumps_safe(value: Any, **kwargs: Any) -> str:
    """带兜底的 `json.dumps`。`engine._to_string` 与 `json_ast.render_json` 共用。

    单点定义是有意的：两个调用点各写一份 `default=` 的话，将来新增类型时
    很容易只改一处，另一处继续 500。
    """
    kwargs.setdefault("ensure_ascii", False)
    kwargs.setdefault("default", _json_default)
    return json.dumps(value, **kwargs)


def _to_string(value: Any) -> str:
    """把任意求值结果转成字符串，方便拼接。

    - None  → "null"（与 JSON 习惯保持一致）
    - bool  → "true"/"false"
    - 字典/列表 → dumps_safe（带非 JSON 原生类型的兜底，见 _json_default）
    - 其他 → str()
    """
    # ⚠️ **深检查先于任何转换**：`${[now]}` 的顶层是 list，
    # 只查顶层会放过里面的函数 → `_json_default` 把它 str() 成 `<function ... at 0x...>`。
    ensure_json_safe(value)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return dumps_safe(value)
    return str(value)


#: Unicode 里的**不可见 / 格式字符**类别：Cc（控制）、Cf（格式，共 170 个）、
#: Zs（空格分隔）、Zl / Zp（行/段分隔）、Mn / Me（组合记号 —— 出现在**首位**时是悬空的
#: 组合符，肉眼不可见）。
#: ⚠️ 还有几个**不在这些类别里**的"隐形字符"（类别是 Lo/Lm），单独列出：Hangul 填充符
#: `\u115f` `\u1160` `\u3164` `\uffa0` —— 它们是网上"隐形字符生成器"的常客，实测
#: 每一个都能让回退守卫/模式判定/`$` 键判据一起静默。
#:
#: ⚠️ `Cn`（未分配码位，82 万个）/ `Co`（私用区，13 万个）也要算（全表扫描
#: 实测）：它们同样**渲染时不可见**，当 body 前缀时把 `{"a": ${x}, "$if": ...}` 判成"纯文本"
#: → 守卫整条不执行 → 200 且 `$if` 分支原样泄漏。全表扫描的结论是：**不可打印类别 =
#: {Cc, Cf, Cs, Co, Cn, Zl, Zp, Zs}，加上 Mn/Me（组合记号）与四个 Hangul 填充符，
#: 就是完整清单** —— 没有第三类缺口。
_INVISIBLE_EXTRA = frozenset({
    "\u115f", "\u1160", "\u3164", "\uffa0",   # Hangul / 半角 Hangul 填充符
    "\u2800",                                    # BRAILLE PATTERN BLANK（渲染为完全空白）
    "\ufffc",                                    # OBJECT REPLACEMENT CHARACTER（渲染空白）
    "\U0001d159",                                # MUSICAL SYMBOL NULL NOTEHEAD（渲染空白）
})


def _is_invisible(ch: str) -> bool:
    """这个字符在屏幕上是"看不见"的吗？

        ⚠️ 三层并集。
        又查出 `So` 类里还有两个渲染空白的成员（`U+FFFC` / `U+1D159`）
        所以下面那句"完整清单"只对**已实测过的**字符成立，不声称数学上的完备。

        1. `not ch.isprintable()` —— Python 自己维护、随 Unicode 版本更新的判据，覆盖
           `{Cc, Cf, Cs, Co, Cn, Zl, Zp}` 以及除 ASCII 空格外的 `Zs`（清单版曾漏 `U+2800`
           空白盲文格，而注释里写着含 `Cs` 代码里却没有）。
        2. `ch.isspace()` —— **ASCII 空格** `' '.isprintable()` 是 **True**，但它显然不可见
           （第一版漏了它，被自己的守卫当场抓到）。
        3. `Mn`/`Me`（组合记号）+ `_INVISIBLE_EXTRA`（几个"能打印但渲染空白"的填充符）
           `isprintable()` 对它们同样是 True。
    """
    return (
        (not ch.isprintable())
        or ch.isspace()
        or unicodedata.category(ch) in ("Mn", "Me")
        or ch in _INVISIBLE_EXTRA
    )


def strip_leading_invisibles(text: str) -> str:
    r"""剥掉**前导**的不可见 / 格式字符（BOM、零宽、软连字符、bidi 控制符、各类空格…）。

        ⚠️ 判据必须是 **Unicode 类别**，不能枚举字面量：
        这个判断原来在三处各写了一份固定集合 `[\s\ufeff\u200b\u2060]`（`mock.py` 的回退
        守卫、`template_tools._detect_mode`、`json_ast._norm_directive_key`），而 Cf 类别共有
        **170** 个字符 —— 补集里任意一个（`\u200c` ZWNJ、`\xad` 软连字符、`\u200e` LRM、
        `\u202a` bidi 嵌入、`\u3164` Hangul 填充符…）都能让"肉眼是 JSON / 肉眼是 `$if`"
        的东西被判成别的东西，**三处一起静默**：回退守卫整条不执行（200 + `$if` 分支泄漏）、
        编辑器把模板当文本模式跳过全部静态校验、`$` 键当普通数据原样输出。
    """
    i = 0
    while i < len(text) and _is_invisible(text[i]):
        i += 1
    return text[i:]


def strip_invisibles(text: str) -> str:
    """去掉**任意位置**的不可见 / 格式字符（用于"归一化键"这类比较）。"""
    return "".join(c for c in text if not _is_invisible(c))


def _scan_placeholders(template: str) -> list[tuple[int, int, str | None]]:
    """扫描字符串里的占位符。

    返回三元组列表：(start, end, expr_or_None)
    - expr_or_None is None 表示 "$${" 转义，结果应输出字面量 "${"
    - 其它情况 expr 为表达式字符串，end 指向 "}" 后第一个字符位置

    解析规则（关键点）：
    - 表达式内允许嵌套 { } 配对（如 dict 字面量、调用参数）
    - 表达式内的引号字符串里不触发 { } 计数（避免 "}" 提前结束）

    ⚠️ 历史：逐 `${` 向后扫 + 未闭合就重扫是 O(n²)（32KB 18.8s）；中间用"工作量预算"
    钉成线性但误伤正常模板。**现在真正实现在 `_scan_placeholders_ex`**（栈式单遍 +
    重扫恢复 + 重扫预算），这里只是它的薄包装。
    """
    results, _truncated, _work = _scan_placeholders_ex(template)
    return results


#: 未闭合 `${` 的**重扫预算**（字符比较次数，不含第一遍）。见 `_scan_placeholders_ex`。
_RESCAN_WORK_BUDGET = 8_000_000


def _stack_pass(
    template: str, pos: int,
) -> tuple[list[tuple[int, int, str | None]], int | None]:
    """从 `pos` 起做一遍**栈式**扫描；返回 `(spans, 最早未闭合的 `${` 下标或 None)`。

    每个字符只访问一次；`${` 入栈、`{` 入栈、`}` 出栈配对，字符串字面量里的花括号
    不计数。EOF 时仍开着的 `${` 由调用方决定怎么恢复。
    """
    results: list[tuple[int, int, str | None]] = []
    stack: list[tuple[bool, int]] = []      # (是否 `${`, 起始下标)
    in_str: str | None = None
    escape_next = False
    i = pos
    n = len(template)
    while i < n:
        if not stack:
            # 只在占位符**外**识别 `$${` 转义与 `${` 开始。
            if template.startswith("$${", i):
                results.append((i, i + 3, None))
                i += 3
                continue
            if template.startswith("${", i):
                stack.append((True, i))
                i += 2
                continue
            i += 1
            continue
        ch = template[i]
        if in_str:
            if escape_next:
                escape_next = False
            elif ch == "\\":
                escape_next = True
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "'" or ch == '"':
            in_str = ch
        elif ch == "{":
            stack.append((False, -1))
        elif ch == "}":
            is_placeholder, start = stack.pop()
            if is_placeholder:
                results.append((start, i + 1, template[start + 2 : i]))
        i += 1
    for is_placeholder, start in stack:     # 栈底 → 栈顶 = 最早 → 最晚
        if is_placeholder:
            return results, start
    return results, None


def _scan_placeholders_ex(
    template: str, max_work: int | None = None,
) -> tuple[list[tuple[int, int, str | None]], bool, int]:
    """扫描占位符；返回 `(spans, truncated, work_used)`。

        `max_work`：**重扫预算**（字符比较次数，不含第一遍）。`None` 时按
        `min(8M, max(32n, 1M))` 取（普通模板足够宽松）；响应头这类父进程热路径会传
        更紧的值（见 `mock._header_render_plan`），避免"4KB 病态头也烧满 1M 预算"。

        返回三元组列表：(start, end, expr_or_None)
        expr_or_None is None 表示 "$${" 转义，结果应输出字面量 "${"
        其它情况 expr 为表达式字符串，end 指向 "}" 后第一个字符位置

        解析规则（关键点）：
        表达式内允许嵌套 { } 配对（如 dict 字面量、调用参数）
        表达式内的引号字符串里不触发 { } 计数（避免 "}" 提前结束）

        ⚠️ **历史与取舍**：
        逐 `${` 向后扫 + 未闭合就 `i += 1` 重扫 → O(n²)（32KB 18.8s，免认证热路径）。
        加"工作量预算"钉成线性，但 `4n+4096` 只够 4 次未闭合重扫 → 10KB 的正常模板里
          5 个字面 `${` 就被判"截断"→ `render_text` 抛 `template_too_complex`（**误伤**）。
        现在：**栈式单遍** + 遇到未闭合时**从它之后重扫**（保留"未闭合的按字面量、
          后面的占位符照常识别"的恢复语义），重扫总量有独立预算（8M 字符）。
          于是：正常模板（哪怕有几十个未闭合 `${`）不会被误判；病态输入仍然线性有界。
        预算真的耗尽时 `truncated=True` —— 调用方必须**大声失败**（渲染抛
          `template_too_complex`、validate 报 issue、响应头丢弃），不许静默少扫。
    """
    results: list[tuple[int, int, str | None]] = []
    n = len(template)
    pos = 0
    # 第一遍 + 重扫预算：`min(8M, max(32n, 1M))`。
    # - 小模板保底 1M 字符（容忍几十上百个未闭合 `${`，不误伤）；
    # - 大模板按 32n 给（10KB→320K、100KB→3.2M、1MB→8M），够几十次重扫；
    # - 病态输入的总工作量仍钉在 O(n) 量级（32KB 全 `${` 实测 ~0.07s，
    #   原实现 18.8s、上一版固定预算 0.53s）。
    if max_work is None:
        budget = n + min(_RESCAN_WORK_BUDGET, max(32 * n, 1_000_000))
    else:
        budget = n + max(0, int(max_work))
    total_budget = budget
    while pos < n:
        if budget <= 0:
            return results, True, total_budget
        spans, unclosed = _stack_pass(template, pos)
        results.extend(spans)
        budget -= n - pos
        if unclosed is None:
            break
        # 最早未闭合的 `${` 按字面量处理，从它之后重扫（恢复语义，与旧实现一致）。
        # ⚠️ 先找**下一个** `${`：没有就说明后面不可能再有
        # 占位符，直接结束 —— 零成本消掉"未闭合 `${` 在尾部"这一整类误报。
        # ⚠️ `find` 只用来判断"后面还有没有 `${`"，**重扫起点必须仍是 `unclosed + 2`**
        # `find` 会命中 `$${` 里的 `${`，从那里起扫会丢掉
        # "`$${` 是转义"的语义，把 `${$${1+1}` 求值成 `'${$2'`（正确是 `'${${1+1}'`）。
        if template.find("${", unclosed + 2) < 0:
            break
        pos = unclosed + 2
    return results, False, total_budget - max(budget, 0)


def _strict_effect_context(ctx: dict[str, Any]) -> dict[str, Any]:
    """strict 上下文副本（实现在 ``http_fns``，上下文构造与渲染共用一份）。"""
    from app.template.functions.http_fns import wrap_strict_http_effects

    return wrap_strict_http_effects(ctx)


def render_text_with_meta(
    template: str,
    ctx: dict[str, Any],
    strict_http_effects: bool = False,
) -> tuple[str, bool]:
    """文本模式渲染，返回 ``(rendered, is_static)``。

    ``is_static=True`` 仅当模板已通过完整扫描且不含任何需要求值的 ``${expr}``
    占位符（空模板、纯字面文本或仅含 ``$${`` 转义时为 True）。
    """
    begin_render()
    try:
        if template is None:
            return "", True
        template = normalize_request_shorthand(template)
        if template is None:
            return "", True

        eval_ctx = _strict_effect_context(ctx) if strict_http_effects else ctx
        placeholders, truncated, _work = _scan_placeholders_ex(template)
        if truncated:
            raise TemplateRenderError(
                "template_too_complex",
                "模板里有过多未闭合的 `${`（重扫预算耗尽），已中止渲染 —— "
                "继续扫描会把服务拖死。请先修掉这些未闭合的 `${`。",
                message_en=(
                    "The template contains too many unclosed `${` (the rescan budget was "
                    "exhausted), so rendering was aborted — continuing to scan would stall "
                    "the service. Fix these unclosed `${` first."
                ),
            )
        if not placeholders:
            return template, True

        out: list[str] = []
        out_len = 0
        pos = 0
        has_expr = False
        for start, end, expr in placeholders:
            check_budget()
            out.append(template[pos:start])
            out_len += start - pos  # 文字段长度（占位符本身不计）
            if expr is None:
                out.append("${")
                out_len += 2
            else:
                has_expr = True
                # sandbox 已对 TemplateRenderError 原样重抛，
                # typed code（如 template_effect_failed）不会被包成 expression_error。
                value = eval_expression(expr, eval_ctx)
                try:
                    s = _to_string(value)
                except SecurityError as e:
                    raise TemplateRenderError(
                        "sandbox_violation",
                        f"沙箱拦截了不安全的访问：{e}",
                        message_en=f"The sandbox blocked an unsafe access: {en_of(e, 'blocked access')}",
                        original=e,
                    ) from e
                except UndefinedError as e:
                    _uf = undefined_hint(expr, ctx)
                    raise TemplateRenderError(
                        "undefined_variable", _uf.zh,
                        message_en=_uf.en, original=e,
                    ) from e
                out.append(s)
                out_len += len(s)
            if out_len > _MAX_OUTPUT_CHARS:
                raise TemplateRenderError(
                    "output_too_large",
                    f"渲染输出超过上限 {_MAX_OUTPUT_CHARS} 字符",
                    message_en=f"Rendered output exceeds the limit of {_MAX_OUTPUT_CHARS} characters",
                )
            pos = end
        out.append(template[pos:])
        out_len += len(template) - pos
        if out_len > _MAX_OUTPUT_CHARS:
            raise TemplateRenderError(
                "output_too_large",
                f"渲染输出超过上限 {_MAX_OUTPUT_CHARS} 字符",
                message_en=f"Rendered output exceeds the limit of {_MAX_OUTPUT_CHARS} characters",
            )
        return "".join(out), not has_expr
    finally:
        end_render()


def render_text(
    template: str,
    ctx: dict[str, Any],
    strict_http_effects: bool = False,
) -> str:
    """文本模式渲染：返回字符串。

    单 ${expr} 占位且整个 template 没有其他字符时，依然返回字符串
    （文本模式不保留原始类型；如需保留类型请走 JSON 模式）。

    ``strict_http_effects=True``：``http_try`` 失败抛 ``TemplateEffectError``
    （code 固定 ``template_effect_failed``），供响应头 / Content-Type 等
    「不允许静默降级」的路径使用；非 strict 保持旧行为。

    R2 红队 D2：累计输出超 _MAX_OUTPUT_CHARS（1MB）抛 output_too_large——
    'x'*1e8 这类百 MB 响应在预算内即可返回，必须另设输出上限。
    """
    out, _is_static = render_text_with_meta(
        template, ctx, strict_http_effects=strict_http_effects
    )
    return out


def scan_placeholders(template: str) -> list[tuple[int, int, str | None]]:
    """公共占位符扫描（供响应头自动识别守卫等调用，与渲染同语义）。

    返回三元组 (start, end, expr_or_None)：expr 为 None 表示 "$${" 转义。

    ⚠️ **预算耗尽时会静默少返回**（其后的合法占位符丢失）。需要区分"扫完了"与
    "被截断"的调用方（静态检查、响应头、lint）请用 `scan_placeholders_ex`。
    """
    return _scan_placeholders(template)


def scan_placeholders_ex(
    template: str, max_work: int | None = None,
) -> tuple[list[tuple[int, int, str | None]], bool]:
    """公共版本：返回 `(spans, truncated)`。`truncated=True` 表示"没扫完"。"""
    results, truncated, _work = _scan_placeholders_ex(template, max_work)
    return results, truncated


def scan_placeholders_ex_work(
    template: str, max_work: int | None = None,
) -> tuple[list[tuple[int, int, str | None]], bool, int]:
    """公共版本：额外返回**实际工作量**（字符比较次数）。

        供父进程热路径做"总工作量预算"。
    """
    return _scan_placeholders_ex(template, max_work)


def has_only_single_placeholder(template: str) -> tuple[bool, str | None]:
    """工具：判断 template 是否"整段就是一个 ${expr}"，是的话返回表达式字符串。

    供 JSON 模式判断 "单占位符保留原始类型" 用。
    """
    if template is None:
        return False, None
    placeholders, truncated, _work = _scan_placeholders_ex(template)
    if truncated:
        return False, None
    # 只能有一个占位符，且不能是 $${ 转义
    if len(placeholders) != 1:
        return False, None
    start, end, expr = placeholders[0]
    if expr is None:
        return False, None
    if start != 0 or end != len(template):
        return False, None
    return True, expr.strip()
