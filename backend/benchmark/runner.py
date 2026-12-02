"""AI 生成基准评测执行器 v2（2026-10-15）。

相对 v1 新增：模型矩阵（--provider）、生成面（--surface）、并发限流、
可用性预筛（--preflight）、零调用重判（--replay）、提示词变体（--variant）、
token 预算硬停（--budget-tokens）、逐探针语义判定与归因。

用法示例：
  cd backend
  .venv/bin/python benchmark/runner.py --stage screen --provider all --preflight
  .venv/bin/python benchmark/runner.py --stage full --provider 5 --surface template --max-attempts 3
  .venv/bin/python benchmark/runner.py --stage full --provider all --replay   # 零 LLM 调用重判

结果落 benchmark/results/<provider>__<variant>__<stage>__<surface>.json。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark import judge as judge_mod  # noqa: E402
from benchmark.cache import ResponseCache, cache_key  # noqa: E402
from benchmark.providers import build_override, pick_provider, safe_name  # noqa: E402
from benchmark.reference import BENCH_FAKER_LOCALE, load_cases  # noqa: E402

BENCHMARK_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BENCHMARK_DIR / "results"
CACHE_PATH = BENCHMARK_DIR / ".cache.json"
CASE_TIMEOUT_S = 600

# 粗筛代表用例（v2）：各档取 1-2 条，覆盖嵌套/条件/大数组/边界/SQL
SCREEN_IDS = {"simple-01", "complex-01", "complex-03", "multidim-04",
              "nested-01", "nested-08", "sql-01"}

# 归因前缀 → 是否属于「上游/环境问题」（Review Focus #5：这类不计入语义分母）
_UPSTREAM_PREFIXES = ("upstream", "timeout")


def is_upstream_failure(attribution: str | None) -> bool:
    """判定失败是否由上游/环境引起（而非模型生成质量）。"""
    return bool(attribution) and attribution.startswith(_UPSTREAM_PREFIXES)


def summarize_tokens(rounds: list[dict]) -> dict:
    """从逐轮 usage 汇总 token。

    token_in 取**合计**而非最后一轮（基线是 max_attempts=3，最后一轮口径不可比）。
    effective_input = prompt_tokens - cached_tokens —— 缓存命中的部分不计费，
    单看 prompt_tokens 会高估成本（审计 I2）。
    """
    tin = tout = cached = 0
    for r in rounds:
        u = (r.get("usage") or {})
        tin += u.get("prompt_tokens") or 0
        tout += u.get("completion_tokens") or 0
        cached += ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
    return {"token_in": tin, "token_out": tout,
            "cached_tokens": cached, "effective_input": tin - cached}


def aggregate_repeats(runs: list[dict]) -> dict:
    """把 N 次重复采样聚成一条结果：**取多数**判定，并保留每次的原始结论。

    `repeat_attributions` 是必需的诊断字段（2026-10-15 实测发现缺失）：
    只留多数那条的归因，就看不出翻转的那次是**上游抖动**还是**模型不稳定**——
    而这两种情况对「配置改动到底有没有效」的结论完全相反。

    平票取**失败**（保守）：质量基准不该把掷硬币的结果记成通过。
    `repeat` 为奇数时不会平票，这条只在偶数时生效。
    """
    if len(runs) == 1:
        return runs[0]
    passes = [bool(x.get("semantic_ok")) for x in runs]
    ok = sum(passes) * 2 > len(passes)
    best = next(x for x, p in zip(runs, passes) if p == ok)
    return {**best, "repeat": len(runs), "repeat_semantic": passes,
            # ⚠️ `first_pass` 也要**逐次**留下（2026-10-15 补，M3 遗留）：
            # 只存多数那条的单布尔，`one_shot` 的噪声底就算不出来——
            # 实验 1 里三个模型的 one_shot 全升，我却只能说「方向一致」，
            # 不能说幅度显著，根因就在这里。
            "repeat_first_pass": [bool(x.get("first_pass")) for x in runs],
            "repeat_attributions": [x.get("attribution") for x in runs],
            "repeat_stable": len(set(passes)) == 1}


def repeat_noise_pp(result: dict, key: str = "repeat_semantic") -> dict | None:
    """实测这份结果**自带**的重复采样抖动（pp）。

    同一配置、同一批用例、同一时间窗内跑 N 次采样 → 每次算一个聚合通过率，
    它们的极差/sd 就是这套配置自己的抖动。没有重复采样时返回 None。

    为什么必须实测：固定噪声底会同时制造**假阳**与**假阴**。实测（2026-10-15，
    repeat=3）：GLM 极差 3.4pp、Kimi 10.0pp、Deepseek 6.7pp——用 ±3pp 判 Kimi，
    纯抖动就会被读成「实验有效」。
    """
    # `key` 可指定要测哪个指标的噪声底：`repeat_semantic`（最终通过率）
    # 或 `repeat_first_pass`（一次性通过率）。**两者抖动不同**——
    # one_shot 的容错为零，通常比 final 更抖（2026-10-15 补）。
    rs = [r for r in (result.get("results") or []) if r.get(key)]
    if not rs:
        return None
    n = max(len(r[key]) for r in rs)
    if n < 2:
        return None
    rates = []
    for i in range(n):
        vals = [bool(r[key][i]) for r in rs if len(r[key]) > i]
        if vals:
            rates.append(sum(vals) / len(vals) * 100.0)
    if len(rates) < 2:
        return None
    return {"n_repeats": n, "rates": [round(x, 1) for x in rates],
            "range_pp": round(max(rates) - min(rates), 1),
            "sd_pp": round(statistics.pstdev(rates), 1)}


def effective_tokens(r: dict) -> int:
    """一条用例的**计费输入 token**，含故障切换的两条腿。

    切换链路会多烧一次调用。若只读 `r["effective_input"]`，主链路的消耗
    会被静默丢弃（`r` 已被替换成备用链路的结果）→ 预算/token 对比偏乐观。
    """
    ft = r.get("failover_tokens")
    if ft:
        return sum(ft.values())
    return r.get("effective_input") or 0


def _rounds_logger(rounds: list[dict]):
    def on_attempt(attempt, err, usage, raw=None):
        raw = raw or {}
        rounds.append({"attempt": attempt, "error": err,
                       "output": raw.get("content", ""),
                       "reasoning": raw.get("reasoning", ""),
                       "usage": usage})
    return on_attempt


# 上游/环境类错误的特征（中文与英文都要覆盖——上游返回的是中文提示）
_UPSTREAM_HINTS = (
    "上游", "upstream", "超时", "timeout", "503", "502", "429", "rate limit",
    # 平台侧「响应里没有可提取的文本」= 上游/模型服务问题（推理模型只回 reasoning
    # 没有 content，间歇出现）。它**不是模板质量问题**——模型没写错模板，是没产出。
    # 实测（2026-10-15）：同一用例三次采样 [True, False, False]，纯属服务端抖动。
    "缺少文本内容",
)


def _error_class(err: str) -> str:
    """把 assist 的错误分成 `upstream`（环境问题）或 `render_fail`（模型产出问题）。"""
    low = str(err).lower()
    return "upstream" if any(h in low or h in str(err) for h in _UPSTREAM_HINTS) else "render_fail"


async def run_template_case(session, case: dict, override: dict, max_attempts: int) -> dict:
    """跑一条模板用例：生成 → 逐探针判定 → 归因。"""
    from app.services.ai_assist import assist

    # ⚠️ `assist()` 的自我校验必须拿到**探针级的请求上下文**。
    # v2 用例把上下文放在 probes 里，case 级没有 `context` —— 原先传 None 会让
    # assist 用空上下文渲染：模板里所有 `request.json.x` 都报「变量未定义」，
    # 于是回喂环路一直在追一个**幻影错误**（2026-10-15 实跑发现：
    # 24 条用例出现「判定通过却归因 render_fail」的矛盾，且每条用例耗时 170-190s）。
    probe = (case.get("probes") or [{}])[0]
    rounds: list[dict] = []
    started = time.perf_counter()
    try:
        result = await asyncio.wait_for(
            assist(session=session, project_id=None, intent=case["intent"],
                   mode=case.get("mode", "json"),
                   context=case.get("context") or probe.get("context"),
                   sample_vars=case.get("sample_vars") or probe.get("sample_vars"),
                   max_attempts=max_attempts,
                   attempt_logger=_rounds_logger(rounds), override=override,
                   faker_locale=BENCH_FAKER_LOCALE),
            timeout=CASE_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        return {"case_id": case["id"], "tier": case["tier"], "surface": "template",
                "render_ok": False, "semantic_ok": False, "first_pass": False,
                "attempts": len(rounds), "attribution": "timeout",
                "elapsed_s": round(CASE_TIMEOUT_S, 1), "rounds": rounds,
                **summarize_tokens(rounds)}
    except Exception as e:  # noqa: BLE001 —— 单条崩溃不该拖垮整轮
        # ⚠️ 不能硬编码 `upstream:` —— 任何异常都算环境故障会**虚高 clean 通过率**
        # （2026-10-15 自查发现）。用 _error_class 按错误内容分类。
        _cls = _error_class(f"{type(e).__name__}: {e}")
        return {"case_id": case["id"], "tier": case["tier"], "surface": "template",
                "render_ok": False, "semantic_ok": False, "first_pass": False,
                "attempts": len(rounds), "attribution": f"{_cls}:{type(e).__name__}: {e}",
                "elapsed_s": round(time.perf_counter() - started, 2), "rounds": rounds,
                **summarize_tokens(rounds)}

    verdict = judge_mod.judge_template(result.get("template") or "", case)
    # 归因以**生产链路的结论**为准：`assist()` 里 lint 先于渲染，而 `judge_case`
    # 直接渲染、绕过 lint —— 于是「lint 拦下的错误」会被显示成「渲染错误」，
    # 归因分析会误导（2026-10-15 实跑发现）。
    attribution = verdict["attribution"]
    if not result.get("render_ok") and result.get("error"):
        # 上游故障必须归成 `upstream:` —— 否则 `is_upstream_failure` 认不出，
        # 会被当成**模型失败**计入语义分母（2026-10-15 实跑：Deepseek-V4-Pro 前 8 条
        # 里 6 条是上游 503，全被算成了模型的问题）。
        attribution = f"{_error_class(result['error'])}:{result['error']}"
    return {
        "case_id": case["id"], "tier": case["tier"], "surface": "template",
        "render_ok": verdict["render_ok"], "semantic_ok": verdict["semantic_ok"],
        "first_pass": verdict["semantic_ok"] and result.get("attempts") == 1,
        "attempts": result.get("attempts"), "attribution": attribution,
        "assist_error": result.get("error"),
        "probes": verdict["probes"],
        "elapsed_s": round(time.perf_counter() - started, 2),
        **summarize_tokens(rounds),
        "rounds": rounds,
    }


def classify_sql_attribution(result: dict, verdict_attr: str) -> str:
    """SQL 用例的最终归因：**上游/环境故障**必须带 `upstream:` 前缀。

    2026-10-16 实测 bug：`generate_sql` 因上游 503 返回 `run_ok=False` 时，
    归因走 `judge_sql` → `sql_fail:#0:run_ok`。于是
      ① `is_upstream_failure` 认不出 → **双链路故障切换从未触发**
         （日志里 `global:` 出现 0 次，而用户明确要求「出现异常则切换至另一条链路」）；
      ② 环境失败被算进 clean 分母 → 基线数字系统性偏低。
    模板面早有 `_error_class` 做这件事，SQL 面漏了。

    ⚠️ **只在 `run_ok=False` 时改判**：模型自己写错 SQL（run_ok=True 但语义不过）
    绝不能洗成环境故障，否则会虚高 clean 通过率（同 `_error_class` 的注释）。
    """
    if result.get("run_ok"):
        return verdict_attr
    err = str(result.get("error") or "")
    if _error_class(err) == "upstream":
        return f"upstream:sql_run: {err[:200]}"
    return verdict_attr


async def run_sql_case(session, case: dict, override: dict, max_attempts: int) -> dict:
    """跑一条 SQL 用例：生成 → 真实试运行 → 形态判定。"""
    from sqlalchemy import select

    from app.models.data_source import DataSource
    from app.services.ai_assist import generate_sql

    rounds: list[dict] = []
    started = time.perf_counter()
    try:
        ds = (await session.execute(
            select(DataSource).where(DataSource.id == case["datasource_id"]))).scalar_one()
        result = await asyncio.wait_for(
            generate_sql(session=session, datasource=ds, intent=case["intent"],
                         max_attempts=max_attempts, attempt_logger=_rounds_logger(rounds),
                         override=override),
            timeout=CASE_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        return {"case_id": case["id"], "tier": case["tier"], "surface": "sql",
                "run_ok": False, "semantic_ok": False, "first_pass": False,
                "attempts": len(rounds), "attribution": "timeout",
                "elapsed_s": round(CASE_TIMEOUT_S, 1), "rounds": rounds,
                **summarize_tokens(rounds)}
    except Exception as e:  # noqa: BLE001
        _cls = _error_class(f"{type(e).__name__}: {e}")   # 同 template：不硬编码 upstream
        return {"case_id": case["id"], "tier": case["tier"], "surface": "sql",
                "run_ok": False, "semantic_ok": False, "first_pass": False,
                "attempts": len(rounds), "attribution": f"{_cls}:{type(e).__name__}: {e}",
                "elapsed_s": round(time.perf_counter() - started, 2), "rounds": rounds,
                **summarize_tokens(rounds)}

    result["row_cap"] = 20          # generate_sql 调 run_db_query 时传的 max_rows
    verdict = judge_mod.judge_sql(result, case)
    return {
        "case_id": case["id"], "tier": case["tier"], "surface": "sql",
        "run_ok": result.get("run_ok"), "semantic_ok": verdict["semantic_ok"],
        "first_pass": verdict["semantic_ok"] and result.get("attempts") == 1,
        "attempts": result.get("attempts"),
        "attribution": classify_sql_attribution(result, verdict["attribution"]),
        "asserts": verdict["asserts"],
        "elapsed_s": round(time.perf_counter() - started, 2),
        **summarize_tokens(rounds),
        "rounds": rounds,
    }


async def run_case_with_failover(sess, case: dict, surface: str, override: dict,
                                 fallback: dict | None, max_attempts: int) -> dict:
    """跑一条用例；主链路上游故障时切备用链路重跑（用户要求：cn/global 双路由）。

    `surface` 是 runner 的 `--surface`（template/sql/all）；用例自身的
    `case["surface"]` 决定用哪个生成器——与 `--surface all` 的语义一致。

    **两个面都要接**：SQL 与响应模板都是用户可见的 AI 生成面，主链路被
    限流时都该自动换链路，而不是直接记成模型失败（2026-10-15 实测缺口：
    原先只有模板面接了 fallback，SQL 面走 else 分支裸跑）。
    """
    runner = (run_template_case
              if surface in ("template", "all") and case.get("surface") == "template"
              else run_sql_case)
    r = await runner(sess, case, override, max_attempts)
    if fallback and is_upstream_failure(r.get("attribution")):
        r2 = await runner(sess, case, fallback, max_attempts)
        r2["failover"] = True
        r2["primary_attribution"] = r.get("attribution")
        r2["failover_tokens"] = {"primary": r.get("effective_input") or 0,
                                 "fallback": r2.get("effective_input") or 0}
        return r2
    return r


def summarize(results: list[dict]) -> dict:
    """按档聚合：渲染/语义/首轮通过率、归因分布、耗时、token。"""
    def rate(sub, key):
        if not sub:
            return None
        return round(sum(1 for r in sub if r.get(key)) / len(sub), 4)

    by_tier: dict[str, dict] = {}
    for tier in sorted({r["tier"] for r in results}):
        sub = [r for r in results if r["tier"] == tier]
        by_tier[tier] = {
            "n": len(sub),
            "render_ok": rate(sub, "render_ok"),
            "semantic_ok": rate(sub, "semantic_ok"),
            "first_pass": rate(sub, "first_pass"),
        }
    attrs: dict[str, int] = {}
    for r in results:
        key = (r.get("attribution") or "unknown").split(":")[0]
        attrs[key] = attrs.get(key, 0) + 1
    # 一次性通过率是**用户体验的真实指标**：用户不会等模型重试 3 轮。
    # 它必须在任何 max_attempts 下都可读——`--max-attempts 1` 时它等于最终通过率，
    # 那正是「看不出差别」的信号，不是「没有这个指标」（2026-10-15 用户指出设计疏漏）。
    # ⚠️ 上游/超时故障**必须排除出语义分母**：独立审计实测（2026-10-15）
    # 一次 503 抖动就足以让同一配置的通过率掉 11.5pp——不排除的话，
    # 「配置间差异」可能全部来自代理抖动，而不是被测对象。
    clean = [r for r in results if not is_upstream_failure(r.get("attribution"))]
    one_shot = rate(clean, "first_pass")
    final = rate(clean, "semantic_ok")
    hard = [r for r in results if r["tier"] != "simple"]
    repeated = [r for r in results if r.get("repeat", 1) > 1]
    unstable = [r["case_id"] for r in repeated if not r.get("repeat_stable")]
    return {
        "n": len(results),
        "n_clean": len(clean),                      # 剔除上游故障后的分母
        "semantic_ok": rate(results, "semantic_ok"),      # 含上游（保留原口径，便于对照）
        "semantic_ok_clean": final,                       # **报告应引用这个**
        "first_pass": rate(results, "first_pass"),
        "first_pass_clean": one_shot,
        "one_shot": one_shot,                     # 首轮就过（用户体验）
        "final": final,                           # N 轮内最终过（系统能力）
        # 救回用**计数**而不是比率：比率相减有浮点舍入（0.6667-0.3333=0.3334）
        "rescued_n": sum(1 for r in results
                         if r.get("semantic_ok") and not r.get("first_pass")),
        "attempts_hist": {str(k): v for k, v in sorted(
            __import__("collections").Counter(
                r.get("attempts") for r in results).items())},
        "hard_semantic_ok": rate(hard, "semantic_ok"),
        "hard_first_pass": rate(hard, "first_pass"),
        "by_tier": by_tier,
        "attribution": attrs,
        "token_in": sum(r.get("token_in") or 0 for r in results),
        "token_out": sum(r.get("token_out") or 0 for r in results),
        "cached_tokens": sum(r.get("cached_tokens") or 0 for r in results),
        "effective_input": sum(r.get("effective_input") or 0 for r in results),
        "elapsed_s": round(sum(r.get("elapsed_s") or 0 for r in results), 1),
        # 噪声底：重复采样下结论翻转的用例数（0 = 该配置下测量稳定）
        "repeat_n": (repeated[0].get("repeat") if repeated else 1),
        "unstable_cases": unstable,
        "unstable_ratio": (round(len(unstable) / len(repeated), 4) if repeated else None),
    }


def apply_variant(name: str | None) -> None:
    """把变体注入 ai_assist（monkeypatch build_system_prompt）。"""
    if not name or name == "baseline":
        return
    from app.services import ai_assist

    from benchmark.variants import load_json_variant, load_variant

    spec = load_json_variant(name)
    if spec is not None:
        from benchmark.variants.sections import apply_variant as assemble, render_sections

        def patched(intent="", knowledge_text="", ui_lang="zh", mode="json"):
            parts = render_sections(intent=intent, knowledge_text=knowledge_text,
                                    ui_lang=ui_lang, mode=mode)
            return assemble(parts, spec)

        ai_assist.build_system_prompt = patched
        return
    ai_assist.build_system_prompt = load_variant(name)


async def _run_provider(session, provider_row, cases, args, cache, out_path=None) -> dict:
    """跑一个 provider 的全部用例（受信号量限流）。

    out_path 不为空时**每跑完一条就落盘**——长跑中途挂掉不会丢已有结果
    （2026-10-15 实测：一次 5 模型基线在第 3 个模型上静默死掉，因只在整轮结束才写盘，
    前两个模型的进度虽然保住了，但那一轮的部分结果全丢）。
    """
    override = build_override(provider_row)
    if args.temperature is not None:
        # 覆盖 DB 行（表里根本没有 temperature 列，不覆盖就是服务端默认 0.2）。
        # 基准比较必须固定温度，否则单次采样下「修好/修坏」可能全是噪声。
        override["temperature"] = args.temperature
    name = safe_name(provider_row)
    results: list[dict] = []
    spent = 0

    def payload() -> dict:
        from benchmark.judge import JUDGE_VERSION

        return {"config": name, "model": provider_row.model, "stage": args.stage,
                "surface": args.surface, "variant": args.variant or "baseline",
                "temperature": args.temperature, "max_attempts": args.max_attempts,
                "repeat": repeat,
                # 口径版本：跨版本的数字**不可比**（策略 v2 硬规则）
                "judge_version": JUDGE_VERSION,
                "results": results, "summary": summarize(results)}

    repeat = max(1, getattr(args, "repeat", 1) or 1)

    # 双路由：主链路被限流/故障时自动切另一条（用户要求，2026-10-15）
    from benchmark.providers import override_for_model, route_variants
    routes = route_variants(provider_row.model)
    fallback = override_for_model(override, routes[1]) if len(routes) > 1 else None

    async def one(sess, case):
        """跑一条用例（含重复采样）。**必须传自己的 session**——见下方并发说明。"""
        nonlocal spent
        runs = []
        for _ in range(repeat):
            r = await run_case_with_failover(
                sess, case, args.surface, override, fallback, args.max_attempts)
            # 两条腿都计入（切换链路 = 多烧一次调用）
            spent += effective_tokens(r)
            runs.append(r)
        # 重复采样：取多数判定，并留下每次的语义结论与归因（噪声底/翻转原因可直读）
        return aggregate_repeats(runs)

    # ⚠️ 并发必须**每条用例一个 session**：`assist()` 会 `await session.commit()`，
    # AsyncSession 不是并发安全的（2026-10-15 实跑踩到：共用 session 会让
    # resolve_ai_settings 全部失败）。原先这里是 for 循环里 await，
    # 那个 semaphore 其实没起作用、--concurrency 是摆设。
    async def one_with_session(case):
        from app.db import SessionLocal

        async with SessionLocal() as own_session:
            return await one(own_session, case)

    done = 0
    for chunk_start in range(0, len(cases), args.concurrency):
        if args.budget_tokens and spent > args.budget_tokens:
            print(f"  [预算耗尽] 已用 {spent} effective_input tokens，停止")
            break
        chunk = cases[chunk_start : chunk_start + args.concurrency]
        batch = await asyncio.gather(*[one_with_session(c) for c in chunk])
        for r in batch:
            results.append(r)
            done += 1
            if out_path is not None:
                out_path.write_text(json.dumps(payload(), ensure_ascii=False, indent=1),
                                    encoding="utf-8")
            mark = "OK " if r.get("semantic_ok") else (
                "UP " if is_upstream_failure(r.get("attribution")) else "FAIL")
            print(f"  [{done}/{len(cases)}] {mark} {r['case_id']} att={r.get('attempts')} "
                  f"{r.get('elapsed_s')}s {str(r.get('attribution'))[:60]}")
    return payload()


def replay_template_case(case: dict, raw_output: str, prev: dict) -> dict:
    """用已保存的模型原始回复**重判**（零 LLM 调用）。

    用途：改断言、改归因逻辑、重出报告时不必重跑模型。
    """
    from app.services.ai_assist import _extract_template_payload, normalize_template

    try:
        parsed = _extract_template_payload(raw_output or "", mode=case.get("mode", "json"))
    except Exception as e:  # noqa: BLE001
        return {**prev, "case_id": case["id"], "tier": case["tier"], "surface": "template",
                "render_ok": False, "semantic_ok": False, "first_pass": False,
                "attribution": f"parse_fail:{type(e).__name__}"}
    # ⚠️ 必须走与 live 同一条归一化：assist() 会把 `${request..x}` 自动修正后渲染，
    # replay 若直接判原始回复，同一份基线会出现 **live 判 PASS、replay 判 FAIL**
    # （2026-10-15 实测确认）——`--replay` 是文档化的一等模式，偏悲观就等于重判不可信。
    verdict = judge_mod.judge_template(normalize_template(parsed["template"]), case)
    return {**prev, "case_id": case["id"], "tier": case["tier"], "surface": "template",
            "render_ok": verdict["render_ok"], "semantic_ok": verdict["semantic_ok"],
            "first_pass": verdict["semantic_ok"] and prev.get("attempts") == 1,
            "attribution": verdict["attribution"], "probes": verdict["probes"]}


def replay_provider(out_path: Path, cases: list[dict]) -> dict:
    """读历史结果 → 逐条重判 → 写回（全程零 LLM 调用）。"""
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in cases}
    replayed: list[dict] = []
    for prev in payload.get("results", []):
        case = by_id.get(prev["case_id"])
        if case is None:
            replayed.append(prev)          # 本轮不跑的用例原样保留
            continue
        rounds = prev.get("rounds") or []
        raw = rounds[-1].get("output", "") if rounds else ""
        replayed.append(replay_template_case(case, raw, prev))
    payload["results"] = replayed
    payload["summary"] = summarize(replayed)
    payload["replayed"] = True
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return payload


async def main_async(args) -> None:
    ids = SCREEN_IDS if args.stage == "screen" else None
    cases = load_cases(tiers=args.tier.split(",") if args.tier else None)
    if ids:
        cases = [c for c in cases if c["id"] in ids]
    if args.surface in ("template", "sql"):
        cases = [c for c in cases if c.get("surface") == args.surface]
    # 只跑指定用例（2026-10-16 加）：**改动只影响少数用例时，不必重跑全部**。
    # 判据是「哪些用例的参考模板或探针请求体里带撞名键/整包回显」——
    # 全量重跑 31 条 × 3 轮 × 2 模型要 36 分钟，只跑 2 条只要 3 分钟。
    if getattr(args, "case_ids", None):
        _want = {x.strip() for x in args.case_ids.split(",") if x.strip()}
        _miss = _want - {c["id"] for c in cases}
        if _miss:
            raise SystemExit(f"--case-ids 里有不存在的用例：{sorted(_miss)}")
        cases = [c for c in cases if c["id"] in _want]
    RESULTS_DIR.mkdir(exist_ok=True)
    apply_variant(args.variant)

    from app.db import SessionLocal

    # --replay：只重判历史结果，零 LLM 调用（改断言/改归因/重出报告时用）
    if args.replay:
        pattern = args.replay_glob or "*__baseline__*"
        targets = sorted(RESULTS_DIR.glob(pattern))
        if not targets:
            print(f"没有匹配 {pattern!r} 的历史结果")
            return
        for path in targets:
            payload = replay_provider(path, cases)
            s = payload["summary"]
            # 同主路径：打 clean 数字 + 上游故障条数（别让代理抖动看起来像模型退化）
            print(f"[{path.name}] 重判完成：final {s.get('final')} one_shot {s.get('one_shot')} "
                  f"（有效 {s.get('n_clean')}/{s.get('n')}，"
                  f"上游故障 {s.get('n', 0) - s.get('n_clean', 0)}）")
        print("（全程零 LLM 调用）")
        return

    async with SessionLocal() as session:
        rows = await pick_provider(session, args.provider)
        if not rows:
            print(f"没有匹配 {args.provider!r} 的可用配置")
            return
        print(f"用例 {len(cases)} 条 × provider {len(rows)} 个")

        if args.preflight:
            available = []
            for row in rows:
                try:
                    override = build_override(row)
                except ValueError as e:
                    print(f"  跳过（配置不可用）：{e}")
                    continue
                probe = next((c for c in cases if c["id"] == "simple-01"), None)
                if probe is None:
                    available.append(row)
                    continue
                r = await run_template_case(session, probe, override, 1)
                if is_upstream_failure(r.get("attribution")):
                    print(f"  预筛剔除 {safe_name(row)}：{r.get('attribution')}")
                else:
                    available.append(row)
            rows = available
            print(f"预筛后可用 provider：{len(rows)} 个")

        cache = ResponseCache(CACHE_PATH)
        for row in rows:
            name = safe_name(row)
            out_path = RESULTS_DIR / f"{name}__{args.variant or 'baseline'}__{args.stage}__{args.surface}.json"
            print(f"[{name}] 开始")
            try:
                payload = await _run_provider(session, row, cases, args, cache, out_path)
            except Exception as e:  # noqa: BLE001 —— 单个 provider 崩掉不拖垮整轮
                print(f"[{name}] 崩了：{type(e).__name__}: {e}")
                continue
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            s = payload["summary"]
            # ⚠️ 必须打**剔除上游故障后**的数字，并显式报上游故障条数。
            # 原先打的是 `semantic_ok`（把上游故障算成模型失败）：2026-10-15
            # Deepseek 跑到一半代理挂了 18/30 条，日志显示「语义 0.3667」，
            # 看着像模型崩了 63pp——**差点据此报出一个完全虚假的结论**。
            _n, _nc = s.get("n", 0), s.get("n_clean", 0)
            _up = _n - _nc
            print(f"[{name}] 完成：final {s.get('final')} one_shot {s.get('one_shot')} "
                  f"（有效 {_nc}/{_n}，上游故障 {_up}）"
                  f" tokens(eff) {s['effective_input']}")
        cache.save()
    print("结果目录：", RESULTS_DIR)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["screen", "full"],
                    help="replay 模式下可不填")
    ap.add_argument("--provider", default="all")
    ap.add_argument("--surface", choices=["template", "sql", "all"], default="template")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--repeat", type=int, default=1,
                    help="每条用例重复采样 N 次取多数（压噪声底；N=1 时不重复）")
    ap.add_argument("--temperature", type=float,
                    help="覆盖采样温度。基准比较建议 0（默认不传=服务端 0.2）")
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--max-attempts", type=int, default=3,
                    help="默认 3：这样「一次性通过率」与「N 轮内通过率」两个指标都能读到；"
                         "设 1 会让两者恒等，看不到回喂的贡献")
    ap.add_argument("--variant")
    ap.add_argument("--replay", action="store_true",
                    help="只重判历史结果，零 LLM 调用")
    ap.add_argument("--replay-glob", help="replay 时的结果文件通配（缺省 *__baseline__*）")
    ap.add_argument("--budget-tokens", type=int)
    ap.add_argument("--tier")
    ap.add_argument("--case-ids", help="只跑这些用例（逗号分隔），缺省跑全部")
    args = ap.parse_args()
    if not args.replay and not args.stage:
        ap.error("非 replay 模式下 --stage 必填")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
