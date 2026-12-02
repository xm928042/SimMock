"""Deterministic intent router (hard gate) for the single-entry assistant.

The planner is expensive and, more importantly, may answer a write request
without ever building a task.  This module is a pure, zero-I/O pre-classifier:
it can only *promote* a request into ``write``/``generate``/``execute`` when
there is textual evidence, and it never lets a write request fall through to
``answer``.  Ambiguous write wishes stay ``answer`` but carry the typed reason
``write_intent_ambiguous`` so the caller can show "未执行" plus a CTA instead
of silently doing nothing.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal

IntentKind = Literal["answer", "generate", "execute", "write"]


@dataclass(frozen=True)
class IntentDecision:
    kind: IntentKind
    reason: str
    matched_rule: str


# 写动作动词。顺序即优先级：先匹配到的证据写进 reason，测试会钉住 新建。
_WRITE_VERBS: tuple[str, ...] = (
    "新建", "创建", "新增", "添加", "删除", "删掉", "移除", "修改",
    "更新", "改成", "改为", "改名", "重命名", "编辑", "保存", "发布",
    "导入", "上传", "建一个", "建个", "加一个", "加个", "加上", "换成",
    "设置为", "设为", "去掉",
)

# 含糊的「动一下」表达：没有对象或页面目标时不能直接当写。
_VAGUE_TWEAKS: tuple[str, ...] = (
    "改一下", "改改", "优化一下", "优化下", "调整一下", "调整下",
    "完善一下", "修一下", "改改看", "看看能不能改",
)

_EXECUTE_VERBS: tuple[str, ...] = (
    "跑一下", "跑一跑", "运行", "执行", "试一下", "试一试", "调用",
    "请求一下",
)

_GENERATE_VERBS: tuple[str, ...] = (
    "生成", "起草", "产出", "写一个", "写个",
)

# 只有「草稿类产物」才是 generate（不落库）；生成资源本身是 write。
_GENERATE_ARTIFACTS: tuple[str, ...] = (
    "模板", "示例", "响应", "用例", "草稿", "fixture", "数据",
)

_RESOURCE_NOUNS: tuple[str, ...] = (
    "接口", "api", "项目", "变量", "资源", "目录", "数据源", "操作",
)

_QUESTION_MARKERS: tuple[str, ...] = (
    "？", "?", "吗", "怎么", "如何", "为什么", "什么", "是否",
    "能不能", "能否", "可否", "可不可以", "要不要", "用不用", "需不需要", "该不该",
    "何时", "什么时候",
)

_EN_WRITE = re.compile(
    r"\b(create|add|delete|remove|update|edit|rename|modify|insert|save)\b"
)
_EN_EXECUTE = re.compile(r"\b(run|execute|invoke|try)\b")
_EN_GENERATE = re.compile(r"\b(generate|draft|produce)\b")
_EN_ARTIFACT = re.compile(r"\b(template|example|response|fixture|draft)\b")
_EN_QUESTION = re.compile(r"\b(what|how|why|explain|does|is|should)\b")


def _normalize(message: str) -> str:
    return unicodedata.normalize("NFKC", message or "").strip()


def _page_state(page_context: Any) -> dict[str, Any] | None:
    """Accept either the request's page_context wrapper or a bare page_state."""

    if not isinstance(page_context, dict):
        return None
    nested = page_context.get("page_state")
    if isinstance(nested, dict):
        return nested
    return page_context


def _has_page_target(page_state: dict[str, Any] | None) -> bool:
    if not page_state:
        return False
    return any(
        page_state.get(key) not in (None, "")
        for key in ("api_id", "example_id", "operation_id")
    )


def _first_marker(text: str, markers: tuple[str, ...]) -> str | None:
    for marker in markers:
        if marker in text:
            return marker
    return None


def _scan_action_marker(
    text: str, markers: tuple[str, ...], english: re.Pattern[str] | None,
    patterns: tuple[re.Pattern[str], ...] = (),
) -> tuple[str | None, bool]:
    """返回 (首个正向动作动词, 是否见过被否定/非动作前缀拦截的候选)。"""
    # 能力词表和 Router 只提供候选；知识/否定/历史/日志名词语境由一个入口裁决。
    from app.services.ai_assistant.capabilities import (
        _action_clauses, _action_context_text, _has_unnegated_verb,
        _is_action_request,
    )

    negated_seen = False
    for clause in _action_clauses(text):
        context = _action_context_text(clause)
        candidates: list[tuple[str, int]] = []
        for marker in markers:
            idx = context.find(marker)
            while idx != -1:
                candidates.append((marker, idx))
                idx = context.find(marker, idx + 1)
        if english is not None:
            candidates.extend((match.group(), match.start()) for match in english.finditer(context.lower()))
        for pattern in patterns:
            candidates.extend((match.group(), match.start()) for match in pattern.finditer(clause))
        for marker, position in candidates:
            if _is_action_request(clause, marker, position=position):
                return marker, negated_seen
            if not _has_unnegated_verb(context, (marker,), case_insensitive=True, position=position):
                negated_seen = True
    return None, negated_seen


