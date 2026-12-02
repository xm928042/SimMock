"""基准结果聚合分析（纯机械，零 token）。

用法：
  cd backend && .venv/bin/python -m benchmark.analyze                       # 全部结果
  cd backend && .venv/bin/python -m benchmark.analyze --glob '*__baseline__*'
  cd backend && .venv/bin/python -m benchmark.analyze --capability-floor    # 只看能力地板

输出：按档通过率、归因分布、判别性用例、能力地板（≥80% 模型都挂的用例）、
      逐用例失败矩阵（哪些用例全挂 = 提示词/知识缺口；只在弱模型挂 = 模型能力）。
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
from pathlib import Path

RESULTS_DIR = Path(__file__).resolve().parent / "results"
UPSTREAM = ("upstream", "timeout")


def load(pattern: str) -> list[dict]:
    out = []
    for f in sorted(glob.glob(str(RESULTS_DIR / pattern))):
        try:
            out.append(json.loads(Path(f).read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    return out


def report(payloads: list[dict], floor_ratio: float = 0.8) -> dict:
    """聚合多份结果 JSON。返回结构化摘要（供报告直接引用）。"""
    by_config: dict[str, dict] = {}
    per_case: dict[str, list[tuple[str, bool | None]]] = collections.defaultdict(list)
    attrs: collections.Counter = collections.Counter()
    tokens = {"token_in": 0, "token_out": 0, "cached_tokens": 0, "effective_input": 0}

    for d in payloads:
        cfg = d.get("config") or "?"
        results = d.get("results") or []
        by_config[cfg] = {
            "model": d.get("model"),
            "n": len(results),
            "semantic_ok": d.get("summary", {}).get("semantic_ok"),
            "first_pass": d.get("summary", {}).get("first_pass"),
            "hard_first_pass": d.get("summary", {}).get("hard_first_pass"),
            "by_tier": {k: v.get("first_pass") for k, v in
                        (d.get("summary", {}).get("by_tier") or {}).items()},
            "effective_input": d.get("summary", {}).get("effective_input"),
        }
        for r in results:
            attr = r.get("attribution") or "unknown"
            if not attr.startswith(UPSTREAM):
                attrs[attr.split(":")[0]] += 1
                per_case[r["case_id"]].append((cfg, bool(r.get("semantic_ok"))))
        for k in tokens:
            tokens[k] += d.get("summary", {}).get(k) or 0

    n_models = max(1, len(payloads))
    floor = sorted(cid for cid, v in per_case.items()
                   if v and sum(1 for _, ok in v if not ok) / len(v) >= floor_ratio)
    allfail = sorted(cid for cid, v in per_case.items() if v and not any(ok for _, ok in v))
    mixed = sorted((cid for cid, v in per_case.items()
                    if v and any(ok for _, ok in v) and any(not ok for _, ok in v)),
                   key=lambda c: -min(sum(1 for _, ok in per_case[c] if ok),
                                      sum(1 for _, ok in per_case[c] if not ok)))
    only_weak = sorted(cid for cid, v in per_case.items()
                       if v and any(not ok for _, ok in v)
                       and sum(1 for _, ok in v if not ok) <= max(1, n_models // 3))
    return {
        "configs": by_config,
        "attribution": dict(attrs),
        "capability_floor": floor,
        "all_fail": allfail,
        "discriminating": mixed[:12],
        "only_weak_models_fail": only_weak,
        "tokens": tokens,
        "n_configs": len(payloads),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--glob", default="*.json")
    ap.add_argument("--capability-floor", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    payloads = load(args.glob)
    if not payloads:
        print("没有匹配的结果文件：", RESULTS_DIR / args.glob)
        return
    r = report(payloads)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    print(f"配置数 {r['n_configs']}")
    print(f"{'配置':28} {'模型':22} {'语义':>6} {'首轮':>6} {'困难首轮':>8} {'eff_token':>10}")
    for cfg, v in r["configs"].items():
        print(f"{cfg:28} {str(v['model'])[:22]:22} {str(v['semantic_ok']):>6} "
              f"{str(v['first_pass']):>6} {str(v['hard_first_pass']):>8} {v['effective_input']:>10}")
    print("\n按档首轮通过率：")
    for cfg, v in r["configs"].items():
        print(f"  {cfg:28} {v['by_tier']}")
    print("\n归因分布：", r["attribution"])
    print("\n能力地板（≥80% 模型都挂 → 真缺口）：", r["capability_floor"])
    print("全挂用例：", r["all_fail"])
    print("只在弱模型挂（模型能力问题）：", r["only_weak_models_fail"])
    print("判别性用例（部分过部分挂，搜索用）：", r["discriminating"])
    print("token 合计：", r["tokens"])


if __name__ == "__main__":
    main()


def paired_compare(a_payloads: list[dict], b_payloads: list[dict],
                   only_config: str | None = None) -> dict:
    """配对比较两轮结果：逐 (模型, 用例) 看 fail→pass / pass→fail。

    比标量通过率灵敏得多——标量在 n_eff≈26 时 SE≈5.9pp，低于噪声底（审计 C3）。
    """
    def index(payloads):
        out = {}
        for d in payloads:
            for r in d.get("results", []):
                out[(d.get("config"), r["case_id"])] = r
        return out

    A, B = index(a_payloads), index(b_payloads)
    if only_config:                      # 只比同一个模型，避免混入不同模型
        A = {k: v for k, v in A.items() if k[0] == only_config}
        B = {k: v for k, v in B.items() if k[0] == only_config}
    fixed, broke, same = [], [], 0
    for k in sorted(set(A) & set(B)):
        ra, rb = A[k], B[k]
        if ra.get("attribution", "").startswith(UPSTREAM) or rb.get("attribution", "").startswith(UPSTREAM):
            continue
        pa, pb = bool(ra.get("semantic_ok")), bool(rb.get("semantic_ok"))
        if not pa and pb:
            fixed.append(k)
        elif pa and not pb:
            broke.append(k)
        else:
            same += 1
    return {"fixed": fixed, "broke": broke, "same": same,
            "net": len(fixed) - len(broke),
            "a_semantic": _rate(A), "b_semantic": _rate(B)}


def _rate(idx: dict) -> float | None:
    vals = [bool(r.get("semantic_ok")) for r in idx.values()
            if not (r.get("attribution") or "").startswith(UPSTREAM)]
    return round(sum(vals) / len(vals), 4) if vals else None
