"""受控实验执行器（策略 v2 §3 的迭代循环）。

一次实验 = 一个变体 × 同批用例 × 同口径 → 与基线**配对比较** → 按噪声底判读。

判读规则（独立审计实测校准，2026-10-15）：
- 口径：温度 0 + `semantic_ok_clean`（剔除上游故障）
- 整体通过率：±2pp 安全带，**<3pp 的差异判「不可判定」**
- 逐用例结论：单次采样有 19% 翻转 → 必须 `--repeat ≥3` 取多数

用法：
  cd backend && .venv/bin/python -m benchmark.iterate --variant hits \\
      --providers "GPT-5.6-Luna,Deepseek-V4.1-Flash,GLM-5.3" --repeat 3
  cd backend && .venv/bin/python -m benchmark.iterate --compare-only --variant hits
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark.analyze import RESULTS_DIR, load, paired_compare  # noqa: E402

# 噪声底：固定常数只是**兜底**。真正用哪个，看基线自带的重复采样实测值
# （`runner.repeat_noise_pp`）——实测（2026-10-15）GLM 3.4pp / Kimi 10.0pp /
# Deepseek 6.7pp，一个常数同时制造假阳与假阴。
NOISE_FLOOR_PP = 3.0


def _cfg_of(path: Path) -> str:
    return path.name.split("__")[0]


async def run_variant(args) -> None:
    from benchmark import runner

    class A:
        pass

    for m in args.providers.split(","):
        a = A()
        a.stage = "full"
        a.provider = m.strip()
        a.surface = args.surface
        a.variant = args.variant
        a.max_attempts = args.max_attempts
        a.concurrency = args.concurrency
        a.temperature = 0.0
        a.repeat = args.repeat
        a.preflight = False
        a.replay = False
        a.replay_glob = None
        a.budget_tokens = None
        a.tier = None
        print(f"===== {m} · variant={args.variant} =====", flush=True)
        try:
            await runner.main_async(a)
        except Exception as e:  # noqa: BLE001
            print(f"  {m} 崩了：{type(e).__name__}: {e}", flush=True)


def judge_result(base: dict, var: dict, variant: str) -> dict:
    """按噪声底判读一次变体实验。"""
    from benchmark.runner import repeat_noise_pp

    p = paired_compare([base], [var])
    b, v = base.get("summary", {}), var.get("summary", {})
    d_one = _delta(b.get("one_shot"), v.get("one_shot"))
    d_fin = _delta(b.get("final"), v.get("final"))
    d_tok = _delta(b.get("token_in"), v.get("token_in"), pct=True)

    # 噪声底取「基线实测抖动」与「常数兜底」的较大者——判读标准必须来自
    # 被测配置自己的抖动，否则模型间的抖动差异会被读成实验效应。
    noise = repeat_noise_pp(base)
    floor = max(NOISE_FLOOR_PP, noise["range_pp"]) if noise else NOISE_FLOOR_PP
    # ⚠️ `one_shot` 要用**它自己的**噪声底：它的容错为零，通常比 final 更抖。
    # 2026-10-15 之前只存多数那条的 `first_pass`，这个底根本算不出来——
    # 实验 1 里三个模型的 one_shot 全升，我只能说「方向一致」而不能说幅度显著。
    noise_fp = repeat_noise_pp(base, key="repeat_first_pass")
    floor_fp = max(NOISE_FLOOR_PP, noise_fp["range_pp"]) if noise_fp else NOISE_FLOOR_PP

    # 判读：整体通过率差 < 噪声底 → 不可判定（无论逐用例怎么翻）
    verdicts = []
    if d_one is not None and abs(d_one) < floor_fp:
        verdicts.append(f"一次性通过率 {d_one:+.1f}pp —— **不可判定**"
                        f"（<{floor_fp:.1f}pp 噪声底，one_shot 自己的）")
    elif d_one is not None:
        verdicts.append(f"一次性通过率 {d_one:+.1f}pp —— 有信号"
                        f"（one_shot 噪声底 {floor_fp:.1f}pp）")
    if d_fin is not None and abs(d_fin) >= floor:
        verdicts.append(f"最终通过率 {d_fin:+.1f}pp —— 有信号")
    if p["net"] < 0:
        verdicts.append(f"配对比较净变化 {p['net']:+d} —— **退化**")
    return {"variant": variant, "config": base.get("config"), "model": base.get("model"),
            "one_shot_delta_pp": d_one, "final_delta_pp": d_fin,
            "token_delta_pct": d_tok, "paired": p, "verdicts": verdicts,
            "noise": noise, "noise_floor_pp": floor,
            "noise_first_pass": noise_fp, "noise_floor_first_pass_pp": floor_fp,
            "baseline": {"one_shot": b.get("one_shot"), "final": b.get("final"),
                         "token_in": b.get("token_in"), "n_clean": b.get("n_clean")},
            "variant_summary": {"one_shot": v.get("one_shot"), "final": v.get("final"),
                                "token_in": v.get("token_in"), "n_clean": v.get("n_clean")}}


def _delta(a, b, pct: bool = False):
    if a is None or b is None:
        return None
    if pct:
        return round((b - a) * 100.0 / a, 1) if a else None
    return round((b - a) * 100.0, 1)


def compare(args) -> None:
    """与同口径基线配对比较。"""
    base_files = sorted(RESULTS_DIR.glob("*__baseline__full__template.json"))
    var_files = sorted(RESULTS_DIR.glob(f"*__{args.variant}__full__template.json"))
    if not base_files:
        print("没有基线结果（*__baseline__full__template.json）——先跑基线")
        return
    if not var_files:
        print(f"没有变体结果（*__{args.variant}__*）——先跑变体")
        return

    bases = {_cfg_of(f): json.loads(f.read_text(encoding="utf-8")) for f in base_files}
    report = []
    for f in var_files:
        cfg = _cfg_of(f)
        var = json.loads(f.read_text(encoding="utf-8"))
        base = bases.get(cfg)
        if base is None:
            print(f"  {cfg}: 无同口径基线，跳过")
            continue
        if base.get("judge_version") != var.get("judge_version"):
            print(f"  {cfg}: **口径版本不同**（{base.get('judge_version')} vs "
                  f"{var.get('judge_version')}）——不可比，跳过")
            continue
        report.append(judge_result(base, var, args.variant))

    if not report:
        print("无可比结果")
        return
    print(f"\n{'模型':24} {'一次性':>8} {'最终':>8} {'token':>8} {'配对净':>7}")
    for r in report:
        bs, vs = r["baseline"], r["variant_summary"]
        print(f"{str(r.get('config') or r['variant']):24} "
              f"{_pct(bs['one_shot'])}→{_pct(vs['one_shot']):>5} "
              f"{_pct(bs['final'])}→{_pct(vs['final']):>5} "
              f"{r['token_delta_pct']:>+7.1f}% {r['paired']['net']:>+7d}")
    print("\n判读：")
    for r in report:
        print(f"  · {r['variant']}")
        for v in r["verdicts"] or ["（无信号变化）"]:
            print(f"      {v}")
        print(f"      修好 {len(r['paired']['fixed'])} 条 / 修坏 {len(r['paired']['broke'])} 条")
    out = RESULTS_DIR / f"_iterate_{args.variant}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n报告写入 {out}")


def _pct(x):
    return f"{x * 100:.0f}%" if isinstance(x, (int, float)) else "—"


async def main_async(args) -> None:
    if not args.compare_only:
        await run_variant(args)
    compare(args)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", required=True)
    ap.add_argument("--providers", default="GPT-5.6-Luna,Deepseek-V4.1-Flash,GLM-5.3")
    ap.add_argument("--surface", default="template")
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--compare-only", action="store_true")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
