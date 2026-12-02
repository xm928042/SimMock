"""指令键扫描器的边界用例（`app/template/directive_scan.py`）。

2026-11-03 对抗审计实测出的三条漏判，全部是「同一段模板，真跑 200 + 指令原样
输出，而守卫说没问题」——静默错值里最坏的一类：

1. **裸占位符里有奇数个 `"`** 让扫描器失同步，把后面的 `"$if"` 吞进表达式；
2. **前导占位符**（`${...}{"$if": ...}`）让「JSON 形状」前缀判据直接放弃；
3. 前导**普通字符**（`x{"$if": ...}`）同理 —— 这是既有回退守卫的形态。

这三条都只依赖纯字符串，不需要数据库，`--noconftest` 也能跑。
"""

from __future__ import annotations

import pytest

from app.template.directive_scan import (
    json_template_with_directives,
    scan_json_keys,
    template_has_directive_key,
)


# ---------------------------------------------------------------- 不该漏

@pytest.mark.parametrize(
    "tpl",
    [
        # ① 裸占位符表达式里的单引号里套双引号：表达式整体是 `'\"'`
        '{"a": ${1 if default(request.query.q, "") == \'"\' else 2}, '
        '"$if": "false", "$then": {"secret": 1}}',
        # ② 前导占位符，之后才是 JSON 对象
        '${default(request.query.p, "")}{"$if": "false", "$then": {"secret": 1}}',
        # ③ 前导普通字符（既有回退守卫的形态）
        'x{"$if": "false", "$then": {"secret": 1}}',
        # ③' 前导占位符 + 前导普通字符混排
        'x${1}{"$if": "false", "$then": {"secret": 1}}',
    ],
)
def test_directives_after_leading_noise_are_detected(tpl: str) -> None:
    assert template_has_directive_key(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        '${default(request.query.p, "")}{"$if": "false", "$then": {"secret": 1}}',
        # 占位符之间/之后有空白也算（`${a} {"b": 1}`）
        '${default(request.query.p, "")}  {"$if": "false", "$then": {"secret": 1}}',
    ],
)
def test_json_shape_survives_leading_placeholder(tpl: str) -> None:
    """「JSON 形状」判据不能只看第一个字符：前导占位符渲染出来可能是空串。

    ⚠️ 只跳过**占位符**，不跳过任意前导文字：`x{"$if": ...}` 在文本模式下
    输出的是 `x{...}`（不是合法 JSON，消费端会解析失败），把它也算「JSON
    形状」会让「纯文本里恰好引用了 JSON 片段」被误杀。
    """
    assert json_template_with_directives(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # NBSP（从文档/网页粘贴 JSON 时最常见的"看不见的空格"）
        '{"$if" : "false"}',
        # word-joiner（网上"隐形字符生成器"的常客）
        '{"$if"⁠: "false"}',
        # 全角冒号（中文输入法下直接打出来的形态）
        '{"$if"： "false"}',
    ],
)
def test_key_colon_gap_survives_invisible_chars(tpl: str) -> None:
    """键与冒号之间夹不可见字符/全角冒号时，仍要认出这是指令键。

    2026-11-03 对抗审计 F4：原判据只跳 `" \\t\\r\\n"`、只认 ASCII 冒号，
    于是（用户从文档粘来的）NBSP/零宽字符/全角冒号让 `$if` 一个都扫不到 →
    文本模式的回退守卫与格式守卫**同时放行**，真跑 200 且指令原样输出。
    引擎对键名做 NFKC 折叠（见 `_is_colon` 的 docstring），判据必须同口径。

    ⚠️ 样本里**只能有 `$if` 一个键**：早先写成 `"$if"<gap>: ..., "$then": ...`
    时两条变异（去掉 `_is_invisible` / 去掉 `_is_colon`）都是绿的 —— `$then`
    的正常冒号把 `template_has_directive_key` 撑成 True，测试根本没验到
    被变异的那条路径（变异验证实测发现）。
    """
    keys, uncertain = scan_json_keys(tpl)
    assert uncertain is False
    assert "$if" in keys
    assert template_has_directive_key(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # 前导占位符 + NBSP gap（2026-11-04 对抗审计 P1：真跑 200 且指令原样输出）
        '${default(request.query.p, "")} {"$if": "false", "$then": {"secret": 1}}',
        # ZWSP gap
        '${1}​{"$if": "false"}',
        # 转义占位符 $${...}：引擎把 `1}`（span 之后）当普通文本 —— 第一个非
        # span 字符是 `1` 不是 `{`，本就**不该**判成 JSON 形状。这条留在反向
        # 用例里钉住语义（见 test_escaped_placeholder_is_not_json_shape）。
    ],
)
def test_json_shape_survives_placeholder_then_invisible_gap(tpl: str) -> None:
    """占位符与 `{` 之间的**不可见字符**不能让「JSON 形状」判据放弃（P1）。

    F2 修的是「前导占位符」，但内层空白跳过只认 ASCII（`" \\t\\r\\n"`）——
    占位符**之后**的 NBSP/BOM/ZWSP 让第一个非 span 字符不是 `{`，
    判成「不是 JSON 形状」→ 三入口全绿、真跑 200 且指令原样输出。
    修法与 F4 同款：跳过判据用引擎的 `_is_invisible`（Unicode 类别）。
    """
    assert json_template_with_directives(tpl) is True


