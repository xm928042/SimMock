"""量化「判定层松紧差」：同一模型、同一批用例，松判（2.2）vs 加固（2.3）。

**不能**用 `iterate.compare()`——它按设计拒绝跨 `judge_version` 比较
（跨版本数字不可比）。但这里的比较**恰恰是有意义的**：两个版本跑的是同一批
模型、同一批 intent，差的只有判定层。所以差异就是「判定层原先看不见的缺陷占比」。

判读同样按各模型实测噪声底：差值在噪声底内 → 不可判定。

用法：cd backend && .venv/bin/python -m benchmark.loose_vs_hardened
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark.runner import repeat_noise_pp  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"

#: 各口径世代的结果目录（当前一代直接放在 RESULTS 下）
GENERATIONS = [
    ("2.2 松判", RESULTS / "_v22_loose"),
    ("2.3 加固", RESULTS / "_v23_hardened"),
    ("2.4 定稿", RESULTS),
]


def _load(paths):
    out = {}
    for f in paths:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        out[d["config"]] = d
    return out


def _compare_pair(name_a, a, name_b, b) -> list[dict]:
    """两个口径世代的对比（跨 judge_version——`iterate.compare()` 按设计拒绝，
    但这里两版跑的是同一批模型、同一批 intent，差的只有判定层，所以有意义）。"""
    print(f"\n=== {name_a} → {name_b} ===")
    print(f"{'模型':22} {name_a:>10} {name_b:>10} {'差':>8} {'噪声底':>8} {'判读':>10}")
    rows = []
    for cfg in sorted(set(a) & set(b)):
        da, db = a[cfg], b[cfg]
        fa, fb = da["summary"].get("final"), db["summary"].get("final")
        if fa is None or fb is None:
            continue
        if da["summary"].get("n") != db["summary"].get("n") or db["summary"].get("n", 0) < 30:
            print(f"{cfg[:22]:22} 跳过：用例数不一致或未跑完 "
                  f"({da['summary'].get('n')} / {db['summary'].get('n')})")
            continue
        n = repeat_noise_pp(da)
        floor = max(3.0, n["range_pp"]) if n else 3.0
        delta = round((fb - fa) * 100, 1)
        verdict = "不可判定" if abs(delta) <= floor else ("判定更严" if delta < 0 else "判定更松")
        print(f"{cfg[:22]:22} {fa*100:>9.1f}% {fb*100:>9.1f}% {delta:>+7.1f}pp "
              f"{floor:>7.1f}pp {verdict:>10}")
        ia = {r["case_id"]: r for r in da["results"]}
        ib = {r["case_id"]: r for r in db["results"]}
        new_fail = [c for c in ia if c in ib
                    and ia[c].get("semantic_ok") and not ib[c].get("semantic_ok")]
        new_pass = [c for c in ia if c in ib
                    and not ia[c].get("semantic_ok") and ib[c].get("semantic_ok")]
        for cid in new_fail:
            print(f"      ↓ {cid:14} {ia[cid].get('repeat_semantic')} → "
                  f"{ib[cid].get('repeat_semantic')}  {ib[cid].get('attribution','')[:52]}")
        for cid in new_pass:
            print(f"      ↑ {cid:14} {ia[cid].get('repeat_semantic')} → "
                  f"{ib[cid].get('repeat_semantic')}")
        rows.append({"from": name_a, "to": name_b, "config": cfg,
                     "a_final": fa, "b_final": fb, "delta_pp": delta,
                     "noise_floor_pp": floor, "verdict": verdict,
                     "newly_fail": new_fail, "newly_pass": new_pass})
    return rows


def main() -> None:
    loaded = []
    for name, d in GENERATIONS:
        got = _load(glob.glob(str(d / "*__baseline__full__template.json")))
        if got:
            loaded.append((name, got))
    if len(loaded) < 2:
        print("至少需要两个口径世代的结果才能比较")
        return
    rows = []
    for i in range(len(loaded) - 1):
        rows += _compare_pair(loaded[i][0], loaded[i][1], loaded[i + 1][0], loaded[i + 1][1])
    out = RESULTS / "_generation_compare.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n写入 {out}")


if __name__ == "__main__":
    main()
