"""助手提示词组装（设计 §8.3）。

上下文只作文本，永不执行；长度在进入提示词前截断，避免一条超长消息把
整个请求打挂。检索到的手册小节按「标题 + 正文」原样给模型整理。
"""
from __future__ import annotations

import json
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
            + _truncate(section.body, SECTION_BODY_LIMIT)
        )
    if query_result is not None:
        raw = json.dumps(query_result, ensure_ascii=False)
        blocks.append("QUERY RESULT:\n" + _truncate(raw, CONTEXT_LIMIT))
    blocks.append(_truncate(message or "", MESSAGE_LIMIT))

    content = _truncate("\n\n".join(blocks), USER_CONTENT_LIMIT)
    messages.append({"role": "user", "content": content})
    return messages
