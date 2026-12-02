"""Router 硬门：四分类必须确定性，且不得把写意图判成 answer-only。"""

from __future__ import annotations

import pytest

from app.services.ai_assistant.v2.router import classify_intent


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("这个接口是干什么的", "answer"),
        ("帮我新建一个接口", "write"),
        ("生成一个返回用户名的模板", "generate"),
        ("跑一下这个接口", "execute"),
        # 2026-11-19 回归：这两条是真实计划请求，曾被 answer 门吞掉
        # （test_ai_assistant_v2_plan_bypass 的守卫用例转红）。
        ("把 999 号接口改名为 renamed", "write"),
        ("在示例 424242 上加一个模板", "write"),
    ],
)
def test_classify_intent_four_way(message, expected):
    decision = classify_intent(message=message)
    assert decision.kind == expected


@pytest.mark.parametrize("text", [
    "接口 553 的调用方式怎么写？",
    "接口 599 何时创建？",
    "先别删接口 553，我只是问问能否调用",
    "最近删除的接口 553 有哪些？",
    "如何删除接口 553？",
    "能不能先告诉我删除变量 499 有什么风险？",
    "可不可以解释一下移除接口 #400 的先决条件？",
])
def test_read_context_does_not_promote_mentioned_actions(text):
    decision = classify_intent(message=text)
    assert decision.kind == "answer", decision
    assert decision.matched_rule == "read_question", decision


@pytest.mark.parametrize(("text", "kind"), [
    ("能不能帮我删掉接口 550？", "write"),
    ("能否试一下 GET 接口 553？", "execute"),
    ("删除接口 553，然后查最近 500 错误日志", "write"),
    ("先别删除接口 553；请把接口 554 改名为 billing", "write"),
    ("别删除接口 401；麻烦你将接口 499 移除，可以吗？", "write"),
    ("可否帮我删了接口 499？", "write"),
    ("可否帮我删了接口 499，然后列出昨天的调用日志？", "write"),
    ("请调用接口 553", "execute"),
])
def test_positive_requests_survive_politeness_and_other_negated_clauses(text, kind):
    assert classify_intent(message=text).kind == kind


def test_no_evidence_default_answer_is_not_a_short_circuit_signal():
    """无意图证据只表示「分类上是 answer」，调用方必须仍走规划器。"""

    decision = classify_intent(message="你好")
    assert decision.kind == "answer"
    assert decision.reason == "no_write_evidence"
    assert decision.matched_rule == "default_answer"


def test_read_question_needs_no_page_target():
    """读问句靠问句标记判定，不依赖页面目标（旧规则只在有目标时才 answer）。"""

    decision = classify_intent(message="这个接口是干什么的")
    assert decision.kind == "answer"
    assert decision.matched_rule == "read_question"


def test_vague_tweak_without_target_is_typed_ambiguous():
    decision = classify_intent(message="用不用改一下？")
    assert decision.kind == "answer"
    assert decision.reason == "write_intent_ambiguous"
    assert decision.matched_rule == "ambiguous_write"


def test_write_evidence_beats_question_marker():
    """硬门：带写证据时，问句形式也必须进 write，不得 answer-only。"""

    decision = classify_intent(message="能不能帮我新建一个接口？")
    assert decision.kind == "write"
    assert decision.matched_rule == "write_verb"


def test_read_question_with_page_target_stays_answer():
    page_context = {
        "page_state": {"page_kind": "api_detail", "api_id": 42},
    }
    decision = classify_intent(
        message="这个接口是干什么的", page_context=page_context
    )
    assert decision.kind == "answer"


def test_vague_tweak_with_page_target_becomes_write():
    page_context = {
        "page_state": {"page_kind": "api_detail", "api_id": 42},
    }
    decision = classify_intent(message="把它改一下", page_context=page_context)
    assert decision.kind == "write"


def test_generate_requires_an_artifact_noun():
    """生成资源本身是写操作；只有生成草稿类产物才是 generate。"""

    assert classify_intent(message="生成一个接口").kind == "write"
    assert classify_intent(message="生成一个返回用户名的模板").kind == "generate"


def test_classification_is_deterministic():
    results = {
        classify_intent(message="用不用改一下？").kind
        for _ in range(100)
    }
    assert results == {"answer"}
    assert all(
        classify_intent(message="帮我新建一个接口").reason == "write_verb:新建"
        for _ in range(100)
    )


@pytest.mark.parametrize("text", [
    "查过去两小时调用失败的接口",
    "帮我统计接口调用失败次数",
    "排查过去两小时调用失败的接口",
    "能否帮我看一下上周调用失败最多的接口？",
])
def test_log_call_noun_is_not_an_execution_request(text):
    assert classify_intent(message=text).kind == "answer"


@pytest.mark.parametrize("value", ["风险核查", "如何兼容", "有什么风险", "请勿删除", "什么时候"])
@pytest.mark.parametrize(("left", "right"), [("「", "」"), ("“", "”"), ('"', '"')])
def test_quoted_field_value_is_not_question_or_negation_context(value, left, right):
    text = f"把接口201改名为{left}{value}{right}，可以吗？"
    assert classify_intent(message=text).kind == "write"


@pytest.mark.parametrize("text", [
    "我还没删除接口499", "我没有删除接口499", "我尚未删除接口499",
])
def test_not_yet_statement_is_not_action_evidence(text):
    # 仅钉住非动作证据，不把无问号陈述强改成 read_question / HTTP 无任务合同。
    assert classify_intent(message=text).kind == "answer"
