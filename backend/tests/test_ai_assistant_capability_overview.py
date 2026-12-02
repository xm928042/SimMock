"""AI 助手「你能做什么」的能力总览（确定性回答）。

截图缺陷：能力问题落到 manual_answer，由模型按手册 23.1 生成，开头写
「依据 23.1 能做什么」，并把检索到的 7 / 23.1 / 9.0 全部塞进参考手册 chip。
用户要的是从头开始的能力介绍，不是手册引用。

钉三件事：
- 「你能做什么」是独立意图，不再落到手册兜底；
- 回答是两段式：查与解释（手册 23.1 的唯一真源）+ 执行写操作（权限快照）；
- 生成路径不碰模型、不写 citations。
"""
from pathlib import Path

import pytest

from app.services.ai_assistant import runner as runner_mod
from app.services.ai_assistant.capabilities import (
    plan_capability, plan_capability_with_page,
)
from app.services.ai_assistant.manual_index import section_by_anchor
from app.services.ai_assistant.permissions import (
    UserAIPermissions, action_for_capability,
)
from app.services.ai_assistant.runner import _capability_overview_answer


ALL_OPEN = UserAIPermissions(True, True, True, True)
ALL_CLOSED = UserAIPermissions(False, False, False, False)
ZH_SECTION = section_by_anchor("ai-assistant-capability", "zh-CN")
EN_SECTION = section_by_anchor("ai-assistant-capability", "en-US")


@pytest.mark.parametrize("text", [
    "你能做什么",
    "你可以做什么？",
    "你能帮我做什么",
    "你有什么能力",
    "你会些什么",
    "你能为我做什么",
    "你都有什么功能",
    "你有哪些功能",
    "你能干嘛",
    "你擅长什么",
    "What can you do?",
    "what can you help me with",
    "What are your capabilities?",
    "What can you do for me?",
    "How can you help me?",
    "What are you capable of?",
    "Can you tell me what you can do?",
    "I want to know what you can do",
])
def test_capability_question_routes_to_overview(text):
    assert plan_capability(text).capability == "capability_overview"


@pytest.mark.parametrize("text", [
    "你好，你能做什么",
    "你能做什么，谢谢",
])
def test_capability_overview_allows_filler_clauses(text):
    """寒暄/道谢不是第二个意图，不能把能力总览挤掉。"""
    assert plan_capability(text).capability == "capability_overview"


@pytest.mark.parametrize("text,expected", [
    ("你能做什么，这个接口怎么配", "manual_answer"),
    ("你能做什么，打开审计", "navigate"),
    ("你可以做什么，有哪些项目", "query_projects"),
    ("你会些什么，顺便看看我的接口", "query_apis"),
])
def test_compound_question_keeps_the_specific_intent(text, expected):
    """同一句里的真实请求优先：能力总览不得吞掉后半句。

    审计 P1-3 的形态是「你能做什么，帮我修改这个模板」被总览吞掉；
    这里用读意图的四种落点钉住「让位」本身。
    """
    assert plan_capability(text).capability == expected


def test_compound_question_does_not_swallow_page_edit():
    plan = plan_capability_with_page(
        "你能做什么，再丰富一点",
        {"project_id": 1, "api_id": 7},
        page_state={
            "page_kind": "example_editor", "project_id": 1, "api_id": 7,
        },
    )
    assert plan.capability == "generate_template"


def test_compound_question_does_not_swallow_template_generation():
    plan = plan_capability_with_page(
        "你能做什么，帮我生成一个模板",
        {"project_id": 1, "api_id": 7},
    )
    assert plan.capability == "generate_template"


@pytest.mark.parametrize("text", [
    "你能做什么样的接口",
    "你能做什么项目",
    "我不想知道你能做什么",
    "别问我你能做什么",
    "这个错误信息说「你能做什么」",
])
def test_capability_mention_is_not_always_an_overview(text):
    """句中出现能力问法 ≠ 用户在问助手本身。"""
    assert plan_capability(text).capability != "capability_overview"


