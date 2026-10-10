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

    - `_NEEDS_OPTIONAL_DEP`：本环境缺 Pillow / xmltodict，跑不了是环境问题。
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
    """黑名单里的方法不许出现在文档里（模板里也调不通，教了是坑）。"""
    documented = {e["name"][len("faker."):] for e in faker_method_entries()}
    leaked = documented & set(faker_fns.BLOCKED)
    assert not leaked, f"黑名单方法被写进了文档: {sorted(leaked)}"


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