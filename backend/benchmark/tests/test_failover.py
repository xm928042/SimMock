"""双路由故障切换的**行为**测试（不是源码 grep）。

背景：用户要求 `cn:` 与 `global:` 两条链路都配上，异常时自动切另一条。
原先只有 `test_runner_has_failover_on_upstream_failure`——它只断言源码里
出现 "route_variants"/"fallback" 字样。实测（2026-10-15）：该测试**在
SQL 面完全没接 failover 的情况下照样通过**，属「形状守卫跟着实现烂掉」。
这里改成注入假 runner、断实际调用序列。
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/


def _run(coro):
    return asyncio.run(coro)


def test_failover_fires_on_upstream_failure_and_uses_alternate_route(monkeypatch):
    import benchmark.runner as R

    calls = []

    async def fake_template(sess, case, override, max_attempts):
        calls.append(override["model"])
        if override["model"] == "cn:m":
            return {"attribution": "upstream:503", "semantic_ok": False,
                    "effective_input": 100}
        return {"attribution": "ok", "semantic_ok": True, "effective_input": 40}

    monkeypatch.setattr(R, "run_template_case", fake_template)
    case = {"id": "simple-01", "tier": "simple", "surface": "template"}
    r = _run(R.run_case_with_failover(
        None, case, "template", {"model": "cn:m"}, {"model": "global:m"}, 3))

    assert calls == ["cn:m", "global:m"], "主链路故障后必须真的用备用链路重跑"
    assert r["failover"] is True
    assert r["primary_attribution"] == "upstream:503"
    assert r["semantic_ok"] is True


def test_no_failover_on_model_side_failure(monkeypatch):
    """模型写错模板不是上游故障——切链路救不了，不该白烧一次调用。"""
    import benchmark.runner as R

    calls = []

    async def fake_template(sess, case, override, max_attempts):
        calls.append(override["model"])
        return {"attribution": "assert_fail:maintenance#0:eq", "semantic_ok": False}

    monkeypatch.setattr(R, "run_template_case", fake_template)
    case = {"id": "nested-01", "tier": "nested", "surface": "template"}
    r = _run(R.run_case_with_failover(
        None, case, "template", {"model": "cn:m"}, {"model": "global:m"}, 3))

    assert calls == ["cn:m"]
    assert "failover" not in r


def test_failover_applies_to_sql_cases_too(monkeypatch):
    """SQL 面同样是用户可见的 AI 生成面，必须享受同一条可用性保证。

    实测缺口（2026-10-15）：`_run_provider.one()` 的 else 分支直接调
    `run_sql_case`，**没有** fallback —— SQL 用例在主链路被限流时直接算失败。
    """
    import benchmark.runner as R

    calls = []

    async def fake_sql(sess, case, override, max_attempts):
        calls.append(override["model"])
        if override["model"] == "cn:m":
            return {"attribution": "upstream:429 queue full", "semantic_ok": False,
                    "effective_input": 70}
        return {"attribution": "ok", "semantic_ok": True, "effective_input": 30}

    monkeypatch.setattr(R, "run_sql_case", fake_sql)
    case = {"id": "sql-01", "tier": "sql", "surface": "sql"}
    r = _run(R.run_case_with_failover(
        None, case, "all", {"model": "cn:m"}, {"model": "global:m"}, 3))

    assert calls == ["cn:m", "global:m"]
    assert r["failover"] is True
    assert r["semantic_ok"] is True


def test_no_fallback_configured_is_a_plain_run(monkeypatch):
    """单路由模型（没有 cn:/global: 前缀）没有备用链路，不该崩。"""
    import benchmark.runner as R

    async def fake_template(sess, case, override, max_attempts):
        return {"attribution": "upstream:503", "semantic_ok": False}

    monkeypatch.setattr(R, "run_template_case", fake_template)
    case = {"id": "simple-01", "tier": "simple", "surface": "template"}
    r = _run(R.run_case_with_failover(None, case, "template", {"model": "m"}, None, 3))

    assert r["attribution"] == "upstream:503"
    assert "failover" not in r


def test_effective_tokens_counts_both_legs_of_a_failover(monkeypatch):
    """切换链路会**多花一次调用**——token 口径必须把两条腿都算上。

    原先 `spent += r.get("effective_input")` 里 r 已被替换成备用链路的结果，
    主链路的消耗被静默丢弃 → 预算统计偏乐观（token 是第一类目标，不能虚报）。
    """
    import benchmark.runner as R

    async def fake_template(sess, case, override, max_attempts):
        if override["model"] == "cn:m":
            return {"attribution": "upstream:503", "semantic_ok": False,
                    "effective_input": 100}
        return {"attribution": "ok", "semantic_ok": True, "effective_input": 40}

    monkeypatch.setattr(R, "run_template_case", fake_template)
    case = {"id": "simple-01", "tier": "simple", "surface": "template"}
    r = _run(R.run_case_with_failover(
        None, case, "template", {"model": "cn:m"}, {"model": "global:m"}, 3))

    assert R.effective_tokens(r) == 140


def test_effective_tokens_without_failover_is_just_the_run():
    import benchmark.runner as R

    assert R.effective_tokens({"effective_input": 55}) == 55
    assert R.effective_tokens({}) == 0
