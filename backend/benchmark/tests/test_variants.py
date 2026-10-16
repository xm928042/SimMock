"""提示词段落化守卫：重构不得改变输出（逐字节）。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/


def _golden():
    path = Path(__file__).resolve().parent / "golden_prompts.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("combo", _golden(),
                         ids=lambda c: f"{c['ui_lang']}-{c['mode']}-{c['intent'][:8]}")
def test_prompt_snapshot_unchanged(combo):
    """段落化重构不得改变提示词输出（逐字节）。"""
    from app.services.ai_assist import build_system_prompt
    got = build_system_prompt(intent=combo["intent"], ui_lang=combo["ui_lang"],
                              mode=combo["mode"])
    assert got == combo["prompt"], "提示词输出变了——段落化重构必须行为保持"


def test_render_sections_joins_to_same_prompt():
    """sections.py 的默认顺序拼接必须等于 build_system_prompt 的输出。"""
    from app.services.ai_assist import build_system_prompt

    from benchmark.variants.sections import DEFAULT_ORDER, render_sections

    for combo in _golden():
        parts = render_sections(intent=combo["intent"], ui_lang=combo["ui_lang"],
                                mode=combo["mode"])
        joined = "".join(parts[k] for k in DEFAULT_ORDER if parts.get(k))
        assert joined == build_system_prompt(intent=combo["intent"],
                                             ui_lang=combo["ui_lang"], mode=combo["mode"])


def test_compact_catalog_shrinks_prompt_and_keeps_names():
    """函数目录占提示词 86%（实测），降级后必须显著变短且保留函数名。"""
    from app.services.ai_assist import build_system_prompt

    from benchmark.variants.sections import apply_variant, render_sections

    full = build_system_prompt(intent="注册响应", ui_lang="zh", mode="json")
    parts = render_sections(intent="注册响应", ui_lang="zh", mode="json")
    names = apply_variant(parts, {"compact_fn_catalog": "names"})
    hits = apply_variant(parts, {"compact_fn_catalog": "hits"})
    # names：去掉参数，只留函数名。
    # ⚠️ 判据量**目录部分**，不是整份提示词——2026-10-16 加了 lint 自检段（+634 字符静态内容）
    # 后，整份提示词的比值从 73% 涨到 76.7%，这条断言就假红了。目录才是杠杆真正作用的对象，
    # 量它才不受提示词其它改动影响。
    from benchmark.variants.sections import _CATALOG_END, _CATALOG_START

    def _catalog_len(text: str) -> int:
        i = text.find(_CATALOG_START)
        j = text.find(_CATALOG_END, i)
        return j - i

    cat_full, cat_names = _catalog_len(full), _catalog_len(names)
    assert cat_names < cat_full * 0.75, (
        f"names 档应显著缩短目录：{cat_names} vs {cat_full}（整份 {len(names)} vs {len(full)}）")
    # hits：再按检索裁剪到命中集，省得更多
    assert len(hits) < len(names), "hits 档应比 names 档更短"
    assert len(hits) < len(full) * 0.5, f"hits 档应省一半以上：{len(hits)} vs {len(full)}"
    for out in (names, hits):
        assert "default" in out and "repeat" in out, "降级后常用函数必须保留"
        assert "你是 Mock API 平台的响应模板专家" in out, "protocol 主体必须保留"


def test_apply_variant_disable_drops_section():
    from benchmark.variants.sections import apply_variant, render_sections
    parts = render_sections(intent="注册响应", ui_lang="zh", mode="json")
    out = apply_variant(parts, {"disable": ["fn_details", "knowledge"]})
    assert parts["fn_details"] not in out or parts["fn_details"] == ""
    assert "你是 Mock API 平台的响应模板专家" in out, "protocol 段必须保留"


# 压缩变体**不得丢掉关键语法规则**——否则搜索会拿残缺提示词去比，结论无意义。
# 实测：hits 档把提示词压到 21%，下列规则全部保留。
_MUST_KEEP = {
    "回复协议": "## 回复协议",
    "语法速查": "## 模板语法速查",
    "$if 值不包 ${}": "$if 的值是表达式本身",
    "$switch 是数组": "$switch：值必须是**数组**",
    "$repeat 放首元素": "$repeat 只在**数组首元素**",
    "变量两个层级": "vars.global",
    "可运行示例": "## 可运行示例",
    "绝对禁止写法": "**绝对禁止**",
    "mode 说明": "## 响应格式模式",
}


def test_compaction_keeps_all_critical_rules():
    from benchmark.variants.sections import DEFAULT_ORDER, apply_variant, render_sections

    parts = render_sections(intent="根据请求头 X-Vip 判断会员等级", ui_lang="zh", mode="json")
    for name, spec in (
        ("hits", {"compact_fn_catalog": "hits", "order": list(DEFAULT_ORDER)}),
        ("disable_fn_details", {"disable": ["fn_details"], "order": list(DEFAULT_ORDER)}),
        ("disable_knowledge", {"disable": ["knowledge"], "order": list(DEFAULT_ORDER)}),
    ):
        out = apply_variant(parts, spec)
        lost = [k for k, v in _MUST_KEEP.items() if v not in out]
        assert not lost, f"{name} 变体丢了关键规则：{lost}"


def test_hits_variant_keeps_protocol_intact_but_shrinks_catalog():
    """hits 档只动函数目录那一段，协议主体逐字不改。"""
    from benchmark.variants.sections import (
        _CATALOG_END, _CATALOG_START, _compact_catalog, DEFAULT_ORDER, render_sections,
    )

    parts = render_sections(intent="注册响应", ui_lang="zh", mode="json")
    proto = parts["protocol"]
    compact = _compact_catalog(proto, "hits", parts["__scan__"])
    # 目录锚点之前 / 之后的两段必须逐字相同（只有目录段被压缩）
    assert compact[:compact.index(_CATALOG_START)] == proto[:proto.index(_CATALOG_START)]
    assert compact[compact.index(_CATALOG_END):] == proto[proto.index(_CATALOG_END):]
    assert len(compact) < len(proto) * 0.5, "只有目录段被压缩"


def test_few_shot_section_is_present_by_default_and_can_be_disabled():
    """2026-10-15 起 few-shot 段是**生产提示词的一部分**（实验 1 验证有效后落地），
    所以默认非空；要 A/B 去掉它用 `{"disable": ["few_shot"]}`。

    原测试断言「默认为空」——那是落地前的行为，已随落地更新。
    """
    from benchmark.variants.sections import _few_shot_section

    assert _few_shot_section(spec=None).strip(), "默认应当带示例（已落地生产）"
    assert not _few_shot_section(spec={"disable": ["few_shot"]}), "disable 后应为空"
    assert not _few_shot_section(spec={"few_shot": ["不存在的示例"]}), "未知示例名应退化成空"


def test_few_shot_spec_injects_examples():
    """spec 指定 few_shot 时必须注入示例，且示例是**可运行的正确模板**。"""
    from benchmark.variants.sections import DEFAULT_ORDER, apply_variant, render_sections
    parts = render_sections(intent="按请求头判断会员等级", ui_lang="zh", mode="json")
    out = apply_variant(parts, {"few_shot": ["conditional_header"],
                                "order": list(DEFAULT_ORDER)})
    assert "参考示例" in out and "X-Vip" in out
    # 注入的示例必须真的能渲染（防止示例本身是错的——那会污染模型）
    import json
    from benchmark.judge import render_probe
    tpl = '{"$if": "request.headers[\'X-Vip\'] == \'true\'", "$then": {"tier": "vip"}, "$else": {"tier": "normal"}}'
    ok, res, err = render_probe(tpl, "json",
                                {"method": "GET", "path": "/", "headers": {"X-Vip": "true"}}, None)
    assert ok and res == {"tier": "vip"}, err


def test_all_few_shot_examples_are_runnable():
    """few-shot 池里的每个示例都必须是**可运行的正确模板**。

    注入一个坏示例比不注入更糟——模型会照着错的学。这条守卫逐个渲染验证。
    """
    import json

    from benchmark.judge import render_probe
    from benchmark.variants.sections import _FEW_SHOT_POOL
    from app.services.ai_assist import lint_template

    ctx = {"method": "POST", "path": "/x", "headers": {"X-Vip": "true"},
           "query": {"channel": "app", "count": "3", "keyword": "phone", "sort": "price"},
           "body": {"level": "gold", "channel": "app", "auto_renew": True}}
    vars_ = {"global": {"service_mode": "normal", "maintenance_msg": "维护中"},
             "interface": {"feature_flag": "on"}}
    bad = []
    for name, text in _FEW_SHOT_POOL.items():
        i = text.rindex("输出")
        tpl = text[text.index("{", i):].strip()
        if lint_template(tpl):
            bad.append((name, "被 lint 拦下"))
            continue
        ok, out, err = render_probe(tpl, "json", ctx, vars_)
        if not ok:
            bad.append((name, str(err)[:60]))
    assert not bad, f"few-shot 池里有不可运行的示例：{bad}"


def test_production_catalog_keeps_core_and_trims_faker_long_tail():
    """防回归：目录裁剪**不能**把核心函数签名一起砍掉。

    实测（2026-10-15）：只裁 faker 长尾 → 三模型通过率变化 +3.3/+3.3/−3.3pp
    （全在噪声底内）、token 合计降 29~43%；
    而把核心签名一起砍掉（变体 `fn_names`）→ 弱模型掉 **10.0pp**。
    所以这条守卫盯的是「**核心签名一个都不能少**」。
    """
    from app.services.ai_knowledge import function_names_line

    line = function_names_line()
    for must in ("random_int(", "random_float(", "uuid_v4()", "now_iso()",
                 "default(value, fallback)", "http_get(", "range(start, stop",
                 "request.json", "$switch", "repeat("):
        assert must in line, f"目录里丢了核心签名 {must!r}——这正是让弱模型掉 10pp 的那个错"
    for gone in ("faker.windows_platform_token", "faker.isbn13",
                 "faker.cryptocurrency", "faker.military_apo", "faker.csv"):
        assert gone not in line, f"faker 长尾 {gone!r} 应被裁掉（省 token 的来源）"
    assert "faker.name()" in line and "faker.email()" in line, "常用 faker 必须保留"


def test_missing_field_default_example_satisfies_its_own_stated_requirement():
    """**示例必须满足它自己声称的需求**——这类错我已经犯过两次：
    A5 的参考模板（4 个不满足自己的 intent）、以及这条示例。

    原示例写的是 `... == 'price' and 'price' or ''`：条件不成立时返回**空字符串**，
    键**仍然存在**，而它自己声称的是「sort 等于 price 时**多给** sorted_by」。
    实测后果（2026-10-15，实验 1）：GLM 照抄这个写法，`nested-10` 从三次全过
    变成**三次全挂**（`assert_fail:no_keyword#1:absent`）——**示例教了一个缺陷**。
    """
    import json as _json

    from benchmark.judge import render_probe
    from benchmark.variants.sections import _FEW_SHOT_POOL

    text = _FEW_SHOT_POOL["missing_field_default"]
    template = text[text.rindex("输出") :].split("\n", 1)[1].strip()
    _json.loads(template)  # 必须是合法 JSON

    cases = [
        # (请求 query, 期望 keyword, sorted_by 是否存在)
        ({"keyword": "phone", "sort": "price"}, "phone", True),
        ({"keyword": "phone"}, "phone", False),      # sort 缺失 → 不给
        ({"keyword": "phone", "sort": "date"}, "phone", False),  # 不是 price → 不给
        ({}, "all", False),                          # keyword 缺失 → all
    ]
    for query, want_kw, want_sorted in cases:
        ok, out, err = render_probe(template, "json",
                                    {"method": "GET", "path": "/s", "query": query}, None)
        assert ok, f"示例渲染失败：{err}"
        assert out.get("keyword") == want_kw, f"query={query} 期望 keyword={want_kw}，实际 {out}"
        assert ("sorted_by" in out) is want_sorted, (
            f"query={query} 期望 sorted_by {'存在' if want_sorted else '**不存在**'}，"
            f"实际 {out}——示例在「不该给」时给了空字符串，会教坏模型")


def test_production_few_shot_section_matches_the_tested_variant():
    """**发你测过的那一份**：生产的 few-shot 段必须与实验 1 的变体逐字一致，
    **顺序也要一致**（实测时用的是 fewshot.json 的顺序，不是 dict 插入顺序——
    两者不同，我落地时正好踩到过）。"""
    from app.services.ai_assist import _FEW_SHOT_SECTION
    from benchmark.variants.sections import _few_shot_section

    assert _FEW_SHOT_SECTION == _few_shot_section(spec=None), "生产与变体漂移了"
    # 顺序守卫：示例出现的先后必须与 fewshot.json 一致
    import json as _json
    from pathlib import Path as _P

    keys = _json.loads((_P(__file__).resolve().parent.parent
                        / "variants" / "fewshot.json").read_text())["few_shot"]
    pos = [_FEW_SHOT_SECTION.find(k.replace("_", " ")[:6]) for k in keys]
    assert pos == sorted(pos), f"示例顺序与 fewshot.json 不一致：{list(zip(keys, pos))}"


def test_few_shot_examples_survive_missing_fields():
    """**每个示例都必须在「条件字段缺失」时正常渲染。**

    2026-10-15 独立审计发现：示例 1/2/3 原先直接取字段
    （`request.headers['X-Vip']`、`request.query.channel`、`vars.global.service_mode`），
    **字段缺失就整份响应失败**——而同一提示词紧跟其后的 `_FIELD_DEFAULTS_SECTION`
    明文要求「headers/query/body 里的字段都可能不存在，一律 `default()` 兜底」。
    等于**用信号更强的 few-shot 教了尾段禁止的写法**（自相矛盾）。
    """
    import json as _json

    from benchmark.judge import render_probe
    from benchmark.variants.sections import _FEW_SHOT_POOL

    EMPTY = {"method": "GET", "path": "/", "headers": {}, "query": {}, "body": {}}
    failures = []
    for name, text in _FEW_SHOT_POOL.items():
        tmpl = text[text.index("{", text.index("输出")):]
        _json.loads(tmpl)
        ok, _, err = render_probe(tmpl, "json", EMPTY, {})
        if not ok:
            failures.append((name, str(err)[:70]))
    assert not failures, (
        f"这些示例在字段/vars 全缺失时渲染失败——它们教了兜底段禁止的写法：{failures}")
