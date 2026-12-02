"""机械搜索：把提示词变异降级为零 LLM 枚举 + 逐用例帕累托选择。

对照审计 Q2：本场景评测信号机械可判定，故不需要 LLM 生成候选——
`build_system_prompt` 是命名段落的顺序拼接，段落开关/压缩是**可枚举的离散空间**。

用法（Task 12）：
  cd backend && .venv/bin/python -m benchmark.search \
      --providers "GLM-5.3,Kimi-K2.6,GLM-5.3-Flash" --cases nested-01,nested-04 \
      --rounds 8,26,36 --budget-tokens 3000000
"""

from __future__ import annotations

import asyncio
from itertools import combinations
from typing import Any

from benchmark.variants.sections import DEFAULT_ORDER, NEVER_DISABLE


def generate_variants(base: dict, level: int = 1) -> list[dict]:
    """机械生成变体（确定性，无随机）。

    level 1：单段开关 + 函数目录三档压缩
    level 2：额外加入两段组合开关
    所有算子都**只删减段落、不换序**（spec §8.4：重排会击穿前缀缓存）。
    """
    order = list(base.get("order") or DEFAULT_ORDER)
    toggleable = [k for k in order if k not in NEVER_DISABLE]
    variants: list[dict] = []
    for k in toggleable:
        variants.append({"disable": [k], "order": order})
    for lvl in ("hits", "names"):
        variants.append({"compact_fn_catalog": lvl, "order": order})
    if level >= 2:
        for a, b in combinations(toggleable, 2):
            variants.append({"disable": [a, b], "order": order})
    # 基线自身也作为一个候选（便于帕累托对齐）
    variants.append({"order": order})
    return variants


def pareto_compare(a: dict, b: dict) -> int:
    """逐用例比较两份结果：>0 表示 a 更好，<0 表示 b 更好，0 表示打平。

    上游/超时类失败不计入任何一方（spec §2.2：环境问题不是生成质量）。
    用逐用例胜负而非标量通过率——后者在 n_eff≈26 时 SE≈5.9pp，低于噪声（审计 C3）。
    """
    from benchmark.runner import is_upstream_failure

    def verdict(r: dict) -> bool | None:
        if is_upstream_failure(r.get("attribution")):
            return None
        return bool(r.get("semantic_ok"))

    amap = {r["case_id"]: verdict(r) for r in a.get("results", [])}
    bmap = {r["case_id"]: verdict(r) for r in b.get("results", [])}
    wins = losses = 0
    for cid, av in amap.items():
        bv = bmap.get(cid)
        if av is None or bv is None:
            continue
        if av and not bv:
            wins += 1
        elif bv and not av:
            losses += 1
    return wins - losses


def select_discriminating_cases(results: list[dict], limit: int = 8) -> list[str]:
    """从基线结果里挑判别性用例：部分模型过、部分模型挂（区分度最高）。

    全过/全挂的用例判别力低，但仍作为兜底保留（否则候选集可能为空）。
    上游失败不计入（它是环境问题，不是用例的判别力）。
    """
    from benchmark.runner import is_upstream_failure

    stat: dict[str, list[int]] = {}
    for r in results:
        if is_upstream_failure(r.get("attribution")):
            continue
        s = stat.setdefault(r["case_id"], [0, 0])
        s[0 if r.get("semantic_ok") else 1] += 1
    mixed = sorted((k for k, (p, f) in stat.items() if p and f),
                   key=lambda k: (-min(stat[k]), k))
    rest = sorted((k for k in stat if k not in set(mixed)), key=lambda k: k)
    return (mixed + rest)[:limit]


