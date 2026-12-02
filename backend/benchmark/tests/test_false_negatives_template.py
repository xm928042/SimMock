"""模板面误杀守卫：**正确但写法不同**的模板必须被判定层接受。

2026-10-16：SQL 面已有 50 条误杀语料，模板面此前**没有永久守卫**——而 4.4/4.5 恰好
大改了模板面的结构断言（`$set` 的「声明了必须被读取」检查、字面量剪枝、`$switch`
活分支剪枝）。这些改动的**误杀风险**是：「读取」的收集面一旦收窄，真用了变量的模板
就会被判成「声明了但没读」。

语料在 `false_negative_template_corpus.json`，**每轮须外部刷新**（硬规则 1）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_template  # noqa: E402
from benchmark.reference import load_cases  # noqa: E402

_CORPUS = json.loads(
    (Path(__file__).parent / "false_negative_template_corpus.json").read_text(encoding="utf-8"))


def test_correct_but_differently_written_templates_are_accepted():
    cases = {c["id"]: c for c in load_cases(surface="template")}
    failures = []
    for case_id, label, template in _CORPUS["variants"]:
        v = judge_template(template, cases[case_id])
        if not v["semantic_ok"]:
            failures.append(f"{case_id} [{label}] → {v['attribution']}")
    assert not failures, (
        "判定层拒绝了**正确**的模板（这是误杀，会让基线系统性偏低）：\n  "
        + "\n  ".join(failures))
