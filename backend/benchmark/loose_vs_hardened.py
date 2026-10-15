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
LOOSE = RESULTS / "_v22_loose"


def _load(paths):
    out = {}
    for f in paths:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        out[d["config"]] = d
    return out


def main() -> None:
    loose = _load(glob.glob(str(LOOSE / "*__baseline__full__template.json")))
    hard = _load(glob.glob(str(RESULTS / "*__baseline__full__template.json")))
    if not hard:
        print("还没有加固基线结果")
        return
    print(f"{'模型':22} {'松判 final':>10} {'加固 final':>10} {'差':>7} {'噪声底':>7} {'判读':>10}")
    rows = []
    for cfg in sorted(set(loose) & set(hard)):
        b, h = loose[cfg], hard[cfg]
        fb, fh = b["summary"].get("final"), h["summary"].get("final")
        if fb is None or fh is None:
            continue
        # ⚠️ 结果文件是**增量写**的：跑一半的文件里 summary 只覆盖已跑完的用例，
        # 直接比会把「Kimi 跑到 12/30 全是 OK」读成「加固后 100%」（实测踩到）。
        if b["summary"].get("n") != h["summary"].get("n") or h["summary"].get("n", 0) < 30:
            print(f"{cfg[:22]:22} 跳过：两边用例数不一致或未跑完 "
                  f"(松判 {b['summary'].get('n')} / 加固 {h['summary'].get('n')})")
            continue
        n = repeat_noise_pp(b)
        floor = max(3.0, n["range_pp"]) if n else 3.0
        delta = round((fh - fb) * 100, 1)
        # 恰好在噪声底上也判「不可判定」——边界不站队
        verdict = "不可判定" if abs(delta) <= floor else ("加固更严" if delta < 0 else "加固更松")
        print(f"{cfg[:22]:22} {fb*100:>9.1f}% {fh*100:>9.1f}% {delta:>+6.1f}pp "
              f"{floor:>6.1f}pp {verdict:>10}")
        # 逐用例：松判过、加固挂 → 判定层原先看不见的缺陷
        bi = {r["case_id"]: r for r in b["results"]}
        hi = {r["case_id"]: r for r in h["results"]}
        newly_fail = [c for c in bi if c in hi
                      and bi[c].get("semantic_ok") and not hi[c].get("semantic_ok")]
        newly_pass = [c for c in bi if c in hi
                      and not bi[c].get("semantic_ok") and hi[c].get("semantic_ok")]
        rows.append({"config": cfg, "loose_final": fb, "hard_final": fh,
                     "delta_pp": delta, "noise_floor_pp": floor, "verdict": verdict,
                     "newly_fail": newly_fail, "newly_pass": newly_pass})
        if newly_fail:
            print(f"    松判放过、加固抓住：{newly_fail}")
        if newly_pass:
            print(f"    松判抓住、加固放过（反例，需查）：{newly_pass}")
    out = RESULTS / "_loose_vs_hardened.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n写入 {out}")


if __name__ == "__main__":
    main()
