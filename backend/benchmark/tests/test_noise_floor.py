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
    # ⚠️ 2026-10-15 起 `one_shot` 用它**自己的**底（`repeat_first_pass`）；
    # 本例没存该字段 → 回退常数 3pp，于是 +5.0pp 被判「有信号」。
    # 这不是退化：旧版拿 final 的底去判 one_shot 是**指标错配**。
    assert r["noise_floor_first_pass_pp"] == 3.0
    assert any("有信号" in v and "一次性" in v for v in r["verdicts"]), r["verdicts"]


def test_judge_result_falls_back_to_the_constant_when_unmeasurable():
    from benchmark.iterate import judge_result

    rs = [_case("c1", False), _case("c2", False)]
    base = _payload("m", rs, 0.0, 0.0)
    var = _payload("m", [_case("c1", True), _case("c2", False)], 0.5, 0.5)

    r = judge_result(base, var, "v")

    assert r["noise_floor_pp"] == 3.0
    assert r["one_shot_delta_pp"] == 50.0
    assert any("有信号" in v for v in r["verdicts"])


def test_one_shot_is_judged_against_its_own_noise_floor():
    """`one_shot` 必须用它**自己的**噪声底——它的容错为零，通常比 final 更抖。

    2026-10-15：实验 1 里三个模型的 `one_shot` 全升（+6.7 / +6.7 / +20.0pp），
    但我只能说「方向一致」，不能说幅度显著——因为只存了多数那条的 `first_pass`，
    这个指标的底算不出来。现已逐次留存，判读也分开用各自的底。
    """
    from benchmark.iterate import judge_result

    def case(cid, fp):
        return {"case_id": cid, "tier": "simple", "semantic_ok": True, "attribution": "ok",
                "repeat_semantic": [True] * 3, "repeat_first_pass": fp}

    rs = [case("c1", [True, True, True]), case("c2", [True, True, True]),
          case("c3", [True, False, True])]
    base = _payload("m", rs, 0.70, 1.0)
    # one_shot +6.7pp：final 的底是 0pp（稳），one_shot 的底是 33.3pp
    var = _payload("m", [dict(c, repeat_first_pass=[True] * 3) for c in rs], 0.7667, 1.0)

    r = judge_result(base, var, "v")

    assert r["noise_floor_pp"] == 3.0, r["noise_floor_pp"]
    assert r["noise_floor_first_pass_pp"] == 33.3, r["noise_floor_first_pass_pp"]
    assert any("不可判定" in v and "一次性" in v for v in r["verdicts"]), r["verdicts"]
