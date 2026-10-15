"""生产提示词待落地的两处改动——**已确认有效，等 Deepseek 结果后应用**。

标 `xfail(strict=True)`：落地后会变 XPASS 报失败，逼我摘标记。
为什么现在不落地：实验 2 正在跑，它读的是**生产的段落函数**——
中途改会让 Kimi/Deepseek 用上不同的基础提示词，把实验污染掉。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from app.services.ai_assist import build_system_prompt  # noqa: E402

_PROMPT = build_system_prompt(intent="如果请求体 invoice 为 true 则多加 invoice 对象",
                              ui_lang="zh", mode="json")


@pytest.mark.xfail(strict=True, reason="实验 2 已确认有效（GLM +16.7pp / Kimi +10.0pp），待落地生产")
def test_production_prompt_states_the_whole_response_fails_on_undefined_variable():
    """现有提示词**从未说明**「变量未定义会让整份响应失败」——不说后果，
    模型没理由警惕 `request.json.invoice` 这种看起来正常的字段访问。

    实测（口径 2.4，三模型）：`nested-07` 三个模型同时三次全挂，
    归因都是 `undefined_variable`。补上这段规则后该类失败 5 条 → 1 条。
    """
    assert "整份响应" in _PROMPT and "default(" in _PROMPT
    assert "字段缺失的兜底" in _PROMPT or "请求字段的兜底" in _PROMPT


@pytest.mark.xfail(strict=True, reason="自相矛盾的旧句，待删")
def test_production_prompt_does_not_discourage_default():
    """现有提示词里 `default()` 的说明**前一句**是「也不要用 default 消掉报错」——
    禁止的语气强于允许，与紧跟其后的「字段缺失的兜底写法：default(...)」直接矛盾。

    这句在 `vars` 语境下（不要把接口级变量改写成全局、也不要靠 default 掩盖
    层级写错）有其道理，但它出现在**通用位置**上，会让模型泛化出
    「不要用 default」这个错误结论。
    """
    assert "也不要用 default 消掉报错" not in _PROMPT
