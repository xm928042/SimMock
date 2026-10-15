"""参考模板校准测试：每条用例的已知正确模板必须通过全部断言。

这是断言层的「防过严」守卫——参考模板跑不过，说明断言写错了。
用例文件尚未添加时该测试自动跳过（parametrize 为空）。

⚠️ 局限（审计 I5）：本测试用**作者自己写的**参考模板去验证作者的断言，
作者若误读需求并写出一致误读的模板，校准照样绿。它证明的是「断言可满足」，
**不证明「需求读对了」**。nested 档另有双实现校验补这个洞。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_case  # noqa: E402
from benchmark.reference import load_cases, load_reference  # noqa: E402


def _template_case_ids():
    return [c["id"] for c in load_cases(surface="template")]


@pytest.mark.parametrize("case_id", _template_case_ids())
def test_reference_template_satisfies_case(case_id):
    case = next(c for c in load_cases() if c["id"] == case_id)
    ref = load_reference(case_id)
    assert ref is not None, f"用例 {case_id} 缺少参考模板 _reference/{case_id}.json"
    result = judge_case(ref["template"], case)
    assert result["render_ok"] is True, f"{case_id} 参考模板渲染失败：{result['probes']}"
    assert result["semantic_ok"] is True, (
        f"{case_id} 参考模板未通过断言（断言过严或需求理解有误）：{result['attribution']}"
    )


def _sql_case_ids():
    return [c["id"] for c in load_cases(surface="sql")]


@pytest.mark.parametrize("case_id", _sql_case_ids())
def test_reference_sql_exists(case_id):
    """参考 SQL 必须存在且非空。

    真实执行校准（跑数据源 + 断言）在 `benchmark/calibrate_sql.py`——
    这里保持 DB-free，避免 benchmark/tests 依赖数据库。
    """
    ref = load_reference(case_id)
    assert ref is not None and str(ref.get("sql", "")).strip(), f"{case_id} 缺参考 SQL"


def test_all_references_pass_lint_and_all_probes():
    """集成守卫：每条参考模板都要过 lint、且**每个探针**都渲染成功并满足断言。

    比逐用例的 judge_case 更严——它把 lint 也纳进来，并逐探针校验。
    参考模板过不了 = 断言/需求/lint 三者之一有错。
    """
    from benchmark.asserts import check_assert
    from benchmark.judge import render_probe
    from app.services.ai_assist import lint_template

    failures = []
    for case in load_cases(surface="template"):
        ref = load_reference(case["id"])
        assert ref is not None, f"{case['id']} 缺参考模板"
        err = lint_template(ref["template"])
        if err:
            failures.append((case["id"], "lint", err[:80]))
            continue
        for probe in case.get("probes") or []:
            ok, out, perr = render_probe(ref["template"], case.get("mode", "json"),
                                         probe.get("context"), probe.get("sample_vars"))
            if not ok:
                failures.append((case["id"], probe["name"], str(perr)[:80]))
                break
            for i, spec in enumerate(probe.get("expect") or []):
                # 必须传请求上下文：eq_request / contains_request 靠它判「是否真的
                # 回显了请求里的值」——不传会判配置错误（这条校准测试抓到了）
                a_ok, detail = check_assert(out, spec, ctx=probe.get("context"))
                if not a_ok:
                    failures.append((case["id"], f"{probe['name']}#{i}", detail[:80]))
                    break
    assert not failures, f"参考模板未通过 lint/渲染/断言：{failures}"
