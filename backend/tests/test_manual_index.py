"""手册分节索引与关键词检索。"""
from __future__ import annotations

import time

from app.services.ai_assistant.manual_index import (
    _resolve_manual, manual_path, parse_sections, search_manual,
)

# 耗时上界取 0.5s：修复前实测 16s（4000 个不同 token），修复后约 0.01s。
# 留两个数量级的余量，CI 机器再慢也不会假红。
SLOW_LIMIT = 0.5


def test_anchor_matches_frontend_rule():
    md = "## 5. 匹配条件（match-conditions）\n正文\n### 5.1 接口级（match-types）\n内容"
    assert [s.anchor for s in parse_sections(md)] == ["match-conditions", "match-types"]


def test_heading_without_parenthesized_slug_falls_back():
    md = "## 详细示例\n正文"
    assert parse_sections(md)[0].anchor == "详细示例"


def test_section_body_stops_at_same_level():
    md = "## A（a）\n甲\n### A1（a1）\n乙\n## B（b）\n丙"
    sections = parse_sections(md)
    assert [s.anchor for s in sections] == ["a", "a1", "b"]
    assert "甲" in sections[0].body and "乙" in sections[0].body
    assert "丙" not in sections[0].body


def test_search_finds_manual_section():
    hits = search_manual("前置步骤", "zh-CN")
    assert hits
    assert any("前置步骤" in h.body for h in hits)


def test_english_manual_is_indexed():
    hits = search_manual("pre-step", "en")
    assert hits
    assert any("pre-step" in h.body.lower() for h in hits)


def test_empty_query_returns_empty():
    assert search_manual("", "zh-CN") == []
    assert search_manual("   ", "zh-CN") == []


def test_unknown_locale_falls_back_to_chinese():
    assert manual_path("fr-FR").name == "user-manual.md"
    assert manual_path("en").name == "user-manual.en.md"


