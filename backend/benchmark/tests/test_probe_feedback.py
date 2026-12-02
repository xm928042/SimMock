"""探针级回喂话术的正确性（杠杆 B / 实验 2 的驱动件）。

发现（2026-10-15）：`build_probe_feedback` 里写的是
`exp = next((e for e in spec.get("expect") or []), {})` —— **永远取第一条 expect**，
不管实际失败的是哪一条。而绝大多数探针有多条断言，所以回喂给模型的**期望是错的**。

这很可能就是之前「探针回喂只救回 1 条」的真正原因：模型不是不肯改，
是被喂了错误的对照表。修法：用断言记录里的 `index` 去取对应的 spec。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_template  # noqa: E402
from benchmark.repair_loop import build_probe_feedback  # noqa: E402


def _case(expects, template_probe_expect=None):
    return {"id": "t", "tier": "simple", "surface": "template", "mode": "json",
            "intent": "测试用例",
            "probes": [{"name": "p", "context": {"method": "GET", "path": "/x"},
                        "expect": expects}]}


def test_feedback_points_at_the_assert_that_actually_failed():
    """第 2 条断言失败时，回喂必须说第 2 条，不能说第 1 条。"""
    case = _case([{"path": "$.a", "op": "eq", "value": 1},
                  {"path": "$.b", "op": "eq", "value": 2}])
    v = judge_template('{"a": 1, "b": 99}', case)
    assert v["attribution"] == "assert_fail:p#1:eq"

    fb = build_probe_feedback(case, v)

    assert "$.b" in fb, f"应该指向真正失败的 $.b：\n{fb}"
    assert "$.a" not in fb.split("跨探针")[0], f"不该提没失败的 $.a：\n{fb}"


def test_feedback_describes_all_items_instead_of_printing_none():
    """新 op 没有 value 字段——原先会打印出 `None`，模型无从下手。"""
    case = _case([{"path": "$.items", "op": "all_items", "sub_path": "name",
                   "inner": {"op": "regex", "value": "[\\u4e00-\\u9fa5]"}}])
    v = judge_template('{"items": [{"name": "张三"}, {"name": "x"}]}', case)
    assert v["semantic_ok"] is False

    fb = build_probe_feedback(case, v)

    assert "None" not in fb, f"不该出现 None：\n{fb}"
    assert "items" in fb and "name" in fb, fb
    assert "每个" in fb or "全部" in fb, f"应说明是「每个元素」：\n{fb}"


def test_feedback_describes_distinct_items():
    case = _case([{"path": "$.orders", "op": "distinct_items", "sub_path": "order_id"}])
    v = judge_template('{"orders": [{"order_id": "a"}, {"order_id": "a"}]}', case)
    assert v["semantic_ok"] is False

    fb = build_probe_feedback(case, v)

    assert "None" not in fb, fb
    assert "order_id" in fb and ("不同" in fb or "两两" in fb), fb


def test_feedback_describes_keys_subset():
    case = _case([{"path": "$", "op": "keys_subset", "value": ["a", "b"]}])
    v = judge_template('{"a": 1, "b": 2, "trace_id": "x"}', case)
    assert v["semantic_ok"] is False

    fb = build_probe_feedback(case, v)

    assert "trace_id" in fb or "多出" in fb, fb
    assert "None" not in fb, fb