def test_escaped_placeholder_is_not_json_shape() -> None:
    """`$${1}` 的 span 只含 3 个字符（`$${`），后面是普通文本 `1}...`。

    「JSON 形状」判据跳 span 后看到的第一个字符是 `1` —— 正确答案是**不算
    JSON 形状**（span 之外是普通文本，`$${` 只是转义的字面量 `$`）。钉住这条
    语义，防止 gap 跳过被放宽成「跳任意字符」时把它误判成 JSON 形状。
    """
    assert json_template_with_directives('$${1}{"$if": "false"}') is False


@pytest.mark.parametrize(
    "tpl",
    [
        # 不可见 gap 之后**不是** JSON 形状 → 仍不许误报
        '${default(request.query.p, "")} hello $if world',
        # 纯文本里的占位符 + gap + 普通文字
        '${1}​the key "$if" is literal text',
    ],
)
def test_invisible_gap_no_false_positive(tpl: str) -> None:
    """gap 跳过只到 `{` / `[` 为止；后面是普通文字仍是合法文本。"""
    assert json_template_with_directives(tpl) is False


def test_scan_keys_survives_odd_quotes_inside_placeholder() -> None:
    """占位符里的引号不能让它**静默失同步** —— 指令键不能无声丢掉。

    ⚠️ 第五轮审计 P0 判据（字符串字面量内容含结构字符 → uncertain）上线后，
    该样本的表达式 `== '"'` 字面量内容是引号 → `uncertain=True`（保守拒绝）。
    这**不是** F1 修复要消灭的静默失同步（那是 `unc=False` + 键全丢 + 守卫放
    行）：`unc=True` → `template_has_directive_key=True` → 回退链与格式守卫
    都拦 —— 与真跑 fmt=xml 时 `$if` 确实会原样出站一致（保守正确）。
    本测试改钉**新语义**：不许 `unc=False` 静默放行（失同步的旧缺陷形态）。
    """
    keys, uncertain = scan_json_keys(
        '{"a": ${1 if default(request.query.q, "") == \'"\' else 2}, '
        '"$if": "false", "$then": {"secret": 1}}'
    )
    assert uncertain is True
    assert template_has_directive_key(
        '{"a": ${1 if default(request.query.q, "") == \'"\' else 2}, '
        '"$if": "false", "$then": {"secret": 1}}'
    ) is True
    # 表达式内容**无**结构字符的占位符不失同步（F1 的原初关切）：
    keys2, uncertain2 = scan_json_keys(
        '{"a": ${1 if default(request.query.q, "") == 3 else 2}, '
        '"$if": "false", "$then": {"secret": 1}}'
    )
    assert uncertain2 is False
    assert "$if" in keys2 and "$then" in keys2


# ---------------------------------------------------------------- 不该误杀