def test_manual_path_covers_docker_and_source_layouts(tmp_path):
    """Docker 里源码在 /app/app/...，手册在 /app/docs；源码仓库在 backend/...

    审计 P1-2：写死 ``parents[4]`` 在容器里会落到根目录 ``/docs``，能力总览
    因此取不到 23.1。候选路径必须同时覆盖两种目录深度。
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    manual = docs / "user-manual.md"
    manual.write_text("# 手册\n", encoding="utf-8")

    source_here = (
        tmp_path / "backend" / "app" / "services" / "ai_assistant"
        / "manual_index.py"
    )
    docker_here = (
        tmp_path / "app" / "services" / "ai_assistant" / "manual_index.py"
    )
    assert _resolve_manual("user-manual.md", here=source_here) == manual
    assert _resolve_manual("user-manual.md", here=docker_here) == manual


def test_manual_path_falls_back_to_chinese_when_english_missing(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    zh = docs / "user-manual.md"
    zh.write_text("# 手册\n", encoding="utf-8")
    here = tmp_path / "backend" / "app" / "services" / "ai_assistant" / "manual_index.py"
    assert _resolve_manual("user-manual.en.md", here=here) == zh


def test_new_ai_assistant_chapter_is_retrievable_by_its_own_name():
    """手册新增 §23 后，问「AI 助手」必须把这一章排在第一。

    这不是为某一节定制：标题包含整句查询，语义上就是「这一节讲的就是你问的
    东西」，它必须压过「正文里顺带提了几十次」的语法总览。改打分规则前先看
    这个用例 —— 之前 template-syntax 靠 body.count("ai") 命中的英文单词噪声
    拿了 57 分，而 ai-assistant 只有 34 分排第 5，用户问助手却拿到语法章节。
    """
    assert search_manual("AI 助手", "zh-CN")[0].anchor == "ai-assistant"


def test_new_ai_assistant_subsection_is_retrievable():
    assert search_manual("个人 AI 配置", "zh-CN")[0].anchor == "ai-assistant-config"


def test_english_manual_titles_match_too():
    assert search_manual("AI assistant", "en")[0].anchor == "ai-assistant"


def test_many_distinct_tokens_stay_fast():
    """8000 字英文长文不能让检索卡住。

    `search_manual` 在 `run_assistant_turn` 里是同步调用，跑在事件循环上：
    修复前 4000 个不同 token 实测 16s，这段时间**所有用户**的接口一起卡死，
    连本请求的响应头都发不出去。用户粘一段英文长文提问就会踩到。
    """
    query = "a " * 4000
    start = time.perf_counter()
    search_manual(query, "zh-CN", 3)
    elapsed = time.perf_counter() - start
    assert elapsed < SLOW_LIMIT, f"检索耗时 {elapsed:.2f}s，长消息会占死事件循环"


def test_repeated_tokens_are_counted_once():
    """同一个词重复几千次不该成倍放大开销（去重后才谈得上上限）。"""
    query = "前置步骤 " * 2000
    start = time.perf_counter()
    hits = search_manual(query, "zh-CN", 3)
    elapsed = time.perf_counter() - start
    assert elapsed < SLOW_LIMIT, f"检索耗时 {elapsed:.2f}s，重复 token 未被去重"
    # 去重不能改变语义：重复问同一个词，结果应与问一次相同
    assert [h.anchor for h in hits] == [
        h.anchor for h in search_manual("前置步骤", "zh-CN", 3)
    ]


def test_different_topics_return_distinct_relevant_sections():
    """回归：不同领域问题必须命中各自对应章节，不再固定返回模板语法/AI 助手。"""
    cases = [
        ("帮我建一个接口变量", {"data-bank", "set-vars", "context"}),
        ("怎么设置登录限流", {"sign-in", "accounts"}),
        ("试一试怎么用", {"try-runner"}),
        ("怎么配匹配条件", {"match-conditions", "stub-conditions"}),
        ("怎么导入 OpenAPI 文档", {"port", "import", "cli-openapi", "cli-import"}),
        ("SSRF 白名单怎么配", {"safety", "http-outbound", "datasource-gate"}),
        ("审计日志能还原吗", {"audit", "call-vs-audit", "audit-restore"}),
        ("怎么配置数据源", {"datasource-personal-grants", "datasource-gate", "data-bank"}),
    ]
    top1_anchors: set[str] = set()
    for query, expected_anchors in cases:
        hits = search_manual(query, "zh-CN", 3)
        assert hits, f"查询 {query!r} 不应为空"
        assert hits[0].anchor in expected_anchors, (
            f"查询 {query!r} 应首中 {expected_anchors}，实际 {[h.anchor for h in hits]}"
        )
        assert hits[0].anchor != "template-syntax", (
            f"查询 {query!r} 不应被 47KB 的 template-syntax 抢占第一名"
        )
        top1_anchors.add(hits[0].anchor)
    assert len(top1_anchors) >= 7, f"8 个不同主题应映射到不同章节，实际仅 {top1_anchors}"


def test_generic_noise_queries_return_no_citations():
    """纯寒暄/确认/单泛词追问/纯标点不应强行弹出无关参考手册。"""
    for query in (
        "确认", "好的", "谢谢", "confirm", "还有哪些功能",
        "为什么不能执行", "10 个接口呢？", "???！！！...", "10 20 99",
    ):
        assert search_manual(query, "zh-CN", 3) == [], f"噪声问句 {query!r} 不应附带参考手册"


def test_low_df_single_terms_not_overfiltered():
    """回归 F2：低 DF 专词查询不得被置信门误杀。"""
    for query, loc in (
        ("限流", "zh-CN"),
        ("限流怎么配", "zh-CN"),
        ("regex", "zh-CN"),
        ("regex 怎么用", "zh-CN"),
        ("redis", "zh-CN"),
        ("redis 怎么配", "zh-CN"),
        ("X-Forwarded-For", "zh-CN"),
        ("yaml", "zh-CN"),
        ("csv", "zh-CN"),
        ("proxy", "zh-CN"),
        ("504", "zh-CN"),
        ("password", "en"),
        ("faker", "zh-CN"),
    ):
        hits = search_manual(query, loc, 3)
        assert hits, f"低频专词 ({query!r}, {loc}) 不得被误杀为空"


def test_cjk_words_not_split_by_single_chars_and_mixed_cjk_ascii():
    """回归 F3/F4：不按单字撕裂合法中文技术词，支持无空格中英混写与符号剥离。"""
    transfer = search_manual("怎么转让项目", "zh-CN", 3)
    assert transfer and transfer[0].anchor == "remove-transfer"

    for q in ("过滤", "过期", "个人配置", "有效", "存在"):
        assert search_manual(q, "zh-CN", 3), f"合法中文词 {q!r} 不得被切碎为空"

    openapi = search_manual("OpenAPI导入", "zh-CN", 3)
    assert openapi and openapi[0].anchor in {"port", "import", "cli-openapi", "cli-import"}
    cli = search_manual("CLI工具", "zh-CN", 3)
    assert cli and any(h.anchor.startswith("cli-") for h in cli)
    assert search_manual("{{request.body}}", "zh-CN", 3)
    assert search_manual("$faker", "zh-CN", 3)
    assert search_manual(".env", "zh-CN", 3)


def test_results_never_duplicate_parent_child_or_anchors():
    """父章与子节不同时出现，且同一次检索不返回重复 anchor（含「详细示例」）。"""
    from app.services.ai_assistant.manual_index import _index, _is_ancestor_or_descendant

    for locale, queries in (
        ("zh-CN", (
            "AI 助手",
            "个人 AI 配置",
            "全局变量和局部变量有什么区别",
            "前置步骤怎么配置",
            "怎么导入 OpenAPI 文档",
            "详细示例",
        )),
        ("en", ("AI assistant", "Detailed examples")),
    ):
        idx = _index(locale)
        assert idx is not None
        sec_to_pos = {id(sec): i for i, sec in enumerate(idx.sections)}
        for query in queries:
            hits = search_manual(query, locale, 3)
            anchors = [h.anchor for h in hits]
            assert len(anchors) == len(set(anchors)), f"重复 anchor：{anchors}"
            positions = [sec_to_pos[id(h)] for h in hits]
            for a_i in range(len(positions)):
                for b_i in range(a_i + 1, len(positions)):
                    assert not _is_ancestor_or_descendant(
                        idx.parent_idxs, positions[a_i], positions[b_i],
                    ), f"查询 {query!r} 同时返回了父子节：{anchors}"


def test_pathological_large_queries_stay_sub_100ms():
    """回归 F5：1MB 单 ASCII 词 / 1MB 无空格中文 / 64 不同 ASCII 词均无 CPU 放大。"""
    # 预热索引缓存后测查询耗时
    search_manual("AI 助手", "zh-CN", 3)
    distinct_64 = " ".join(f"word{i:02d}" for i in range(64))
    for label, payload in (
        ("64-distinct-ascii", distinct_64),
        ("1mb-single-ascii", "a" * 1_000_000),
        ("1mb-cjk", "接口变量模板" * 160_000),
    ):
        t0 = time.perf_counter()
        search_manual(payload, "zh-CN", 3)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.1, f"{label} 耗时 {elapsed:.3f}s，超过 100ms 上界"


def test_strip_slug_marker_matches_frontend_single_replace():
    """回归 F9：仅剥离首个 ASCII 括号标记，保留后续括号说明。"""
    from app.services.ai_assistant.manual_index import strip_slug_marker

    assert strip_slug_marker("7. 模板语法（template-syntax）") == "7. 模板语法"
    assert (
        strip_slug_marker("13.1 HTTP 出站（http-outbound）（模板 / 步骤）")
        == "13.1 HTTP 出站（模板 / 步骤）"
    )
    assert strip_slug_marker("22. 命令行（OpenAPI / CI）（cli-openapi）") == "22. 命令行（OpenAPI / CI）"


def test_long_parent_chapter_does_not_drown_specific_subsection(monkeypatch):
    """合成变异回归：40KB 父章含无关长子节时，查询目标小节必须直中该子节。"""
    from app.services.ai_assistant import manual_index as mi

    filler = "这是一段与目标无关的通用接口模板示例说明文字。\n" * 600
    md = (
        "## 1. 巨无霸总章（giant）\n总览。\n"
        f"### 1.1 巨型子表（giant-table）\n{filler}\n"
        "### 1.2 令牌轮换（token-rotation）\n"
        "令牌轮换用于在凭据泄露后立即吊销旧令牌并签发新令牌。\n"
        "## 2. 其他章节（other）\n无关内容。\n"
    )
    fake_idx = mi._build_index(md)
    monkeypatch.setattr(mi, "_index", lambda _locale: fake_idx)
    hits = search_manual("令牌轮换怎么吊销旧令牌", "zh-CN", 3)
    assert hits and hits[0].anchor == "token-rotation"


def test_english_diverse_topic_queries():
    """英文手册同样按主题精准命中，不被超长章节垄断。"""
    assert search_manual("how to use Try It", "en", 3)[0].anchor == "try-runner"
    assert search_manual("how to import OpenAPI", "en", 3)[0].anchor in {"port", "cli-import", "import"}
    assert search_manual("global variables vs interface variables", "en", 3)[0].anchor == "data-bank"
    assert search_manual("AI assistant", "en", 3)[0].anchor == "ai-assistant"