async def successive_halving(run_variant, variants: list[dict], case_ids: list[str],
                             round_sizes: tuple[int, ...] = (8, 26, 36),
                             budget_tokens: int | None = None) -> dict:
    """分层淘汰。`run_variant(variant, case_ids) -> {"results": [...], "tokens": n}`。

    轮 1 用少量判别性用例筛掉大部分变体；后续轮逐步加宽。
    每轮与当前冠军做 pareto_compare，只有「赢的用例数 > 输的用例数」才换冠军。
    """
    champion: dict | None = None
    survivors = list(variants)
    spent = 0
    history: list[dict] = []
    for rnd, n_cases in enumerate(round_sizes, start=1):
        subset = case_ids[:n_cases]
        scored: list[tuple[dict, dict]] = []
        for v in survivors:
            r = await run_variant(v, subset)
            spent += r.get("tokens") or 0
            scored.append((v, r))
            if budget_tokens and spent > budget_tokens:
                return {"champion": champion, "stopped": "budget",
                        "spent": spent, "history": history}
        if champion is not None:
            scored.append((champion["variant"], champion["result"]))
        scored.sort(key=lambda t: -t[1].get("summary", {}).get("semantic_ok", 0))
        top_variant, top_result = scored[0]
        # 用逐用例帕累托确认冠军（标量只用于排序初筛）
        if champion is not None and pareto_compare(top_result, champion["result"]) <= 0:
            top_variant, top_result = champion["variant"], champion["result"]
        champion = {"variant": top_variant, "result": top_result}
        # 记录**逐候选**分数，而不是只有冠军：否则「冠军是不是真的最好」无法判断
        # （2026-10-15 实跑踩到：两个候选并列 0.75，冠军是按排序选出来的，无从分辨）
        board = [{"variant": v, "semantic_ok": r.get("summary", {}).get("semantic_ok"),
                  "token_in": r.get("summary", {}).get("token_in"),
                  "tokens": r.get("tokens")} for v, r in scored]
        board.sort(key=lambda x: -(x["semantic_ok"] or 0))
        history.append({"round": rnd, "cases": len(subset), "candidates": len(scored),
                        "board": board,
                        "champion_variant": top_variant,
                        "champion_semantic_ok": top_result.get("summary", {}).get("semantic_ok"),
                        "tied_at_top": sum(1 for b in board
                                           if b["semantic_ok"] == board[0]["semantic_ok"])})
        keep = max(1, len(scored) // 2)
        survivors = [v for v, _ in scored[:keep]]
    return {"champion": champion, "stopped": "converged", "spent": spent, "history": history}


def apply_spec(spec: dict) -> None:
    """把变体 spec 应用到 ai_assist（monkeypatch build_system_prompt）。

    ⚠️ 必须在每次 `run_variant` **之前**调用——否则所有变体都会用同一份提示词，
    搜索结果全是噪声（2026-10-15 自查发现的 bug）。
    """
    from app.services import ai_assist

    from benchmark.variants.sections import apply_variant, render_sections

    def patched(intent: str = "", knowledge_text: str = "",
                ui_lang: str = "zh", mode: str = "json") -> str:
        parts = render_sections(intent=intent, knowledge_text=knowledge_text,
                                ui_lang=ui_lang, mode=mode)
        return apply_variant(parts, spec)

    ai_assist.build_system_prompt = patched


# ---------------- CLI（Task 12 用） ----------------

async def _run_variant_factory(session, providers, temperature=None, concurrency=4):
    from benchmark.providers import build_override
    from benchmark.reference import load_cases
    from benchmark.runner import run_template_case, summarize

    overrides = []
    for p in providers:
        ov = build_override(p)
        if temperature is not None:
            ov["temperature"] = temperature      # 搜索结果必须可复现
        overrides.append((p, ov))
    all_cases = {c["id"]: c for c in load_cases(surface="template")}

    sem = asyncio.Semaphore(concurrency)

    async def run(variant_spec: dict, case_ids: list[str]) -> dict:
        apply_spec(variant_spec)          # 关键：先换提示词，再跑
        cases = [all_cases[cid] for cid in case_ids if cid in all_cases]

        async def one(case, ov):
            # ⚠️ 每个并发任务必须用自己的 session：`assist()` 会 `await session.commit()`，
            # 而 AsyncSession **不是并发安全的**——共用一个 session 会报
            # 「This session is in 'prepared' state; no further SQL can be emitted」
            # 并让 resolve_ai_settings 全部失败、结果全是垃圾（2026-10-15 实跑踩到）。
            from app.db import SessionLocal

            async with sem, SessionLocal() as own_session:
                return await run_template_case(own_session, case, ov, 1)

        # 并发跑：顺序执行时一轮 128 次调用要 30+ 分钟，搜索根本跑不到收敛
        results = await asyncio.gather(*[one(c, ov) for _p, ov in overrides for c in cases])
        return {"results": list(results), "summary": summarize(results),
                "tokens": sum(r.get("effective_input") or 0 for r in results)}
    return run


async def _main_async(args) -> None:
    import json

    from app.db import SessionLocal

    from benchmark.providers import pick_provider
    from benchmark.reference import load_cases
    from benchmark.runner import run_template_case

    async with SessionLocal() as session:
        providers = []
        for name in args.providers.split(","):
            providers.extend(await pick_provider(session, name.strip()))
        cases = load_cases(surface="template")
        if args.cases:
            wanted = {c.strip() for c in args.cases.split(",")}
            cases = [c for c in cases if c["id"] in wanted]

        variants = generate_variants({"order": list(DEFAULT_ORDER)}, level=args.level)
        print(f"候选变体 {len(variants)} 个 × provider {len(providers)} 个 × 用例 {len(cases)} 条")

        run = await _run_variant_factory(session, providers, getattr(args, "temperature", None),
                                         getattr(args, "concurrency", 4))
        rounds = tuple(int(x) for x in args.rounds.split(",")) if args.rounds else (8, 26, 36)
        out = await successive_halving(run, variants, [c["id"] for c in cases],
                                       round_sizes=rounds,
                                       budget_tokens=args.budget_tokens)
        print(json.dumps({"history": out["history"], "stopped": out["stopped"],
                          "spent": out["spent"],
                          "champion_variant": out["champion"]["variant"] if out["champion"] else None},
                         ensure_ascii=False, indent=1))
        if out["champion"]:
            from benchmark.variants import _VARIANTS_DIR
            path = _VARIANTS_DIR / "search_1.json"
            path.write_text(json.dumps(out["champion"]["variant"], ensure_ascii=False, indent=1),
                            encoding="utf-8")
            print("冠军变体已写入：", path)


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", required=True, help="逗号分隔的 provider 名/ID")
    ap.add_argument("--cases", help="逗号分隔的用例 ID；缺省=全部模板用例")
    ap.add_argument("--rounds", default="8,26,36")
    ap.add_argument("--level", type=int, default=1)
    ap.add_argument("--budget-tokens", type=int)
    ap.add_argument("--temperature", type=float, help="搜索结果必须可复现，建议 0")
    ap.add_argument("--concurrency", type=int, default=4)
    asyncio.run(_main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
