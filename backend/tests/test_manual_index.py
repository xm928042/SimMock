"""手册分节索引与关键词检索。"""
from __future__ import annotations

from app.services.ai_assistant.manual_index import (
    manual_path, parse_sections, search_manual,
)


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
