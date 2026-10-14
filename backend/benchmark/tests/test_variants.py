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
    # names：去掉参数，只留函数名（407 个名字本身就长，省约 40%）
    assert len(names) < len(full) * 0.75, f"names 档应显著缩短：{len(names)} vs {len(full)}"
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
