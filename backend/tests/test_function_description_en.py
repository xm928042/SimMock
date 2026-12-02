"""函数说明的中英双列守卫（用户截图 #15：补全弹窗整段中文）。

## 这条契约
`GET /template/functions` 的每一条都必须同时带：

- `description`：中文，**永不缺**（AI 知识库与课程式存量消费者按中文匹配）
- `description_en`：英文，当前 408 条全部非空

前端 `utils/fnText.ts` 的取法：`locale === 'en' && 英文非空` 才用英文，
否则回落中文（空串等同未提供 —— 渲染出空白比中文更像 bug）。
两侧守卫的分工：本文件守**后端发得全**，`frontend/scripts/function-description-i18n.test.mts`
守**前端取对了**。

## 为什么必须守键集，不能只守非空
英文底表（`faker_doc_en.LABELS_EN` 等）是**手写的第二份清单**。上游 Faker 新增
一个方法时，`_LABELS` 会跟着补中文，英文表却不会自动长出来 ——
`_missing_label_en()` 兜一句 "no description yet"，界面上不红不白，正是
「翻了一半」的典型形态。所以四处键集都做**双向 diff**：少一条是漏译，
多一条是表里躺了死键（同样说明两边已经脱节）。

## 允许的 CJK：语言自称
`${faker_ja}` / `${faker_zh}` 的英文说明里带「日本語」「中文」—— 那是**该语言
的自称**，翻掉才是错的。所以判据不是「有没有 CJK」，而是「**剥掉该 locale 的
native 后**还有没有 CJK」；native 从 `ALL_LOCALES` 现场取，不写死字符串
（写死就等于把「自称」这件事抄了一遍，改名时两边一起错）。

跑法（纯逻辑，不碰 DB）：
  cd backend && python -m pytest tests/test_function_description_en.py --noconftest -q
"""
from __future__ import annotations

import re

import pytest

from app.template import faker_locales
from app.template import faker_doc_en as en_tables
from app.template.faker_doc import (
    _LABELS,
    _NOTES,
    _missing_label_en,
    faker_locale_entries,
    faker_method_entries,
)
from app.template.manual import list_categories, list_functions

#: 汉字（含扩展 A 与兼容区，与前端 CJK 守卫同一族判据）。
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

#: `_missing_label_en()` 的判据词。英文说明里出现它 = 有方法没写英文。
_MISSING_SENTINEL = "no description yet"


def _entries() -> list[dict]:
    return list_functions()


# ---------------------------------------------------------------------------
# 1. 出口：408 条逐条双列
# ---------------------------------------------------------------------------

def test_every_entry_has_english():
    missing = [e["name"] for e in _entries() if not e.get("description_en")]
    assert not missing, f"{len(missing)} 条没有 description_en：{missing[:8]}"


def test_no_fallback_sentinel_leaks():
    """降级稿件混进出口 = 有方法漏译（英文表少一条，中文表却全）。"""
    leaked = [
        e["name"] for e in _entries()
        if _MISSING_SENTINEL in e["description_en"]
    ]
    assert not leaked, f"{len(leaked)} 条英文说明仍是降级文案：{leaked[:8]}"


def test_chinese_is_retained():
    """英文是**增列**，不是替换：中文原文必须一条不少。"""
    no_cjk = [e["name"] for e in _entries() if not _CJK.search(e["description"])]
    assert not no_cjk, f"{len(no_cjk)} 条中文说明被抹掉了：{no_cjk[:8]}"


def _locale_of_entry(name: str):
    """`faker_zh` → 该标记对应的 locale；不是按标记展开的条目 → None。

    ⚠️ 必须走 `faker_locales.by_short()`，**不能**用
    `{loc.short: loc for loc in ALL_LOCALES}` 自己重建映射：同一标记下有多条
    locale（`zh` 下有 zh_CN/zh_TW），字典推导取**最后一条**（zh_TW，自称
    「繁體中文」），而生产口径挑的是**无地区后缀或排序最前**的一条（zh_CN，
    「中文」）。本条守卫第一版就这么写，于是 faker_zh 被误报混入中文。
    """
    short = name.removeprefix("faker_")
    if short == name:
        return None          # 名字里没有 `faker_` 前缀（如 `faker.locale`）
    try:
        return faker_locales.by_short(short)
    except ValueError:
        return None          # `faker("xx_XX")` 这类非标记条目


