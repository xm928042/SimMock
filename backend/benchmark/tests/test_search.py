"""机械搜索单测（零 token：不调 LLM，用假结果）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.search import generate_variants, pareto_compare
from benchmark.variants.sections import DEFAULT_ORDER


def test_generate_variants_is_deterministic_and_covers_disable():
    base = {"order": list(DEFAULT_ORDER)}
    vs = generate_variants(base, level=1)
    assert len(vs) >= 4
    assert vs == generate_variants(base, level=1)
    # 至少有一个变体关掉了函数详情
    assert any("fn_details" in (v.get("disable") or []) for v in vs)
    # 至少有一个变体压缩函数目录
    assert any(v.get("compact_fn_catalog") for v in vs)
    # 基线自身也在候选里（便于帕累托对齐）
    assert any(not v.get("disable") and not v.get("compact_fn_catalog") for v in vs)


def test_generate_variants_never_reorders_stable_prefix():
    """spec §8.4：重排会击穿前缀缓存，变异算子不得产出重排。"""
    base = {"order": list(DEFAULT_ORDER)}
    for v in generate_variants(base, level=2):
        order = v.get("order")
        if order is None:
            continue
        it = iter(base["order"])
        assert all(k in it for k in order), f"变体重排了段落：{order}"


def test_generate_variants_never_disables_protocol():
    base = {"order": list(DEFAULT_ORDER)}
    for v in generate_variants(base, level=2):
        assert "protocol" not in (v.get("disable") or []), "protocol 是提示词主体，不可关"


def test_pareto_compare_counts_per_case_wins():
    a = {"results": [{"case_id": "c1", "semantic_ok": True}, {"case_id": "c2", "semantic_ok": False}]}
    b = {"results": [{"case_id": "c1", "semantic_ok": False}, {"case_id": "c2", "semantic_ok": False}]}
    assert pareto_compare(a, b) > 0          # a 赢 1 输 0
    assert pareto_compare(b, a) < 0
    assert pareto_compare(a, a) == 0


def test_pareto_compare_ignores_upstream_failures():
    """上游失败不算任何一方输——否则环境抖动会污染选择。"""
    a = {"results": [{"case_id": "c1", "semantic_ok": True}]}
    b = {"results": [{"case_id": "c1", "semantic_ok": False, "attribution": "upstream:429"}]}
    assert pareto_compare(a, b) == 0


def test_pareto_compare_handles_disjoint_case_sets():
    a = {"results": [{"case_id": "c1", "semantic_ok": True}]}
    b = {"results": [{"case_id": "c2", "semantic_ok": True}]}
    assert pareto_compare(a, b) == 0


def test_select_discriminating_cases_prefers_mixed():
    """判别性 = 部分模型过、部分模型挂；全挂或全过判别力低。"""
    from benchmark.search import select_discriminating_cases
    results = [
        {"case_id": "mixed", "semantic_ok": True, "attribution": "ok"},
        {"case_id": "mixed", "semantic_ok": False, "attribution": "assert_fail:a#0:eq"},
        {"case_id": "allpass", "semantic_ok": True, "attribution": "ok"},
        {"case_id": "allpass", "semantic_ok": True, "attribution": "ok"},
        {"case_id": "allfail", "semantic_ok": False, "attribution": "assert_fail:b#0:eq"},
        {"case_id": "allfail", "semantic_ok": False, "attribution": "assert_fail:b#0:eq"},
    ]
    got = select_discriminating_cases(results, limit=3)
    assert got[0] == "mixed"
    assert "allfail" in got and "allpass" in got   # 兜底也要有


def test_select_discriminating_cases_skips_upstream():
    from benchmark.search import select_discriminating_cases
    results = [
        {"case_id": "flaky", "semantic_ok": False, "attribution": "upstream:429"},
        {"case_id": "flaky", "semantic_ok": True, "attribution": "ok"},
        {"case_id": "real", "semantic_ok": True, "attribution": "ok"},
        {"case_id": "real", "semantic_ok": False, "attribution": "assert_fail:a#0:eq"},
    ]
    got = select_discriminating_cases(results, limit=2)
    assert got[0] == "real", "上游失败不该算作判别性信号"


def test_build_reflect_prompt_includes_histogram_and_samples():
    from benchmark.reflect import build_reflect_prompt
    p = build_reflect_prompt(
        [{"case_id": "nested-01", "attribution": "assert_fail:a#0:eq"},
         {"case_id": "nested-04", "attribution": "assert_fail:b#1:absent"}],
        "段落原文")
    assert "assert_fail" in p and "nested-01" in p and "段落原文" in p


def test_reflect_strips_code_fence():
    """模型常把段落包在 ``` 里——必须剥掉，否则会把围栏写进提示词。"""
    from benchmark.reflect import strip_fence
    assert strip_fence("```\nhello\n```") == "hello"
    assert strip_fence("```markdown\nhello\n```") == "hello"
    assert strip_fence("hello") == "hello"


def test_apply_spec_actually_changes_the_prompt():
    """自查发现的 bug：run_variant 原先没应用变体 → 所有变体用同一份提示词。

    这条测试钉住「apply_spec 真的会改变 ai_assist.build_system_prompt 的输出」。
    """
    from app.services import ai_assist

    from benchmark.search import apply_spec
    from benchmark.variants.sections import DEFAULT_ORDER

    original = ai_assist.build_system_prompt
    try:
        baseline = original(intent="注册响应，返回 username", ui_lang="zh", mode="json")
        apply_spec({"compact_fn_catalog": "hits", "order": list(DEFAULT_ORDER)})
        compacted = ai_assist.build_system_prompt(intent="注册响应，返回 username",
                                                  ui_lang="zh", mode="json")
        assert compacted != baseline, "apply_spec 必须改变提示词"
        assert len(compacted) < len(baseline) * 0.5, "hits 档应显著缩短"

        apply_spec({"disable": ["fn_details", "knowledge"], "order": list(DEFAULT_ORDER)})
        disabled = ai_assist.build_system_prompt(intent="注册响应，返回 username",
                                                 ui_lang="zh", mode="json")
        assert disabled != compacted, "换一个 spec 必须换一份提示词"
    finally:
        ai_assist.build_system_prompt = original


def _fake_run_factory(scores: dict):
    """假 run_variant：按 variant 的指纹查表返回预设结果。"""
    async def run(variant, case_ids):
        key = str(sorted(variant.items()))
        ok = scores.get(key, False)
        results = [{"case_id": cid, "semantic_ok": ok, "attribution": "ok" if ok else "assert_fail:x#0:eq"}
                   for cid in case_ids]
        return {"results": results, "tokens": len(case_ids),
                "summary": {"semantic_ok": 1.0 if ok else 0.0}}
    return run


def test_successive_halving_picks_the_better_variant():
    import asyncio
    from benchmark.search import successive_halving
    good = {"order": ["protocol"], "disable": []}
    bad = {"order": ["protocol"], "disable": ["knowledge"]}
    scores = {str(sorted(good.items())): True, str(sorted(bad.items())): False}
    out = asyncio.run(successive_halving(_fake_run_factory(scores), [bad, good],
                                         ["c1", "c2"], round_sizes=(2,), budget_tokens=None))
    assert out["champion"]["variant"] == good
    assert out["stopped"] == "converged"
    assert out["spent"] == 4


def test_successive_halving_stops_on_budget():
    import asyncio
    from benchmark.search import successive_halving
    v = {"order": ["protocol"]}
    out = asyncio.run(successive_halving(_fake_run_factory({str(sorted(v.items())): True}),
                                         [v, dict(v)], ["c1"], round_sizes=(1, 1),
                                         budget_tokens=1))
    assert out["stopped"] == "budget"


def test_successive_halving_records_history():
    import asyncio
    from benchmark.search import successive_halving
    v = {"order": ["protocol"]}
    out = asyncio.run(successive_halving(_fake_run_factory({str(sorted(v.items())): True}),
                                         [v], ["c1", "c2"], round_sizes=(1, 2),
                                         budget_tokens=None))
    assert [h["round"] for h in out["history"]] == [1, 2]
    assert out["history"][0]["champion_variant"] == v


def test_search_module_imports_are_complete():
    """CLI 路径必须有完整导入——`asyncio` 曾只在 main() 里局部导入，
    导致 _run_variant_factory 里的 asyncio.gather 在运行时 NameError（实跑发现）。"""
    import ast
    from pathlib import Path
    src = Path(__file__).resolve().parents[1] / "search.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    top_imports = {n.name.split(".")[0] for node in tree.body
                   if isinstance(node, ast.Import) for n in node.names}
    top_imports |= {node.module.split(".")[0] for node in tree.body
                    if isinstance(node, ast.ImportFrom) and node.module}
    # 模块级函数里用到的标准库必须已导入
    for fn in tree.body:
        if isinstance(fn, ast.AsyncFunctionDef):
            used = {n.value.id for n in ast.walk(fn)
                    if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
            missing = used & {"asyncio"} - top_imports
            assert not missing, f"{fn.name} 用了未在模块级导入的 {missing}"


def test_concurrent_paths_open_their_own_session():
    """并发路径必须每条用例一个 session。

    实跑踩到：`assist()` 会 `await session.commit()`，AsyncSession **不是并发安全的**——
    共用 session 会让它进入 'prepared' 态、`resolve_ai_settings` 全部失败、结果全是垃圾。
    这条用源码级断言钉住（真跑需要 MySQL + 模型）。
    """
    import inspect

    from benchmark import runner, search
    for fn in (search._run_variant_factory, runner._run_provider):
        src = inspect.getsource(fn)
        assert "SessionLocal()" in src, f"{fn.__name__} 的并发路径必须开自己的 session"
        assert "asyncio.gather" in src, f"{fn.__name__} 应当并发执行"


def test_successive_halving_records_full_scoreboard():
    """history 必须记录**逐候选**分数：否则「冠军是否真的最好」无法判断。

    实跑踩到：两个候选并列 0.75，冠军是按排序选出来的，输出里只有冠军分数，无从分辨。
    """
    import asyncio

    from benchmark.search import successive_halving

    async def run(variant, case_ids):
        ok = variant.get("disable") != ["knowledge"]
        return {"results": [{"case_id": c, "semantic_ok": ok, "attribution": "ok"} for c in case_ids],
                "tokens": 1,
                "summary": {"semantic_ok": 1.0 if ok else 0.5, "token_in": 10}}

    good = {"order": ["protocol"], "disable": []}
    bad = {"order": ["protocol"], "disable": ["knowledge"]}
    out = asyncio.run(successive_halving(run, [good, bad], ["c1"], round_sizes=(1,)))
    board = out["history"][0]["board"]
    assert len(board) == 2, "必须记录全部候选，不只冠军"
    assert board[0]["semantic_ok"] == 1.0 and board[1]["semantic_ok"] == 0.5
    assert out["history"][0]["tied_at_top"] == 1
