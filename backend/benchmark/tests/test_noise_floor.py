"""噪声底必须**实测**，不能是常数。

背景（2026-10-15 基线自带 repeat=3 实测）：同一配置、同一批用例、同一时间窗
内三次采样的聚合一次性通过率是 GLM 86.7/83.3/86.7（极差 3.4pp）、
Kimi 73.3/73.3/63.3（极差 10.0pp）、Deepseek 93.3/100/100（极差 6.7pp）。
固定 ±3pp 会把 Kimi 的**纯抖动**读成「实验有效」——正是「想到啥做啥」的温床。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/


def _case(cid, sem, attr="ok"):
    return {"case_id": cid, "tier": "simple", "semantic_ok": sem, "attribution": attr}


def _payload(config, results, one_shot, final, token_in=1000):
    return {"config": config, "model": "cn:x", "judge_version": "2.2",
            "results": results, "summary": {"one_shot": one_shot, "final": final,
                                            "token_in": token_in, "n_clean": len(results)}}


def test_repeat_noise_pp_measures_the_spread():
    from benchmark.runner import repeat_noise_pp

    # rep 聚合率设计成 75 / 75 / 50 → 极差 25pp
    rs = [
        {**_case("c1", True), "repeat_semantic": [True, True, True]},
        {**_case("c2", True), "repeat_semantic": [True, True, True]},
        {**_case("c3", True), "repeat_semantic": [True, True, False]},
        {**_case("c4", False), "repeat_semantic": [False, False, False]},
    ]
    n = repeat_noise_pp(_payload("m", rs, 0.75, 0.75))

    assert n["n_repeats"] == 3
    assert n["rates"] == [75.0, 75.0, 50.0]
    assert n["range_pp"] == 25.0


def test_repeat_noise_pp_is_none_when_not_repeated():
    from benchmark.runner import repeat_noise_pp

    assert repeat_noise_pp(_payload("m", [_case("c1", True)], 1.0, 1.0)) is None
    assert repeat_noise_pp({}) is None


def test_judge_result_uses_the_measured_floor_not_the_constant():
    """Kimi 那类高抖动模型：+5pp 必须判「不可判定」，而不是「有信号」。"""
    from benchmark.iterate import judge_result

    rs = [
        {**_case("c1", True), "repeat_semantic": [True, True, True]},
        {**_case("c2", True), "repeat_semantic": [True, True, True]},
        {**_case("c3", True), "repeat_semantic": [True, True, False]},
        {**_case("c4", False), "repeat_semantic": [False, False, False]},
    ]
    base = _payload("Kimi-K2.6", rs, 0.70, 0.70)
    var = _payload("Kimi-K2.6", [_case(c["case_id"], True) for c in rs], 0.75, 0.75)

    r = judge_result(base, var, "fewshot")

    assert r["one_shot_delta_pp"] == 5.0
    assert r["noise_floor_pp"] == 25.0, "用实测极差（25pp）而不是常数 3pp"
    assert any("不可判定" in v for v in r["verdicts"]), r["verdicts"]


def test_judge_result_falls_back_to_the_constant_when_unmeasurable():
    from benchmark.iterate import judge_result

    rs = [_case("c1", False), _case("c2", False)]
    base = _payload("m", rs, 0.0, 0.0)
    var = _payload("m", [_case("c1", True), _case("c2", False)], 0.5, 0.5)

    r = judge_result(base, var, "v")

    assert r["noise_floor_pp"] == 3.0
    assert r["one_shot_delta_pp"] == 50.0
    assert any("有信号" in v for v in r["verdicts"])