def test_english_has_no_cjk():
    """剥掉该 locale 的自称后，英文说明里不该再有汉字。

    只对 `${faker_xx}` 条目剥 native —— 其它条目本就该一个汉字都没有。
    """
    bad: list[str] = []
    for e in _entries():
        text = e["description_en"]
        loc = _locale_of_entry(e["name"])
        if loc is not None:
            text = text.replace(loc.native, "")
        if _CJK.search(text):
            bad.append(e["name"])
    assert not bad, f"{len(bad)} 条英文说明混入中文：{bad[:8]}"


def test_categories_have_english():
    """分类页签名也是界面文本（tab 标签），同样按 label_en/回落规则取。"""
    cats = list_categories()
    assert cats, "分类列表为空 —— 这条断言会退化成恒真"
    missing = [c["key"] for c in cats if not c.get("label_en")]
    assert not missing, f"分类缺 label_en：{missing}"
    same = [c["key"] for c in cats if c["label_en"] == c["label"]]
    assert not same, f"分类的英文与中文逐字相同（等于没翻）：{same}"


# ---------------------------------------------------------------------------
# 2. 底表：键集双向对齐（漏译 / 死键都要红）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "zh_table, en_table, label",
    [
        (_LABELS, en_tables.LABELS_EN, "方法名"),
        (_NOTES, en_tables.NOTES_EN, "方法注释"),
        (faker_locales._BASE, en_tables.BASE_LABELS_EN, "语言名"),
        (faker_locales._REGION, en_tables.REGION_LABELS_EN, "地区名"),
        (faker_locales._OVERRIDE, en_tables.OVERRIDE_LABELS_EN, "逐条覆写"),
    ],
)
def test_en_table_keys_match_chinese(zh_table, en_table, label):
    only_zh = sorted(set(zh_table) - set(en_table))
    only_en = sorted(set(en_table) - set(zh_table))
    assert not only_zh, f"{label}：中文表有、英文表缺（漏译）→ {only_zh[:8]}"
    assert not only_en, f"{label}：英文表有、中文表没有（死键/已脱节）→ {only_en[:8]}"


def test_en_tables_have_no_cjk():
    """底表里混进中文 = 有人把中文原文粘到了英文列（逐条翻时最容易发生）。"""
    for name in (
        "LABELS_EN", "NOTES_EN", "BASE_LABELS_EN",
        "REGION_LABELS_EN", "OVERRIDE_LABELS_EN", "OVERRIDE_DEPRECATED_EN",
    ):
        table = getattr(en_tables, name)
        bad = [k for k, v in table.items() if _CJK.search(str(v))]
        assert not bad, f"{name} 里有中文：{bad[:8]}"


# ---------------------------------------------------------------------------
# 3. locale：93 条英文名齐全，且真的进了条目的英文说明
# ---------------------------------------------------------------------------

def test_every_locale_has_english_label():
    """空 label_en 会让 `${faker_xx}` 的英文说明回落成中文（静默半翻）。

    上游加 locale 时这条会红 —— 那是**预期**：补一行英文名，而不是让界面
    悄悄显示中文。`deprecated_en` 只在中文有 deprecated 时才要求。
    """
    assert len(faker_locales.ALL_LOCALES) > 0
    missing = [loc.code for loc in faker_locales.ALL_LOCALES if not loc.label_en]
    assert not missing, f"{len(missing)} 个 locale 缺英文名：{missing[:8]}"
    same = [loc.code for loc in faker_locales.ALL_LOCALES if loc.label_en == loc.label]
    assert not same, f"英文名与中文名逐字相同（等于没翻）：{same[:8]}"
    dep_missing = [
        loc.code for loc in faker_locales.ALL_LOCALES
        if loc.deprecated and not loc.deprecated_en
    ]
    assert not dep_missing, f"有废弃提示但没英文：{dep_missing}"