@pytest.mark.parametrize(
    "tpl",
    [
        # 纯文本里只是**出现** `$if` 字样
        'note: the key {"$if": "true"} is just literal text',
        # JSON Schema / MongoDB 的 `$` 业务键
        '{"$schema": "https://json-schema.org/draft/2020-12/schema", "$ref": "#/x"}',
        '{"$oid": "507f1f77bcf86cd799439011", "$date": 1}',
        # 前导占位符但**不是** JSON 形状
        "${1} hello $if world",
    ],
)
def test_no_false_positive(tpl: str) -> None:
    assert json_template_with_directives(tpl) is False


# ---------------------------------------------------------------- N1（第三轮对抗审计）

@pytest.mark.parametrize(
    "tpl",
    [
        # 前导未闭合 `"`：引号错位配对，`$if` 永不落键位置（实测 scan=([], False)）
        '"{"$if": "false", "$then": {"secret": 1}}',
        # 前导普通字符 + 引号错位
        'x"{"$if": "false"}',
        # 前导字符串里含占位符
        '"${a}{"$if": "false"}',
        # 尾部截断的普通字符串（无指令键，但扫描器同样"静默吞掉行尾"）
        'He said "hi',
    ],
)
def test_unterminated_string_is_uncertain(tpl: str) -> None:
    """未闭合的字符串必须置 uncertain，不能静默判 False（N1）。

    字符串分支扫到末尾没等到闭引号时，行尾被整体吞进字符串 —— 后面是否藏着
    键位置的指令键已不可判。原来静默返回 False，让前导 `"` 成为**唯一在 JSON
    回退链也泄漏**的形态（真跑 200 且 `$if/$then` 原样进响应体）。
    """
    keys, uncertain = scan_json_keys(tpl)
    assert uncertain is True
    assert template_has_directive_key(tpl) is True


def test_unterminated_string_still_reports_closed_keys() -> None:
    """uncertain 不清空已扫出的键（早退也要带走已见键，便于诊断）。"""
    keys, uncertain = scan_json_keys('{"a": 1, "$if": "false", "b": "x')
    assert uncertain is True
    assert "a" in keys and "$if" in keys


@pytest.mark.parametrize(
    "tpl",
    [
        # 偶数引号全闭合但**配对错位**：`"{` `$if` 各自成串，每个字符串都
        # "正常闭合" → N1 的 j>=n 早退覆盖不到（第四轮审计发现 1a）
        '"{""$if" "false" "$then": {"secret": 1}}',
        # 对象内缺逗号：`"x"` 后直接跟 `"$if"`（第四轮审计发现 1a'）
        '{"a": "x" "$if" "y"}',
        # 数组内缺逗号
        '{"a": ["x" "y"]}',
        # 裸字面量后串
        '{"a": tru "b": 1}',
        # 前导串族：第一个串闭合后直接开下一个串（发现 1c）
        '"abc" "$if"',
        '"hi" "bye"',
    ],
)
def test_adjacent_strings_outside_json_grammar_are_uncertain(tpl: str) -> None:
    """JSON 结构上下文里「串间直连」（无 `: , } ]` 分隔）必须置 uncertain（发现 1）。

    引号总数为偶数、全部闭合但**配对错位**时，N1 的未闭合早退永不触发——
    每个字符串都"正常闭合"，指令字样落在串间裸 token 里，永不落键位 →
    `scan_json_keys=([], False)` → 三入口全绿、真跑 200 且 `$if/$then` 原样
    出站（实测与 N1 同危害：`$then` 守住的 secret 进响应体）。

    信号设计（原型 18/18 验证）：**开新串时** `prev`（上一个非空白字符）必须是
    结构符（`:` `,` `[` `{`）或行首，否则——
    - 若处在 JSON 结构上下文（`{}[]` 栈非空）→ uncertain；
    - 或前导串族（prev 恰是上一个串的闭引号）→ uncertain。
    纯文本对话（`He said "hi" then "bye"`）栈空且 prev 是词尾字母 → 不置，
    不误杀「文本模式引用带引号的内容」。
    """
    keys, uncertain = scan_json_keys(tpl)
    assert uncertain is True
    assert template_has_directive_key(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # 正常 JSON（键值/空串/数组/嵌套）——零误杀对照
        '{"a": "b"}',
        '{"a": "", "b": ""}',
        '{"a": 1, "b": ["x", "y"]}',
        '{"a": {"b": "c"}}',
        '{"名": "值"}',
        '{"a": [1, {"b": 2}]}',
        '{"a": null}',
        # 纯文本对话（栈空 + prev 是词尾）：不置 uncertain
        'He said "hi" then "bye"',
        # 前导普通字符 + 正常 JSON
        'x{"a": "b"}',
        # 串内花括号不污染结构栈
        '{"a": "x} {"}',
    ],
)
def test_adjacent_strings_no_false_positive(tpl: str) -> None:
    assert scan_json_keys(tpl)[1] is False


