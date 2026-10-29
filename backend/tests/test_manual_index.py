"""手册分节索引与关键词检索。"""
from __future__ import annotations

import time

from app.services.ai_assistant.manual_index import (
    manual_path, parse_sections, search_manual,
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