@pytest.mark.parametrize("text", [
    "你能帮我修改模板吗",
    "你能删除这个接口吗",
    "你会配置前置步骤吗",
    "这个接口能做什么",
    "what can you do with this api",
    # 同一句里还有明确写操作时，真实请求优先于自我介绍。
    "你能做什么，帮我创建一个项目",
])
def test_specific_questions_are_not_overview(text):
    assert plan_capability(text).capability != "capability_overview"


def test_capability_overview_is_read_only():
    """能力总览不经过任何操作权限门：它是读意图，权限段只解释状态。"""
    assert action_for_capability("capability_overview") is None


def test_manual_section_lookup_is_the_single_source():
    assert ZH_SECTION is not None, "中文手册应存在 23.1 能力小节"
    assert "手册问答" in ZH_SECTION.body
    assert EN_SECTION is not None, "英文手册应存在 23.1 能力小节"
    assert "Manual Q&A" in EN_SECTION.body


def test_zh_answer_is_two_sections_without_manual_reference():
    answer = _capability_overview_answer(ZH_SECTION, ALL_OPEN, locale="zh-CN")
    assert answer.startswith("### 我可以帮你做这些事")
    assert "#### 查与解释" in answer
    assert ZH_SECTION.body in answer
    assert "#### 执行写操作" in answer
    assert "**已开启**：新增数据 · 修改数据 · 删除数据 · 数据源查询" in answer
    assert "确认后才执行" in answer
    # 用户不想要「依据 23.1」的手册引用感，也不该出现无关章节号。
    assert "依据" not in answer
    assert "23.1" not in answer


def test_partial_permissions_split_enabled_and_disabled():
    perms = UserAIPermissions(True, False, False, True)
    answer = _capability_overview_answer(ZH_SECTION, perms, locale="zh-CN")
    assert "**已开启**：新增数据 · 数据源查询" in answer
    assert "**未开启**：修改数据、删除数据" in answer
    assert "开启方式" in answer
    # 入口真实形状：面板头部两根滑杆，不是齿轮（2026-11-17 用户实测）。
    assert "AI 助手面板右上角的「操作权限」（滑杆图标）" in answer
    assert "齿轮" not in answer


def test_english_enable_hint_names_the_real_ui_entry():
    perms = UserAIPermissions(True, False, False, True)
    answer = _capability_overview_answer(EN_SECTION, perms, locale="en-US")
    assert (
        '- **To enable**: open the "Operation permissions" button (sliders icon)'
        in answer
    )
    assert "gear" not in answer.lower()


def test_all_closed_never_promises_execution():
    answer = _capability_overview_answer(ZH_SECTION, ALL_CLOSED, locale="zh-CN")
    assert "所有写操作权限均未开启" in answer
    assert "我只给人工步骤" in answer
    assert "确认后才执行" not in answer
    assert "开启方式" in answer


def test_english_answer_uses_english_copy_and_labels():
    answer = _capability_overview_answer(EN_SECTION, ALL_OPEN, locale="en-US")
    assert answer.startswith("### What I can help with")
    assert "#### Look things up and explain" in answer
    assert EN_SECTION.body in answer
    assert "#### Write operations" in answer
    # ACTION_LABELS_EN 与操作权限面板英文文案逐字一致（2026-11-17 审计 P2-2）。
    assert "**Enabled**: Create data, Update data, Delete data, Data source query" in answer
    assert "confirm" in answer
    assert "确认" not in answer


def test_overview_branch_skips_llm_and_citations():
    source = Path(runner_mod.__file__).read_text(encoding="utf-8")
    start = source.index('if plan.capability == "capability_overview":')
    end = source.index("sections = []", start)
    branch = source[start:end]
    assert "_capability_overview_answer(" in branch
    # 固定锚点：退回关键词检索会把 7 / 23.1 / 9.0 等无关小节重新带回来。
    assert '"ai-assistant-capability"' in branch
    assert "_manual_sections(" not in branch
    assert 'meta={"capability_overview": True}' in branch
    assert "return AssistantTurn(" in branch
    assert "resolve_ai_settings" not in branch
    assert "_call_llm" not in branch
    assert "turn.citations" not in branch