# ---------------------------------------------------------------- 第五轮审计（P0/P1/P2）

@pytest.mark.parametrize(
    "tpl",
    [
        # P0 形态 A：占位符渲染出结构字符拼出指令模板（第五轮审计实测：
        # 真跑 fmt=xml/text 200 且 $then 守住的 secret 原样出站）
        "${'{'}${'\"'}$if${'\"'}: \"false\", ${'\"'}$then${'\"'}: {\"secret\": 1}}",
        # P0 形态 B：裸占位符 `${'{'}` 打开结构 + 值内动态引号（query.q='"'）
        "${'{'}\"a\": \"${request.query.q}, \"$if\": \"false\", "
        "\"$then\": {\"secret\": 1}, \"z\": \"x${request.query.q}}",
        # 裸 $set 版
        "${'{'}${'\"'}$set${'\"'}: {\"a\": 1}}",
        # 值位置占位符字面量内容含结构字符（冒号）→ 保守置 uncertain
        '{"a": ${default(q, "x:y")}}',
    ],
)
def test_placeholder_rendering_struct_chars_are_uncertain(tpl: str) -> None:
    """占位符**字符串字面量内容**含 JSON 结构字符 → 结构不可判 → uncertain（P0）。

    占位符对扫描器是"不透明 token"，但它渲染出的引号/花括号会**真实改变
    输出结构**：`${'{'}` 渲染成 `{` 把后面的 `"$if"` 变成键 → json.loads(原文)
    失败 → 回退文本插值 → 指令原样出站（200）。判据看表达式**字符串字面量的
    内容**（`default(q, "ok")` 内容无结构字符 → 放行；`'{'`/`'"'` 内容是
    结构字符 → uncertain），不误杀正常写法。
    """
    keys, uncertain = scan_json_keys(tpl)
    assert uncertain is True
    assert template_has_directive_key(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # 字面量内容无结构字符的正常占位符 → 放行
        '{"a": ${default(q, "ok")}}',
        '{"a": ${1+1}}',
        '{"a": ${faker.address()}}',
    ],
)
def test_placeholder_without_struct_chars_not_flagged(tpl: str) -> None:
    """P0 判据的反向：字面量内容干净 → 不置 uncertain（零误杀对照）。"""
    assert scan_json_keys(tpl)[1] is False


@pytest.mark.parametrize(
    "tpl",
    [
        # 纯文本对话：行首是字母 → 前导串族分支不触发（第五轮审计 P1：
        # JSON 模式下旧判据把这类正常纯文本 500 掉，且错误文案谎报"有指令键"）
        'He said "hi" "bye"',
        # 行首字母 + 串间直连 + 引用 JSON 片段字样（合法文本引用）
        'note: he said "the key is $if" loudly',
    ],
)
def test_leading_text_with_adjacent_quotes_not_flagged(tpl: str) -> None:
    """前导串族信号必须**行首引号**才触发（P1 修正）。

    第四轮的 `prev == '"'` 分支把「纯文本里相邻引号」也当成前导串族 →
    `uncertain=True` → JSON 模式回退链 500（旧版 200），三入口矛盾
    （真跑红、校验绿）。修正后：栈空时只有**整个 body 以引号开头**
    （`"abc" "$if"` 才是真·前导串族）才置 uncertain。
    """
    _, uncertain = scan_json_keys(tpl)
    assert uncertain is False
    assert template_has_directive_key(tpl) is False


