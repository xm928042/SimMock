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
from app.services.ai_assistant.prompt import (
    _section_window,
    build_messages,
    _phrase_anchor,
)


def test_manual_window_targets_query_relevant_part():
    """检索命中长节时，正文窗口应包含与查询词相关的段落，而非恒取开头。"""
    sections = search_manual("前置步骤怎么配置", "zh-CN", 3)
    assert sections, "检索应命中含前置步骤说明的长节"
    target = next(
        (s for s in sections if len(s.body) > 1200 and "前置步骤" in s.body[1200:]),
        None,
    )
    assert target is not None, "前提：命中长节且答案在节的开头 1200 字之外"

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


# ---------------------------------------------------------------------------
# 审计修复（C1 / I1 / I2）：build_messages 与窗口函数的资源上界 + 大小写口径
# ---------------------------------------------------------------------------


def test_build_messages_bounded_on_huge_message():
    """C1：1MB message 不得拖垮 build_messages（事件循环里同步调用）。

    _section_window 的 query 来自完整 message（runner 未截断就传入），
    _tokens/_sliding_best 在 1MB 查询上的分词与滑窗打分是线性 × 常数放大，
    实测在协程里同步跑会卡事件循环。修法：build_messages 入口把 message
    截到 MESSAGE_LIMIT 再进入窗口打分（与 blocks 尾部的用户消息同口径）。
    """
    huge = ("甲乙丙丁" * 250_000) + " 前置步骤怎么配置"  # ~1MB
    sections = search_manual("前置步骤", "zh-CN", 3)
    t0 = time.perf_counter()
    msgs = build_messages(
        message=huge, locale="zh-CN", context=None,
        sections=sections, query_result=None,
    )
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5, f"1MB message 下 build_messages 耗时 {elapsed:.2f}s"
    content = msgs[-1]["content"]
    assert "前置步骤怎么配置" in content, "截断保留查询尾部（有效部分）"
    assert len(content) < 30_000, "整体内容必须有上界"


def test_section_window_alignment_distance_bounded():
    """I1：段首对齐不得把锚点移出窗口（对齐距离无界 = 窗口失效）。

    缺陷形态：锚点在段中间时 rfind 到段首可能退回很远（长段落无换行时
    aligned=0），窗口完全丢失锚点上下文。对齐距离必须有界（< limit//3）。
    """
    # 锚点「目标词」出现在第 9000 字处；其前 9000 字是无换行的长段
    body = "无关铺垫" * 2250 + "\n含目标词的行\n" + "其他" * 500
    win = _section_window(body, "目标词", 1200)
    assert "目标词" in win, "对齐后窗口仍须包含锚点"
    # 反向：锚点前是无换行超长段，对齐应受距离约束而非一路退回段首/0
    body2 = "无关铺垫" * 3000 + "目标词\n尾部"
    win2 = _section_window(body2, "目标词", 1200)
    assert "目标词" in win2


def test_section_window_case_insensitive_anchor():
    """I2：英文锚点大小写折叠（与 search_manual 口径一致）。

    查询「PreSteps」、正文「presteps 配置」：片段锚大小写敏感时零匹配，
    退化到滑窗（弱信号）。锚匹配应 IGNORECASE。
    """
    body = "intro\n" + "x" * 3000 + "\npresteps 配置：在编辑器页签里按顺序执行。\n" + "x" * 3000
    win = _section_window(body, "PreSteps", 1200)
    assert "页签里按顺序执行" in win, "大小写折叠后应命中配置段"