def test_api_carries_locale_english():
    api = faker_locales.to_api()
    assert len(api) == len(faker_locales.ALL_LOCALES)
    keys = {"label", "label_en", "deprecated", "deprecated_en"}
    bad = [row["code"] for row in api if not keys <= set(row)]
    assert not bad, f"to_api() 少字段：{bad[:8]}"


def test_locale_entries_use_english_label():
    """接线检查：`label_en` 真的被拼进了条目，而不只是躺在表里。

    `label_en` 缺失时 `faker_locale_entries()` 会回落中文（故意的降级），
    所以上面那条测表、这条测**条目** —— 少任何一条，半翻都能蒙混过去。
    """
    bad: list[str] = []
    for e in faker_locale_entries():
        loc = _locale_of_entry(e["name"])
        if loc is None:
            continue  # faker.locale / faker("xx_XX") 两条不是按标记展开的
        if not e["description_en"].startswith(loc.label_en):
            bad.append(f"{e['name']} 期望以 {loc.label_en!r} 开头")
    assert not bad, "；".join(bad[:5])


def test_missing_helpers_still_distinct():
    """自证：降级文案与真实英文说明确实不同 —— 否则第 2 条断言恒真。"""
    assert _MISSING_SENTINEL in _missing_label_en("whatever")
    assert _MISSING_SENTINEL not in en_tables.LABELS_EN.get("name", "")


# ---------------------------------------------------------------------------
# 8. 名称 / 签名：含中文的条目必须有对应英文（2026-10-30 用户截图 #18）
# ---------------------------------------------------------------------------
# 为什么单列一组：`name` / `signature` 也是**渲染到英文界面的字段**（函数库卡片
# 标题与签名行），而指令类条目的中文占位符（`<字段>` / `变量名` / `次数表达式`）
# 在英文界面里同样是中文。只守 `description_en` 时，卡片标题仍会露中文。
# 判据与 `description_en` 同构：**含汉字才要求给**英文；英文非空、无汉字、
# 且不能与中文逐字相同（那是把中文抄了一遍）。

def _field_pairs(zh_field: str, en_field: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for e in _entries():
        zh = e.get(zh_field) or ""
        if not _CJK.search(zh):
            continue
        out.append((e["name"], zh, e.get(en_field) or ""))
    return out


@pytest.mark.parametrize("zh_field,en_field", [("name", "name_en"), ("signature", "signature_en")])
def test_chinese_name_or_signature_has_english(zh_field, en_field):
    bad = [f"{n} 缺 {en_field}（{zh!r}）" for n, zh, en in _field_pairs(zh_field, en_field) if not en.strip()]
    assert not bad, "含中文的条目必须有英文半：\n  " + "\n  ".join(bad[:10])


@pytest.mark.parametrize("zh_field,en_field", [("name", "name_en"), ("signature", "signature_en")])
def test_english_name_or_signature_is_real(zh_field, en_field):
    bad = []
    for n, zh, en in _field_pairs(zh_field, en_field):
        if not en.strip():
            continue  # 上一条已单独报，这里不重复
        if _CJK.search(en):
            bad.append(f"{n} 的 {en_field} 还带汉字：{en!r}")
        elif en == zh:
            bad.append(f"{n} 的 {en_field} 与中文逐字相同（等于没翻）")
    assert not bad, "英文半不合格：\n  " + "\n  ".join(bad[:10])


def test_name_signature_self_check():
    """自证：语料里确实存在「含中文的 name/signature」——否则上面两条恒真。"""
    assert _field_pairs("name", "name_en"), "语料里没有含中文的 name，守卫在空转"
    assert _field_pairs("signature", "signature_en"), "语料里没有含中文的 signature，守卫在空转"
    # 反例：纯 ASCII 的条目不需要英文半（别把判据写成「每条都必须有」）
    ascii_only = [e for e in _entries() if not _CJK.search(e.get("name") or "")]
    assert ascii_only, "语料里没有纯 ASCII 的 name，反例没被覆盖"