@pytest.mark.parametrize(
    "tpl",
    [
        # 前缀渲染成空白
        "${' '}\"$if\": \"false\", \"$then\": {\"secret\": 1}}",
        # 前缀是 format 拼出的 `{`（静态判不出函数返回值）
        "${'%c'|format(123)}${'%c'|format(34)}$if${'%c'|format(34)}: \"false\", \"$then\": {\"secret\": 1}}",
        # 前缀是 ZWSP（引擎渲染出不可见字符）
        "${'\\u200b'}\"$if\": \"false\", \"$then\": {\"secret\": 1}}",
    ],
)
def test_leading_dynamic_prefix_with_directive_key_is_blocked(tpl: str) -> None:
    """前导**动态前缀**（占位符）+ 键位置指令键 → 必须拦（第六轮发现 1）。

    前缀是占位符 → 渲染后是不是 JSON 形状**静态不可判**（可能渲染成 `{`
    → 整个 body 是合法 JSON 指令模板；也可能渲染成 `x` → 不是）。旧实现
    用「跳过占位符后首字符是不是 `{`/`[`」当形状门，于是这类形态**全部漏**：
    真跑 200 + `$then` 守住的 secret 明文出站 + 校验放行（实测三入口全绿）。

    判据分工：**静态可判的形状**用首字符门（前缀是普通文字 → 不是 JSON 形状
    → 不拦，那是 F3 挂起族）；**静态不可判的形状**（前缀是占位符）→ 保守，
    只要确实存在作者写的指令键（键位置）就拦。
    """
    assert json_template_with_directives(tpl) is True
    assert template_has_directive_key(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # `$if` 不在键位置（后面没有冒号）→ 不算指令键 → 不拦
        "${default(x, \"\")} hello $if world",
        "${'x'} note: the key \"$if\" is literal text",
        # 无指令键 → 不拦（F2 回归：前导占位符 + 正常 JSON）
        "${'x'} {\"a\": 1}",
        "${default(x, \"\")} {\"a\": 1}",
    ],
)
def test_leading_dynamic_prefix_without_directive_key_not_blocked(tpl: str) -> None:
    """前导动态前缀的**反向对照**：没有键位置指令键 → 不拦（零误杀）。"""
    assert json_template_with_directives(tpl) is False


@pytest.mark.parametrize(
    "tpl",
    [
        # `$${` 是引擎的**转义**写法（渲染成字面 `${`），它的 span 在
        # `all_spans` 里但**不在**真占位符 `spans` 里（expr is None）——
        # 键-冒号 gap 判据 `k in spans` 两支都不命中 → 指令键静默不进清单
        # 也不置 uncertain → 三入口全绿、真跑 200 且 secret 明文出站（实测）。
        '{"$if" $${ : "false", "$then" $${ : {"secret": 1}}}',
        # 单键最小形态
        '{"$if" $${ : "false"}',
        # gap 夹 `$${` + 真实占位符混合
        '{"$if" $${ ${1} : "false"}',
    ],
)
def test_escaped_placeholder_in_key_colon_gap_is_uncertain(tpl: str) -> None:
    """键-冒号 gap 里夹 `$${` 转义 span → gap 不可判 → uncertain（第六轮发现 2）。

    gap 里放任何东西，键名/结构就静态判不了（gap 里的内容渲染后会插到键与
    冒号之间）。旧判据只看真占位符 `spans`，`$${`（转义，expr=None）漏网
    → 指令键被静默丢掉。该形态在 JSON 模式本来就 500（json_missing_colon），
    收紧零成本。
    """
    keys, uncertain = scan_json_keys(tpl)
    assert uncertain is True
    assert template_has_directive_key(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # NBSP gap（合法引擎形态：JSON 模式解析容忍 / 文本模式插值原样）
        '{"a": "b"}',
        '{"a": 1, "b": 2}',
        # 全角空格 gap
        '{"a":　"b"}',
        # 数组前导 NBSP
        '[ "x"]',
    ],
)
def test_invisible_gap_before_string_not_flagged(tpl: str) -> None:
    """不可见字符不更新 prev（P2 修正）。

    第四轮的 prev 更新只跳 ASCII 空白，NBSP/全角空格把 prev 污染成
    "非结构符" → 开串信号把 `{"a": "b"}` 这类**合法引擎形态**误置
    uncertain → 文本模式 500 + validate 误报。判据用引擎的 `_is_invisible`
    （Unicode 类别），与 F4 的 gap 跳过同口径。
    """
    _, uncertain = scan_json_keys(tpl)
    assert uncertain is False