def _first_action_marker(
    text: str, markers: tuple[str, ...], english: re.Pattern[str] | None,
    patterns: tuple[re.Pattern[str], ...] = (),
) -> str | None:
    marker, _negated = _scan_action_marker(text, markers, english, patterns)
    return marker


def classify_intent(
    *, message: str, page_context: Any = None
) -> IntentDecision:
    """Classify one user message without LLM, I/O, or randomness.

    Order matters and is part of the contract:

    1. concrete write verb  → write   (hard gate; beats question markers)
    2. execute verb         → execute
    3. generate verb + artifact noun → generate
    4. generate verb + resource noun → write
    5. vague tweak + page target     → write
    6. vague tweak                   → answer + write_intent_ambiguous
    7. question marker               → answer（read_question）
    8. anything else                 → answer（default_answer：无任何证据，
       调用方应保守地交给规划器，不据此短路——见 matched_rule 注释）
    """

    text = _normalize(message)
    lowered = text.lower()
    page_state = _page_state(page_context)
    has_target = _has_page_target(page_state)

    from app.services.ai_assistant.capabilities import (
        _DELETE_VERBS, _PAGE_EXPLICIT_CREATE_RE, _PAGE_EXPLICIT_DELETE_RE,
    )

    write_marker, write_negated = _scan_action_marker(
        text, _WRITE_VERBS + _DELETE_VERBS, _EN_WRITE,
        (_PAGE_EXPLICIT_CREATE_RE, _PAGE_EXPLICIT_DELETE_RE),
    )
    if write_marker:
        return IntentDecision("write", f"write_verb:{write_marker}", "write_verb")

    execute_marker, execute_negated = _scan_action_marker(
        text, _EXECUTE_VERBS, _EN_EXECUTE,
    )
    if execute_marker:
        return IntentDecision(
            "execute", f"execute_verb:{execute_marker}", "execute_verb"
        )

    generate_marker = _first_action_marker(text, _GENERATE_VERBS, _EN_GENERATE)
    if generate_marker:
        artifact = _first_marker(text, _GENERATE_ARTIFACTS) or (
            _EN_ARTIFACT.search(lowered).group(0)
            if _EN_ARTIFACT.search(lowered)
            else None
        )
        if artifact:
            return IntentDecision(
                "generate",
                f"generate_verb:{generate_marker}:artifact:{artifact}",
                "generate_artifact",
            )
        if _first_marker(text, _RESOURCE_NOUNS):
            return IntentDecision(
                "write",
                f"generate_verb:{generate_marker}:resource",
                "write_verb",
            )
        return IntentDecision(
            "answer", "write_intent_ambiguous", "ambiguous_write"
        )

    tweak_marker = _first_action_marker(text, _VAGUE_TWEAKS, None)
    if tweak_marker:
        if has_target:
            return IntentDecision(
                "write", f"vague_write:{tweak_marker}:page_target", "vague_write"
            )
        return IntentDecision(
            "answer", "write_intent_ambiguous", "ambiguous_write"
        )

    if _is_question(text, lowered):
        return IntentDecision("answer", "read_question", "read_question")

    if write_negated or execute_negated:
        # 只有被否定的写/执行动词：分类为 answer，但 matched_rule 仍用
        # default_answer 语义 → 调用方不短路规划器（误判不会吞掉请求，
        # 只是不再被强行提升为 write）。
        return IntentDecision("answer", "write_negated", "default_answer")

    # 无任何意图证据（闲聊/寒暄/未识别的祈使句）。分类上仍是 answer，但
    # matched_rule="default_answer" 明确表示「不是 read_question 那种有
    # 正证据的问答」：调用方据此**不得**短路规划器——把未识别的写请求
    # 当纯问答会让它静默消失（回归：「把 999 号接口改名…」
    # 「在示例 424242 上加一个模板」曾被 answer 门吞掉）。默认交规划器，
    # 0 步时自然回落 /stream 回答。
    return IntentDecision("answer", "no_write_evidence", "default_answer")


def _is_question(text: str, lowered: str) -> bool:
    return bool(
        _first_marker(text, _QUESTION_MARKERS)
        or _EN_QUESTION.search(lowered)
    )
