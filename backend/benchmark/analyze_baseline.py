"""基线体检：找出「该怀疑用例，而不是怀疑模型」的信号（零 LLM）。

为什么需要（2026-10-16 实测）：`complex-05` 的 `no_status` 探针断言了一个 intent
**从未要求**的响应字段（参考实现自己加的），结果 Deepseek/GLM/Kimi **三个模型全挂在
同一条断言上、归因完全一致**。我当时把它读成「三个模型都犯同一个错」——而正确读法是
**先怀疑用例**。单测拿不到基线数据，所以这个判据放在这里。

三个信号，按可疑度排序：
1. **参考实现在同一口径下也过不了** → 100% 是用例/判定层错（不是模型）
2. **所有模型在同一条断言上同样失败** → 高度可疑（模型不太可能犯一模一样的错）
3. **重复采样不稳定**（repeat_stable=False）→ 判定层在抖（随机值上的概率断言）

用法：cd backend && .venv/bin/python -m benchmark.analyze_baseline
"""
from __future__ import annotations

import collections
import glob
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

RESULTS = Path(__file__).resolve().parent / "results"


def _load(surface: str) -> dict[str, dict]:
    out = {}
    for f in sorted(glob.glob(str(RESULTS / f"*__baseline__full__{surface}.json"))):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        out[d.get("config") or Path(f).stem] = d
    return out


def main() -> None:
    for surface in ("template", "sql"):
        runs = _load(surface)
        if not runs:
            continue
        versions = {d.get("judge_version") for d in runs.values()}
        print(f"\n===== {surface} 面（{len(runs)} 个模型，口径 {sorted(versions)}）=====")
        if len(versions) > 1:
            print("  ⚠️ **混口径**：这些结果不能横向比，先清掉重跑")

        # 信号 0：**同一模型下不同用例拿到逐字节相同的产出** → 网关/客户端把响应串了
        # （2026-10-16 实测：180 次 SQL 请求里 8 对交叉，约 4%；模板面 0 对）
        print("\n-- 信号 0：不同用例拿到相同产出（疑似响应串台）--")
        crossed = False
        for name, d in runs.items():
            by_out: dict[str, list[str]] = collections.defaultdict(list)
            for r in d["results"]:
                rounds = r.get("rounds") or []
                if rounds:
                    by_out[str(rounds[0].get("output"))[:200]].append(r["case_id"])
            for out, cids in by_out.items():
                if len(cids) > 1:
                    crossed = True
                    print(f"  ** {name[:20]}: {cids}")
        if not crossed:
            print("  （无）")

        # 信号 2：跨模型一致性——同一条断言上所有模型都失败
        fails: dict[str, list[str]] = collections.defaultdict(list)
        unstable: dict[str, list[str]] = collections.defaultdict(list)
        for name, d in runs.items():
            for r in d["results"]:
                if not r.get("semantic_ok"):
                    fails[r["case_id"]].append(f"{name[:18]} → {r.get('attribution', '')[:60]}")
                if r.get("repeat_stable") is False:
                    unstable[r["case_id"]].append(name[:18])

        n = len(runs)
        print("\n-- 信号 2：所有模型都失败（先怀疑用例）--")
        hit = False
        for cid, who in sorted(fails.items()):
            if len(who) >= n:
                hit = True
                print(f"  ** {cid}（{n}/{n} 全挂）")
                for w in who[:3]:
                    print(f"       {w}")
        if not hit:
            print("  （无：没有一条用例是所有模型都挂的）")

        print("\n-- 信号 3：重复采样不稳定（判定层在抖）--")
        if unstable:
            for cid, who in sorted(unstable.items()):
                print(f"  {cid}: {sorted(set(who))}")
        else:
            print("  （无）")

        # 信号 4：**重试率**（计数器，不受缓存/抖动噪声影响）
        # 2026-10-16 加的：重试占模板面**总有效输入 17.4%**，且重试的缓存命中率 72.8%
        # （并不免费）。而「通过率」在噪声底（3–10pp）之下根本读不出这类改动，
        # 重试率是**能直接读出**的信号——A29 就是靠它把 lint 段的假改善证伪的。
        print("\n-- 信号 4：重试率（计数器，比通过率灵敏）--")
        causes: dict[str, int] = collections.Counter()
        for name, d in sorted(runs.items()):
            rs = [len(r.get("rounds") or []) for r in d["results"]]
            n, retry = len(rs), sum(1 for x in rs if x > 1)
            first = retry_tok = 0
            for r in d["results"]:
                for i, rd in enumerate(r.get("rounds") or []):
                    pt = ((rd.get("usage") or {}).get("prompt_tokens")) or 0
                    if i == 0: first += pt
                    else: retry_tok += pt
                    if i > 0:
                        e = str(rd.get("error") or "")
                        m = re.search(r"\[(\w+)\]", e)
                        if e: causes[m.group(1) if m else e[:24]] += 1
            print(f"  {name[:24]:26} 重试 {retry:>2}/{n:<3} ({100*retry/max(n,1):>3.0f}%) "
                  f"轮次 {sum(rs):>3} 重试 prompt 占比 {100*retry_tok/max(first+retry_tok,1):>4.1f}%")
        if causes:
            print("  重试原因 Top5：" + " | ".join(f"{k}×{v}" for k, v in causes.most_common(5)))

        print("\n-- 各模型总览 --")
        for name, d in sorted(runs.items()):
            s = d["summary"]
            print(f"  {name[:24]:26} n={s.get('n'):>3} clean={s.get('n_clean'):>3} "
                  f"一次性={s.get('one_shot')} 最终={s.get('final')}")


if __name__ == "__main__":
    main()
