"""`cell_where`：按另一列定位行，再比较目标列。

为什么需要（2026-10-16 第八轮审计）：GROUP BY 类用例的**行序不确定**，
`rows[0].cnt` 钉不住任何东西（`rows[0]` 可能是任意一个项目）。审计用
`COUNT(*) - 5`、`COUNT(*) - COUNT(*)` 把 cnt 列整体改掉，`rows[0].cnt lte 30`
照样通过——因为它断的是「某个项目的计数 ≤ 30」而不是「项目 2 的计数 = 6」。

有了按主键定位的行，断言才能钉**真值**，而不是钉一个宽松的界。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import _eval_sql_assert  # noqa: E402


def _run(spec, rows):
    ok, detail, _ = _eval_sql_assert(spec["op"], spec.get("value"), spec,
                                     {"run_ok": True, "sample_rows": rows}, 20)
    return ok, detail


ROWS = [{"id": 19, "cnt": 6}, {"id": 2, "cnt": 11}, {"id": 20, "cnt": 3}]


def test_finds_row_by_key_and_matches_value():
    ok, d = _run({"op": "cell_where", "key": "id", "key_value": 2,
                  "path": "cnt", "cmp": "eq", "value": 11}, ROWS)
    assert ok, d


def test_rejects_loose_bound_that_a_wrong_value_would_pass():
    """核心：`COUNT(*)-5` 这类整体偏移必须被抓（旧断言 lte 30 会放过）。"""
    ok, d = _run({"op": "cell_where", "key": "id", "key_value": 2,
                  "path": "cnt", "cmp": "eq", "value": 11},
                 [{"id": 2, "cnt": 6}])
    assert not ok and "6" in d


def test_missing_key_row_is_fail_closed():
    """结果里没有这个 key 行 → **失败**，不是跳过。

    否则把 `GROUP BY` 去掉、或过滤条件写错导致项目 2 不在结果里，
    断言会静默通过——正是本轮审计里 `columns_eq` 修过的同一类漏洞。
    """
    ok, d = _run({"op": "cell_where", "key": "id", "key_value": 2,
                  "path": "cnt", "cmp": "eq", "value": 11},
                 [{"id": 19, "cnt": 6}])
    assert not ok and "没有" in d


def test_equality_without_cmp_compares_strings_exactly():
    ok, d = _run({"op": "cell_where", "key": "id", "key_value": 2,
                  "path": "name", "value": "授权演示"},
                 [{"id": 2, "name": "grant-demo"}])
    assert not ok and "grant-demo" in d


def test_equality_accepts_correct_string():
    ok, d = _run({"op": "cell_where", "key": "id", "key_value": 2,
                  "path": "name", "value": "授权演示"},
                 [{"id": 2, "name": "授权演示"}])
    assert ok, d


def test_key_can_be_string():
    ok, d = _run({"op": "cell_where", "key": "method", "key_value": "GET",
                  "path": "kind", "value": "read"},
                 [{"method": "POST", "kind": "write"}, {"method": "GET", "kind": "read"}])
    assert ok, d


def test_cmp_gte_used_for_unstable_values():
    """值随数据漂移时用 `cmp`（如 `gte`），不钉死——但界必须**紧**。"""
    ok, d = _run({"op": "cell_where", "key": "id", "key_value": 2,
                  "path": "cnt", "cmp": "gte", "value": 6},
                 [{"id": 2, "cnt": 6}])
    assert ok, d
    ok, d = _run({"op": "cell_where", "key": "id", "key_value": 2,
                  "path": "cnt", "cmp": "gte", "value": 6},
                 [{"id": 2, "cnt": 1}])
    assert not ok, "整体 -5 的偏移必须被紧界抓住"


# ---------- sql_absent ----------

def test_sql_absent_rejects_forbidden_construct():
    """`COUNT(*)` 在 LEFT JOIN 计数场景下语义错（孤儿项目应为 0 却得 1），
    但开发库**没有孤儿项目**，两种写法输出逐字节相同 → 行为层不可观测。
    只能退到文本层**负断言**：接受一切非 `COUNT(*)` 的正确写法。
    """
    from benchmark.judge import _eval_sql_assert

    def run(sql):
        ok, d, _ = _eval_sql_assert("sql_absent", None, {"op": "sql_absent", "value": "COUNT(*)"},
                                    {"run_ok": True, "sql": sql, "sample_rows": [{"a": 1}]}, 20)
        return ok, d

    ok, d = run("SELECT p.id, COUNT(a.id) AS cnt FROM p LEFT JOIN a ON a.project_id = p.id")
    assert ok, d
    ok, d = run("SELECT p.id, COUNT(*) AS cnt FROM p LEFT JOIN a ON a.project_id = p.id")
    assert not ok and "COUNT(*)" in d
    ok, d = run("SELECT p.id, SUM(CASE WHEN a.id IS NOT NULL THEN 1 ELSE 0 END) FROM p")
    assert ok, "其它正确写法不能被误杀"


def test_sql_absent_is_case_insensitive_and_whitespace_tolerant():
    from benchmark.judge import _eval_sql_assert

    ok, _, _ = _eval_sql_assert("sql_absent", None, {"op": "sql_absent", "value": "COUNT(*)"},
                                {"run_ok": True, "sql": "SELECT count( * ) AS c FROM t",
                                 "sample_rows": [{"c": 1}]}, 20)
    assert not ok


def test_set_ops_fail_closed_when_result_is_truncated():
    """结果被 `max_rows` 截断时，集合类断言只看得到前 N 行 → **不可判定**，必须失败。

    2026-10-16 第九轮审计：`cell_set_eq` 读 `sample_rows`（上限 20），而 `rows_eq`
    读 `row_count`。两个口径不一致 → 18 行的结果把 6 个成员全塞进 20 行窗口内，
    集合相等就成立；反过来也会报出「少了 28/29/30」这种**方向对但理由错**的失败
    （它们只是落在第 20 行之后）。
    """
    from benchmark.judge import _eval_sql_assert

    spec = {"op": "cell_set_eq", "path": "rows[*].id", "value": [1, 2]}
    # 未被截断：正常判定
    ok, d, _ = _eval_sql_assert("cell_set_eq", spec["value"], spec,
                                {"run_ok": True, "sample_rows": [{"id": 1}, {"id": 2}],
                                 "row_count": 2, "row_cap": 20}, 20)
    assert ok, d
    # 被截断（row_count 50 > 采样 2 行）：不可判定 → 失败
    ok, d, _ = _eval_sql_assert("cell_set_eq", spec["value"], spec,
                                {"run_ok": True, "sample_rows": [{"id": 1}, {"id": 2}],
                                 "row_count": 50, "row_cap": 20}, 20)
    assert not ok and "截断" in d
