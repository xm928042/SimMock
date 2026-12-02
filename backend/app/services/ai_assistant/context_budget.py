"""Model-level context window budget helpers for AI Assistant.

Keeps input context budgeting cleanly decoupled from ``max_tokens`` (which caps
completion/output tokens only). When a configuration does not set an explicit
``context_window`` (``None``), ``DEFAULT_CONTEXT_WINDOW`` (128,000 tokens)
applies consistently across discovery, bundle, planner, and replan paths.
"""

from __future__ import annotations

from typing import Any

from app.errors import AppError, ErrorCode

DEFAULT_CONTEXT_WINDOW = 128_000
MIN_CONTEXT_WINDOW = 4_096
MAX_CONTEXT_WINDOW = 2_000_000


def estimate_tokens(text: str) -> int:
    """Conservative upper-bound token estimate: ASCII 4 chars ~= 1, non-ASCII 1 ~= 1."""
    if not text:
        return 0
    ascii_count = sum(1 for char in text if ord(char) < 128)
    non_ascii = len(text) - ascii_count
    return (ascii_count + 3) // 4 + non_ascii


def effective_context_window(source: Any) -> int:
    """Resolve effective context window from int | None | AISettings | AIConfig."""
    if isinstance(source, bool):
        return DEFAULT_CONTEXT_WINDOW
    if type(source) is int:
        val: Any = source
    else:
        val = getattr(source, "context_window", None) if source is not None else None
    if type(val) is int and val >= MIN_CONTEXT_WINDOW:
        return min(val, MAX_CONTEXT_WINDOW)
    return DEFAULT_CONTEXT_WINDOW


def effective_prompt_token_budget(
    context_window: Any = None,
    *,
    max_output_tokens: int | None = None,
) -> int:
    """Available input-prompt token budget after reserving completion headroom."""
    cw = effective_context_window(context_window)
    if type(max_output_tokens) is int and max_output_tokens > 0:
        reserve = min(max_output_tokens, cw // 2)
    else:
        reserve = min(8_192, cw // 4)
    return max(2_048, cw - reserve)


def effective_focus_body_token_budget(
    context_window: Any = None,
    *,
    max_output_tokens: int | None = None,
) -> int:
    """Token budget reserved for an active response template body."""
    prompt_budget = effective_prompt_token_budget(
        context_window, max_output_tokens=max_output_tokens,
    )
    overhead = min(12_000, prompt_budget // 3)
    return max(1_024, prompt_budget - overhead)


def context_window_exceeded_error(
    estimated_tokens: int, context_window: int,
) -> AppError:
    """Build localized AppError when active body or prompt exceeds model window."""
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"当前上下文估算约 {estimated_tokens} tokens，超出所选 AI 配置的上下文窗口"
        f"（{context_window} tokens）。请在 AI 配置中调大上下文窗口、"
        "切换更大窗口的模型，或在编辑器中仅选中需要修改的局部片段",
        key="errors.ai.contextWindowExceeded",
        params={"p1": str(estimated_tokens), "p2": str(context_window)},
    )
