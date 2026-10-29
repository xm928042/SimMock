"""prompt.build_messages 的分节截断质量（Task 1 实测发现的 P1 缺陷）。

缺陷形态：SECTION_BODY_LIMIT 只砍每节**开头** 1200 字。检索命中了正确的节
（如第 7 节模板语法，47K 字），但答案（「前置步骤在响应模板编辑器的
『前置步骤』页签配置」）位于节深处——被截掉后模型如实回答「手册没写」。
用户拿到的是错误结论，不是截断提示。

安全边界（subagent 审计前置自检）：``_phrase_anchor`` 的最坏查询（4000 字、
与正文零匹配）曾实测 10s CPU——助手请求走线程池，几条并发就能占满池子，
这是 DoS 面。窗口函数必须有确定的复杂度上界。
"""
import time

from app.services.ai_assistant.manual_index import search_manual
from app.services.ai_assistant.prompt import build_messages, _phrase_anchor


def test_manual_window_targets_query_relevant_part():
    """检索命中长节时，正文窗口应包含与查询词相关的段落，而非恒取开头。"""
    sections = search_manual("前置步骤怎么配置", "zh-CN", 3)
    assert sections, "检索应命中模板语法等节"
    target = next(s for s in sections if s.anchor == "template-syntax")
    assert "前置步骤" in target.body[1200:], "前提：答案在节的开头 1200 字之外"

    msgs = build_messages(
        message="前置步骤怎么配置？",
        locale="zh-CN",
        context=None,
        sections=sections,
        query_result=None,
    )
    content = msgs[-1]["content"]
    assert "页签配置" in content, (
        "答案句应进入提示词，否则模型只能答「手册没写」"
    )


def test_manual_window_prefers_explanation_over_passing_mention():
    """「提及」与「说明」的区分：说明区短语密度高，优先选说明区。

    第 7 节里「前置步骤」出现 9 次：12419 处只是「须先配前置步骤」的顺带
    一提（该窗口内仅 1 次），29341 附近的配置说明窗口内出现 6 次。纯
    token 覆盖区分不开两者（都 5 分），必须按片段出现次数优先。
    """
    sections = search_manual("前置步骤怎么配置", "zh-CN", 3)
    msgs = build_messages(
        message="前置步骤怎么配置？",
        locale="zh-CN",
        context=None,
        sections=sections,
        query_result=None,
    )
    content = msgs[-1]["content"]
    # 配置说明段的核心句「前置步骤」页签配置 + 按顺序执行必须进入提示词
    for marker in ("页签配置", "按顺序执行"):
        assert marker in content, f"说明区标志句「{marker}」应进入提示词"


def test_phrase_anchor_has_bounded_cost_on_worst_query():
    """最坏查询（上限长度、正文零匹配）必须有复杂度上界，不许 10s 空转。

    助手请求在线程池里跑窗口函数：一条 4000 字无匹配查询曾实测占住工人
    10s——并发几条就把池占满，后续所有请求排队。上界定为 1s（含余量）。
    """
    query = "不存在词" * 570  # ~3990 字，查询内部片段彼此不重复出现在正文
    body = "甲" * 47000  # 与查询零匹配的正文（同 SECTION_BODY_LIMIT 场景规模）
    t0 = time.perf_counter()
    _phrase_anchor(body, query, 1200)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"最坏查询耗时 {elapsed:.2f}s，超出 1s 上界（DoS 面）"


def test_manual_window_keeps_short_sections_intact():
    """短节（不超过窗口上限）整节保留，不受窗口选择影响。"""
    sections = search_manual("数据银行", "zh-CN", 3)
    short = next((s for s in sections if len(s.body) <= 1200), None)
    msgs = build_messages(
        message="数据银行是什么",
        locale="zh-CN",
        context=None,
        sections=[short] if short else sections[:1],
        query_result=None,
    )
    content = msgs[-1]["content"]
    assert content.count("MANUAL SECTION") == 1
    if short:
        assert short.body in content
