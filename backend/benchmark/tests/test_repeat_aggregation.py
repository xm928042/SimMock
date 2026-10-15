"""重复采样聚合的测试。

背景（2026-10-15 实测）：基线自带 repeat=3，同一配置三次采样的**聚合**
一次性通过率是 GLM 86.7/83.3/86.7、Kimi 73.3/73.3/63.3、Deepseek 93.3/100/100。
也就是说 ±3pp 的固定噪声底对 Kimi 根本不成立（极差 10pp）。
要判读实验，就必须能看出每次翻转**为什么**翻——是上游抖动还是模型不稳定，
这两种情况的结论完全相反。原实现只留多数那条的归因，信息被丢掉了。
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/


def test_aggregate_repeats_records_every_attribution():
    from benchmark.runner import aggregate_repeats

    runs = [
        {"case_id": "x", "semantic_ok": True, "attribution": "ok", "attempts": 1},
        {"case_id": "x", "semantic_ok": False, "attribution": "upstream:503", "attempts": 1},
        {"case_id": "x", "semantic_ok": True, "attribution": "ok", "attempts": 2},
    ]
    agg = aggregate_repeats(runs)

    assert agg["repeat"] == 3
    assert agg["repeat_semantic"] == [True, False, True]
    assert agg["repeat_attributions"] == ["ok", "upstream:503", "ok"], \
        "每次采样的归因必须留下——否则分不清上游抖动与模型不稳定"
    assert agg["repeat_stable"] is False
    assert agg["semantic_ok"] is True, "取多数"


def test_aggregate_repeats_single_run_is_a_passthrough():
    from benchmark.runner import aggregate_repeats

    one = {"case_id": "x", "semantic_ok": False, "attribution": "assert_fail:a#0:eq"}
    assert aggregate_repeats([one]) == one
    assert "repeat" not in aggregate_repeats([one])


def test_aggregate_repeats_tie_prefers_failure():
    """平票取失败（保守）——质量基准不该把掷硬币记成通过。

    repeat 为奇数时不会平票；这条只在 repeat 为偶数时生效。
    """
    from benchmark.runner import aggregate_repeats

    runs = [{"semantic_ok": True, "attribution": "ok"},
            {"semantic_ok": False, "attribution": "assert_fail:a#0:eq"}]
    agg = aggregate_repeats(runs)

    assert agg["semantic_ok"] is False
    assert agg["repeat_semantic"] == [True, False]
