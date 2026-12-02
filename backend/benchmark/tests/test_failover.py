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


def test_sql_upstream_503_is_classified_as_upstream_not_model_failure():
    """SQL 生成因上游 503 失败时，归因必须是 `upstream:` 前缀。

    2026-10-16 实测：基线跑到一半，日志里 9 次 `503 all accounts are temporarily
    unavailable`（`cn:` 路由挂），但归因全被 `judge_sql` 写成 `sql_fail:#0:run_ok`——
    既不以 `upstream` 开头，于是：
      ① `is_upstream_failure` 认不出 → **双链路故障转移从未触发**（日志里 `global:`
         出现 0 次，用户明确要求「出现异常则切换至另一条链路」）；
      ② 这些环境失败被算进 clean 分母 → **基线数字系统性偏低**。
    模板面早就有 `_error_class` 做这件事，SQL 面漏了。
    """
    from benchmark.runner import classify_sql_attribution, is_upstream_failure

    err = ("上游 AI 服务返回 503：all accounts are temporarily unavailable, "
           "please retry later（请求地址：http://127.0.0.1:7863/v1/chat/completions）")
    attr = classify_sql_attribution({"run_ok": False, "error": err}, "sql_fail:#0:run_ok")
    assert is_upstream_failure(attr), f"{attr!r} 必须触发链路切换，实际不触发"
    assert "503" in attr or "上游" in attr, "要留下可归因的原始信息"

    # 反向守卫 1：模型自己的 SQL 写错（run_ok=True、语义不过）**不算**环境故障，
    # 否则会把真实失败洗成环境问题、虚高 clean 通过率
    assert classify_sql_attribution({"run_ok": True}, "sql_fail:#3:cell_eq") == "sql_fail:#3:cell_eq"
    # 反向守卫 2：SQL 语法错导致 run_ok=False，但错误来自数据库而非上游
    attr2 = classify_sql_attribution(
        {"run_ok": False, "error": "You have an error in your SQL syntax near 'SELEC'"},
        "sql_fail:#0:run_ok")
    assert not is_upstream_failure(attr2), "数据库语法错不能被当成环境故障"


def test_failover_branch_fires_on_upstream_and_not_on_model_failure(monkeypatch):
    """`run_case_with_failover` 的分支行为（确定性，不依赖网关状态）。

    上游故障 → 必须换链路并把结果标成 `failover`；模型自己写错 → **不许**换链路
    （换了会把真实失败洗成环境问题、虚高 clean 通过率）。
    """
    import asyncio

    from benchmark import runner as R

    case = {"id": "x", "tier": "sql", "surface": "sql"}

    calls: list = []

    async def fake_upstream_then_ok(sess, c, override, max_attempts):
        calls.append(override)
        if len(calls) == 1:
            return {"attribution": "upstream:sql_run: 503", "semantic_ok": False,
                    "effective_input": 10}
        return {"attribution": "ok", "semantic_ok": True, "effective_input": 20}

    monkeypatch.setattr(R, "run_sql_case", fake_upstream_then_ok)
    r = asyncio.run(R.run_case_with_failover(None, case, "sql", {"model": "a"}, {"model": "b"}, 1))
    assert len(calls) == 2, "上游故障必须换链路重跑"
    assert r["failover"] is True and r["semantic_ok"] is True
    assert r["primary_attribution"].startswith("upstream")
    assert r["failover_tokens"] == {"primary": 10, "fallback": 20}

    calls.clear()

    async def fake_model_fail(sess, c, override, max_attempts):
        calls.append(override)
        return {"attribution": "sql_fail:#3:cell_eq", "semantic_ok": False,
                "effective_input": 5}

    monkeypatch.setattr(R, "run_sql_case", fake_model_fail)
    r = asyncio.run(R.run_case_with_failover(None, case, "sql", {"model": "a"}, {"model": "b"}, 1))
    assert len(calls) == 1, "模型自己的失败不该换链路"
    assert not r.get("failover")
