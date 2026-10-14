"""判定层单测（零 token、无 DB）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_case, render_probe


def _case(probes):
    return {"id": "t-01", "tier": "nested", "mode": "json", "probes": probes}


def test_render_probe_ok():
    ok, out, err = render_probe(
        '{"v": "${request.json.x}"}', "json",
        {"method": "POST", "path": "/", "body": {"x": 1}}, None,
    )
    assert ok is True and err is None
    assert out == {"v": 1}


def test_render_probe_reports_error():
    ok, out, err = render_probe("{not json", "json", {"method": "GET", "path": "/"}, None)
    assert ok is False and err


def test_judge_all_probes_pass():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
        {"name": "b", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
    ])
    r = judge_case('{"v": 1}', case)
    assert r["render_ok"] is True and r["semantic_ok"] is True
    assert r["attribution"] == "ok"


def test_judge_assert_fail_attribution():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 2}]},
    ])
    r = judge_case('{"v": 1}', case)
    assert r["render_ok"] is True and r["semantic_ok"] is False
    assert r["attribution"] == "assert_fail:a#0:eq"


def test_judge_render_fail_short_circuits():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"},
         "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
    ])
    r = judge_case("{broken", case)
    assert r["render_ok"] is False and r["semantic_ok"] is False
    assert r["attribution"].startswith("render_fail:")


def test_judge_cross_probe_distinct():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/a"}, "expect": []},
        {"name": "b", "context": {"method": "GET", "path": "/b"}, "expect": []},
    ])
    case["cross_probes"] = [{"op": "distinct", "probes": ["a", "b"], "path": "$.v"}]
    # 模板对两个探针产出相同值 → distinct 失败
    r = judge_case('{"v": 1}', case)
    assert r["semantic_ok"] is False
    assert r["attribution"].startswith("cross_fail:")


def test_judge_semantic_ok_when_probes_differ():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/a"}, "expect": []},
        {"name": "b", "context": {"method": "GET", "path": "/b"}, "expect": []},
    ])
    case["cross_probes"] = [{"op": "distinct", "probes": ["a", "b"], "path": "$.v"}]
    tpl = '{"v": "${request.path}"}'
    r = judge_case(tpl, case)
    assert r["semantic_ok"] is True


def test_judge_probe_context_actually_used():
    """同一模板在不同探针上下文下必须产出不同结果——否则探针机制是摆设。"""
    case = _case([
        {"name": "vip", "context": {"method": "GET", "path": "/", "headers": {"X-Vip": "true"}},
         "expect": [{"path": "$.tier", "op": "eq", "value": "vip"}]},
        {"name": "plain", "context": {"method": "GET", "path": "/", "headers": {"X-Vip": "false"}},
         "expect": [{"path": "$.tier", "op": "eq", "value": "normal"}]},
    ])
    tpl = ('{"$if": "request.headers[\'X-Vip\'] == \'true\'", '
           '"$then": {"tier": "vip"}, "$else": {"tier": "normal"}}')
    r = judge_case(tpl, case)
    assert r["semantic_ok"] is True, r["attribution"]
    # 忽略头部的模板必须在 plain 探针上挂掉
    r2 = judge_case('{"tier": "vip"}', case)
    assert r2["semantic_ok"] is False
    assert r2["attribution"] == "assert_fail:plain#0:eq"
