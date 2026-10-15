"""探针级回喂（策略 v2 杠杆 B）。

**问题（实测数据支撑）**：修正后的失败全是 `assert_fail`（条件分支写错 / 漏需求），
而 `assist()` 的自我校验只看 lint + 渲染——**它看不见断言**。
于是回喂环路对「需求不满足」这类失败**没有任何反馈**：
模型只知道「能渲染」，不知道「在 X 上下文下、`$.y` 该是 A 却是 B」。
实测：GLM-5.3 在 `--max-attempts 3` 下只救回 1 条（63.3% → 66.7%）。

**做法**：基准侧驱动修复循环——每轮判定失败后，把**探针级差异**喂回去。

用法：
  cd backend && .venv/bin/python -m benchmark.repair_loop --provider "GLM-5.3" --repeat 3
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark import judge as judge_mod  # noqa: E402
from benchmark.providers import build_override, pick_provider, safe_name  # noqa: E402
from benchmark.reference import load_cases  # noqa: E402
from benchmark.runner import CASE_TIMEOUT_S, summarize  # noqa: E402


def build_probe_feedback(case: dict, verdict: dict) -> str:
    """把判定结果翻译成模型能用的**探针级**修复指令。"""
    lines = ["你的模板能渲染，但**在具体请求下的输出不符合需求**。逐条对照：", ""]
    for probe in verdict.get("probes") or []:
        if probe.get("render_ok") and all(a.get("ok") for a in probe.get("asserts") or []):
            continue
        spec = next((p for p in case.get("probes") or [] if p.get("name") == probe["name"]), {})
        ctx = spec.get("context") or {}
        lines.append(f"### 请求上下文「{probe['name']}」")
        lines.append(f"```json\n{json.dumps(ctx, ensure_ascii=False)}\n```")
        if not probe.get("render_ok"):
            lines.append(f"- 渲染失败：{probe.get('error')}")
            lines.append("")
            continue
        for a in probe.get("asserts") or []:
            if a.get("ok"):
                continue
            exp = next((e for e in spec.get("expect") or []), {})
            lines.append(f"- `{exp.get('path')}` 期望 `{exp.get('op')}` "
                         f"{exp.get('value', exp.get('value_path', ''))}，"
                         f"**实际不符**：{a.get('detail')}")
        lines.append("")
    if case.get("cross_probes"):
        lines.append("### 跨探针要求")
        for x in case["cross_probes"]:
            lines.append(f"- 探针 {x.get('probes')} 的 `{x.get('path')}` 取值**必须不同**"
                         "（说明条件分支确实分叉了）")
    lines.append("")
    lines.append("请据此修正模板：**让每个上下文下的输出都满足上述期望**，"
                 "而不是只让模板能渲染。重新只输出 {\"template\": ..., \"explain\": ...}。")
    return "\n".join(lines)


async def run_case_with_probe_repair(session, case, override, max_attempts: int) -> dict:
    """基准侧修复循环：每轮用**探针级反馈**驱动修复。"""
    from app.services.ai_assist import assist

    history: list[dict[str, str]] = []
    rounds: list[dict] = []
    started = time.perf_counter()
    last = None
    for attempt in range(1, max_attempts + 1):
        try:
            r = await asyncio.wait_for(
                assist(session=session, project_id=None, intent=case["intent"],
                       mode=case.get("mode", "json"),
                       context=(case.get("probes") or [{}])[0].get("context"),
                       sample_vars=(case.get("probes") or [{}])[0].get("sample_vars"),
                       max_attempts=1, history=history, override=override),
                timeout=CASE_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            return {"case_id": case["id"], "tier": case["tier"], "surface": "template",
                    "render_ok": False, "semantic_ok": False, "first_pass": False,
                    "attempts": attempt, "attribution": f"upstream:{type(e).__name__}: {e}",
                    "elapsed_s": round(time.perf_counter() - started, 2), "rounds": rounds}
        last = r
        verdict = judge_mod.judge_template(r.get("template") or "", case)
        rounds.append({"attempt": attempt, "error": r.get("error"),
                       "output": json.dumps({"template": r.get("template"),
                                             "explain": r.get("explain")}, ensure_ascii=False),
                       "verdict": verdict["attribution"]})
        if verdict["semantic_ok"]:
            return {"case_id": case["id"], "tier": case["tier"], "surface": "template",
                    "render_ok": verdict["render_ok"], "semantic_ok": True,
                    "first_pass": attempt == 1, "attempts": attempt,
                    "attribution": "ok", "probes": verdict["probes"],
                    "elapsed_s": round(time.perf_counter() - started, 2), "rounds": rounds}
        # 关键：把**探针级差异**喂回给模型
        fb = build_probe_feedback(case, verdict)
        history = history + [
            {"role": "user", "content": f"用户需求：{case['intent']}"},
            {"role": "assistant", "content": json.dumps(
                {"template": r.get("template") or "", "explain": r.get("explain") or ""},
                ensure_ascii=False)},
            {"role": "user", "content": fb},
        ]
    v = judge_mod.judge_template((last or {}).get("template") or "", case)
    return {"case_id": case["id"], "tier": case["tier"], "surface": "template",
            "render_ok": v["render_ok"], "semantic_ok": False, "first_pass": False,
            "attempts": max_attempts, "attribution": v["attribution"],
            "probes": v["probes"],
            "elapsed_s": round(time.perf_counter() - started, 2), "rounds": rounds}


async def main_async(args) -> None:
    from app.db import SessionLocal

    from benchmark.judge import JUDGE_VERSION

    cases = load_cases(surface="template")
    RESULTS_DIR = Path(__file__).resolve().parent / "results"
    RESULTS_DIR.mkdir(exist_ok=True)
    async with SessionLocal() as session:
        rows = await pick_provider(session, args.provider)
        row = rows[0]
        override = build_override(row)
        override["temperature"] = args.temperature
        name = safe_name(row)
        out = RESULTS_DIR / f"{name}__{args.variant}__full__template.json"
        results = []
        for i, case in enumerate(cases):
            rs = [await run_case_with_probe_repair(session, case, override, args.max_attempts)
                  for _ in range(args.repeat)]
            passes = [bool(x.get("semantic_ok")) for x in rs]
            best = rs[passes.index(max(set(passes), key=passes.count))]
            results.append({**best, "repeat": args.repeat, "repeat_semantic": passes,
                            "repeat_stable": len(set(passes)) == 1})
            mark = "OK " if best["semantic_ok"] else "FAIL"
            print(f"  [{i+1}/{len(cases)}] {mark} {case['id']} att={best.get('attempts')} "
                  f"{best.get('attribution')}", flush=True)
            out.write_text(json.dumps(
                {"config": name, "model": row.model, "stage": "full", "surface": "template",
                 "variant": args.variant, "temperature": args.temperature,
                 "max_attempts": args.max_attempts, "repeat": args.repeat,
                 "judge_version": JUDGE_VERSION, "results": results,
                 "summary": summarize(results)}, ensure_ascii=False, indent=1), encoding="utf-8")
        s = summarize(results)
        print(f"[{name}] 完成：一次性 {s['one_shot']} 最终 {s['final']} "
              f"救回 {s['rescued_n']} 条 token_in {s['token_in']}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True)
    ap.add_argument("--variant", default="probe_repair")
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--temperature", type=float, default=0.0)
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
