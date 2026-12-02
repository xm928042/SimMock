"""faker 函数库文档（manual.py 的 faker 分类）与实现的一致性守卫。

背景：`manual.py` 的 faker 分类不再手写，改由 `faker_doc.py` 从真实 Faker
实例反射生成。这套生成逻辑有两类可能出错，而且**都不会让任何现有测试变红**：

1. **文档教了一个调不通的写法** —— 面板上点「试运行」直接报错，用户照抄模板
   就是坏的（这正是 2026-08-29 评审发现的「手册第 7 章语法与引擎不符」那类问题，
   当时靠 `test_manual_consistency.py` 补的渲染守卫堵住）。
2. **实现有的方法没进文档** —— 用户知道 Faker 有 `iban()` 却翻不到。
   `_missing_label()` 的降级文案（「暂缺中文说明」）也会掩盖这件事。

本文件双向钉死：

- `test_every_documented_example_renders`：面板里**每一条**示例都能被引擎
  真实渲染通过（faker + faker_lang 两个分类全覆盖）。
- `test_no_documented_method_is_missing`：实现能调的方法都在面板里。
- `test_no_label_is_missing`：没有「暂缺中文说明」的降级文案残留。
- `test_locale_entries_unique_per_mark`：语言条目按标记而非 locale 展开，
  不产出同名条目（否则前端 `v-for :key` 撞键）。
- `test_locale_tables_match_source`：手册语言表与 `ALL_LOCALES` 同源。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.template import faker_locales
from app.template.context import build_default_context
from app.template.engine import render_text
from app.template.errors import TemplateRenderError
from app.template.faker_doc import (
    _ALLOW_EMPTY_EXAMPLE,
    _HIDDEN,
    _LABELS,
    _NEEDS_OPTIONAL_DEP,
    _public_methods,
    faker_locale_entries,
    faker_method_entries,
    faker_method_markdown_tables,
    locale_markdown_table,
)
from app.template.manual import list_categories, list_functions
from app.template.functions import faker_fns


def _ctx():
    return build_default_context(
        method="GET", path="/x", headers={}, query={}, body="{}",
    )


# ---------------------------------------------------------------------------
# 0) 手册文件本身没被写坏
# ---------------------------------------------------------------------------

MANUAL = Path(__file__).resolve().parents[2] / "docs" / "user-manual.md"


def test_manual_has_the_locale_tables_injected():
    """手册里必须有生成出来的语言表，且与代码一致。

    这是 `scripts/gen_manual_locales.py --check` 的等价断言，顺手在 pytest 里
    做掉，免得 CI 漏跑那个脚本。
    """
    text = MANUAL.read_text(encoding="utf-8")
    begin = "<!-- faker-locales:begin -->"
    end = "<!-- faker-locales:end -->"
    assert begin in text and end in text, "手册缺少 faker 语言表占位标记"
    block = text[text.index(begin): text.index(end) + len(end)]
    for loc in faker_locales.ALL_LOCALES:
        assert f"`{loc.code}`" in block, f"手册语言表缺 {loc.code}"


def test_manual_is_not_character_split():
    """手册不许出现「逐字符拆行」。

    真实事故：`gen_manual_locales.py` 对一个**已 join 好的字符串**又 join 了一次，
    手册从 2100 行变成 8397 行、整篇被打散成单个字一行。
    """
    text = MANUAL.read_text(encoding="utf-8")
    lines = text.split("\n")
    allowed = {"", "|", "-", "#", ">", "*", ":", "："}
    bad = [
        (i, ln) for i, ln in enumerate(lines, 1)
        if len(ln.strip()) == 1 and ln.strip() not in allowed
    ]
    assert len(bad) <= 30, (
        f"手册有 {len(bad)} 处逐字符拆行（正常 ≤30，JSON 代码块里的 `}}` "
        f"等单字符行会命中）: {bad[:5]}"
    )
    # 更直接的判据：行数相对字符数的比例。被打散时行数会逼近字符数。
    chars = len(text.replace("\n", ""))
    assert len(lines) < chars * 0.5, (
        f"行数({len(lines)}) 相对字符数({chars}) 异常高，疑似被逐字符拆行"
    )


# ---------------------------------------------------------------------------
# 1) 面板里的每一条示例都必须能真渲染
# ---------------------------------------------------------------------------

_FAKER_ENTRIES = faker_method_entries() + faker_locale_entries()


def _short(entry) -> str:
    """条目名 → 方法名（`faker.iban` → `iban`；语言条目原样返回）。"""
    name = entry["name"]
    return name[len("faker."):] if name.startswith("faker.") else name


def test_entry_count_is_not_trivially_small():
    """防「反射失败 → 只剩几个方法」被上面那批用例静默放过。"""
    assert len(faker_method_entries()) > 250, "faker 方法条目异常少，反射可能失效"
    assert len(faker_locale_entries()) > 50, "语言条目异常少"


@pytest.mark.parametrize(
    "entry", _FAKER_ENTRIES, ids=[e["name"] for e in _FAKER_ENTRIES],
)
def test_every_documented_example_renders(entry):
    """每条文档示例都能被引擎真实渲染通过。

    用引擎真跑而不是「看字符串长得像」，是这份守卫的全部意义：面板上的
    「试运行」按钮就是拿 `example` 灌给 `/template/try` 的，这里红就是那里红。

    两类豁免都是**显式登记**的，不是把断言改松：

    - `_NEEDS_OPTIONAL_DEP`：本环境只缺 xmltodict；Pillow 已是运行时依赖，`faker.image` 必须真实渲染。
      登记了就能在装包后删掉，恢复检查。
    - `_ALLOW_EMPTY_EXAMPLE`：方法语义上就允许返回空串，示例渲染出空值不是 bug。
    """
    method = _short(entry)
    if method in _NEEDS_OPTIONAL_DEP:
        pytest.skip(f"需要可选依赖 {_NEEDS_OPTIONAL_DEP[method]}，本环境未安装")
    got = render_text(entry["example"], _ctx())
    assert isinstance(got, str)
    if method in _ALLOW_EMPTY_EXAMPLE:
        return
    # 不能是空串：空串通常意味着示例算出来是 None/空，等于教用户一个空字段
    assert got.strip(), f"{entry['name']} 的示例渲染出空串: {entry['example']!r}"


@pytest.mark.parametrize(
    "entry", _FAKER_ENTRIES, ids=[e["name"] for e in _FAKER_ENTRIES],
)
def test_every_documented_example_is_a_call(entry):
    """示例必须是可调用的写法（`${...}` 包住一个调用），不是裸名。

    唯一例外是 `faker.locale` —— 它是**属性**不是方法，写成 `${faker.locale}`
    才拿得到语言代码，写成 `${faker.locale()}` 会报「faker 没有方法 locale」。
    """
    example = entry["example"]
    assert example.startswith("${") and example.endswith("}"), example
    if entry["name"] == "faker.locale":
        assert example == "${faker.locale}", example
        return
    assert "(" in example, f"{entry['name']} 的示例不是函数调用: {example}"


def test_optional_dep_entries_say_so():
    """缺可选依赖的方法必须在描述里写清缺哪个包，否则用户只会看到报错。"""
    for name, dep in _NEEDS_OPTIONAL_DEP.items():
        entry = next(e for e in faker_method_entries() if e["name"] == f"faker.{name}")
        assert dep in entry["description"], (
            f"faker.{name} 依赖 {dep}，但描述里没写"
        )


def test_optional_dep_registry_matches_reality():
    """登记在册的方法必须**真的**缺包；不缺了就从表里删掉恢复渲染检查。"""
    import importlib.util

    from app.template.functions import faker_fns

    ns = faker_fns.faker_namespace("en")
    for name, dep in _NEEDS_OPTIONAL_DEP.items():
        module = {"Pillow": "PIL", "xmltodict": "xmltodict"}.get(dep, dep)
        if importlib.util.find_spec(module) is not None:
            pytest.fail(
                f"{dep} 已经装上了，把 faker.{name} 从 _NEEDS_OPTIONAL_DEP 里删掉"
            )
        # 确认它确实是「缺包」而不是别的原因失败
        try:
            getattr(ns, name)()
        except Exception as e:  # noqa: BLE001 — 这里就是要看原始异常文本
            assert dep in str(e), f"faker.{name} 的失败原因不是缺 {dep}: {e}"
        else:
            pytest.fail(f"faker.{name} 现在能跑了，应从 _NEEDS_OPTIONAL_DEP 删掉")


def test_returns_field_is_not_always_string():
    """`returns` 不能全填 string —— dict/list 的方法填错会误导 JSON 模板用法。"""
    rets = {e["name"]: e["returns"] for e in faker_method_entries()}
    assert rets["faker.profile"] == "object"
    assert rets["faker.pylist"] == "list"
    assert rets["faker.name"] == "string"
    assert len(set(rets.values())) > 5, "返回类型标注明显没填全"


# ---------------------------------------------------------------------------
# 2) 实现有的必须在文档里
# ---------------------------------------------------------------------------


def test_no_documented_method_is_missing():
    """实现能调的方法都在面板里（黑名单与 _HIDDEN 除外）。"""
    documented = {
        e["name"][len("faker."):] for e in faker_method_entries()
    }
    missing = set(_public_methods()) - _HIDDEN - documented
    assert not missing, f"这些方法能调但没进面板: {sorted(missing)}"


def test_no_label_is_missing():
    """不许留「暂缺中文说明」的降级文案。"""
    fallback = "暂缺中文说明"
    bad = [
        e["name"] for e in faker_method_entries() if fallback in e["description"]
    ]
    assert not bad, f"这些方法缺中文说明，请补进 faker_doc._LABELS: {bad}"


def test_blocked_methods_are_not_documented():
    """黑名单里的名字不许出现在**手写的三张表**里（模板里也调不通，教了是坑）。

    ⚠️ 原来断言的是 `faker_method_entries()` 与 `BLOCKED` 的交集 —— 那条**构造性永真**：
    `_public_methods()` 自己就写了 `if name in faker_fns.BLOCKED: continue`，
    所以交集在任何实现下都是空集，这条测试**不可能红**
    （2026-10-16 守卫质量审计实测：把 `seed_instance` 塞进 `_EXAMPLES` + `_LABELS` 仍然绿）。

    改成查**手写**的表：它们是人维护的，真会残留（`_LABELS` 里的 `locales` / `unique`
    就是这么被 `test_labels_table_has_no_stale_entries` 抓到的）。
    """
    from app.template.faker_doc import _EXAMPLES, _LABELS, _NOTES

    for table_name, table in (("_LABELS", _LABELS), ("_NOTES", _NOTES), ("_EXAMPLES", _EXAMPLES)):
        leaked = sorted(set(table) & set(faker_fns.BLOCKED))
        assert not leaked, f"{table_name} 里残留了黑名单名字: {leaked}"


def test_signature_does_not_leak_internals():
    """签名不许露出 self/cls。

    ⚠️ **不要**在这里禁 `min_value` / `max_value` —— 那是 Faker `pydecimal()`
    的**公开参数名**（实测 `inspect.signature` 给出
    `(left_digits, right_digits, positive, min_value, max_value)`）。
    「反射会泄露内部参数名」说的是**我们自己**的函数（`random_int(min, max)`
    对外、内部叫 `min_value`），那些在 `_FUNCTIONS` 里手写；faker 条目既然
    是反射出来的，公开参数名照实显示才对。
    """
    for e in faker_method_entries():
        sig = e["signature"]
        assert "self" not in sig and "cls" not in sig, sig


def test_method_entries_are_sorted_own_first():
    """排序：自研中文方法在前，其余按名字 —— 面板首屏是用户最常用的。"""
    entries = faker_method_entries()
    # 必须按 `.items()` 拿 (name, member)：写成 `for n in vars(...)` 时 n 是
    # 字符串键，`callable(n)` 恒 False → own 恒空集 → flags 全 1 → 断言恒真，
    # 这个守卫曾经零有效覆盖（把生产侧排序的 0/1 对调也不会红）。
    # 口径与生产侧 `faker_doc._own_method_names()` 对齐（那里多算一个 `locale`，
    # 但 locale 走 faker_locale_entries()，不进本表，故此处不算）。
    own = {
        name for name, member in vars(type(faker_fns.faker_namespace())).items()
        if not name.startswith("_") and callable(member)
    }
    flags = [0 if e["name"][len("faker."):] in own else 1 for e in entries]
    assert own, "自研方法集合推导为空，守卫会空转（own 推导写错了？）"
    assert flags == sorted(flags), "自研方法没有排在前面"


# ---------------------------------------------------------------------------
# 3) 语言条目
# ---------------------------------------------------------------------------


def test_locale_entries_unique_per_mark():
    """每个 `${faker_xx}` 只能有一条 —— 否则前端 v-for 的 :key 撞键。

    实测踩过：初版按 93 个 locale 展开，`faker_en`（en/en_US/en_GB/en_AU…共
    13 个）产出了 13 条同名条目。
    """
    names = [e["name"] for e in faker_locale_entries()]
    dup = [n for n in set(names) if names.count(n) > 1]
    assert not dup, f"语言条目重名: {dup}"


def test_locale_entries_cover_every_mark():
    """56 个唯一语言标记每个都要有一条 `${faker_xx}`。"""
    marks = {loc.short for loc in faker_locales.ALL_LOCALES}
    got = {e["name"][len("faker_"):] for e in faker_locale_entries()
           if e["name"].startswith("faker_")}
    assert got == marks, f"缺: {sorted(marks - got)} 多: {sorted(got - marks)}"


def test_locale_entry_description_states_actual_locale():
    """每条语言说明必须写清「实际取哪个 locale」。

    这是 `${faker_en}` 最容易被误解的地方：用户以为它是 en_US，实际是 en。
    """
    for e in faker_locale_entries():
        if not e["name"].startswith("faker_"):
            continue
        short = e["name"][len("faker_"):]
        picked = faker_locales.by_short(short)
        assert f"`{picked.code}`" in e["description"], (
            f"{e['name']} 的说明里没写清实际 locale 是 {picked.code}"
        )


def test_faker_lang_category_registered():
    """新分类必须在分类标签里，否则前端 tab 不出来。"""
    keys = {c["key"] for c in list_categories()}
    assert "faker_lang" in keys


def test_list_functions_by_category_filters():
    """`category` 过滤对新增分类生效（面板按分类取数据）。"""
    lang = list_functions("faker_lang")
    assert len(lang) == len(faker_locale_entries())
    assert all(e["category"] == "faker_lang" for e in lang)
    assert list_functions("no_such_cat") == []


# ---------------------------------------------------------------------------
# 4) 手册表格与数据源同源
# ---------------------------------------------------------------------------


def test_locale_tables_match_source():
    """手册语言表由 `ALL_LOCALES` 生成，必须每个 locale 都出现且不多不少。"""
    table = locale_markdown_table()
    for loc in faker_locales.ALL_LOCALES:
        assert f"`{loc.code}`" in table, f"语言全表缺 {loc.code}"
    # 代码列计数：每个 locale 恰好一行
    body = [ln for ln in table.splitlines() if ln.startswith("| `")]
    assert len(body) == len(faker_locales.ALL_LOCALES)


def test_locale_table_stars_match_by_short():
    """★ 必须且只能打在 `by_short()` 判定的那一行。

    这是合并两张表后唯一的新语义：93 行里每行都写 `${faker_en.name()}`，
    只有带 ★ 的那一行才是「`${faker_en}` 真的解析到这儿」。少打会让用户
    找不到默认 locale，多打会让规则失效。
    """
    lines = locale_markdown_table().splitlines()
    body = [ln for ln in lines if ln.startswith("| `")]

    def code_of(line: str) -> str:
        return line.split("`")[1]

    # ★ 必须落在**自己那一列**。扫整行 `"★" in line` 有洞：把 ★ 从「★ 默认」
    # 挪进「备注」，星数与每行的有/无星判定全都一样，测试照样绿 —— 而生成的
    # 手册会整列错位。所以按列取值，且列号从表头推导，不写死。
    #
    # `"| a | b |".split("|")` → `["", " a ", " b ", ""]`，首尾是行首/行尾的
    # `|` 留下的空串，所以第 N 列对应下标 N+1。
    header = next(ln for ln in lines if ln.startswith("| 代码"))
    assert "| ★ 默认 |" in header, f"表头缺「★ 默认」列: {header}"
    star_col = next(
        i for i, cell in enumerate(header.split("|")) if cell.strip() == "★ 默认"
    )

    # 7 列这件事不能裸奔：所有正文行列数必须与表头一致，少列/多列都要红。
    # 分隔行也纳入比较 —— 它同样决定渲染出的表格宽度，只查正文会漏掉
    # 「表头 7 列、分隔线 6 列」这种 markdown 静默渲染歪的情况。
    assert len(lines[1].split("|")) == len(header.split("|")), (
        f"分隔行列数与表头不一致: {lines[1]!r}"
    )
    assert all(len(ln.split("|")) == len(header.split("|")) for ln in body), (
        f"正文行列数与表头不一致: 表头 {len(header.split('|'))} 列"
    )

    def starred(line: str) -> bool:
        return line.split("|")[star_col].strip() == "★"

    marks = {loc.short for loc in faker_locales.ALL_LOCALES}
    assert len(body) == len(faker_locales.ALL_LOCALES)
    assert sum(1 for ln in body if starred(ln)) == len(marks), (
        f"★ 数量 {sum(1 for ln in body if starred(ln))} != 唯一标记数 {len(marks)}"
    )

    # ★ 只能出现在「★ 默认」这一列，别处出现同样算错位。
    for ln in body:
        stray = [
            i for i, cell in enumerate(ln.split("|"))
            if i != star_col and "★" in cell
        ]
        assert not stray, f"★ 出现在非「★ 默认」列 {stray}: {ln}"

    for ln in body:
        code = code_of(ln)
        loc = next(l for l in faker_locales.ALL_LOCALES if l.code == code)
        should = faker_locales.by_short(loc.short).code == code
        assert starred(ln) is should, f"{code} 的 ★ 应为 {should}: {ln}"


def test_generated_tables_have_no_character_split_lines():
    """生成结果里不许出现「单个非标点字符独占一行」。

    比逐字符比对更直接的信号：markdown 表格里除 `|`/`-` 以外不会有一列宽 1 的
    正文行，出现就是被 join 坏了。
    """
    allowed = {"", "|", "-", "#", ">", "*", ":", "："}
    common, rest = faker_method_markdown_tables()
    for name, table in (
        ("locale_markdown_table", locale_markdown_table().splitlines()),
        ("faker_method_markdown_tables", common + rest),
    ):
        bad = [
            ln for ln in table
            if len(ln.strip()) == 1 and ln.strip() not in allowed
        ]
        assert not bad, f"{name} 出现逐字符拆行: {bad[:5]}"


def test_faker_method_markdown_tables_cover_every_entry():
    """方法全表必须一条不漏地覆盖函数库面板的 faker 分类。"""
    common, rest = faker_method_markdown_tables()
    headers = 2  # 每段各一行表头 + 一行分隔线
    body = common[headers:] + rest[headers:]
    names = {ln.split("`")[1] for ln in body}
    expected = {e["signature"] for e in faker_method_entries()}
    assert names == expected, (
        f"缺: {sorted(expected - names)[:5]} 多: {sorted(names - expected)[:5]}"
    )


def test_faker_method_markdown_tables_split_own_first():
    """自研方法必须在常用段，其余在折叠段。"""
    common, rest = faker_method_markdown_tables()
    # 表格里写的是**真实签名**（`faker.bank_card_cn(length=None)`），自研集合是
    # 裸方法名（`bank_card_cn`），两边都要归一到 `faker.<方法名>` 再比。
    common_names = {
        ln.split("`")[1].split("(")[0] for ln in common[2:]
    }
    # `locale` 是「当前语言」属性，由 faker_locale_entries() 单独出条目（避免
    # 两处同名撞 Vue 的 :key），因此**不在**方法全表里，比较时要排除。
    own = {
        f"faker.{name}"
        for name, member in vars(type(faker_fns.faker_namespace())).items()
        if not name.startswith("_") and (callable(member) or name == "locale")
    } - {f"faker.{n}" for n in _HIDDEN}
    assert common_names == own, (
        f"常用段与自研方法不符，多: {sorted(common_names - own)[:5]} "
        f"缺: {sorted(own - common_names)[:5]}"
    )
    assert not any(
        ln.split("`")[1].split("(")[0] in common_names for ln in rest[2:]
    ), "折叠段重复包含了常用段的方法"


def test_generated_table_functions_return_expected_types():
    """生成函数的返回类型必须是调用方假定的那个。

    真实事故：`gen_manual_locales.py` 对两个生成函数都 `"\n".join(...)`，但
    `locale_markdown_table()` 返回的是**已 join 好的 str**，再 join 等于每个
    字符拆一行，手册从 2100 行变成 8397 行。所以这里把返回类型钉死。
    """
    assert isinstance(locale_markdown_table(), str), (
        "locale_markdown_table 必须返回 str（内部已 join），"
        "返回 list 会让调用方二次 join 导致逐字符拆行"
    )
    common, rest = faker_method_markdown_tables()
    assert isinstance(common, list) and isinstance(rest, list), (
        "faker_method_markdown_tables 必须返回 (list[str], list[str])，"
        "两段都是待 join 的行"
    )
    assert all(isinstance(ln, str) for ln in common + rest), (
        "方法全表的每一行都必须是 str"
    )


def test_faker_method_tables_header_and_separator_columns_match():
    """两段表的所有行，列数必须与表头一致。

    markdown 表格少一列/多一列不会报错，只会静默渲染歪，所以列数要逐行钉死。
    说明列里出现一个裸 `|`（比如往 `_NOTES` 写「A|B」这种文案）就会多出一列，
    而这种行可能出现在任何位置 —— 只抽查首尾会漏掉。
    """
    common, rest = faker_method_markdown_tables()
    for name, table in (("常用段", common), ("折叠段", rest)):
        assert len(table) > 2, f"{name} 只有表头没有正文"
        want = len(table[0].split("|"))
        wrong = [
            (i, ln) for i, ln in enumerate(table) if len(ln.split("|")) != want
        ]
        assert not wrong, (
            f"{name} 有 {len(wrong)} 行列数与表头({want} 列)不一致: {wrong[:3]}"
        )


def test_labels_table_has_no_stale_entries():
    """`_LABELS` 里不许残留已不存在的方法名（上游删了方法就会显形）。"""
    real = set(_public_methods())
    stale = set(_LABELS) - real
    assert not stale, f"_LABELS 里有实现已不存在的方法: {sorted(stale)}"

# ---------------------------------------------------------------------------
# 5) state / state_abbr 的「本地实现」探针必须**跨进程稳定**
# ---------------------------------------------------------------------------
# 背景（2026-10-14 复审定性）：探针原先对每个 locale 只采样一次，判据是
# 「这次采到的值不在 en 的州名/缩写值域里 → 判为本地实现」。而 it_IT 的
# state_abbr 是**真本地实现**（110 个意大利省代码），其中 20 个**与 en 的缩写同名**
# （AL/AR/CA/CO/CT/FM/ME/MI/MN/MO/MS/MT/OR/PA/PR/RI/TN/VA/VI/VT）—— 单次采样有
# 20/110 = 18.2% 概率把 it_IT 误判成「en 兜底」而踢出允许集。手册面板里
# state_abbr 的示例恰好写死 it_IT（`${faker("it_IT").state_abbr()}`），
# 于是**每个进程**有 12~15% 概率这一条渲染报错（实测 40 次新鲜探测里 it_IT
# 掉出 5 次）。这不是测试噪声，是用户可见的产品缺陷：任何 it_IT 项目里这个写法
# 都会随机报错。


def _fresh_probes(n: int) -> list[tuple[frozenset[str], frozenset[str]]]:
    """**绕过缓存**直连探针跑 n 次（缓存只保证同进程内稳定，掩盖不了跨进程掷骰子）。"""
    from app.template.functions.faker_fns import _probe_state_locales

    return [_probe_state_locales() for _ in range(n)]


def _cached_scopes():
    """走**用户路径**取缓存后的允许集（`_concept_error` 就是这个入口）。

    名字刻意与 `faker_fns._state_scopes` 区分：后者在
    `test_it_it_is_stably_in_the_state_abbr_allow_set` 里是**函数内 import** 的，
    同名会读起来像同一个东西。
    """
    from app.template.functions.faker_fns import _state_scopes

    return _state_scopes()


#: 金标准允许集 —— 对应 **Faker 30.6.0**（`backend/pyproject.toml` 钉的版本）。
#: 这是"任何形态的掷骰子"的照妖镜：探针结果与它不一致就红。
#: ⚠️ **升级 Faker 必须复核这两个集合**（属地/省码可能增删），并同步改这里的字面量。
_GOLDEN_STATE = frozenset((
    "cs_CZ", "da_DK", "de", "de_AT", "de_DE", "en", "en_AU", "en_BD", "en_CA",
    "en_GB", "en_IE", "en_IN", "en_MS", "en_NZ", "en_PH", "en_PK", "en_TH",
    "en_US", "es", "es_ES", "es_MX", "fa_IR", "fi_FI", "hi_IN", "hr_HR", "hy_AM",
    "id_ID", "it_IT", "pt_BR", "ro_RO", "sk_SK", "sl_SI", "sv_SE", "ta_IN", "vi_VN",
))
_GOLDEN_STATE_ABBR = frozenset((
    "en", "en_AU", "en_BD", "en_CA", "en_GB", "en_IE", "en_IN", "en_MS", "en_NZ",
    "en_PH", "en_PK", "en_TH", "en_US",
    "es_MX", "hy_AM", "id_ID", "it_IT", "pt_BR", "ro_RO", "vi_VN",
))


def test_state_probe_matches_the_golden_allow_sets():
    """探针结果必须**逐字等于金标准**（state 35 个 / state_abbr 20 个，Faker 30.6.0）。

    为什么必须钉字面量：`_state_scopes()` 的进程内缓存 + 任何函数内记忆化，都会让
    "同进程多次调用一致"变得**平凡为真**，于是"每进程掷一次、进程间不同"这种形态
    能骗过重复性断言（复审的复现反例）。钉死一个绝对目标后，摇出来的不是这一个
    集合就红 —— 无论它是在哪一层、掷了几次。
    """
    got_state, got_abbr = _cached_scopes()
    assert got_state == _GOLDEN_STATE, (
        f"state 允许集与金标准不符（差集：多 {sorted(got_state - _GOLDEN_STATE)} / "
        f"少 {sorted(_GOLDEN_STATE - got_state)}）—— 探针在掷骰子，或 en 值域集合漏了值。"
        "若确实是 Faker 升级导致，需复核后同步 _GOLDEN_STATE。"
    )
    assert got_abbr == _GOLDEN_STATE_ABBR, (
        f"state_abbr 允许集与金标准不符（差集：多 {sorted(got_abbr - _GOLDEN_STATE_ABBR)} / "
        f"少 {sorted(_GOLDEN_STATE_ABBR - got_abbr)}）—— 同一原因；"
        "it_IT 掉了就是它被同名值误伤（18.2% 概率）而 K 又退回了单次采样。"
    )
    for i, (s, a) in enumerate(_fresh_probes(6)):
        assert (s, a) == (_GOLDEN_STATE, _GOLDEN_STATE_ABBR), (
            f"第 {i + 1} 次新鲜探测偏离金标准（state 差集 "
            f"{sorted(s ^ _GOLDEN_STATE)} / abbr 差集 {sorted(a ^ _GOLDEN_STATE_ABBR)}）"
        )


def test_has_local_sample_requires_repeated_evidence():
    """判据必须「多采几次再下结论」，且拿到域外值就**早退** —— 纯机制的确定性断言。

    这条不掷骰子，所以它**必然**能抓住"把 K 改回 1"这类回归（概率性用例只有约 91%
    会红）。桩序列照抄 it_IT 的真实形态：前两次采到与 en 同名的值，第三次露出
    本地值（意大利省名）。
    """
    from app.template.functions.faker_fns import _US_STATE_ABBR, _has_local_sample

    calls: list[int] = []

    def bumpy_sample():
        calls.append(1)
        return {1: "CA", 2: "CO"}.get(len(calls), "Benevento")

    assert _has_local_sample(bumpy_sample, _US_STATE_ABBR) is True
    assert len(calls) == 3, (
        "拿到域外值就该早退；且 K=1 时这里会是 1 次调用 + 返回 False（判据退化成单次采样）"
    )


def test_has_local_sample_gives_up_only_after_k_samples():
    """K 次全在域内 → 判兜底，且**恰好**采样 K 次；K 本身是承重参数，不许被悄悄调小。"""
    from app.template.functions.faker_fns import (
        _PROBE_SAMPLES,
        _US_STATE_ABBR,
        _has_local_sample,
    )

    calls: list[int] = []

    def always_us():
        calls.append(1)
        return "CA"

    assert _has_local_sample(always_us, _US_STATE_ABBR) is False
    assert len(calls) == _PROBE_SAMPLES, (
        f"兜底判定应恰好采样 K={_PROBE_SAMPLES} 次，实际 {len(calls)} 次"
    )
    assert _PROBE_SAMPLES >= 12, (
        f"K 被调小到 {_PROBE_SAMPLES}：最坏本地 locale（pt_BR，p=0.255）的误判率 "
        f"0.255^K 会抬头，it_IT 亦然"
    )


def test_state_probe_is_repeatable_within_a_process():
    """同一进程内重复探测必须给出**逐字相同**的允许集。

    ⚠️ **覆盖范围（别高估它）**：这条只能抓「**每次调用重新掷骰子**」这一类。
    它**抓不到**「每进程掷一次、进程间不同」—— 复审给过可复现反例：给探针加函数内
    记忆化 + K=1，本用例 8/8 全绿，而同批 8 个进程的允许集出现 4 种不同结果。
    跨进程这一半由 `test_state_probe_matches_the_golden_allow_sets` 的**金标准字面量**
    兜住（摇出的不是那一个集合就红），机制那一半由
    `test_has_local_sample_requires_repeated_evidence` 的**纯桩断言**兜住。
    这里**绕过缓存**直连 `_probe_state_locales()` 连跑 12 次：单次采样实现在 12 次里
    几乎必然出现两种不同结果（允许集大小在 19~28 间漂移），多采样实现则次次相同。
    """
    results = _fresh_probes(12)
    # **两个**允许集都要稳定：state_abbr 的抖动来自 it_IT 类同名碰撞，state 的抖动
    # 来自两个值域集合没补全时真兜底 locale 的漏判（见 _US_STATES 处注释）。
    distinct = {(tuple(sorted(r[0])), tuple(sorted(r[1]))) for r in results}
    assert len(distinct) == 1, (
        f"探针跨次不确定：12 次里出现 {len(distinct)} 种允许集（state / state_abbr）"
        " —— 采样次数退回了单次，或两个值域集合又漏了值"
    )


def test_it_it_is_stably_in_the_state_abbr_allow_set():
    """`state_abbr` 的**文档示例所用 locale** 必须在允许集里，且**每次都成立**。

    定点理由（不是随手挑的 locale）：`faker_doc._EXAMPLES["state_abbr"]` 写死
    `${faker("it_IT").state_abbr()}`，它一旦掉出允许集，`_concept_error` 就会抛
    「it_IT 没有这个概念」→ 手册面板这一条必红（用户可见）。
    缓存值也要看一眼：用户走的是缓存路径，缓存里没有就是当场坏。
    """
    from app.template.faker_doc import _EXAMPLES
    from app.template.functions.faker_fns import _state_scopes

    assert 'faker("it_IT")' in _EXAMPLES["state_abbr"], (
        "示例已不再用 it_IT —— 这条定点用例的前提变了，请同步改判据"
    )
    assert "it_IT" in _state_scopes()[1], "缓存里的允许集没有 it_IT（用户路径当场坏）"
    missing = [i for i, (_, abbr) in enumerate(_fresh_probes(12)) if "it_IT" not in abbr]
    assert not missing, (
        f"it_IT 在 12 次新鲜探测里掉出允许集 {len(missing)} 次"
        "（单次采样实现下每次约 18.2%）"
    )


# ---------------------------------------------------------------------------
# 3) 文档隐藏的名字必须**真的调不到**（"隐藏"与"拦得住"不能是两件事）
# ---------------------------------------------------------------------------


def test_documentation_hidden_names_are_unreachable_in_templates():
    """`_HIDDEN` 里每个名字（`locale` 除外）在模板里都必须取不到、也调不到。

    ⚠️ 这条守的是**文档契约**（"面板里隐藏的名字，模板里也调不到"），
    **不是**后门的硬编码钉子 —— 它迭代的 `_HIDDEN` 是从 `_UNREACHABLE` **派生**的，
    所以把某个名字从 `_UNREACHABLE` 摘掉时它跟着缩小、照样全绿。
    真正的钉子在 `tests/test_faker_backdoor_pinned.py`（硬编码名单，不迭代实现）。

    ⚠️ 断言必须是 `TemplateRenderError` 而不是 `Exception`：后者连"引擎整个坏掉"
    （比如开头无条件 `raise ZeroDivisionError`）都收 —— 实测那种变异下这条仍然全绿
    （2026-10-17 守卫质量审计）。
    """
    ctx = _ctx()
    _names = sorted(_HIDDEN - {"locale"})
    # ⚠️ 名单被删空时循环体不执行 → 这条会**永真**（2026-10-17 审计实测：
    # `_HIDDEN = frozenset()` 下仍 1 passed）。先钉住"名单非空"。
    assert len(_names) >= 5, f"只枚举到 {len(_names)} 个隐藏名，守卫失去判别力"
    for name in _names:
        for tpl in ("${faker.%s}" % name, "${faker.%s()}" % name):
            with pytest.raises(TemplateRenderError):
                render_text(tpl, ctx)


# ⚠️ **后门的硬编码钉子不在这个文件里**，在 `tests/test_faker_backdoor_pinned.py`。
# 那边是专门的钉子文件（硬编码名单 + 端到端"共享单例没被钉死"的测试）。
# 这里只守**文档契约**：`_HIDDEN` 派生关系、漂移、`locale` 例外 —— 不重复钉后门。
# （2026-10-16 合并：此前两处各有一份硬编码名单，覆盖取并集但会漂移。）


def test_blocked_names_are_unreachable_in_templates():
    """`BLOCKED` 里每个名字在模板里都必须取不到（不只是"调不到"）。

    ⚠️ 这条**迭代实现自己的名单**，所以它只能防"名单被绕过"，**防不了"名单被删小"** ——
    后者由 `tests/test_faker_backdoor_pinned.py` 的 `test_hardcoded_pin_is_subset_of_blocked`（硬编码名单）兜。
    两条都要有，缺一条就有一半是空转的。
    """
    ctx = _ctx()
    assert len(faker_fns.BLOCKED) >= 20, (
        f"BLOCKED 只剩 {len(faker_fns.BLOCKED)} 条，守卫失去判别力"
    )
    for name in sorted(faker_fns.BLOCKED):
        # ⚠️ 同样是 `TemplateRenderError` 而不是 `Exception`（见上一条的说明）
        with pytest.raises(TemplateRenderError):
            render_text("${faker.%s}" % name, ctx)


def test_faker_locale_property_is_still_reachable():
    """`locale` 是**文档化的属性**，不许被上面的收紧误伤。

    `${faker.locale}` → 当前语言（由 `faker_locale_entries()` 单独出条目，
    所以它不在方法全表里、却在 `_HIDDEN` 里）。收紧时最容易顺手把它一起拦掉。
    """
    assert render_text("${faker.locale}", _ctx()) == faker_fns.faker_namespace().locale


def test_hidden_and_blocked_sets_cannot_drift():
    """`_HIDDEN` 必须从 `_UNREACHABLE` **派生**，且后者必须是 `BLOCKED` 的子集。

    两份手工名单各自维护必然漂移（这就是那次后门的成因）。这条断言把
    "想隐藏一个名字，就得先在拦截集合里把它拦住"变成机械可查的约束。
    """
    assert _HIDDEN - {"locale"} == set(faker_fns._UNREACHABLE)
    assert set(faker_fns._UNREACHABLE) <= set(faker_fns.BLOCKED)


def test_bare_faker_method_names_do_not_leak_a_bound_method_repr():
    """`${faker.name}`（漏括号）必须**大声**，不许渲染出带**堆地址**的方法对象 repr。

    ⚠️ `_BoundMethod` 只包住走 `__getattr__` 的名字；类里**手写定义**的 34 个方法
    （`name` / `email` / `phone` / `address` / `city` / …，恰好是最常用的那批）
    走**常规查找**，`__getattr__` 压根不被触发 —— 于是 `${faker.name}` 拿到裸
    bound method，repr 里带 ASLR 基址（`0x...`），随**响应体**与**响应头**出网，
    而 mock 端点是免认证公开的；`lint_template` 与 `/template/validate` 对这条全放行
    （2026-10-16 全局审计实测）。对照组 `${faker.aba}`（走 `_BoundMethod`）干净。

    判据三件：报错、**不含 `0x`**、且加括号照常。
    """
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    cls = type(faker_fns.faker_namespace("zh_CN"))
    own = sorted(n for n, m in vars(cls).items() if not n.startswith("_") and callable(m))
    assert len(own) >= 30, f"只枚举到 {len(own)} 个手写方法，守卫可能失去判别力"

    for name in own:
        with pytest.raises(TemplateRenderError) as ei:
            render_text("${faker.%s}" % name, _ctx())
        assert ei.value.code == "method_not_called", name
        assert "0x" not in str(ei.value), f"{name} 的报错里带了内存地址"
        # 加括号必须照常（含内部互调，如 phone_number() 调 self.phone()）
        out = render_text("${faker.%s()}" % name, _ctx())
        assert out and not out.startswith("<"), f"{name} 被误伤: {out[:40]!r}"


def test_bound_method_path_is_loud_too():
    """`__getattr__` 那条路径（289 个 Faker 原生方法）**也要大声**。

    ⚠️ 2026-10-17 审计：`b949f29` 只包了类里**手写**的 34 个方法，
    走 `__getattr__` 的 `_BoundMethod` 仍是 `'<faker zh_CN.aba>'` —— 静默给一个
    没有信息量的 repr。而"漏括号"与"名字拼错"只有两种正确动作：**加括号** 或 **改名**，
    给 repr 让人对着猜就是静默错值。这条守卫把两半都钉住。
    """
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    # 存在但漏括号 → 提示加括号
    with pytest.raises(TemplateRenderError) as ei:
        render_text("${faker.aba}", _ctx())
    assert ei.value.code == "method_not_called", ei.value.code
    assert "加括号" in str(ei.value)
    # 不存在 → 提示拼写（不是"加括号"）
    with pytest.raises(TemplateRenderError) as ei2:
        render_text("${faker.nosuchmember_zzz}", _ctx())
    assert ei2.value.code == "unknown_faker_member", ei2.value.code
    # 加括号照常
    assert render_text("${faker.aba()}", _ctx())


def test_faker_method_comparison_matches_a_bare_bound_method():
    """`${faker.name == faker.name}` 必须是 `true`。

    ⚠️ 包装对象默认按 identity 比 → 两次取值是两个对象 → 值从 `true` 翻成 `false`，
    **且不报错**（2026-10-17 审计实测）。修法是给包装类补 `__eq__`/`__hash__`，
    委托给底层绑定方法（与裸 bound method 的语义一致）。
    """
    from app.template.engine import render_text

    assert render_text("${faker.name == faker.name}", _ctx()) == "true"
    assert render_text("${faker.name != faker.name}", _ctx()) == "false"


def test_bound_method_comparison_matches_a_bare_bound_method():
    """`_BoundMethod`（289 个 Faker 原生方法走的路径）的比较语义也要与裸方法一致。

    ⚠️ 2026-10-17 审计 F-7：只给 `_MethodNeedsCall` 补 `__eq__/__hash__` 是"只关了一半"
    —— 实测 `${faker.aba == faker.aba}` → `false`、
    `${[faker.aba, faker.aba]|unique|list|length}` → 2（同一个方法被当成两个）。
    """
    from app.template.engine import render_text

    assert render_text("${faker.aba == faker.aba}", _ctx()) == "true"
    assert render_text("${faker.aba != faker.aba}", _ctx()) == "false"
    assert render_text("${[faker.aba, faker.aba]|unique|list|length}", _ctx()) == "1"
    # `_MethodNeedsCall` 那一半（手写方法）不许回归
    assert render_text("${faker.name == faker.name}", _ctx()) == "true"

    # ⚠️ 必须**真的**与裸 bound method 对照（2026-10-17 审计）：只断言
    # `faker.aba == faker.aba` → true 的话，把 `__eq__` 写成**恒真**也能过。
    ns = faker_fns.faker_namespace("zh_CN")
    inst = faker_fns._faker_for("zh_CN")

    # ⚠️ **两个包装类都要钉**（2026-10-17 审计：只测 `aba`（`_BoundMethod`）的话，
    # 把 `_MethodNeedsCall.__eq__` 写成**恒真**仍然全绿）：
    #   `aba` 走 `__getattr__` → `_BoundMethod`
    #   `name` 是手写方法 → `_MethodNeedsCall`
    # 判据用"相等性**非恒定**"（自己等于自己、不等于别的、不等于字面量）——
    # 这样恒真与恒假两种烂实现都会红，而且对两类都成立。
    # （`_BoundMethod` 额外能对照真 Faker 方法：它的 `_attr` 就是那个方法；
    #   `_MethodNeedsCall` 的 `_fn` 是**手写**包装方法，没有可对照的裸方法。）
    for member in ("aba", "name", "email"):
        w = getattr(ns, member)
        w2 = (
            faker_fns._BoundMethod(ns, member)
            if member == "aba"
            else faker_fns._MethodNeedsCall(ns, member, object.__getattribute__(ns, member))
        )
        assert w is getattr(ns, member), f"{member}: 同实例重复取值应复用缓存包装对象"
        assert w is not w2, f"{member}: 两个包装对象应是独立实例"
        assert w == w2, f"{member}: 等价包装对象应相等"
        assert hash(w) == hash(w2), f"{member}: 哈希必须稳定"
        assert w != "some-literal", f"{member}: 不该等于字面量（恒真 __eq__ 会红）"
    # 不同成员的哈希必须**互不相同** —— 钉住"恒为常数"的烂 `__hash__`。
    # ⚠️ 集合里必须含**两个走同一个包装类**的成员（2026-10-17 第 6 轮守卫质量审计 F4）：
    # 原来写 `("aba", "name", "email")`，而 `name`/`email` 是手写方法（走
    # `_MethodNeedsCall`）、只有 `aba` 走 `_BoundMethod` —— 把 `_BoundMethod.__hash__`
    # 改成恒 42，集合仍是 3 个元素（另外两个来自另一个类）→ 全绿。
    # `ein` 实测也走 `_BoundMethod`，于是这一类有 2 个代表。
    # ⚠️ 必须**两个包装类各有两个代表**（2026-10-17 第 7 轮守卫质量审计 ②）：
    # `aba` / `ein` 走 `_BoundMethod`，`name` / `email` 是手写方法走 `_MethodNeedsCall` ——
    # 只给一个代表时，那一个类的 `__hash__` 改成恒 42 撞不出"长度≠4"，仍全绿。
    _hashes = {hash(getattr(ns, m)) for m in ("aba", "ein", "name", "email")}
    assert len(_hashes) == 4, (
        f"四个不同成员的哈希撞在一起（{_hashes}）—— `__hash__` 可能被写成常数"
    )
    assert ns.aba != ns.name, "不同方法必须不等（恒真 __eq__ 会红）"
    assert ns.name != ns.email, "不同方法必须不等（恒真 __eq__ 会红）"
    # `_BoundMethod` 那一半还能与**真 Faker 方法**对照
    assert ns.aba == getattr(inst, "aba"), "`_BoundMethod` 应等于底层裸 bound method"
    assert ns.aba != getattr(inst, "name"), "`_BoundMethod` 不该等于别的方法"


def test_bare_faker_method_in_a_condition_is_loud_too():
    """`$if` 的**条件位置**里裸写 `faker.<方法>` 也必须大声（不许静默为真）。

    ⚠️ 2026-10-17 审计：条件位置是**裸表达式**（没有 `${}`、也不经 `_to_string`），
    所以它走的是 `bool(包装对象)` —— 包装类没定义 `__bool__` 时**默认恒为 True**，
    于是 `{"$if": "faker.name", "$then": "A", "$else": "B"}` **静默走 `$then`**；
    连拼错的名字（`faker.nosuchmember_zzz`）也静默为真。
    两个包装类都要补（`_MethodNeedsCall` = 手写方法，`_BoundMethod` = `__getattr__` 那条路）。
    """
    from app.template.context import build_default_context
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    ctx = build_default_context()
    for cond, code in (("faker.name", "method_not_called"),
                       ("faker.aba", "method_not_called"),
                       ("faker.nosuchmember_zzz", "unknown_faker_member")):
        tpl = '{"$if": "%s", "$then": "A", "$else": "B"}' % cond
        with pytest.raises(TemplateRenderError) as ei:
            render_json(tpl, ctx)
        assert ei.value.code == code, (cond, ei.value.code)
    # 正常条件不受影响
    assert render_json('{"$if": "true", "$then": "A", "$else": "B"}', ctx) == '"A"'


# ---------------------------------------------------------------------------
# 静态规则对引擎必须 sound：三处误报（2026-10-17 第 5 轮审计 FP-3 / FP-5 / N-5）
# ---------------------------------------------------------------------------


def test_bare_member_scan_skips_string_literals() -> None:
    """`find_bare_member_use` 不能把**字符串字面量**里的 `faker.` 当用法。

    ⚠️ `${"faker.name"}` 只是个字符串常量，引擎正常返回 `faker.name`（第 5 轮 FP-3）。
    """
    from app.template.functions.faker_fns import find_bare_member_use

    assert find_bare_member_use('"faker.name"') is None
    assert find_bare_member_use("'faker.aba'") is None
    assert find_bare_member_use('"a" + faker.name') == "name"          # 字面量之外的仍要抓
    assert find_bare_member_use('faker.name|default("faker.aba")') == "name"


@pytest.mark.parametrize("expr", ["faker.name == faker.name", "faker.aba != 1",
                                  "faker.aba is none", "faker.aba in [1]"])
def test_comparison_context_is_not_flagged(expr: str) -> None:
    """比较位置**不算**"漏括号"：`__eq__` 生效、引擎不报错（第 5 轮 FP-5）。

    ⚠️ 静态拦它就和引擎对不上：`${faker.aba == faker.aba}` 引擎返回 `true`。
    """
    from app.template.functions.faker_fns import find_bare_member_use

    assert find_bare_member_use(expr) is None


def test_non_callable_class_attributes_are_not_flagged() -> None:
    """`faker.alters_data` / `faker.unsafe_callable` 是**非方法的类属性**（第 5 轮 N-5）。

    引擎正常返回 `false`，静态却按"漏括号"拦下。
    """
    from app.template.functions.faker_fns import find_bare_member_use, is_property_member

    assert is_property_member("alters_data") and is_property_member("unsafe_callable")
    # ⚠️ 不存在的名字**不能**被判成属性 —— 否则整条规则对未知成员失效
    assert not is_property_member("nosuchmember")
    assert find_bare_member_use("faker.alters_data") is None


def test_static_and_engine_agree_on_these_members() -> None:
    """上面三条的**引擎侧对照**：静态放行的，引擎必须真的不报错。"""
    from app.template.context import build_default_context
    from app.template.engine import render_text

    ctx = build_default_context()
    assert render_text("${faker.alters_data}", ctx) == "false"
    assert render_text("${faker.aba == faker.aba}", ctx) == "true"
    assert render_text('${"faker.name"}', ctx) == "faker.name"


# ---------------------------------------------------------------------------
# 第 6 轮审计 ④/⑥/⑤：比较豁免的两个方向 + 下划线属性
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("expr", [
    # 成员在**左**、容器在右 → `__eq__` 生效，引擎正常
    "faker.name in [1]", "faker.name not in [1]",
    # 闭括号包一层 → 引擎也正常（第 6 轮审计 ⑥ 的存量误伤）
    "[faker.name] == 1", "(faker.name) == 1",
    # 右操作数位置
    '"x" == faker.name', "1 == faker.name", "faker.aba is none",
])
def test_safe_comparison_positions_are_not_flagged(expr: str) -> None:
    """这些位置引擎**都能跑**（`__eq__` / identity），静态不许拦。"""
    from app.template.context import build_default_context
    from app.template.functions.faker_fns import find_bare_member_use
    from app.template.sandbox import eval_expression

    eval_expression(expr, build_default_context())      # 引擎必须先能跑
    assert find_bare_member_use(expr) is None, expr


@pytest.mark.parametrize("expr", [
    # ⚠️ `in` **不对称**：成员当**容器**时引擎报错（第 6 轮审计 ④/⑨）——
    # 我上一轮把 `in` 当成和 `==` 同类的"不触发取值"位置，于是这几条静态放行。
    "1 in faker.name", "'x' in faker.name", "1 not in faker.name",
    "faker.aba in faker.aba",
])
def test_member_as_container_is_flagged(expr: str) -> None:
    """成员当 `in` 的**容器**时引擎必错 —— 静态必须拦（与引擎同口径）。"""
    from app.template.context import build_default_context
    from app.template.functions.faker_fns import find_bare_member_use
    from app.template.errors import TemplateRenderError
    from app.template.sandbox import eval_expression

    with pytest.raises(TemplateRenderError):
        eval_expression(expr, build_default_context())
    assert find_bare_member_use(expr) is not None, expr


@pytest.mark.parametrize("member", ["__doc__", "__module__", "__dict__", "__weakref__"])
def test_dunder_members_are_flagged_again(member: str) -> None:
    """下划线成员必须继续被拦（第 6 轮审计 ⑤）。

    ⚠️ 为接住 `alters_data` / `unsafe_callable` 而把判据放宽成"任意非 callable 类属性"
    时，`__doc__` / `__module__` / `__dict__` 也一起被放行了 —— 而它们该由
    `_FakerNamespace.__getattribute__` 的下划线规则拦成错（引擎报 undefined_variable）。
    """
    from app.template.context import build_default_context
    from app.template.functions.faker_fns import find_bare_member_use
    from app.template.errors import TemplateRenderError
    from app.template.sandbox import eval_expression

    with pytest.raises(TemplateRenderError):
        eval_expression(f"faker.{member}", build_default_context())
    assert find_bare_member_use(f"faker.{member}") is not None, member


@pytest.mark.parametrize("expr", [
    "1 == (faker.name)", "1 != (faker.name)", "1 == [faker.name]",
    "(faker.name,) == 1", "[faker.name] == 1", "(faker.name) == 1",
])
def test_bracketed_comparison_operands_are_not_flagged(expr: str) -> None:
    """括号/中括号/元组包一层的比较操作数，引擎正常 → 静态不许拦（第 7 轮审计 C2）。

    ⚠️ 尾侧第 6 轮加了 `[)\]}\s]*`（修 `(faker.name) == 1`），**前侧没加镜像** →
    `1 == (faker.name)` / `1 == [faker.name]` / `(faker.name,) == 1` 仍误报。
    """
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.functions.faker_fns import find_bare_member_use

    render_text(f"${{{expr}}}", build_default_context())     # 引擎必须先能跑
    assert find_bare_member_use(expr) is None, expr


@pytest.mark.parametrize("expr", ["$i\u0301f", "$íf", "$i\u0307f"])
def test_combining_marks_in_directive_typos_are_caught(expr: str) -> None:
    """带组合音符的指令笔误（`$íf` / `$i\u0301f`）要拦（第 7 轮审计 B2）。

    ⚠️ 骨架规则把 `í` 当"非标识符字符"删掉后剩 `f`，什么也匹配不上 —— 而同类的
    `$i\u0307f`（NFKC 不合成）却能拦住，判据不一致且引擎静默。骨架前先 NFKD 拆开
    组合记号即可。
    """
    from app.template.json_ast import looks_like_directive_typo

    assert looks_like_directive_typo(expr), expr
