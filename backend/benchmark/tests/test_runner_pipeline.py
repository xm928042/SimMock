"""runner 管线自测：缓存/归因分类/token 汇总（零 token、不调 LLM）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.cache import ResponseCache


def test_cache_roundtrip(tmp_path):
    c = ResponseCache(tmp_path / "c.json")
    assert c.get("k1") is None
    c.put("k1", "hello")
    assert c.get("k1") == "hello"
    c.save()
    c2 = ResponseCache(tmp_path / "c.json")
    assert c2.get("k1") == "hello"


def test_cache_tolerates_corrupt_file(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{not json", encoding="utf-8")
    c = ResponseCache(p)          # 不该抛
    assert c.get("k") is None
    c.put("k", "v")
    c.save()
    assert ResponseCache(p).get("k") == "v"


def test_cache_key_is_stable():
    from benchmark.cache import cache_key
    a = cache_key("prov-1", "sys prompt", "user prompt", 4000)
    b = cache_key("prov-1", "sys prompt", "user prompt", 4000)
    assert a == b
    assert cache_key("prov-2", "sys prompt", "user prompt", 4000) != a
    # 改了 max_tokens 必须换键，否则取到陈旧回复
    assert cache_key("prov-1", "sys prompt", "user prompt", 8000) != a


def test_summarize_tokens_sums_rounds_and_subtracts_cache():
    # 审计 I3/I2：token_in 必须是合计（不是最后一轮），且要能算出 effective_input
    from benchmark.runner import summarize_tokens
    rounds = [
        {"usage": {"prompt_tokens": 1000, "completion_tokens": 100,
                   "prompt_tokens_details": {"cached_tokens": 600}}},
        {"usage": {"prompt_tokens": 1200, "completion_tokens": 150,
                   "prompt_tokens_details": {"cached_tokens": 800}}},
    ]
    got = summarize_tokens(rounds)
    assert got["token_in"] == 2200 and got["token_out"] == 250
    assert got["cached_tokens"] == 1400
    assert got["effective_input"] == 800


def test_summarize_tokens_tolerates_missing_usage():
    from benchmark.runner import summarize_tokens
    assert summarize_tokens([]) == {"token_in": 0, "token_out": 0,
                                    "cached_tokens": 0, "effective_input": 0}
    assert summarize_tokens([{}])["token_in"] == 0


def test_is_upstream_failure_classification():
    # Review Focus #5：上游/超时类失败必须能与「模型生成质量差」区分开
    from benchmark.runner import is_upstream_failure
    assert is_upstream_failure("upstream:429 rate limited") is True
    assert is_upstream_failure("timeout") is True
    assert is_upstream_failure("assert_fail:nested-01#0:eq") is False
    assert is_upstream_failure("render_fail:lint_switch_not_array") is False
    assert is_upstream_failure("ok") is False
    assert is_upstream_failure(None) is False


def test_screen_ids_are_defined_for_v2():
    """粗筛用例必须真实存在于 v2 用例集里，否则 screen 阶段空跑。"""
    from benchmark.reference import load_cases
    from benchmark.runner import SCREEN_IDS
    known = {c["id"] for c in load_cases()}
    missing = SCREEN_IDS - known
    assert not missing, f"SCREEN_IDS 里有不存在的用例：{missing}"


def test_replay_provider_rejudges_without_llm(tmp_path):
    """--replay 必须真重判历史回复（零 LLM），而不是照常调模型。"""
    import json

    from benchmark.runner import replay_provider

    case = {"id": "c1", "tier": "simple", "surface": "template", "mode": "json",
            "probes": [{"name": "a", "context": {"method": "GET", "path": "/"},
                        "expect": [{"path": "$.v", "op": "eq", "value": 1}]}]}
    payload = {"config": "x", "results": [{
        "case_id": "c1", "tier": "simple", "attempts": 1, "semantic_ok": False,
        "attribution": "assert_fail:a#0:eq", "elapsed_s": 1.0, "token_in": 10,
        "rounds": [{"output": '{"template": "{\\"v\\": 1}"}'}]}]}
    path = tmp_path / "r.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    out = replay_provider(path, [case])
    assert out["replayed"] is True
    r = out["results"][0]
    # 原结果是 False（旧断言），重判后应变成 True —— 证明真的重判了
    assert r["semantic_ok"] is True and r["attribution"] == "ok"
    assert out["summary"]["semantic_ok"] == 1.0


def test_replay_provider_keeps_unknown_cases(tmp_path):
    import json

    from benchmark.runner import replay_provider
    payload = {"config": "x", "results": [{"case_id": "gone", "tier": "simple",
                                           "semantic_ok": True, "rounds": []}]}
    path = tmp_path / "r.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    out = replay_provider(path, [])
    assert out["results"][0]["case_id"] == "gone"


def test_summarize_reports_noise_floor():
    """--repeat 的噪声统计：翻转用例数必须能从 summary 直接读出。"""
    from benchmark.runner import summarize
    results = [
        {"case_id": "stable", "tier": "nested", "semantic_ok": True,
         "repeat": 3, "repeat_semantic": [True, True, True], "repeat_stable": True},
        {"case_id": "flaky", "tier": "nested", "semantic_ok": True,
         "repeat": 3, "repeat_semantic": [True, False, True], "repeat_stable": False},
        {"case_id": "single", "tier": "simple", "semantic_ok": True},
    ]
    s = summarize(results)
    assert s["repeat_n"] == 3
    assert s["unstable_cases"] == ["flaky"]
    assert s["unstable_ratio"] == 0.5


def test_summarize_without_repeat_has_no_noise_fields():
    from benchmark.runner import summarize
    s = summarize([{"case_id": "a", "tier": "simple", "semantic_ok": True}])
    assert s["repeat_n"] == 1 and s["unstable_cases"] == [] and s["unstable_ratio"] is None


def test_attribution_prefers_assist_error_over_rejudge():
    """归因必须反映生产链路：assist() 里 lint 先于渲染。

    直接 judge_case 会绕过 lint，把「lint 拦下的错误」显示成渲染错误。
    这里用源码级断言钉住这个口径（真正跑一次 LLM 成本高）。
    """
    import inspect

    from benchmark import runner
    src = inspect.getsource(runner.run_template_case)
    assert "assist_error" in src
    assert 'if not result.get("render_ok") and result.get("error")' in src, (
        "归因必须优先采用 assist() 的错误（含 lint），而不是 judge_case 的渲染错误")


def test_template_case_passes_probe_context_to_assist():
    """`assist()` 的自我校验必须拿到探针级上下文。

    实跑踩到：v2 用例的上下文在 probes 里、case 级没有 `context`，
    原先传 None → assist 用空上下文渲染 → 所有 `request.json.x` 报「变量未定义」
    → 回喂环路追幻影错误（24 条「判定通过却归因 render_fail」的矛盾）。
    """
    import inspect

    from benchmark import runner
    src = inspect.getsource(runner.run_template_case)
    assert 'case.get("context") or probe.get("context")' in src, \
        "assist 必须回落到探针级 context"
    assert 'probe.get("sample_vars")' in src, "sample_vars 同样要回落"


def test_error_class_separates_upstream_from_model_faults():
    """上游 503/超时必须归成 upstream，否则会被当成模型失败计入语义分母。

    实跑踩到：Deepseek-V4-Pro 前 8 条里 6 条是上游 503，归因却写成 `render_fail:`，
    `is_upstream_failure` 认不出 → 被算成模型的问题。
    """
    from benchmark.runner import _error_class, is_upstream_failure
    assert _error_class("上游 AI 服务返回 503：upstream timed out: rotation") == "upstream"
    assert _error_class("AI 服务请求超时（timeout=60s）") == "upstream"
    assert _error_class("rate limit exceeded") == "upstream"
    assert _error_class("[template_syntax_error] 表达式语法错误") == "render_fail"
    assert _error_class("[lint_js_operator] 用了 &&") == "render_fail"
    # 归因前缀必须能被 is_upstream_failure 认出
    assert is_upstream_failure("upstream:上游 AI 服务返回 503") is True


def test_summary_exposes_one_shot_and_rescued():
    """一次性通过率必须是一等指标，且与「最终通过」分开。

    用户 2026-10-15 指出：所有基线跑在 --max-attempts 1 下，
    首轮通过 ≡ 最终通过，这个关键指标在构造上不可见。
    """
    from benchmark.runner import summarize
    results = [
        {"case_id": "a", "tier": "nested", "semantic_ok": True, "first_pass": True, "attempts": 1},
        {"case_id": "b", "tier": "nested", "semantic_ok": True, "first_pass": False, "attempts": 2},
        {"case_id": "c", "tier": "nested", "semantic_ok": False, "first_pass": False, "attempts": 3},
    ]
    s = summarize(results)
    assert s["one_shot"] == round(1 / 3, 4), "一次性 = 首轮就过"
    assert s["final"] == round(2 / 3, 4), "最终 = N 轮内过"
    assert s["rescued_n"] == 1, "救回 = 最终过但非首轮过的条数"
    assert s["attempts_hist"] == {"1": 1, "2": 1, "3": 1}


def test_pipeline_selftest_with_mock_llm():
    """管线自测（零 token）：用假 LLM 走完整 run_template_case 链路。

    这是因子表 F-b（harness 正确性）的控制手段——**当初有这个测试就能抓住幻影 bug**：
    它会断言 `assist()` 收到的是探针级 context，而不是 None。
    """
    import asyncio
    import json
    from pathlib import Path

    from benchmark.reference import load_cases
    from benchmark.runner import run_template_case, summarize

    case = next(c for c in load_cases() if c["id"] == "nested-01")
    ref = json.loads((Path(__file__).resolve().parents[1] / "cases" / "v2" / "_reference"
                      / "nested-01.json").read_text(encoding="utf-8"))["template"]

    import app.services.ai_assist as A
    seen: dict = {}

    async def fake_assist(**kw):
        seen.update(kw)
        return {"template": ref, "explain": "", "syntax_notes": [], "render_ok": True,
                "sample_output": None, "error": None, "attempts": 1,
                "thinking_nodes": [], "usage": {}}

    class _S:
        async def commit(self):
            pass

    orig = A.assist
    A.assist = fake_assist
    try:
        r = asyncio.run(run_template_case(_S(), case,
                                          {"api_key": "x", "base_url": "http://x", "model": "m"}, 1))
    finally:
        A.assist = orig

    # ① 最关键：必须传探针级 context（幻影 bug 就是这里传了 None）
    assert seen.get("context") is not None, "assist 必须收到探针级 context"
    assert seen["context"].get("headers"), "探针的 headers 必须传进去"
    # ② 判定链路要能跑通并给出三件套
    assert r["semantic_ok"] is True and r["attribution"] == "ok"
    s = summarize([r])
    assert s["one_shot"] == 1.0 and s["final"] == 1.0 and s["rescued_n"] == 0


def test_summary_excludes_upstream_from_semantic_denominator():
    """上游故障必须排除出语义分母。

    独立审计实测（2026-10-15）：一次 503 抖动让同一温度 0 配置的通过率掉 11.5pp。
    不排除的话，「配置间差异」可能全来自代理抖动而非被测对象。
    """
    from benchmark.runner import summarize
    results = [
        {"case_id": "ok1", "tier": "nested", "semantic_ok": True, "first_pass": True, "attribution": "ok"},
        {"case_id": "bad", "tier": "nested", "semantic_ok": False, "first_pass": False,
         "attribution": "assert_fail:a#0:eq"},
        {"case_id": "up1", "tier": "nested", "semantic_ok": False, "first_pass": False,
         "attribution": "upstream:上游 AI 服务返回 503"},
        {"case_id": "up2", "tier": "nested", "semantic_ok": False, "first_pass": False,
         "attribution": "timeout"},
    ]
    s = summarize(results)
    assert s["n"] == 4 and s["n_clean"] == 2, "上游故障要排除出分母"
    assert s["semantic_ok_clean"] == 0.5, "剔除上游后：1 过 / 2 有效 = 0.5"
    assert s["semantic_ok"] == 0.25, "含上游的旧口径保留，便于对照"


def test_exception_attribution_uses_error_class_not_hardcoded_upstream():
    """异常归因不能硬编码 upstream——否则任何异常都剔出分母，虚高 clean 通过率。

    2026-10-15 自查发现：`except Exception` 分支原写死 `upstream:`，
    连「intent 不能为空」这类业务错都会被当成环境故障。
    """
    import inspect

    from benchmark import runner
    src = inspect.getsource(runner.run_template_case)
    assert '_cls = _error_class(' in src, "异常分支必须走 _error_class"
    assert 'f"upstream:{type(e).__name__}' not in src, "不能硬编码 upstream 前缀"


def test_missing_text_content_counts_as_upstream():
    """「响应缺少文本内容」是上游/模型服务问题，不是模板质量。

    实测（2026-10-15）：同一用例三次采样 [True, False, False]——纯服务端抖动
    （推理模型间歇性只回 reasoning、没有 content）。计入模型质量会污染读数。
    但它**不能**被无差别地算上游：见
    test_exception_attribution_uses_error_class_not_hardcoded_upstream。
    """
    from benchmark.runner import _error_class, is_upstream_failure
    assert _error_class("AppError: AI 服务响应缺少文本内容（choices[0].message.content 为空）") == "upstream"
    assert is_upstream_failure("upstream:AppError: AI 服务响应缺少文本内容") is True
    # 业务错仍算模型侧
    assert _error_class("AppError: intent 不能为空") == "render_fail"


def test_completion_line_reports_clean_rates_and_upstream_count():
    """2026-10-15 实测教训：Deepseek 跑到一半代理挂了 18/30 条，
    完成行显示「语义 0.3667」，看着像模型崩了 63pp——差点据此报出虚假结论。

    完成行必须打**剔除上游故障后**的数字，并显式报上游故障条数。
    """
    import inspect

    from benchmark import runner

    src = inspect.getsource(runner.main_async)
    assert "n_clean" in src, "完成行必须报有效样本数"
    assert "上游故障" in src, "完成行必须显式报上游故障条数"
    # 两条完成行（主路径 / replay）都要报 clean 数字
    assert src.count("n_clean") >= 2, "主路径与 replay 的完成行都要报有效样本数"
    assert src.count("上游故障") >= 2, "两条完成行都要显式报上游故障条数"


def test_generate_sql_reports_usage_so_tokens_are_not_always_zero():
    """守卫：SQL 面必须回传 usage。

    2026-10-15 实跑发现：`generate_sql` **声明了 `attempt_logger` 却从不调用**，
    于是 `rounds` 恒空 → `summarize_tokens` 恒返回 0 → **SQL 基线的 token 永远是 0**，
    任何 token 对比都做不了。与 `prompt_variant` 那个死参数同一类错。
    """
    import inspect

    from app.services.ai_assist import generate_sql

    src = inspect.getsource(generate_sql)
    assert "attempt_logger(" in src, "generate_sql 从不调用 attempt_logger——token 会恒为 0"
    # 至少要覆盖「成功」与「试运行失败」两条路径
    assert src.count("attempt_logger(") >= 2, "失败轮次的 token 也要回传"
