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
