"""生产提示词的请求字段兜底规则——**已落地**（2026-10-15）。

实验 2 三模型验证：`undefined_variable` 类失败 5 条 → 0 条，
final +16.7 / +10.0 / +3.3pp（前两个超过各自噪声底）。
原以 `xfail(strict=True)` 钉住（当时实验在跑、不能动生产段落），现已摘标记。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from app.services.ai_assist import build_system_prompt  # noqa: E402

_PROMPT = build_system_prompt(intent="如果请求体 invoice 为 true 则多加 invoice 对象",
                              ui_lang="zh", mode="json")


def test_production_prompt_states_the_whole_response_fails_on_undefined_variable():
    """现有提示词**从未说明**「变量未定义会让整份响应失败」——不说后果，
    模型没理由警惕 `request.json.invoice` 这种看起来正常的字段访问。

    实测（口径 2.4，三模型）：`nested-07` 三个模型同时三次全挂，
    归因都是 `undefined_variable`。补上这段规则后该类失败 5 条 → 1 条。
    """
    assert "整份响应" in _PROMPT and "default(" in _PROMPT
    assert "字段缺失的兜底" in _PROMPT or "请求字段的兜底" in _PROMPT


def test_production_prompt_does_not_discourage_default():
    """现有提示词里 `default()` 的说明**前一句**是「也不要用 default 消掉报错」——
    禁止的语气强于允许，与紧跟其后的「字段缺失的兜底写法：default(...)」直接矛盾。

    这句在 `vars` 语境下（不要把接口级变量改写成全局、也不要靠 default 掩盖
    层级写错）有其道理，但它出现在**通用位置**上，会让模型泛化出
    「不要用 default」这个错误结论。
    """
    assert "也不要用 default 消掉报错" not in _PROMPT


def test_production_section_matches_the_tested_variant():
    """**发你测过的那一份**：生产段落与实验 2 的变体文本必须逐字一致。

    位置也一致——变体是**尾段**注入，生产也尾段追加。改位置 = 换了个没测过的形态。
    """
    from app.services.ai_assist import _FIELD_DEFAULTS_SECTION as prod
    from benchmark.variants.sections import _FIELD_DEFAULTS_SECTION as variant

    assert prod == variant, "生产与变体文本漂移了——实验结论就不再适用于生产"
