"""受控实验执行器的判读逻辑单测（不连库、不调 LLM）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.iterate import NOISE_FLOOR_PP, judge_result


def _payload(cfg, one_shot, final, token_in, cases):
    return {"config": cfg, "judge_version": "2.1", "summary": {
        "one_shot": one_shot, "final": final, "token_in": token_in,
        "n_clean": len(cases)},
        "results": [{"case_id": c, "semantic_ok": ok, "attribution": "ok" if ok else "assert_fail:x#0:eq"}
                    for c, ok in cases]}


def test_small_delta_is_declared_unjudgeable():
    """噪声底之内的差异必须判「不可判定」，不能当成改进。

    独立审计实测：温度 0 剔除上游后 ±1pp（sd 0.8），安全带设 3pp。
    """
    base = _payload("m1", 0.70, 0.80, 100000, [("a", True), ("b", False)])
    var = _payload("m1", 0.71, 0.81, 100000, [("a", True), ("b", False)])
    r = judge_result(base, var, "v1")
    assert any("不可判定" in v for v in r["verdicts"]), r["verdicts"]


def test_large_delta_is_a_signal():
    base = _payload("m1", 0.50, 0.60, 100000, [("a", False), ("b", False)])
    var = _payload("m1", 0.70, 0.80, 100000, [("a", True), ("b", True)])
    r = judge_result(base, var, "v1")
    assert any("有信号" in v for v in r["verdicts"]), r["verdicts"]
    assert r["paired"]["net"] == 2


def test_regression_is_flagged():
    base = _payload("m1", 0.70, 0.80, 100000, [("a", True), ("b", True)])
    var = _payload("m1", 0.70, 0.80, 100000, [("a", False), ("b", True)])
    r = judge_result(base, var, "v1")
    assert any("退化" in v for v in r["verdicts"]), r["verdicts"]


def test_token_delta_reported():
    base = _payload("m1", 0.70, 0.80, 100000, [("a", True)])
    var = _payload("m1", 0.70, 0.80, 80000, [("a", True)])
    r = judge_result(base, var, "v1")
    assert r["token_delta_pct"] == -20.0


def test_noise_floor_constant_matches_audit():
    assert NOISE_FLOOR_PP == 3.0, "噪声底来自独立审计实测（±1pp sd → 3pp 安全带）"


def test_judge_result_carries_config_name_for_display():
    """判读结果必须带 config 名——否则报告里「模型」那一列会全是变体名。"""
    from benchmark.iterate import judge_result
    base = _payload("9-GLM-5_3", 0.7, 0.8, 100, [("a", True)])
    var = _payload("9-GLM-5_3", 0.7, 0.8, 100, [("a", True)])
    r = judge_result(base, var, "fewshot")
    assert r["config"] == "9-GLM-5_3" and r["variant"] == "fewshot"
