"""模板级结构断言（审计 A1 根因 4 的最后一环）。

intent 明说「用 $switch 写一下」——这是**行为判定原理上看不见**的要求：
`$if` 链能产生完全相同的输出。只能对**模板文本**做结构断言。

刻意保持极简（只支持字面包含/不包含）：模板结构断言极易写成「形状守卫」，
能不用就不用，只在 intent 明写了指令名时才用。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import check_template_assert  # noqa: E402


def test_template_contains_passes_when_present():
    ok, _ = check_template_assert('{"$switch": []}', {"op": "template_contains", "value": "$switch"})
    assert ok is True


def test_template_contains_fails_when_absent():
    ok, detail = check_template_assert('{"$if": "x", "$then": {}}',
                                       {"op": "template_contains", "value": "$switch"})
    assert ok is False
    assert "$switch" in detail


def test_template_absent():
    assert check_template_assert('{"a": 1}', {"op": "template_absent", "value": "$set"})[0] is True
    assert check_template_assert('{"$set": {}}', {"op": "template_absent", "value": "$set"})[0] is False


def test_empty_value_is_a_config_error_not_a_pass():
    """空串 `in` 任何字符串都成立——会让断言永真（最阴的一类假信号）。"""
    ok, detail = check_template_assert("anything", {"op": "template_contains", "value": ""})
    assert ok is False
    assert "配置错误" in detail


def test_unknown_op_raises():
    import pytest
    with pytest.raises(ValueError):
        check_template_assert("x", {"op": "template_regex", "value": "x"})


def test_judge_template_enforces_case_level_template_asserts():
    """judge_template 必须真的执行 case 级 template_asserts。"""
    from benchmark.judge import judge_template

    case = {"id": "t1", "tier": "simple", "mode": "json",
            "intent": "用 $switch 分档",
            "template_asserts": [{"op": "template_contains", "value": "$switch"}],
            "probes": [{"name": "p", "context": {}, "expect": [{"path": "$.a", "op": "eq", "value": 1}]}]}

    v_if = judge_template('{"$if": "true", "$then": {"a": 1}}', case)
    assert v_if["semantic_ok"] is False
    assert v_if["attribution"].startswith("template_assert_fail"), v_if["attribution"]

    v_sw = judge_template('{"$switch": [{"$if": "true", "$then": {"a": 1}}]}', case)
    assert v_sw["semantic_ok"] is True, v_sw["attribution"]


def test_cases_without_template_asserts_are_unaffected():
    from benchmark.judge import judge_template

    case = {"id": "t2", "tier": "simple", "mode": "json", "intent": "x",
            "probes": [{"name": "p", "context": {}, "expect": [{"path": "$.a", "op": "eq", "value": 1}]}]}
    assert judge_template('{"a": 1}', case)["semantic_ok"] is True
