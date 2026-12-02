"""Router 否定句：被否定的写/执行动词不得把请求提升为 write/execute。

判错方向只能是「交给规划器」（matched_rule=default_answer），不能吞请求。
"""

from __future__ import annotations

import pytest

from app.services.ai_assistant.v2.router import classify_intent


@pytest.mark.parametrize(
    "message",
    [
        "不要删除这个接口",
        "别新建项目，先看看有哪些",
        "千万别删除",
        "先不要运行",
        "don't delete it",
        "don’t delete it",
        "cannot delete this api",
        "do not create a project",
    ],
)
def test_negated_write_is_not_promoted(message):
    decision = classify_intent(message=message)
    assert decision.kind == "answer"
    assert decision.reason == "write_negated"
    # 不短路规划器：与无证据问答同一语义
    assert decision.matched_rule == "default_answer"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("不要删除A，把B删除", "write"),            # 逗号切断否定作用域
        ("别忘了新建一个接口", "write"),            # 提醒不是否定
        ("不需要新建项目，直接在现有项目里添加接口", "write"),
        ("please delete it", "write"),
        ("帮我新建一个接口", "write"),
        ("跑一下这个接口", "execute"),
    ],
)
def test_affirmed_verbs_still_win(message, expected):
    assert classify_intent(message=message).kind == expected


def test_negation_is_deterministic():
    first = classify_intent(message="不要删除这个接口")
    assert all(classify_intent(message="不要删除这个接口") == first for _ in range(100))
