"""探针级回喂的单测（不调 LLM）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.repair_loop import build_probe_feedback


def _case():
    return {"id": "t", "probes": [
        {"name": "vip", "context": {"headers": {"X-Vip": "true"}},
         "expect": [{"path": "$.tier", "op": "eq", "value": "vip"}]},
        {"name": "plain", "context": {"headers": {"X-Vip": "false"}},
         "expect": [{"path": "$.tier", "op": "eq", "value": "normal"}]},
    ]}


def _verdict():
    return {"probes": [
        {"name": "vip", "render_ok": True, "asserts": [{"ok": True, "detail": ""}]},
        {"name": "plain", "render_ok": True,
         "asserts": [{"ok": False, "detail": "期望 'normal'，实际 'vip'"}]},
    ]}


def test_feedback_points_at_the_failing_probe_only():
    fb = build_probe_feedback(_case(), _verdict())
    assert "plain" in fb, "必须点名失败的探针"
    assert "vip" not in fb.split("### 请求上下文")[1].split("\n")[0], "通过的探针不该出现在反馈里"
    assert "期望 'normal'，实际 'vip'" in fb, "必须带期望 vs 实际"


def test_feedback_includes_probe_context():
    """模型需要知道「在什么请求下」错了——上下文必须带上。"""
    fb = build_probe_feedback(_case(), _verdict())
    assert "X-Vip" in fb


def test_feedback_mentions_cross_probe_requirement():
    c = _case()
    c["cross_probes"] = [{"op": "distinct", "probes": ["vip", "plain"], "path": "$.tier"}]
    fb = build_probe_feedback(c, _verdict())
    assert "必须不同" in fb


def test_feedback_instructs_requirement_not_renderability():
    """关键：要明确告诉模型「不是让它能渲染，而是让它满足需求」。

    因为 assist() 的自我校验只看 lint+渲染，看不见断言——
    这正是回喂对 assert_fail 无效的根因。
    """
    fb = build_probe_feedback(_case(), _verdict())
    assert "能渲染" in fb and "不符合需求" in fb
    assert "满足上述期望" in fb
