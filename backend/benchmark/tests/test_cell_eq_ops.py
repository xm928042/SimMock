"""`cell_eq` / `cell_set_eq`：把「宽松的界」换成「钉死真值」。

2026-10-16 第八轮审计：SQL 面 20 条里 18 条可被攻破，根因是**值级断言缺失或界太松**
（`rows[0].cnt lte 30` 断的是「某个项目 ≤30」，`COUNT(*)-5` 照样过）。
`cell_cmp` 只收数字，字符串列（name / path / method / kind / label）**根本没有
可用的精确相等断言**——这是审计里「列选错、列互换」那一族能全过的直接原因。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import _eval_sql_assert  # noqa: E402


def _run(spec, rows):
    ok, detail, _ = _eval_sql_assert(spec["op"], spec.get("value"), spec,
                                     {"run_ok": True, "sample_rows": rows}, 20)
    return ok, detail


# ---------- cell_eq ----------

def test_cell_eq_accepts_exact_string():
    ok, d = _run({"op": "cell_eq", "path": "rows[0].name", "value": "授权演示"},
                 [{"name": "授权演示"}])
    assert ok, d


def test_cell_eq_rejects_wrong_string():
    """审计 A1：`SELECT code AS name` 返回 `grant-demo`，别名对上就过。"""
    ok, d = _run({"op": "cell_eq", "path": "rows[0].name", "value": "授权演示"},
                 [{"name": "grant-demo"}])
    assert not ok and "grant-demo" in d


def test_cell_eq_rejects_numeric_string_confusion():
    """`rows[0].id` 是字符串 `'109'` 不等于数字 `109`——类型也要钉。"""
    ok, _ = _run({"op": "cell_eq", "path": "rows[0].id", "value": 109}, [{"id": "109"}])
    assert not ok


def test_cell_eq_missing_column_is_fail_closed():
    ok, d = _run({"op": "cell_eq", "path": "rows[0].name", "value": "x"}, [{"id": 1}])
    assert not ok and "name" in d


def test_cell_eq_works_on_rows_star():
    """`rows[*]` 时要求**每一行**都等于该值（用于单值列）。"""
    ok, _ = _run({"op": "cell_eq", "path": "rows[*].kind", "value": "read"},
                 [{"kind": "read"}, {"kind": "read"}])
    assert ok
    ok, _ = _run({"op": "cell_eq", "path": "rows[*].kind", "value": "read"},
                 [{"kind": "read"}, {"kind": "write"}])
    assert not ok


# ---------- cell_set_eq ----------

def test_cell_set_eq_is_order_insensitive():
    """行序不由 intent 决定时必须按**集合**比，否则会误杀正确 SQL。"""
    ok, d = _run({"op": "cell_set_eq", "path": "rows[*].method",
                  "value": ["GET", "POST"]}, [{"method": "POST"}, {"method": "GET"}])
    assert ok, d


def test_cell_set_eq_rejects_extra_and_missing():
    ok, _ = _run({"op": "cell_set_eq", "path": "rows[*].method", "value": ["GET", "POST"]},
                 [{"method": "GET"}, {"method": "POST"}, {"method": "PUT"}])
    assert not ok, "多出一个成员必须失败"
    ok, _ = _run({"op": "cell_set_eq", "path": "rows[*].method", "value": ["GET", "POST"]},
                 [{"method": "GET"}])
    assert not ok, "少一个成员必须失败"


def test_cell_set_eq_rejects_wrong_column_that_happens_to_have_same_cardinality():
    """审计 A6：`SELECT DISTINCT path AS method` 返回 4 个 path，行数凑巧等于方法数。"""
    ok, d = _run({"op": "cell_set_eq", "path": "rows[*].method",
                  "value": ["GET", "POST", "PUT", "DELETE"]},
                 [{"method": "/users/{id}"}, {"method": "/users"},
                  {"method": "/auth/login"}, {"method": "/projects"}])
    assert not ok and "method" in d


def test_cell_set_eq_rejects_loose_bound_survivor():
    """审计 A13：`HAVING COUNT(*) < AVG` 方向反，答案集整体换掉。"""
    ok, _ = _run({"op": "cell_set_eq", "path": "rows[*].project_id", "value": [22, 23, 24]},
                 [{"project_id": 2}, {"project_id": 19}, {"project_id": 20}])
    assert not ok
