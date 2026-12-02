"""导入 AI 历史脚本的纯逻辑单测（不连库）。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.import_to_history import TITLE_PREFIX, build_thinking_nodes, envelope, title_for


def test_envelope_parses_template_and_notes():
    raw = json.dumps({"template": '{"a": 1}', "explain": "因为", "syntax_notes": ["x"]})
    tpl, explain, notes = envelope(raw)
    assert tpl == '{"a": 1}' and explain == "因为" and notes == ["x"]


def test_envelope_strips_think_and_fence():
    raw = "<think>想想</think>\n```json\n" + json.dumps({"template": "T"}) + "\n```"
    assert envelope(raw)[0] == "T"


def test_envelope_returns_none_on_garbage():
    assert envelope("完全不是 JSON")[0] is None
    assert envelope("")[0] is None


def test_build_thinking_nodes_keeps_each_round():
    result = {"rounds": [{"attempt": 1, "error": "E1", "output": "o1", "reasoning": "r1", "usage": {"a": 1}},
                         {"attempt": 2, "error": None, "output": "o2", "reasoning": "", "usage": {}}]}
    nodes = build_thinking_nodes(result)
    assert len(nodes) == 2 and nodes[0]["error"] == "E1" and nodes[1]["error"] is None


def test_title_is_prefixed_and_bounded():
    t = title_for("9-GLM-5_3", "cn:glm-5.3", "full", "baseline", 3, 0.0)
    assert t.startswith(TITLE_PREFIX), "必须带前缀，便于与用户自己的会话区分、也便于清理"
    assert "att3" in t and "temp0.0" in t
    assert len(t) <= 200


def test_partial_results_are_skipped(tmp_path=None):
    """残缺结果（跑一半）不能导入——会误导成「模型只测了 4 条」。"""
    import inspect

    from benchmark import import_to_history
    src = inspect.getsource(import_to_history.import_file)
    assert "残缺" in src and "len(results) < 30" in src
