"""模板原文里的 JSON 指令键扫描（**单一真源**）。

两个消费者，判据必须完全一致，否则会出现「校验说没问题、真跑静默错值」：

`routers/mock.py`：JSON 模式回退文本模式时，模板里若有指令键 → 拒绝回退；
`routers/template_tools.py`：响应格式不是 JSON 时，JSON 形状 + 指令键 →
  校验报错 / 预览报错（`$if` 在文本模式只是普通键，会原样输出）。

历史：这两个函数原本住在 `routers/mock.py`（只服务回退守卫）。为
「格式 ↔ 模板语义」守卫复用时搬到 `app/template/`，避免 routers 互相 import，
也让子进程校验不必加载整个 mock 路由。mock.py 保留同名私有别名，调用点不变。
"""

from __future__ import annotations

import json
import unicodedata

from app.template.engine import _is_invisible, scan_placeholders, strip_leading_invisibles
from app.template.json_ast import _RESERVED_KEYS, looks_like_directive_typo


def _fold(ch: str) -> str:
    """单字符 NFKC 折叠（**仅当**折叠结果仍是单个字符；多字符展开保持原样）。

        ⚠️ **逐字符**折叠，绝不对整段模板做 NFKC —— 后者会改变字符串长度，占位符 /
        键位置的 span 偏移全部错位。第八轮容器符与引号此前只认 ASCII，
        `｛＂$if＂: ...｝` 让 `scan_json_keys` 键扫描完全失明（连键都扫不到）→
        三入口全绿、真跑 200 且 `$if` 守住的 secret 明文出站。
    """
    if not ch:
        return ch
    folded = unicodedata.normalize("NFKC", ch)
    return folded if len(folded) == 1 else ch


def _is_colon(ch: str) -> bool:
    """`:` 及其**兼容变体**（全角 `：` / `︓`）—— 引擎按 NFKC 折叠后看键名，这里同口径。"""
    return _fold(ch) == ":"


def _is_quote(ch: str) -> bool:
    """`"` 及其兼容变体（全角 `＂`）—— 键扫描的字符串定界符。"""
    return _fold(ch) == '"'


def _is_open_curly(ch: str) -> bool:
    """`{` 及其兼容变体（`｛` / `﹛` / `︷` 等）。"""
    return _fold(ch) == "{"


def _is_close_curly(ch: str) -> bool:
    """`}` 及其兼容变体（`｝` / `﹜` / `︸` 等）。"""
    return _fold(ch) == "}"


def _is_open_bracket(ch: str) -> bool:
    """`[` 及其兼容变体（`［` / `﹇` 等）。"""
    return _fold(ch) == "["


def _is_close_bracket(ch: str) -> bool:
    """`]` 及其兼容变体（`］` / `﹈` 等）。"""
    return _fold(ch) == "]"


def _is_backslash(ch: str) -> bool:
    """`\\` 及其兼容变体（全角 `＼`）—— 字符串内的转义前缀。"""
    return _fold(ch) == "\\"


#: JSON 结构字符：占位符**字符串字面量的内容**
#: 出现这些字符时，渲染输出会改变 JSON 结构 → 键/值结构静态不可判。
_STRUCT_CHARS = frozenset('{}[]\":,')


