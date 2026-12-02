"""断言的响应字段**必须**在 intent 或该探针的请求上下文里出现过。

为什么需要（2026-10-16 基线实测）：`complex-05` 的 `no_status` 探针断言
`$.status == 'other'`，而 intent 对「其它情况」**只说返回 reason 为 cancelled**——
`status` 是**参考实现自己加的**字段。结果 **Deepseek/GLM/Kimi 三个模型全挂在同一条
断言上**，归因完全一致，基线因此系统性偏低。这是「我写的标准答案自己是错的」第 4 次。

⚠️ **这个守卫只报真阳性，覆盖不了 complex-05 那一类。** 我第一版想用「leaf 是否作为
**响应**字段被提到」来判（靠 `请求体`/`query` 这类上下文词区分），**变异验证当场失败**：
`complex-05` 的 intent 里第二处 `status`（「；status 是 pending 返回…」）前面没有
「请求体」三个字，启发式就放行了；同时又误报 `complex-04`（它的 `departments` 只出现在
「请求体 departments 是数组」里，但 intent 后文说「响应保持同样结构返回」）。
**两个方向都不可靠的守卫比没有更糟**——所以这里只保留「哪儿都没出现过」这一档，
它单调、无假阳。

真正抓 complex-05 那一类的信号是**跨模型一致性**（三个模型同一条断言同样失败 →
先怀疑用例），它放在 `benchmark/analyze_baseline.py` 里，不在单测里——单测拿不到基线数据。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.reference import load_cases  # noqa: E402


def _leaf_field(path: str) -> str:
    """`$.invoice.url` → `url`；`$.items[3].seq` → `seq`。"""
    return re.sub(r"\[\d+\]", "", str(path).split(".")[-1])


def test_every_asserted_field_exists_somewhere_in_the_case():
    """断言字段必须出现在 intent **或该探针的请求上下文**里。

    只报「凭空出现」的字段——这是单调的判据，不会误伤合法用例。
    """
    offenders = []
    for case in load_cases(surface="template"):
        if case.get("intent_dynamic_keys"):
            continue
        hay_intent = case["intent"]
        for probe in case.get("probes") or []:
            hay_probe = str(probe.get("context") or "")
            for spec in probe["expect"]:
                path = spec.get("path")
                if not isinstance(path, str) or not path.startswith("$."):
                    continue
                leaf = _leaf_field(path)
                if leaf and leaf not in hay_intent and leaf not in hay_probe:
                    offenders.append(
                        f"{case['id']}/{probe['name']}: 断言了 {path}（op={spec.get('op')}），"
                        f"但 intent 与探针请求里都没有 {leaf!r}")
    assert not offenders, (
        "断言的字段在 intent 与探针请求里都没有依据——这是**用例设计缺陷**：\n  "
        + "\n  ".join(sorted(set(offenders)))
        + "\n\n修法：把字段写进 intent，或删掉该断言。")
