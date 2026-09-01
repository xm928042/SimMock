"""AI 生成基准评测执行器（2026-08-31）。

进程内直调 assist()（真实 LLM 调用），逐轮采集错误/耗时/usage。
纯机械执行，零 agent token。

用法：
  python benchmark/runner.py --stage screen            # 粗筛：screen 用例 × 12 配置
  python benchmark/runner.py --stage full --config thinking-off_mt4000_current
  python benchmark/runner.py --stage full              # 精评：全用例 × top 配置

结果落 benchmark/results/<config>__<stage>.json；已有用例自动跳过（断点续跑）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from app.errors import AppError  # noqa: E402
from app.services import ai_assist  # noqa: E402


def error_category(msg: str) -> str:
    """错误归类（分析维度）：截断/语法/JSON解析/上游/其它。"""
    m = msg or ""
    if "max_tokens" in m or "截断" in m:
        return "max_tokens_truncated"
    if "template_syntax_error" in m:
        return "template_syntax"
    if "无法解析" in m and "JSON" in m:
        return "json_parse"
    if "上游" in m or "AI 服务" in m or "API Key" in m:
        return "upstream"
    return "other"

BENCHMARK_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BENCHMARK_DIR / "results"
CASES_DIR = BENCHMARK_DIR / "cases"
CASE_TIMEOUT_S = 600

# 12 配置网格（spec：thinking 2 × max_tokens 3 × prompt 2）
CONFIGS: dict[str, dict] = {}
for thinking in ("enabled", "disabled"):
    for mt in (2000, 4000, 8000):
        for variant in ("current", "enhanced"):
            name = f"thinking-{thinking}_mt{mt}_{variant}"
            CONFIGS[name] = {"thinking": thinking, "max_tokens": mt, "prompt_variant": variant}
# 生产形态：不带 thinking 参数（DS/新模型不需要也不支持 thinking 开关参数）
for mt in (4000, 8000):
    for variant in ("current", "enhanced"):
        name = f"production_mt{mt}_{variant}"
        CONFIGS[name] = {"thinking": None, "max_tokens": mt, "prompt_variant": variant}

# 粗筛代表用例（覆盖四类 tier 各 1-2 条，由 cases 文件 id 指定）
SCREEN_IDS = {
    "simple-01", "complex-01", "complex-03", "multidim-01", "adversarial-01",
}


def load_cases(tiers: list[str] | None = None, ids: set[str] | None = None) -> list[dict]:
    cases: list[dict] = []
    for f in sorted(CASES_DIR.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        cases.extend(data.get("cases", []))
    if tiers:
        cases = [c for c in cases if c["tier"] in tiers]
    if ids:
        cases = [c for c in cases if c["id"] in ids]
    return cases


def build_payload_config(config: dict, monkey: dict | None = None) -> None:
    """把评测配置应用到 ai_assist 模块（runner 运行期生效）。"""
    ai_assist._benchmark_max_tokens = config["max_tokens"]
    ai_assist._benchmark_thinking = config["thinking"]


async def run_case(case: dict, config: dict, session) -> dict:
    """跑单条用例，返回逐轮数据与最终结果。"""
    from app.services.ai_assist import assist

    rounds: list[dict] = []

    def on_attempt(attempt: int, err: str | None, usage: dict, raw_output: dict | None = None) -> None:
        raw = raw_output or {}
        rounds.append({
            "attempt": attempt,
            "error": err,
            "output": raw.get("content", ""),
            "reasoning": raw.get("reasoning", ""),
            "usage": usage,
        })

    started = time.perf_counter()
    try:
        result = await asyncio.wait_for(
            assist(
                session=session,
                project_id=None,  # None → resolve 走公共配置/env
                intent=case["intent"],
                mode=case["validate"].get("mode", "json"),
                context=case.get("context"),
                sample_vars=case.get("sample_vars"),
                max_attempts=3,
                prompt_variant=config["prompt_variant"],
                attempt_logger=on_attempt,
            ),
            timeout=CASE_TIMEOUT_S,
        )
        elapsed = time.perf_counter() - started
    except AppError as e:
        # assist 抛出的业务错误（如 max_tokens 截断）= 该配置下的真实失败样本，
        # 记录归类后继续——评测不能因单条崩溃
        return {"case_id": case["id"], "tier": case["tier"], "render_ok": False,
                "attempts": rounds[-1]["attempt"] if rounds else 0,
                "error": e.message, "error_category": error_category(e.message),
                "rounds": rounds, "elapsed_s": round(time.perf_counter() - started, 2)}
    except asyncio.TimeoutError:
        return {"case_id": case["id"], "error": "评测超时(600s)", "timed_out": True,
                "rounds": rounds, "elapsed_s": round(CASE_TIMEOUT_S, 1)}

    final_usage = rounds[-1]["usage"] if rounds else {}
    return {
        "case_id": case["id"],
        "tier": case["tier"],
        "render_ok": result["render_ok"],
        "attempts": result["attempts"],
        "error": result["error"],
        "first_pass": result["render_ok"] and result["attempts"] == 1,
        "elapsed_s": round(elapsed, 2),
        "error_category": error_category(result["error"]) if result["error"] else None,
        "rounds": rounds,
        "token_in": final_usage.get("prompt_tokens"),
        "token_out": final_usage.get("completion_tokens"),
    }


async def main_async(args) -> None:
    ids = SCREEN_IDS if args.stage == "screen" else None
    cases = load_cases(tiers=args.tier.split(",") if args.tier else None, ids=ids)
    config_names = [args.config] if args.config else list(CONFIGS)
    RESULTS_DIR.mkdir(exist_ok=True)

    from app.db import SessionLocal

    for name in config_names:
        config = CONFIGS[name]
        out_path = RESULTS_DIR / f"{name}__{args.stage}.json"
        done: dict[str, dict] = {}
        if out_path.exists():  # 断点续跑
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            done = {r["case_id"]: r for r in prev.get("results", []) if not r.get("timed_out")}
        remaining = [c for c in cases if c["id"] not in done]
        print(f"[{name}] 用例 {len(cases)} 条，已完成 {len(done)}，待跑 {len(remaining)}")
        results = list(done.values())
        for i, case in enumerate(remaining):
            build_payload_config(config)
            async with SessionLocal() as session:
                r = await run_case(case, config, session)
            results.append(r)
            tmp = {"config": name, "stage": args.stage, "results": results}
            out_path.write_text(json.dumps(tmp, ensure_ascii=False, indent=1), encoding="utf-8")
            mark = "OK " if r.get("render_ok") else ("TIMEOUT" if r.get("timed_out") else "FAIL")
            print(f"  [{i+1}/{len(remaining)}] {mark} {r['case_id']} attempts={r.get('attempts')} "
                  f"{r.get('elapsed_s', '?')}s err={str(r.get('error'))[:60]}")
    print("完成。结果目录：", RESULTS_DIR)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["screen", "full"], required=True)
    ap.add_argument("--config", help="指定单个配置名；缺省 = 全部配置")
    ap.add_argument("--tier", help="逗号分隔 tier 过滤")
    asyncio.run(main_async(ap.parse_args()))