def _literal_content_has_struct(expr: str) -> bool:
    """占位符表达式里的**字符串字面量内容**是否含 JSON 结构字符。

    ⚠️ 看的是字面量**内容**而不是定界符：`default(q, "ok")` 的字面量内容是
    `ok`（渲染值不含结构字符）→ 放行；`'{'` 的内容是 `{`、`'"'` 的内容是
    `"`（渲染输出就是结构字符）→ 拦。逐字符扫、转义跟随。
    """
    quote: str | None = None
    content: list[str] = []
    i = 0
    while i < len(expr):
        c = expr[i]
        if quote:
            if c == "\\" and i + 1 < len(expr):
                content.append(expr[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
                i += 1
                continue
            content.append(c)
            i += 1
            continue
        if c in ("'", '"'):
            quote = c
        i += 1
    return any(c in _STRUCT_CHARS for c in content)


def scan_json_keys(raw: str) -> tuple[list[str], bool]:
    r"""扫出模板原文里**处在键位置**的字符串内容；并报告"静态判不了"的形态。

        返回 `(键文本列表, uncertain)`。`uncertain=True` 只留给一种情况：**键名里混了
        `${...}` 占位符**（占位符渲染成什么必须真求值才知道）→ 调用方保守拒绝回退。

        ⚠️ **占位符识别整体交给引擎自己的 `scan_placeholders`**——手写第二份词法器是这一族反复出问题的根因。引擎的语义（实测）：

        `$${` → 产出 `(s, e, None)`，是**转义**不是占位符（平台文档教的字面量写法）
        未配对的 `${` → **根本不产出 span**，当字面量继续扫
        真正的占位符 → 产出 `(s, e, 表达式)`，`e` 是引擎自己算的结束位置

        我上一轮自己实现时把"未配对的 `${`"当成"判不了"→ 一刀切 500，于是
        `{"a": ${1}, "note": "用 $${ 转义"}` 这种**渲染完全正确**的模板被误杀
        （基线 200）；而且 `$${` / `\${` 两族还能让扫描器失同步、把 `$if` 漏掉（200 + 泄漏）。

        ⚠️ **键位置要靠括号栈判**：JSON **数组**元素也是逗号分隔，
        只有处于 `{}` 内的 `,` 才算键分隔符（否则 `[${a}, ${b}]` 会被误判成"键位置占位符"，
        而那正是平台自己的 AI few-shot 教的形态）。
    """
    # 引擎认的**全部**占位符 span（含 `$${` 转义），键位置判据只认真占位符
    all_spans = {s0: e0 for s0, e0, _expr in scan_placeholders(raw)}
    spans = {s0: e0 for s0, e0, expr in scan_placeholders(raw) if expr is not None}
    keys: list[str] = []
    stack: list[str] = []          # 未闭合的 `{` / `[`
    prev = ""                      # 上一个有意义的字符（不在字符串里、不可见字符不算）
    first_char = ""                # 第一个可见字符（"" = 还没出现）
    i, n = 0, len(raw)
    while i < n:
        # ⚠️ **裸占位符必须整体跳过**：原来只在字符串
        # 内部跳 span，顶层逐字符走 —— 表达式里只要有一个未配对的 `"`（例如
        # `== '\"'`），扫描器就把后面的 `"$if"` 当成字符串开头吞掉，
        # 指令键一个都扫不到 → 回退守卫与格式守卫**同时放行**，真跑 200 且
        # 分支原样输出（实测）。占位符内容对扫描器是**不透明**的：它渲染出什么
        # 与键结构无关，跳过才是正确语义（引擎也只在 span 上求值）。
        if i in all_spans:
            if i in spans and stack and stack[-1] == "{" and prev in ("{", ","):
                # **对象里**的键位置上出现裸占位符 → 判不了（数组元素不算）
                return keys, True
            # ⚠️ **字符串字面量内容含结构字符的占位符 → 结构不可判**
            # 占位符对扫描器是"不透明 token"，
            # 但它**渲染出的引号/花括号会真实改变输出结构**——
            # `${'{'}${'"'}$if${'"'}: "false", ...}` 渲染成合法 JSON 指令模板
            # → json.loads(原文) 失败 → 回退文本插值 → `$if/$then` 原样出站
            # （200，`$then` 守住的 secret 进响应体，实测）。看表达式**字符串
            # 字面量的内容**：`default(q, "ok")` 内容无结构字符 → 放行（正常
            # 写法，零误杀）；`'{'` / `'"'` 内容是结构字符 → uncertain。
            if i in spans:
                e0 = all_spans[i]
                if e0 >= i + 3 and _literal_content_has_struct(raw[i + 2 : e0 - 1]):
                    return keys, True
            if not first_char:
                first_char = "$"
            i = all_spans[i]
            prev = "$"             # 占位符 = 一个不透明的值 token
            continue
        ch = raw[i]
        if _is_quote(ch):
            if not first_char:
                first_char = '"'
            # ⚠️ **开新串的上下文必须是结构符**：
            # 合法 JSON 里开一个新字符串，上一个非空白字符只能是 `:`（键后）、
            # `,`（元素分隔）、`[` / `{`（容器开头）或行首。引号**总数为偶数、
            # 全部闭合但配对错位**的形态（`"{""$if" "false" ...`，发现 1a）、
            # 缺逗号（`{"a": "x" "$if" "y"}`）、串间裸 token（`"abc" "$if"`，
            # 发现 1c）让每个字符串都"正常闭合" → N1 的未闭合早退**完全覆盖
            # 不到**，指令字样落在串间裸 token 里永不落键位 → 三入口全绿、
            # 真跑 200 且 `$if/$then` 原样出站（实测与 N1 同危害）。
            # 信号：`prev` 不在结构符集时——
            # - 处在 JSON 结构上下文（栈非空）→ uncertain；
            # - 或**前导串族**（prev 恰是上一个串的闭引号 **且整个 body 以引号
            # 开头**，第五轮 P1 修正）→ uncertain。前导串族才需要看串间直连；
            #   纯文本对话（`He said "hi" "bye"`，行首是字母）栈空 → 不置
            # ⚠️ 冒号要用 `_is_colon`（NFKC 同口径）：全角 `：` 后跟值串是合法
            # 形态（`{"$if"： "false"}`），prev 被更新成 `：` 后若按 `==":"` 判
            # 就会误伤（F4 的样本当场抓到，见 test_key_colon_gap）。
            in_json_ctx = bool(stack) or (prev == '"' and first_char == '"')
            if in_json_ctx and not (
                prev == "" or prev in (",", "[", "{") or _is_colon(prev)
            ):
                return keys, True
            j = i + 1
            buf: list[str] = []
            has_ph = False
            while j < n:
                if j in spans:
                    # 真占位符：整体跳过（里面可能有引号），**先不下结论** —— 要等看清
                    # 这个字符串是键还是值（值里的 `"${x}"` 是平台教的正常写法）
                    has_ph = True
                    j = spans[j]
                    continue
                c = raw[j]
                if _is_backslash(c):
                    buf.append(raw[j : j + 2])
                    j += 2
                    continue
                if _is_quote(c):
                    break
                buf.append(c)
                j += 1
            # ⚠️ **未闭合字符串必须置 uncertain**：
            # 扫到末尾还没等到闭引号 → 行尾被整体吞进字符串，后面是否藏着键位置的
            # 指令键已不可判。原实现静默当"普通字符串"继续 —— 前导 `"` 让引号错位
            # 配对（`"{"$if": ...}` 把 `"{​$if"` 当完整字符串），`$if` 永不落键位置
            # → **三入口全绿、真跑 200 且 `$if/$then` 原样进响应体**（实测；第四轮
            # 发现同族还有偶数引号全闭合形态，见上方开串信号）。已扫出的键
            # **保留**（uncertain 不清空，便于诊断）。
            if j >= n:
                return keys, True
            k = j + 1
            # ⚠️ 键与冒号之间的**不可见字符**也要跳过：
            # 原来只跳 `" \t\r\n"`，而 NBSP / ZWSP 等 Cf、Zs 字符让
            # `{"$if"<NBSP>: ...}` 被当成"键后面不是冒号" → 键不进清单 →
            # 文本模式 200 且 `$if` 原样输出。判据用引擎的 `_is_invisible`
            # （Unicode 类别，不是字面量清单，理由见它的 docstring）。
            while k < n and _is_invisible(raw[k]):
                k += 1
            # ⚠️ 键与冒号之间夹着占位符 → 键名判不了：
            # 换成 span 模型时**漏带了这条**，于是 `"$if"${""}: "false"` 被当成普通键，
            # `$if`/`$then` 一个都扫不到 → 回退放行 → **200 且分支原样泄漏**（实测 4 种 gap
            # 全泄漏，定向 fuzz 216 条）。`raw.startswith("${", k)` 那一支额外覆盖"未配对的
            # `${` 夹在这里"的形态（更严，且实测这些模板本来就是 500，无成本）。
            # ⚠️ **必须看 `all_spans` 而不是 `spans`**：
            # `$${`（引擎的**转义**写法，渲染成字面 `${`）的 span 在 `all_spans` 里但
            # `expr is None` → 被 `spans` 排除 → 两支都不命中 → 指令键**静默不进
            # 清单也不置 uncertain** → 三入口全绿、真跑 200 且 `$then` 守住的 secret
            # **明文出站**（实测）。gap 里放任何东西，键名/结构就静态判不了 ——
            # 该形态在 JSON 模式本来就 500（json_missing_colon），收紧零成本。
            if k in all_spans or raw.startswith("${", k):
                return keys, True
            if k < n and _is_colon(raw[k]):
                if has_ph:
                    return keys, True       # 键名里混了占位符 → 判不了
                keys.append("".join(buf))
            i = j + 1
            prev = '"'
            continue
        if _is_open_curly(ch):
            stack.append("{")
        elif _is_open_bracket(ch):
            stack.append("[")
        elif _is_close_curly(ch) or _is_close_bracket(ch):
            if stack:
                stack.pop()
        elif i in spans and stack and stack[-1] == "{" and prev in ("{", ","):
            # **对象里**的键位置上出现裸占位符 → 判不了（数组元素不算）
            return keys, True
        # ⚠️ **不可见字符不更新 prev / first_char**：
        # 原来只跳 ASCII 空白（`" \t\r\n"`），NBSP / 全角空格把 prev 污染成
        # "非结构符" → 开串信号把 `{"a": "b"}` 这类**合法引擎形态**误置
        # uncertain（文本模式 500 + validate 误报，实测 4 形态全中）。
        # 判据用引擎的 `_is_invisible`（Unicode 类别），与 F4 的 gap 跳过同口径。
        if not first_char and not _is_invisible(ch):
            first_char = _fold(ch)
        if not _is_invisible(ch) and ch not in " \t\r\n":
            # 结构判据（`prev in (",", "[", "{")` / `prev == '"'`）必须看到
            # **折叠后**的形态：全角引号/逗号/容器符否则被当成普通字符 →
            # 开串信号误置 uncertain（或漏置），第八轮同族。
            prev = _fold(ch)
        i += 1
    return keys, False


def template_has_directive_key(raw_body: str) -> bool:
    """模板**原文**里有没有指令键（含笔误）？有 → 不能回退文本模式。

        用在 JSON 模式回退路径上：回退走文本插值，指令在那边只是普通键
        于是 `{"a": ${request.json.n}, "$if": "false", "$then": {"secret": 1}}`
        会**把 `$if` 守着的分支原样输出**（守卫失效 + 静默错值），而且返回 200。

        ⚠️ 判据必须落在**模板原文**上，不能落在**渲染结果**上。
        早先的实现扫的是渲染后的 JSON 键集合，于是**请求数据**里的同名键被误判：

            body 模板 {"payload": ${request.json.body}}
            请求数据 {"$set": {"a": 1}}
            → 渲染结果 {"payload": {"$set": {"a": 1}}} ← `$set` 是**数据**，不是指令
            → 旧判据判"半执行" → 500。用户没写任何指令，却拿到"指令被丢掉了"。

        模板原文里出现的 `$set` 才是**作者写的指令**，那才该大声（JSON 模式下它一定
        会被对象层处理掉，回退就等于把它当普通键输出）。数据里的 `$xxx` 键在响应体里
        原样发出去是**对的** —— 响应体不会被平台二次当模板解析。
    """
    _keys, _uncertain = scan_json_keys(raw_body)
    if _uncertain:
        # 键名里混了 `${...}` 占位符 → 静态判不了它渲染成什么 → **保守拒绝回退**
        # （见 `_scan_json_keys` 的说明：这类形态实测能让 `$if` 分支原样泄漏）
        return True
    for k in _keys:
        if k in _RESERVED_KEYS or looks_like_directive_typo(k):
            return True
        # ⚠️ **JSON 转义键**也要看穿：
        #     {"a": ${request.json.n}, "\u0024if": 1}
        # 引擎的 JSON 路径先 `json.loads`，于是它看到的是 `$if` → 认作指令；
        # 而回退路径把 `\u0024if` **原样**发出去，客户端解码后拿到的正是 `$if` ——
        # 同一个"指令被当普通键输出"，原文扫描却因为转义而放行（实测 200）。
        # 判据：把键文本按 JSON 字符串解码后再比一次。
        if "\\" in k:
            try:
                _decoded = json.loads(f'"{k}"')
            except Exception:  # noqa: BLE001 —— 解不开就按原文判（上面已判过）
                continue
            if _decoded != k and (
                _decoded in _RESERVED_KEYS or looks_like_directive_typo(_decoded)
            ):
                return True
    return False


def json_template_with_directives(raw: str) -> bool:
    """这段模板是不是「JSON 形状 + 含 JSON 指令键」？

        只在这个交集上判定「误选了非 JSON 格式」。纯文本/XML 里出现 `$if` 字样
        （不以前导 `{` / `[` 开头）是合法数据，不能误杀；JSON 数组同理。

        ⚠️ **前导占位符要跳过**：`${default(x, "")}{...}`
        这种模板在文本模式下占位符可能渲染成空串、把 JSON 原样发出去，而前缀
        判据只看第一个字符就放弃 → 三入口全绿、指令照样泄漏。跳过的是**占位符
        本身**（它对结构不透明），不是任意前导文字 —— `note: the key {"$if": ...}`
        仍是合法文本，不能误杀。

        ⚠️ **跳过占位符后必须区分「形状可判」与「形状不可判」**：旧实现只问「跳完后第一个字符是不是 `{`/`[`」，于是
        **前导是占位符**的形态一律判「不是 JSON 形状」→ 放行。但占位符渲染出什么
        静态不可判（可能渲染成 `{` → 整个 body 是合法 JSON 指令模板；也可能渲染成
        `x`/` ` → 不是），实测 `${'{'}"$if": "false", "$then": {...}}` 真跑 200 +
        `$then` 守住的 secret **明文出站** + 校验放行（三入口全绿）。

        修法（分工清晰，两族都不误杀）：
        前缀是**普通文字**（含 `$${` 转义渲染出的字面文本）→ 形状**静态可判** =
          不是 JSON 形状 → 不拦（F3 挂起族：`x{"$if": ...}` 显式非 JSON 格式泄漏，
          由用户裁决）；
        前缀是**真占位符**（`expr is not None`）→ 渲染后可能是 `{`/`x`/空串，
          形状**静态不可判** → 保守：只要**确实存在作者写的键位置指令键**就拦
          （`template_has_directive_key`）。注意这里的 `template_has_directive_key`
          内部已把 `uncertain` 折叠成 True，所以「结构不可判」也算有指令键
          与回退守卫同口径。

        ⚠️ **`$${` 转义不算「不可判前缀」**（实测钉住）：`$${` 渲染成字面 `${` +
        后续文本，是**确定性**的普通文本前缀 → 形状可判。`$${1}{"$if": "false"}`
        渲染成 `${1}{"$if": "false"}`（首字符 `$`，不是 JSON 形状）→ 不拦
        （与 `x{"$if": ...}` 同族，F3 挂起）。把转义误当"不可判前缀"会把它错拦。
    """
    text = strip_leading_invisibles(raw or "")
    all_spans = {s0: e0 for s0, e0, _expr in scan_placeholders(text)}
    #: **真占位符** span（`expr is not None`）—— 只有它渲染后才可能变成结构。
    #: `$${` 转义 span（expr=None）渲染成字面文本 → 前缀形状仍可判。
    spans = {s0: e0 for s0, e0, expr in scan_placeholders(text) if expr is not None}
    i = 0
    prefix_has_placeholder = False
    while True:
        if i in spans:
            prefix_has_placeholder = True
            i = spans[i]
        elif i in all_spans:
            # `$${` 转义 → 渲染成字面 `${`（确定性文本），形状仍可判
            i = all_spans[i]
        else:
            break
        # 占位符之间/之后的空白也跳过（`${a} {"b": 1}`）。
        # P1）：NBSP / BOM / ZWSP 夹在占位符与 `{` 之间时，第一个非 span 字符
        # 不是 `{` → 判成「不是 JSON 形状」→ 三入口全绿、真跑 200 且指令原样
        # 输出（实测泄漏）。F4（键-冒号 gap）是同款修法；真跑的 render_text
        # 会把 NBSP 原样发出去，客户端按容忍空白的 JSON 解析器就能拿到
        # 「指令被当普通键」的错误响应。
        while i < len(text) and (_is_invisible(text[i]) or text[i] in " \t\r\n"):
            i += 1
    if not template_has_directive_key(raw):
        # 没有作者写的指令键 → 一律不拦（纯文本里的 `$if` 字样是合法数据）
        return False
    if prefix_has_placeholder:
        # 前缀是真占位符 → 渲染后的形状不可判 → 保守拦
        return True
    # 前缀是普通文字/转义文本 → 形状可判：只有 `{`/`[` 开头才是 JSON 形状。
    # ⚠️ 逐字符 NFKC 折叠：`｛`/`［` 及其兼容变体与 ASCII 同判
    # 只认 ASCII 时 `｛"$if": ...｝` 三入口全绿、真跑 200 且 secret 明文出站。
    return _fold(text[i : i + 1]) in ("{", "[")


#: ⚠️ 这条文案在 `routers/mock.py`（真跑）与 `routers/template_tools.py`（校验）
#: 各写一份**字面量**，不要抽成共享常量：`scripts/i18n/diagnostics.py` 用 AST 判
#: 「同 code 的中文是否唯一」，message 传 Name 会被当成 dynamic → 目录禁止建键，
#: 英文界面就只能靠 `message_en`。改文案必须两处逐字同步，并同步
#: `scripts/i18n/chunks/b07_diagnostics.py` 的 ENTRIES（template / validate 两个键）。
