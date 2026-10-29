"""助手提示词组装（设计 §8.3）。

上下文只作文本，永不执行；长度在进入提示词前截断，避免一条超长消息把
整个请求打挂。检索到的手册小节按「标题 + 正文」原样给模型整理。
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.services.ai_assistant.manual_index import ManualSection

MESSAGE_LIMIT = 4000
SECTION_BODY_LIMIT = 1200
CONTEXT_LIMIT = 8000
USER_CONTENT_LIMIT = 12000
# 单条历史消息的正文上限。总量由 runner 的字符预算控制，这里再截一次是
# 防「一轮超长回答独占全部预算」，把后面的往来挤掉。
HISTORY_ITEM_LIMIT = 1500

_SYSTEM_ZH = (
    "你是 MockPlatfrom 的站内助手。回答规则：\n"
    "1. 只用给你的手册小节与查询结果作答，不要编造手册里没有的功能；\n"
    "2. 用简体中文，先给结论再给步骤；\n"
    "3. 提到手册小节时保留小节标题，前端会渲染成可点击的锚点；\n"
    "4. 查询结果只做摘要与归类，不要臆造不存在的项目或接口；\n"
    "5. 你只能回答与解释，不能直接改数据。"
)

_SYSTEM_EN = (
    "You are the in-app assistant for MockPlatfrom. Rules:\n"
    "1. Answer only from the manual excerpts and query results given to you; "
    "never invent features the manual does not describe;\n"
    "2. Reply in English; lead with the conclusion, then the steps;\n"
    "3. Keep manual section titles verbatim — the UI renders them as anchors;\n"
    "4. Summarise query results only; never invent projects or APIs;\n"
    "5. You explain only; you cannot change data."
)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit]


def _section_window(body: str, query: str, limit: int) -> str:
    """在长节里选与查询最相关的窗口，而不是恒取开头。

    砍头截断的缺陷形态（Task 1 三模型实测）：「前置步骤怎么配置」检索命中
    第 7 节（47K 字），但答案在节深处——开头 1200 字里没有，模型只能如实
    答「手册没写」。打分分两层：先找查询在正文中**最长连续片段**（如
    「前置步骤」）作锚——连续出现比零散 token 可靠得多；无连续片段才退回
    滑窗按去重 token 计数（单字 CJK 处处命中，不参与）。
    """
    if len(body) <= limit:
        return body
    start = _phrase_anchor(body, query, limit)
    if start is None:
        start = _sliding_best(body, query, limit)
    if start is None:
        return body[:limit]
    # 对齐到段首，让模型看到完整条目而不是半句话。对齐距离必须有界：锚点
    # 前是一段无换行长文时 rfind 会一路退回 0，窗口完全丢掉锚点（审计 I1）。
    # 只回退不超过 1/3 窗口；再远就保持锚点原位，牺牲条目完整性保相关性。
    nl = body.rfind("\n", max(0, start - limit // 3), start)
    aligned = -1 if nl == -1 else nl + 1
    if 0 <= aligned <= start and aligned + limit <= len(body):
        start = aligned
    return body[start : start + limit]


def _phrase_anchor(body: str, query: str, limit: int) -> int | None:
    """查询在正文中的最长连续片段（>=3 字）出现处作窗口锚；无则 None。

    查询「前置步骤怎么配置」在正文里最长的连续片段是「前置步骤」——它
    出现 9 次，每次都比散落的「怎么」「配置」更能代表答案所在。同一片段
    多处出现时按 ``(片段在窗口内出现次数, token 覆盖数)`` 双键取最高——
    首次出现常常只是顺带一提（「须先配前置步骤」），配置说明所在窗口里
    这个短语会出现好几次。锚点往前留 1/3 窗口作上下文。

    复杂度上界（DoS 面，测试钉住）：助手请求在线程池里跑窗口函数，一条
    4000 字零匹配查询曾实测 10s CPU。所以片段长度只探到一个即止（最长
    片段最有代表性，不需要全长度扫描）；正文匹配用单次 ``finditer``
    线性收集，候选窗口再按片段出现次数线性数——总代价
    O(|片段| × 出现次数 × 窗口长)，与「片段×正文×全长度」的乘积无关。
    """
    text = (query or "").strip()[:64]
    if len(text) < 3:
        return None
    # 英文锚点大小写折叠（审计 I2）：查询「PreSteps」须命中正文「presteps」，
    # 与 search_manual 的大小写口径一致；片段比较统一走小写态。
    text_lc = text.lower()
    tokens = {
        t
        for t in _tokens(query)
        if len(t) >= 2 or not re.fullmatch(r"[一-鿿]", t)
    }
    tokens = {t if t.isascii() else t for t in (x.lower() if x.isascii() else x for x in tokens)}
    # 只探最长片段：查询与正文的最长公共连续片段是最强信号，长片段无
    # 匹配时短片段退化成滑窗已覆盖的信号，不值得再付一遍扫描代价。
    frag = text_lc
    while len(frag) >= 3:
        positions = [m.start() for m in re.finditer(re.escape(frag), body.lower())]
        if positions:
            best: tuple[int, int, int] | None = None  # (次数, 覆盖数, 起点)
            for pos in positions:
                cand = max(0, pos - limit // 3)
                window = body[cand : cand + limit].lower()
                key = (window.count(frag), sum(1 for t in tokens if t in window))
                if best is None or key > best[:2]:
                    best = (key[0], key[1], cand)
            return best[2]
        frag = frag[:-1]
    return None


def _sliding_best(body: str, query: str, limit: int) -> int | None:
    """滑窗按「窗口内命中的去重查询 token 数」选最优起点；全零时 None。"""
    tokens = {
        t
        for t in _tokens(query)
        if len(t) >= 2 or not re.fullmatch(r"[一-鿿]", t)
    }
    tokens = {x.lower() if x.isascii() else x for x in tokens}
    tokens = {t for t in tokens if t in body.lower()}
    if not tokens:
        return None
    step = max(limit // 2, 1)

    def score(start: int) -> int:
        window = body[start : start + limit].lower()
        return sum(1 for t in tokens if t in window)

    best_start, best_score = 0, score(0)
    for start in range(step, max(len(body) - limit, 0) + 1, step):
        s = score(start)
        if s > best_score:
            best_start, best_score = start, s
    return None if best_score == 0 else best_start


def _tokens(text: str) -> list[str]:
    """查询分词：CJK 单字 + 相邻二元 + 拉丁词，供窗口打分用。"""
    spans = re.findall(r"[A-Za-z0-9_]+|[一-鿿]", text or "")
    out: list[str] = []
    for i, tok in enumerate(spans):
        out.append(tok)
        nxt = spans[i + 1] if i + 1 < len(spans) else ""
        if tok.isascii() and nxt.isascii():
            continue
        if re.fullmatch(r"[一-鿿]", tok) and re.fullmatch(r"[一-鿿]", nxt):
            out.append(tok + nxt)
    return out


def build_messages(
    *,
    message: str,
    locale: str,
    context: dict[str, Any] | None,
    sections: list[ManualSection] | None,
    query_result: list[dict[str, Any]] | None,
    history: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """组装一次模型调用的消息序列。

    ``history`` 是**本会话之前的往来**（不含当前这条），按时间正序。没有它
    多轮对话就是断的：「第二个是什么」这种指代问题，模型看不到上一轮问了
    什么、答了什么，只能瞎猜（spec §8.3：历史 + 上下文 + 检索节）。
    """
    # 入口先截断（审计 C1）：message 同时是 _section_window 的查询——runner
    # 传的是未截断原文，1MB 粘贴会让 _tokens/滑窗打分在事件循环里空转数秒。
    # 截到 MESSAGE_LIMIT（与 blocks 尾部的用户消息同口径）；保留尾部而非
    # 头部：长粘贴场景下有效提问通常在后半段。
    text = message or ""
    if len(text) > MESSAGE_LIMIT:
        text = text[-MESSAGE_LIMIT:]
    message = text
    system = _SYSTEM_EN if (locale or "").lower().startswith("en") else _SYSTEM_ZH

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    for item in history or []:
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        body = _truncate(item.get("content") or "", HISTORY_ITEM_LIMIT).strip()
        if body:
            messages.append({"role": role, "content": body})

    blocks: list[str] = []
    if context:
        raw = json.dumps(context, ensure_ascii=False)
        blocks.append("PAGE CONTEXT:\n" + _truncate(raw, CONTEXT_LIMIT))
    for section in sections or []:
        blocks.append(
            f"MANUAL SECTION [{section.anchor}] {section.title}\n"
            + _section_window(section.body, message, SECTION_BODY_LIMIT)
        )
    if query_result is not None:
        raw = json.dumps(query_result, ensure_ascii=False)
        blocks.append("QUERY RESULT:\n" + _truncate(raw, CONTEXT_LIMIT))
    blocks.append(_truncate(message or "", MESSAGE_LIMIT))

    content = _truncate("\n\n".join(blocks), USER_CONTENT_LIMIT)
    messages.append({"role": "user", "content": content})
    return messages
