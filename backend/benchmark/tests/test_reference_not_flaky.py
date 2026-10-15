"""参考实现**不许抖**：同一份参考模板重判 N 次必须次次通过。

为什么需要（2026-10-16 第十一轮的余波）：`judge_template` 会**重新渲染**模板，
所以随机字段让判定**非确定**。`distinct_items` 要求随机值**两两不同**——那只是
**概率**成立（生日碰撞），于是参考模板自己有约 **2%** 的失败率（300 次实测），
基线数字因此带噪声，且属**误杀**方向。

这一类在 complex-01 上修过一次，**但没有横向扫描**，multidim-04 / complex-02
带着同一个毛病又活了两轮（硬规则 12：修复要横向传播，机械扫描只在同一用例内传播）。
这个守卫就是那条规则的机械化。

⚠️ 只渲染 + 判定，**零 LLM 调用**，可以放心多跑几轮。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_template  # noqa: E402
from benchmark.reference import load_cases, load_reference  # noqa: E402

_ROUNDS = 25


def _template_case_ids() -> list[str]:
    return [c["id"] for c in load_cases(surface="template")]


@pytest.mark.parametrize("case_id", _template_case_ids())
def test_reference_template_passes_every_round(case_id: str):
    """参考实现重判 N 次必须全过——任何一次失败都是**误杀**（或参考实现自己错）。"""
    cases = {c["id"]: c for c in load_cases(surface="template")}
    case = cases[case_id]
    template = load_reference(case_id)["template"]
    failures = []
    for i in range(_ROUNDS):
        v = judge_template(template, case)
        if not v["semantic_ok"]:
            failures.append(f"第 {i + 1} 次：{v['attribution']}")
    assert not failures, (
        f"{case_id} 的**参考实现**重判 {_ROUNDS} 次里有 {len(failures)} 次失败——"
        f"判定层在抖（多半是随机值上用了 `distinct_items` 这类概率断言）：\n  "
        + "\n  ".join(failures[:5]))