# ------------------------------------------------- 第八轮：NFKC 结构符折叠
# 2026-11-04 第八轮对抗审计 P0：容器符/引号只认 ASCII →
#   `｛"$if": "false", "$then": {"secret": ...}}` 三入口全绿、真跑 200 且
#   secret 明文出站。修法：**逐字符** NFKC 折叠（`_fold`），不做整串 NFKC
#   （会改变长度、破坏占位符/键位置的 span 偏移）。

@pytest.mark.parametrize(
    "tpl",
    [
        '｛"$if": "false", "$then": {"secret": 1}}',           # 全角左花括号
        '［{"$if": "false", "$then": {"secret": 1}}］',        # 全角方括号
        '﹛"$if": "false", "$then": {"secret": 1}﹜',           # 小型花括号（U+FE5B/FE5C）
        '︷"$if": "false", "$then": {"secret": 1}︸',            # 竖排花括号（U+FE37/FE38）
        '﹇{"$if": "false", "$then": {"secret": 1}}﹈',          # 竖排方括号（U+FE47/FE48）
    ],
)
def test_fullwidth_container_is_json_shape(tpl: str) -> None:
    """全角/兼容容器符必须与 ASCII 同判（第八轮审计 P0-1）。

    旧判据 `text[i:i+1] in ("{", "[")` 只认 ASCII → 键扫描明明扫到了 `$if`，
    却因首字符不是 `{` 被判「不是 JSON 形状」→ 三入口全绿、真跑 200 且
    `$then` 守住的 secret 明文出站（实测）。
    """
    keys, uncertain = scan_json_keys(tpl)
    assert "$if" in keys
    assert uncertain is False
    assert template_has_directive_key(tpl) is True
    assert json_template_with_directives(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # 全角引号 + 全角容器：旧扫描器连键都扫不到（`ch == '"'` 只认 ASCII）
        '｛＂$if＂: ＂false＂, ＂$then＂: ｛＂secret＂: 1｝｝',
        # ASCII 容器 + 全角引号
        '{＂$if＂: ＂false＂, ＂$then＂: {＂secret＂: 1}}',
        # 值引号用全角、键引号 ASCII —— 键仍可扫
        '{"$if": ＂false＂, "$then": {"secret": 1}}',
        # 全角逗号 + 全角冒号 + 全角引号
        '｛＂$if＂： ＂false＂， ＂$then＂： ｛＂secret＂： 1｝｝',
        # 全角反斜杠转义 + 全角引号（`＼＂` 折叠后是 `\"`，不得提前闭串）
        '｛＂$if＂： ＂false＂， ＂$then＂： ｛＂secret＂： ＂a＼＂b＂｝｝',
    ],
)
def test_fullwidth_quotes_keys_are_scanned(tpl: str) -> None:
    """全角引号必须能进出字符串（第八轮审计 P0-2）。

    旧实现 `if ch == '"'` 只认 ASCII —— `｛＂$if＂: ...｝` 的键扫描完全失明
    （返回 `([], False)`，连 `template_has_directive_key` 都到不了），三入口
    全绿 + 真跑 200 + secret 明文出站（实测）。
    """
    keys, uncertain = scan_json_keys(tpl)
    assert "$if" in keys
    assert "$then" in keys
    assert uncertain is False
    assert template_has_directive_key(tpl) is True
    assert json_template_with_directives(tpl) is True


@pytest.mark.parametrize(
    "tpl",
    [
        # 纯文本里的全角引号 + $if 字样：没有键位置的冒号 → 不是指令键
        '他说＂$if＂不是键',
        # 以普通文字开头（形状不是 JSON）→ 即使有键也不拦（F3 挂起族口径不变）
        '前缀｛"$if": "false"｝',
        # 全角引号包住普通键值，无指令键
        '｛＂name＂：＂张三＂｝',
        # 全角容器 + 普通键
        '［＂a＂，＂b＂］',
    ],
)
def test_fullwidth_variants_do_not_overblock(tpl: str) -> None:
    """NFKC 折叠必须**双向**：纯文本/非指令键不得被误拦。"""
    assert json_template_with_directives(tpl) is False
