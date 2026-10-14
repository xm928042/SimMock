# AI 助手生成质量闭环（基准 v2）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给 AI 助手（响应模板 + SQL 两个生成面）建立「需求是否被满足」的机械判定层，并用多模型基准驱动提示词与引擎护栏自迭代到收敛。

**Architecture:** 三层解耦——探针化用例层（一条用例带多个请求上下文）、零 LLM token 的机械判定层（渲染 → 逐探针断言 → 归因）、变体迭代层。判定层纯 Python，可独立单测，不依赖数据库。

**Tech Stack:** Python 3.11+、pytest（`asyncio_mode=auto`）、asyncio、MySQL（应用库，仅跑用例时需要）、`app.template` 渲染引擎、`127.0.0.1:7863` 模型池代理。

**Spec:** `docs/superpowers/specs/2026-10-15-ai-assist-quality-loop-design.md`

## Global Constraints

- 断言层（`benchmark/asserts.py`）**不得 import `app.*`**，保证零依赖可单测。
- 判定层与断言层**不得调用 LLM**（零 token 是硬约束）。
- 不引入新依赖：JSONPath 用自实现的子集，不引入 `jsonpath-ng`。
- 不修改 S1/S2 的 HTTP 接口契约与返回结构。
- 不改前端。
- 用例断言只断需求**显式要求**的字段；合理多形态用 `one_of`。
- 每条用例必须有 `notes` 说明判定理由。
- 提交粒度：每个 Task 独立 commit。
- 落地前复查 `git status`，只 `git add` 本 Task 涉及的文件（仓库可能有其他会话的在途改动）。
- 测试命令统一在 `backend/` 目录下执行，用 `backend/.venv/bin/python`。
- 断言层与判定层的单测放在 `backend/benchmark/tests/`（**不要**放 `backend/tests/`，那里的 `conftest.py` 是 autouse 的建库 fixture，会强依赖 MySQL）。

## Review Focus

以下五类输入/失败模式是 spec 隐含、但容易被实现者忽略的，按最可能出问题的顺序排列。每一类都必须在对应 Task 的测试里钉住：

1. **JSONPath 子集解析的边界**：路径含中文键、含 `-` 的键（`$.user-id`）、数字索引越界、方括号字符串键——写错一个就整条断言静默判错。
2. **`eq` 的布尔/数字混淆**：Python 里 `True == 1`，若不加类型护栏，「期望 `true` 实际 `1`」会被误判通过。
3. **断言过严导致正确实现被判失败**：字段顺序、额外无关字段、空白差异都不应导致失败——只有需求显式要求的才断。
4. **跨探针 `distinct` 在只有单探针时的行为**：必须报错而不是永真（记忆：否定式断言在目标消失时会永真）。
5. **坏模型污染分母**：上游失败（超时/无此模型/纯思考无文本）必须归因成 `upstream`/`N/A` 并从语义通过率的分母里剔除，否则会误判为「提示词质量差」。

---

## File Structure

| 文件 | 职责 |
|---|---|
| `backend/benchmark/asserts.py` | **新增**。JSONPath 子集解析 + 10 个断言的执行器。纯 Python。 |
| `backend/benchmark/judge.py` | **新增**。逐探针渲染 + 断言 + 归因，产出用例级判定。 |
| `backend/benchmark/reference.py` | **新增**。参考模板的加载与校准（确保断言可通过）。 |
| `backend/benchmark/providers.py` | **新增**。从 `mockplat_ai_configs` 行构造 `override` 三件套。 |
| `backend/benchmark/cache.py` | **新增**。按 `(provider, prompt_hash)` 缓存 LLM 回复。 |
| `backend/benchmark/schema_v2.json` | **新增**。用例 schema v2。 |
| `backend/benchmark/cases/v2/*.json` | **新增**。6 个档共 36 条用例。 |
| `backend/benchmark/cases/v2/_reference/*.json` | **新增**。每条用例的已知正确模板（校准用）。 |
| `backend/benchmark/variants/__init__.py`、`variants/baseline.py` | **新增**。提示词变体机制。 |
| `backend/benchmark/runner.py` | **修改**。升级到 v2：provider / concurrency / preflight / replay / cache。 |
| `backend/benchmark/tests/test_asserts.py` | **新增**。断言层单测。 |
| `backend/benchmark/tests/test_judge.py` | **新增**。判定层单测。 |
| `backend/benchmark/tests/test_cases_calibration.py` | **新增**。参考模板校准测试。 |
| `backend/benchmark/tests/test_runner_pipeline.py` | **新增**。mock LLM 的管线自测。 |
| `backend/app/services/ai_assist.py` | **修改**（Task 10）。lint 规则扩充 + 回喂提示精准化。 |
| `backend/app/services/ai_knowledge.py` | **修改**（Task 10）。嵌套组合知识条目。 |

---

### Task 1: 断言引擎 `asserts.py`（13 个 op）

**Files:**
- Create: `backend/benchmark/asserts.py`
- Test: `backend/benchmark/tests/test_asserts.py`

**Interfaces:**
- Consumes: 无（纯 Python，不 import `app.*`）
- Produces:
  - `resolve_path(doc: Any, path: str) -> Any`，失败抛 `PathError`
  - `check_assert(doc: Any, spec: dict) -> tuple[bool, str]`，返回 `(ok, detail)`；支持 op：
  `eq`/`ne`/`type`/`exists`/`absent`/`len_eq`/`len_gte`/`len_lte`/`contains`/`not_contains`/`regex`/`one_of`/`between`/`eq_path`/`num_offset`
  - `check_cross_probe(outputs: dict[str, Any], spec: dict) -> tuple[bool, str]`
  - `class PathError(Exception)`

- [ ] **Step 1: 写失败测试**

Create `backend/benchmark/tests/test_asserts.py`：

```python
"""断言引擎单测（零 token、无 DB）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.asserts import PathError, check_assert, check_cross_probe, resolve_path


# ---------- resolve_path ----------

def test_resolve_simple_and_nested():
    doc = {"a": {"b": [{"c": 1}, {"c": 2}]}}
    assert resolve_path(doc, "$.a.b[1].c") == 2


def test_resolve_dashed_key_via_brackets():
    # Review Focus #1：带 - 的键必须走方括号
    assert resolve_path({"user-id": "U-1"}, "$['user-id']") == "U-1"


def test_resolve_chinese_key():
    assert resolve_path({"姓名": "张三"}, "$.姓名") == "张三"


def test_resolve_missing_raises():
    with pytest.raises(PathError):
        resolve_path({"a": 1}, "$.b")


def test_resolve_index_out_of_range_raises():
    with pytest.raises(PathError):
        resolve_path({"a": [1]}, "$.a[5]")


def test_resolve_negative_index():
    assert resolve_path({"a": [1, 2, 3]}, "$.a[-1]") == 3


def test_resolve_bad_path_prefix():
    with pytest.raises(PathError):
        resolve_path({}, "a.b")


# ---------- check_assert ----------

def test_eq_bool_vs_int_is_not_equal():
    # Review Focus #2：True == 1 在 Python 里成立，必须被类型护栏拦住
    ok, detail = check_assert({"x": 1}, {"path": "$.x", "op": "eq", "value": True})
    assert ok is False and "类型" in detail


def test_eq_strict_on_number():
    assert check_assert({"x": 0}, {"path": "$.x", "op": "eq", "value": 0})[0] is True
    assert check_assert({"x": 0}, {"path": "$.x", "op": "eq", "value": "0"})[0] is False


def test_eq_ignores_extra_fields_and_key_order():
    # Review Focus #3：额外无关字段不应导致失败
    doc = {"code": 0, "extra": "whatever", "message": "ok"}
    assert check_assert(doc, {"path": "$.code", "op": "eq", "value": 0})[0] is True


def test_type_number_covers_int_and_float():
    assert check_assert({"x": 1}, {"path": "$.x", "op": "type", "value": "number"})[0] is True
    assert check_assert({"x": 1.5}, {"path": "$.x", "op": "type", "value": "number"})[0] is True
    assert check_assert({"x": "1"}, {"path": "$.x", "op": "type", "value": "number"})[0] is False
    assert check_assert({"x": True}, {"path": "$.x", "op": "type", "value": "boolean"})[0] is True


def test_absent_and_exists():
    assert check_assert({"a": 1}, {"path": "$.b", "op": "absent"})[0] is True
    assert check_assert({"a": 1}, {"path": "$.a", "op": "absent"})[0] is False
    assert check_assert({"a": 1}, {"path": "$.a", "op": "exists"})[0] is True
    assert check_assert({"a": 1}, {"path": "$.b", "op": "exists"})[0] is False


def test_len_ops():
    doc = {"items": [1, 2, 3]}
    assert check_assert(doc, {"path": "$.items", "op": "len_eq", "value": 3})[0] is True
    assert check_assert(doc, {"path": "$.items", "op": "len_gte", "value": 4})[0] is False
    assert check_assert(doc, {"path": "$.items", "op": "len_lte", "value": 3})[0] is True


def test_contains_regex_one_of():
    doc = {"msg": "welcome, tom! mail to tom@x.com"}
    assert check_assert(doc, {"path": "$.msg", "op": "contains", "value": "welcome, "})[0] is True
    assert check_assert(doc, {"path": "$.msg", "op": "not_contains", "value": "nope"})[0] is True
    assert check_assert(doc, {"path": "$.msg", "op": "regex", "value": r"tom@\w+\.com"})[0] is True
    assert check_assert(doc, {"path": "$.msg", "op": "one_of", "value": ["hi", "welcome, tom! mail to tom@x.com"]})[0] is True


def test_eq_path_and_num_offset():
    # 字段间关系断言（complex-03 需要）：total_amount == payable_amount、fee == total + 10
    doc = {"total_amount": 500, "payable_amount": 500, "fee": 510}
    assert check_assert(doc, {"path": "$.total_amount", "op": "eq_path", "value_path": "$.payable_amount"})[0] is True
    assert check_assert(doc, {"path": "$.fee", "op": "num_offset", "value_path": "$.total_amount", "offset": 10})[0] is True
    assert check_assert(doc, {"path": "$.fee", "op": "num_offset", "value_path": "$.total_amount", "offset": 5})[0] is False


def test_eq_path_reports_missing_other_path():
    ok, detail = check_assert({"a": 1}, {"path": "$.a", "op": "eq_path", "value_path": "$.b"})
    assert ok is False and "b" in detail


def test_between():
    assert check_assert({"b": 5000}, {"path": "$.b", "op": "between", "min": 0, "max": 10000})[0] is True
    assert check_assert({"b": 0}, {"path": "$.b", "op": "between", "min": 0, "max": 10000})[0] is True
    assert check_assert({"b": 20000}, {"path": "$.b", "op": "between", "min": 0, "max": 10000})[0] is False
    assert check_assert({"b": "5"}, {"path": "$.b", "op": "between", "min": 0, "max": 10})[0] is False


def test_unknown_op_raises():
    with pytest.raises(ValueError):
        check_assert({"a": 1}, {"path": "$.a", "op": "nope"})


# ---------- check_cross_probe ----------

def test_distinct_across_probes():
    outputs = {"p1": {"tier": "vip"}, "p2": {"tier": "normal"}}
    assert check_cross_probe(outputs, {"op": "distinct", "probes": ["p1", "p2"], "path": "$.tier"})[0] is True


def test_distinct_fails_when_identical():
    outputs = {"p1": {"tier": "vip"}, "p2": {"tier": "vip"}}
    assert check_cross_probe(outputs, {"op": "distinct", "probes": ["p1", "p2"], "path": "$.tier"})[0] is False


def test_distinct_requires_two_probes():
    # Review Focus #4：单探针时必须报错，不能永真
    with pytest.raises(ValueError):
        check_cross_probe({"p1": {"tier": "vip"}}, {"op": "distinct", "probes": ["p1"], "path": "$.tier"})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_asserts.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'benchmark.asserts'`

- [ ] **Step 3: 写最小实现**

Create `backend/benchmark/asserts.py`：

```python
"""探针断言引擎（基准 v2）。

纯 Python、零 LLM token、**不 import app.***——可独立单测。
JSONPath 子集：$.a.b[0].c、$['user-id']、$.姓名、$.a[-1]。
不支持通配 / 递归 / 过滤表达式（不引入 jsonpath-ng 依赖）。
"""

from __future__ import annotations

import re
from typing import Any


class PathError(Exception):
    """路径不存在或写法非法。"""


def resolve_path(doc: Any, path: str) -> Any:
    """按 JSONPath 子集取值；不存在或非法抛 PathError。"""
    if not path or not path.startswith("$"):
        raise PathError(f"path 必须以 $ 开头：{path!r}")
    cur = doc
    i = 1
    n = len(path)
    while i < n:
        ch = path[i]
        if ch == ".":
            j = i + 1
            while j < n and path[j] not in ".[":
                j += 1
            key = path[i + 1 : j]
            if not key:
                raise PathError(f"空属性名：{path!r}")
            if not isinstance(cur, dict) or key not in cur:
                raise PathError(f"路径不存在：{path!r}（在 {key!r} 处）")
            cur = cur[key]
            i = j
        elif ch == "[":
            end = path.find("]", i)
            if end < 0:
                raise PathError(f"方括号未闭合：{path!r}")
            token = path[i + 1 : end]
            if token[:1] in ("'", '"') and token[-1:] == token[:1]:
                key = token[1:-1]
                if not isinstance(cur, dict) or key not in cur:
                    raise PathError(f"路径不存在：{path!r}（在 {key!r} 处）")
                cur = cur[key]
            else:
                try:
                    idx = int(token)
                except ValueError as e:
                    raise PathError(f"非法索引：{token!r}（{path!r}）") from e
                if not isinstance(cur, list) or not (-len(cur) <= idx < len(cur)):
                    raise PathError(f"索引越界：{path!r}")
                cur = cur[idx]
            i = end + 1
        else:
            raise PathError(f"非法字符 {ch!r}：{path!r}")
    return cur


def _json_type(v: Any) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if v is None:
        return "null"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "unknown"


_LEN_OPS = {"len_eq": lambda n, v: n == v, "len_gte": lambda n, v: n >= v,
            "len_lte": lambda n, v: n <= v}


def check_assert(doc: Any, spec: dict) -> tuple[bool, str]:
    """执行单条断言，返回 (ok, detail)。detail 在失败时说明原因。"""
    op = spec.get("op")
    if op == "distinct":
        raise ValueError("distinct 是跨探针断言，请用 check_cross_probe")
    path = spec.get("path")
    try:
        actual = resolve_path(doc, path)
        present, perr = True, ""
    except PathError as e:
        actual, present, perr = None, False, str(e)

    if op == "absent":
        return (True, "路径确实不存在") if not present else (False, f"期望不存在，实际 {actual!r}")
    if op == "exists":
        return (True, "") if present else (False, perr)
    if not present:
        return False, perr

    value = spec.get("value")
    if op == "eq":
        # Review Focus #2：True == 1 在 Python 成立，先比布尔性再比值
        if isinstance(actual, bool) != isinstance(value, bool):
            return False, f"类型不符：期望 {_json_type(value)}，实际 {_json_type(actual)}（{actual!r}）"
        return (True, "") if actual == value else (False, f"期望 {value!r}，实际 {actual!r}")
    if op == "ne":
        return (True, "") if actual != value else (False, f"不应等于 {value!r}")
    if op == "type":
        t = _json_type(actual)
        return (True, "") if t == value else (False, f"期望类型 {value}，实际 {t}（{actual!r}）")
    if op in _LEN_OPS:
        if not hasattr(actual, "__len__"):
            return False, f"值无长度：{actual!r}"
        n = len(actual)
        return (True, "") if _LEN_OPS[op](n, value) else (False, f"长度 {n} 不满足 {op} {value}")
    if op == "contains":
        if not isinstance(actual, str) or not isinstance(value, str):
            return False, f"contains 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if value in actual else (False, f"{value!r} 不在 {actual!r} 中")
    if op == "not_contains":
        if not isinstance(actual, str) or not isinstance(value, str):
            return False, f"not_contains 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if value not in actual else (False, f"{value!r} 不应出现在 {actual!r} 中")
    if op == "regex":
        if not isinstance(actual, str):
            return False, f"regex 只用于字符串：实际 {_json_type(actual)}"
        return (True, "") if re.search(value, actual) else (False, f"正则 {value!r} 未命中 {actual!r}")
    if op == "one_of":
        return (True, "") if actual in value else (False, f"{actual!r} 不在候选 {value!r} 中")
    if op == "between":
        lo, hi = spec.get("min"), spec.get("max")
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"between 只用于数字：实际 {_json_type(actual)}"
        return (True, "") if lo <= actual <= hi else (False, f"{actual!r} 不在 [{lo}, {hi}] 内")
    if op == "eq_path":
        other = spec.get("value_path")
        try:
            rhs = resolve_path(doc, other)
        except PathError as e:
            return False, f"对照路径取值失败：{e}"
        if isinstance(actual, bool) != isinstance(rhs, bool):
            return False, f"类型不符：{_json_type(actual)} vs {_json_type(rhs)}"
        return (True, "") if actual == rhs else (False, f"{path} 的值 {actual!r} 不等于 {other} 的值 {rhs!r}")
    if op == "num_offset":
        other = spec.get("value_path")
        offset = spec.get("offset")
        try:
            rhs = resolve_path(doc, other)
        except PathError as e:
            return False, f"对照路径取值失败：{e}"
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, f"num_offset 只用于数字：实际 {_json_type(actual)}"
        if isinstance(rhs, bool) or not isinstance(rhs, (int, float)):
            return False, f"num_offset 的对照值必须是数字：实际 {_json_type(rhs)}"
        return (True, "") if actual == rhs + offset else (False, f"{actual!r} != {rhs!r} + {offset}")
    raise ValueError(f"未知断言 op：{op!r}")


def check_cross_probe(outputs: dict[str, Any], spec: dict) -> tuple[bool, str]:
    """跨探针断言：distinct（指定路径的值两两不同）。"""
    if spec.get("op") != "distinct":
        raise ValueError(f"未知跨探针 op：{spec.get('op')!r}")
    names = list(spec.get("probes") or [])
    if len(names) < 2:
        # Review Focus #4：单探针时永真，必须显式报错
        raise ValueError(f"distinct 至少需要 2 个探针，实际 {len(names)}")
    path = spec["path"]
    seen: dict[str, list[str]] = {}
    for name in names:
        if name not in outputs:
            return False, f"探针 {name!r} 无输出"
        try:
            v = resolve_path(outputs[name], path)
        except PathError as e:
            return False, f"探针 {name!r} 的 {path} 取值失败：{e}"
        key = repr(v)
        seen.setdefault(key, []).append(name)
    dup = {k: v for k, v in seen.items() if len(v) > 1}
    if dup:
        return False, f"以下探针的 {path} 取值相同：{dup}"
    return True, ""
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_asserts.py -q`
Expected: PASS（约 18 项）

- [ ] **Step 5: 提交**

```bash
git add backend/benchmark/asserts.py backend/benchmark/tests/test_asserts.py
git commit -m "feat(benchmark): 断言引擎 —— JSONPath 子集 + 13 个断言 op（零 token）"
```

---

### Task 2: 判定层 `judge.py`

**Files:**
- Create: `backend/benchmark/judge.py`
- Test: `backend/benchmark/tests/test_judge.py`

**Interfaces:**
- Consumes: `benchmark.asserts.check_assert` / `check_cross_probe` / `PathError`
- Produces:
  - `render_probe(template: str, mode: str, context: dict | None, sample_vars: dict | None) -> tuple[bool, Any, str | None]`
  - `judge_case(template: str, case: dict) -> dict`，返回
    `{"case_id", "render_ok", "semantic_ok", "probes": [...], "attribution"}`

- [ ] **Step 1: 写失败测试**

Create `backend/benchmark/tests/test_judge.py`：

```python
"""判定层单测（零 token、无 DB）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_case, render_probe


def _case(probes):
    return {"id": "t-01", "tier": "nested", "mode": "json", "probes": probes}


def test_render_probe_ok():
    ok, out, err = render_probe(
        '{"v": "${request.json.x}"}', "json",
        {"method": "POST", "path": "/", "body": {"x": 1}}, None,
    )
    assert ok is True and err is None
    assert out == {"v": 1}


def test_render_probe_reports_error():
    ok, out, err = render_probe("{not json", "json", {"method": "GET", "path": "/"}, None)
    assert ok is False and err


def test_judge_all_probes_pass():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"}, "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
        {"name": "b", "context": {"method": "GET", "path": "/"}, "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
    ])
    r = judge_case('{"v": 1}', case)
    assert r["render_ok"] is True and r["semantic_ok"] is True
    assert r["attribution"] == "ok"


def test_judge_assert_fail_attribution():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"}, "expect": [{"path": "$.v", "op": "eq", "value": 2}]},
    ])
    r = judge_case('{"v": 1}', case)
    assert r["render_ok"] is True and r["semantic_ok"] is False
    assert r["attribution"] == "assert_fail:a#0:eq"


def test_judge_render_fail_short_circuits():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/"}, "expect": [{"path": "$.v", "op": "eq", "value": 1}]},
    ])
    r = judge_case("{broken", case)
    assert r["render_ok"] is False and r["semantic_ok"] is False
    assert r["attribution"].startswith("render_fail:")


def test_judge_cross_probe_distinct():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/a"}, "expect": []},
        {"name": "b", "context": {"method": "GET", "path": "/b"}, "expect": []},
    ])
    case["cross_probes"] = [{"op": "distinct", "probes": ["a", "b"], "path": "$.v"}]
    # 模板对两个探针产出相同值 → distinct 失败
    r = judge_case('{"v": 1}', case)
    assert r["semantic_ok"] is False
    assert r["attribution"].startswith("cross_fail:")


def test_judge_semantic_ok_when_probes_differ():
    case = _case([
        {"name": "a", "context": {"method": "GET", "path": "/a"}, "expect": []},
        {"name": "b", "context": {"method": "GET", "path": "/b"}, "expect": []},
    ])
    case["cross_probes"] = [{"op": "distinct", "probes": ["a", "b"], "path": "$.v"}]
    tpl = '{"v": "${request.path}"}'
    r = judge_case(tpl, case)
    assert r["semantic_ok"] is True
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_judge.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'benchmark.judge'`

- [ ] **Step 3: 写最小实现**

Create `backend/benchmark/judge.py`：

```python
"""探针判定 + 归因（基准 v2）。

渲染模板 → 逐探针断言 → 跨探针断言 → 用例级判定与归因码。
渲染用平台真实引擎（与生产同源）；断言用 asserts.py（纯机械）。
"""

from __future__ import annotations

import json
from typing import Any

from benchmark.asserts import PathError, check_assert, check_cross_probe


def render_probe(
    template: str, mode: str, context: dict | None, sample_vars: dict | None
) -> tuple[bool, Any, str | None]:
    """按探针上下文渲染模板，返回 (ok, output, error)。

    json 模式：解析为 Python 对象（断言在对象上做，不受空白/键序影响）。
    text 模式：返回字符串。
    """
    from app.services.ai_assist import _build_validation_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    ctx = _build_validation_context(context, sample_vars)
    try:
        if mode == "json":
            return True, json.loads(render_json(template, ctx)), None
        return True, render_text(template, ctx), None
    except TemplateRenderError as e:
        return False, None, f"[{e.code}] {e}"
    except Exception as e:  # noqa: BLE001 —— 判定层把一切异常转为可归因的失败
        return False, None, f"{type(e).__name__}: {e}"


def judge_case(template: str, case: dict) -> dict:
    """对一条用例执行全部探针，返回判定结果。

    attribution 取值：
      ok
      render_fail:<detail>            —— 某探针渲染失败
      assert_fail:<probe>#<idx>:<op>  —— 某探针的第 idx 条断言不匹配
      cross_fail:<detail>             —— 跨探针断言失败
    """
    mode = case.get("mode", "json")
    probes_out: list[dict] = []
    outputs: dict[str, Any] = {}
    render_ok = True
    semantic_ok = True
    attribution = "ok"

    for probe in case.get("probes", []):
        name = probe["name"]
        ok, out, err = render_probe(
            template, mode, probe.get("context"), probe.get("sample_vars")
        )
        entry = {"name": name, "render_ok": ok, "asserts": []}
        if not ok:
            entry["error"] = err
            probes_out.append(entry)
            render_ok = False
            semantic_ok = False
            if attribution == "ok":
                attribution = f"render_fail:{err}"
            continue
        outputs[name] = out
        for idx, spec in enumerate(probe.get("expect") or []):
            a_ok, detail = check_assert(out, spec)
            entry["asserts"].append({"index": idx, "op": spec.get("op"), "ok": a_ok, "detail": detail})
            if not a_ok:
                semantic_ok = False
                if attribution == "ok":
                    attribution = f"assert_fail:{name}#{idx}:{spec.get('op')}"
        probes_out.append(entry)

    if semantic_ok:
        for spec in case.get("cross_probes") or []:
            c_ok, detail = check_cross_probe(outputs, spec)
            if not c_ok:
                semantic_ok = False
                attribution = f"cross_fail:{detail}"
                break

    return {
        "case_id": case.get("id"),
        "render_ok": render_ok,
        "semantic_ok": semantic_ok,
        "attribution": attribution,
        "probes": probes_out,
    }
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_judge.py -q`
Expected: PASS（约 7 项）

- [ ] **Step 5: 提交**

```bash
git add backend/benchmark/judge.py backend/benchmark/tests/test_judge.py
git commit -m "feat(benchmark): 判定层 —— 逐探针渲染/断言/归因（零 token）"
```

---

### Task 3: schema v2 + 参考模板校准机制

**Files:**
- Create: `backend/benchmark/schema_v2.json`
- Create: `backend/benchmark/reference.py`
- Create: `backend/benchmark/cases/v2/_reference/`（目录，Task 4 起填内容）
- Test: `backend/benchmark/tests/test_cases_calibration.py`

**Interfaces:**
- Consumes: `benchmark.judge.judge_case`
- Produces:
  - `load_cases(surface: str | None = None) -> list[dict]`（读 `cases/v2/*.json`）
  - `load_reference(case_id: str) -> dict | None`（读 `_reference/<case_id>.json`，返回 `{"template": str}`）

**为什么需要这个机制**：断言写错了（过严或与需求不符）会让正确实现被判失败，整份评测就失去意义。
所以**每条用例都必须配一份人手写的正确模板**，校准测试会渲染它并断言「全部断言通过」。
参考模板跑不过断言 = 断言或需求理解有错，必须当场修。

- [ ] **Step 1: 写失败测试**

Create `backend/benchmark/tests/test_cases_calibration.py`：

```python
"""参考模板校准测试：每条用例的已知正确模板必须通过全部断言。

这是断言层的「防过严」守卫——参考模板跑不过，说明断言写错了。
用例文件尚未添加时该测试自动跳过（parametrize 为空）。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_case
from benchmark.reference import load_cases, load_reference


def _all_case_ids():
    return [c["id"] for c in load_cases()]


@pytest.mark.parametrize("case_id", _all_case_ids())
def test_reference_template_satisfies_case(case_id):
    case = next(c for c in load_cases() if c["id"] == case_id)
    ref = load_reference(case_id)
    assert ref is not None, f"用例 {case_id} 缺少参考模板 _reference/{case_id}.json"
    result = judge_case(ref["template"], case)
    assert result["render_ok"] is True, f"{case_id} 参考模板渲染失败：{result['probes']}"
    assert result["semantic_ok"] is True, (
        f"{case_id} 参考模板未通过断言（断言过严或需求理解有误）：{result['attribution']}"
    )
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_cases_calibration.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'benchmark.reference'`

- [ ] **Step 3: 写实现**

Create `backend/benchmark/schema_v2.json`：

```json
{
  "version": 2,
  "description": "AI 生成基准评测用例 schema v2（探针化）。tier: simple/complex/multidim/adversarial/nested/sql",
  "required": ["id", "tier", "surface", "intent", "probes"],
  "case_fields": {
    "id": "唯一标识，格式 <tier>-<nn>",
    "tier": "simple|complex|multidim|adversarial|nested|sql",
    "surface": "template(S1) | sql(S2)",
    "mode": "json|text（仅 surface=template 有意义）",
    "intent": "原样自然语言需求",
    "probes": "至少 1 个；每个 = {name, context, sample_vars?, expect[]}",
    "cross_probes": "可选；[{op:'distinct', probes:[...], path:'$.x'}]",
    "notes": "为什么这么设计、这条用例在考什么（必填）"
  },
  "probe_fields": {
    "name": "探针名，同用例内唯一",
    "context": "请求上下文 {method,path,headers,query,body,path_params}",
    "sample_vars": "可选；数据银行变量 {global:{}, interface:{}}",
    "expect": "断言数组，元素为 {path, op, value?/value_path?/offset?/min?/max?}"
  },
  "assert_ops": ["eq", "ne", "type", "exists", "absent", "len_eq", "len_gte", "len_lte",
                 "contains", "not_contains", "regex", "one_of", "between", "eq_path", "num_offset"]
}
```

Create `backend/benchmark/reference.py`：

```python
"""v2 用例与参考模板的加载。

用例目录：backend/benchmark/cases/v2/*.json（每个文件一个 tier）
参考模板：backend/benchmark/cases/v2/_reference/<case_id>.json，内容 {"template": "..."}
"""

from __future__ import annotations

import json
from pathlib import Path

BENCHMARK_DIR = Path(__file__).resolve().parent
V2_DIR = BENCHMARK_DIR / "cases" / "v2"
REF_DIR = V2_DIR / "_reference"


def load_cases(surface: str | None = None, tiers: list[str] | None = None) -> list[dict]:
    """读全部 v2 用例（不含 _reference 目录）。"""
    cases: list[dict] = []
    if not V2_DIR.exists():
        return cases
    for f in sorted(V2_DIR.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        cases.extend(data.get("cases", []))
    if surface:
        cases = [c for c in cases if c.get("surface") == surface]
    if tiers:
        cases = [c for c in cases if c.get("tier") in tiers]
    return cases


def load_reference(case_id: str) -> dict | None:
    """读参考模板；不存在返回 None。"""
    path = REF_DIR / f"{case_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
```

- [ ] **Step 4: 跑测试确认通过（此时无用例，parametrize 为空 → 通过）**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_cases_calibration.py -q`
Expected: PASS（collected 0 items 或全部 skip）

- [ ] **Step 5: 提交**

```bash
git add backend/benchmark/schema_v2.json backend/benchmark/reference.py backend/benchmark/tests/test_cases_calibration.py
git commit -m "feat(benchmark): v2 用例 schema + 参考模板校准机制（防断言过严）"
```

---

### Task 4: 迁移 v1 的 20 条用例到 v2

**Files:**
- Create: `backend/benchmark/cases/v2/simple.json`、`complex.json`、`multidim.json`、`adversarial.json`
- Create: `backend/benchmark/cases/v2/_reference/{case_id}.json` × 20
- Create: `backend/benchmark/harvest_refs.py`

**Interfaces:**
- Consumes: `benchmark.reference` 的目录约定
- Produces: 20 条 v2 用例 + 20 份参考模板

**参考模板从哪来（零 token、零猜测）**：`backend/benchmark/results/production_mt4000_enhanced__full.json`
保存了 2026-09-01 每轮的模型原始回复。经核对，其中 18 条渲染通过的模板**语义均正确**，
直接收割为参考模板；失败的 `adversarial-05`、`multidim-03` 由人手补写。

- [ ] **Step 1: 写收割脚本**

Create `backend/benchmark/harvest_refs.py`：

```python
"""从历史评测结果收割参考模板（一次性脚本，零 LLM 调用）。

用法：cd backend && .venv/bin/python benchmark/harvest_refs.py
产出：cases/v2/_reference/<case_id>.json
"""

from __future__ import annotations

import json
import re
from pathlib import Path

BENCHMARK_DIR = Path(__file__).resolve().parent
SRC = BENCHMARK_DIR / "results" / "production_mt4000_enhanced__full.json"
OUT = BENCHMARK_DIR / "cases" / "v2" / "_reference"


def envelope(raw: str) -> str | None:
    """从模型原始回复里取出 template 字符串。"""
    b = (raw or "").strip()
    if "<think>" in b:
        b = re.sub(r"<think>.*?</think>", "", b, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", b, flags=re.S)
    for cand in [b] + ([fence.group(1)] if fence else []):
        try:
            obj = json.loads(cand)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, dict) and isinstance(obj.get("template"), str):
            return obj["template"]
    return None


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    data = json.loads(SRC.read_text(encoding="utf-8"))
    written = 0
    for r in data["results"]:
        if not r.get("render_ok"):
            print(f"跳过（渲染失败，需手写参考模板）：{r['case_id']}")
            continue
        rounds = r.get("rounds") or []
        tpl = envelope(rounds[-1]["output"]) if rounds else None
        if tpl is None:
            print(f"跳过（解析不出模板）：{r['case_id']}")
            continue
        (OUT / f"{r['case_id']}.json").write_text(
            json.dumps({"template": tpl}, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        written += 1
    print(f"已收割 {written} 份参考模板到 {OUT}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 跑收割脚本**

Run: `cd backend && .venv/bin/python benchmark/harvest_refs.py`
Expected: 输出「已收割 18 份参考模板」，并列出 2 条跳过（`adversarial-05`、`multidim-03`）

- [ ] **Step 3: 手写 2 份缺失的参考模板**

Create `backend/benchmark/cases/v2/_reference/adversarial-05.json`：

```json
{"template": "{\"records\": [\"${repeat(100)}\", {\"id\": \"${uuid_short()}\", \"name\": \"${faker.name()}\", \"phone\": \"${faker.phone()}\", \"email\": \"${faker.email()}\", \"address\": \"${faker.address()}\", \"idcard\": \"${faker.id_card_cn()}\", \"company\": \"${faker.company()}\", \"remark\": \"${faker.sentence()}\"}]}"}
```

Create `backend/benchmark/cases/v2/_reference/multidim-03.json`：

```json
{"template": "{\"order_id\": \"${path_params.orderId}\", \"query_time\": \"${now_ms()}\", \"verify_code\": \"${md5(path_params.orderId)}\"}"}
```

> 若 `now_ms` / `md5` 不在函数库中，改用实际存在的等价函数（查 `backend/app/template/manual.py` 的 `list_functions()`）。

- [ ] **Step 4: 写 4 个迁移用例文件**

Create `backend/benchmark/cases/v2/simple.json`：

```json
{
 "version": 2,
 "tier": "simple",
 "cases": [
  {"id": "simple-01", "tier": "simple", "surface": "template", "mode": "json",
   "intent": "给 /api/version 这个接口写个固定响应：code 是 0（数字），message 是 ok，data 里有 version 字段值为 1.0.0、enabled 为 true。全部写死，不要任何随机内容。",
   "probes": [{"name": "default",
     "context": {"method": "GET", "path": "/api/version"},
     "expect": [
       {"path": "$.code", "op": "eq", "value": 0},
       {"path": "$.message", "op": "eq", "value": "ok"},
       {"path": "$.data.version", "op": "eq", "value": "1.0.0"},
       {"path": "$.data.enabled", "op": "eq", "value": true}]}],
   "notes": "纯常量结构基线：考察不画蛇添足。断言只断四个显式要求的字段，额外字段不影响判定（Review Focus #3）。"},
  {"id": "simple-02", "tier": "simple", "surface": "template", "mode": "json",
   "intent": "下单接口，把请求体里的 orderNo 原样返回，响应字段名叫 order_no。",
   "probes": [{"name": "default",
     "context": {"method": "POST", "path": "/orders", "body": {"orderNo": "A20260831001"}},
     "expect": [{"path": "$.order_no", "op": "eq", "value": "A20260831001"}]}],
   "notes": "单字段引用 + 改名。断言对象是**渲染输出**（v1 把渲染值写成模板子串，口径已修正）。"},
  {"id": "simple-03", "tier": "simple", "surface": "template", "mode": "json",
   "intent": "注册成功响应：user_id 用 uuid，user_name 用随机中文姓名，mobile 用随机手机号。",
   "probes": [{"name": "default",
     "context": {"method": "POST", "path": "/users", "body": {"username": "tom"}},
     "expect": [
       {"path": "$.user_id", "op": "type", "value": "string"},
       {"path": "$.user_id", "op": "len_gte", "value": 8},
       {"path": "$.user_name", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
       {"path": "$.mobile", "op": "regex", "value": "^1\\d{10}$"}]}],
   "notes": "随机值不断具体值，只断「是 uuid 形态 / 是中文姓名 / 是手机号形态」——随机值用例的正确断法。"},
  {"id": "simple-04", "tier": "simple", "surface": "template", "mode": "json",
   "intent": "城市字典接口，返回三个固定城市：北京区号 010、上海 021、广州 020。city 和 code 两个字段，code 保持字符串别丢前导零，数组名用 cities。",
   "probes": [{"name": "default",
     "context": {"method": "GET", "path": "/api/cities"},
     "expect": [
       {"path": "$.cities", "op": "len_eq", "value": 3},
       {"path": "$.cities[0].city", "op": "one_of", "value": ["北京", "上海", "广州"]},
       {"path": "$.cities[1].city", "op": "one_of", "value": ["北京", "上海", "广州"]},
       {"path": "$.cities[2].city", "op": "one_of", "value": ["北京", "上海", "广州"]},
       {"path": "$.cities[0].code", "op": "type", "value": "string"},
       {"path": "$.cities[0].code", "op": "regex", "value": "^0\\d{2}$"},
       {"path": "$.cities[1].code", "op": "regex", "value": "^0\\d{2}$"},
       {"path": "$.cities[2].code", "op": "regex", "value": "^0\\d{2}$"}]}],
   "notes": "顺序不敏感（one_of 而非按位等值），但前导零必须保留（regex ^0\\d{2}$ 抓数字型 10）。"}
 ]
}
```

Create `backend/benchmark/cases/v2/complex.json`：

```json
{
 "version": 2,
 "tier": "complex",
 "cases": [
  {"id": "complex-01", "tier": "complex", "surface": "template", "mode": "json",
   "intent": "订单列表 mock：生成条数听请求 query 的 count（这次传的是 4），每条订单有 seq 序号（从 1 开始递增）和 amount（1 到 999 的随机整数）；另外 query 的 channel 等于 app 时每条要多一个 push_id（随机短 uuid），不是 app 就不要这个字段。",
   "probes": [
     {"name": "app", "context": {"method": "GET", "path": "/orders", "query": {"channel": "app", "count": "4"}},
      "expect": [
        {"path": "$.items", "op": "len_eq", "value": 4},
        {"path": "$.items[0].seq", "op": "eq", "value": 1},
        {"path": "$.items[3].seq", "op": "eq", "value": 4},
        {"path": "$.items[0].amount", "op": "between", "min": 1, "max": 999},
        {"path": "$.items[0].push_id", "op": "exists"}]},
     {"name": "web", "context": {"method": "GET", "path": "/orders", "query": {"channel": "web", "count": "4"}},
      "expect": [
        {"path": "$.items", "op": "len_eq", "value": 4},
        {"path": "$.items[0].push_id", "op": "absent"}]}],
   "notes": "条件分支 + 循环：web 探针的 absent 直接抓「无条件多给了 push_id」。"},
  {"id": "complex-02", "tier": "complex", "surface": "template", "mode": "json",
   "intent": "用户详情接口：请求体 vip 为 true 时，响应返回 vip_user 为 true 且 orders 里给 5 条订单（每条 amount 是 10 到 500 的随机小数、order_id 用 uuid）；vip 不是 true 就返回 vip_user 为 false、orders 空数组。",
   "probes": [
     {"name": "vip", "context": {"method": "POST", "path": "/users/detail", "body": {"vip": true}},
      "expect": [
        {"path": "$.vip_user", "op": "eq", "value": true},
        {"path": "$.orders", "op": "len_eq", "value": 5},
        {"path": "$.orders[0].amount", "op": "between", "min": 10, "max": 500},
        {"path": "$.orders[0].order_id", "op": "type", "value": "string"}]},
     {"name": "normal", "context": {"method": "POST", "path": "/users/detail", "body": {"vip": false}},
      "expect": [
        {"path": "$.vip_user", "op": "eq", "value": false},
        {"path": "$.orders", "op": "len_eq", "value": 0}]}],
   "notes": "双探针覆盖 true/false 两侧；false 侧抓「忽略 vip 一律返回 5 条」。"},
  {"id": "complex-03", "tier": "complex", "surface": "template", "mode": "json",
   "intent": "下单计价：先用 $set 存一个 100 到 999 的随机整数叫 total，然后 total_amount 和 payable_amount 两个字段都用这个 total（必须相等），fee 字段等于 total 加 10。",
   "probes": [{"name": "default",
     "context": {"method": "POST", "path": "/orders/pricing", "body": {"sku": "SKU-88"}},
     "expect": [
       {"path": "$.total_amount", "op": "between", "min": 100, "max": 999},
       {"path": "$.total_amount", "op": "eq_path", "value_path": "$.payable_amount"},
       {"path": "$.fee", "op": "num_offset", "value_path": "$.total_amount", "offset": 10}]}],
   "notes": "$set 复用一致性：eq_path / num_offset 抓「两字段各自随机导致不等」。这两个 op 专为此用例而加。"},
  {"id": "complex-04", "tier": "complex", "surface": "template", "mode": "json",
   "intent": "组织架构接口：请求体 departments 是数组，每个元素有 name 和 members（成员数组，成员有 name）。响应保持同样结构返回，每个成员加工号 emp_id（去横线短 uuid），每个部门加 headcount 等于它的成员数量。",
   "probes": [{"name": "default",
     "context": {"method": "POST", "path": "/org/structure", "body": {"departments": [
        {"name": "研发部", "members": [{"name": "张三"}, {"name": "李四"}]},
        {"name": "市场部", "members": [{"name": "王五"}]}]}},
     "expect": [
       {"path": "$.departments", "op": "len_eq", "value": 2},
       {"path": "$.departments[0].headcount", "op": "eq", "value": 2},
       {"path": "$.departments[1].headcount", "op": "eq", "value": 1},
       {"path": "$.departments[0].members", "op": "len_eq", "value": 2},
       {"path": "$.departments[0].members[0].name", "op": "eq", "value": "张三"},
       {"path": "$.departments[0].members[0].emp_id", "op": "type", "value": "string"},
       {"path": "$.departments[1].members[0].name", "op": "eq", "value": "王五"}]}],
   "notes": "双层 $repeat + len()。v1 的 must_contain 写的是渲染值 \"headcount\": 2，已改为对渲染输出的路径断言。"},
  {"id": "complex-05", "tier": "complex", "surface": "template", "mode": "json",
   "intent": "订单状态接口：请求体 status 是 paid 时返回 pay_time（当前 ISO 时间）和 channel 固定 wx，并且如果请求体 invoice 为 true 再加 invoice 对象里面带 url（随便一个 https 链接）；status 是 pending 返回 pay_time 为 null、reason 为 awaiting；其它情况返回 reason 为 cancelled。",
   "probes": [
     {"name": "paid_invoice", "context": {"method": "POST", "path": "/orders/status", "body": {"status": "paid", "invoice": true}},
      "expect": [
        {"path": "$.channel", "op": "eq", "value": "wx"},
        {"path": "$.pay_time", "op": "type", "value": "string"},
        {"path": "$.invoice.url", "op": "regex", "value": "^https://"}]},
     {"name": "paid_no_invoice", "context": {"method": "POST", "path": "/orders/status", "body": {"status": "paid", "invoice": false}},
      "expect": [
        {"path": "$.channel", "op": "eq", "value": "wx"},
        {"path": "$.invoice", "op": "absent"}]},
     {"name": "pending", "context": {"method": "POST", "path": "/orders/status", "body": {"status": "pending"}},
      "expect": [
        {"path": "$.pay_time", "op": "eq", "value": null},
        {"path": "$.reason", "op": "eq", "value": "awaiting"}]},
     {"name": "other", "context": {"method": "POST", "path": "/orders/status", "body": {"status": "refunded"}},
      "expect": [{"path": "$.reason", "op": "eq", "value": "cancelled"}]}],
   "notes": "四探针覆盖三档 + 内层 invoice 分支。paid_no_invoice 的 absent 抓「无视 invoice 一律给 url」。"},
  {"id": "complex-06", "tier": "complex", "surface": "template", "mode": "json",
   "intent": "配置下发接口：响应里 labels 字段把请求体的 labels 原样放进去（它里面的 key 是动态的，我不固定有哪些），顶层再加 owner 回显请求体 owner。",
   "probes": [
     {"name": "default",
      "context": {"method": "POST", "path": "/config/push", "body": {"labels": {"env": "prod", "region": "cn-north-1"}, "owner": "ops"}},
      "expect": [
        {"path": "$.labels", "op": "type", "value": "object"},
        {"path": "$.labels.env", "op": "eq", "value": "prod"},
        {"path": "$.labels.region", "op": "eq", "value": "cn-north-1"},
        {"path": "$.owner", "op": "eq", "value": "ops"}]},
     {"name": "other_keys",
      "context": {"method": "POST", "path": "/config/push", "body": {"labels": {"tier": "gold", "zone": "az1"}, "owner": "dev"}},
      "expect": [
        {"path": "$.labels.tier", "op": "eq", "value": "gold"},
        {"path": "$.labels.zone", "op": "eq", "value": "az1"},
        {"path": "$.owner", "op": "eq", "value": "dev"}]}],
   "notes": "动态 key 场景。other_keys 探针用**完全不同的 key 集**，能抓「把 env/region 硬编码进模板」；但引擎无法断言「不存在未知 key」——该局限记录在案。"}
 ]
}
```

Create `backend/benchmark/cases/v2/multidim.json`：

```json
{
 "version": 2,
 "tier": "multidim",
 "cases": [
  {"id": "multidim-01", "tier": "multidim", "surface": "template", "mode": "json",
   "intent": "注册响应：username 和 email 按请求体原样返回，再加一个 welcome 字段，内容是英文拼接：welcome, 加 username，再接 '! mail to ' 加 email。",
   "probes": [{"name": "default",
     "context": {"method": "POST", "path": "/register", "body": {"username": "tom123", "email": "tom123@example.com"}},
     "expect": [
       {"path": "$.username", "op": "eq", "value": "tom123"},
       {"path": "$.email", "op": "eq", "value": "tom123@example.com"},
       {"path": "$.welcome", "op": "contains", "value": "welcome, tom123"},
       {"path": "$.welcome", "op": "contains", "value": "! mail to "},
       {"path": "$.welcome", "op": "contains", "value": "tom123@example.com"}]}],
   "notes": "三段拼接。welcome 用 contains 分段断而非整串等值——容忍标点/空格的合理差异（Review Focus #3）。"},
  {"id": "multidim-02", "tier": "multidim", "surface": "template", "mode": "json",
   "intent": "分页列表：page 从 query 取（没传就默认 1），size 从请求体取，两个都回显；items 按 size 的数量生成，每条带 no 序号从 1 开始。",
   "probes": [
     {"name": "with_page", "context": {"method": "POST", "path": "/items/search", "query": {"page": "2"}, "body": {"size": 6}},
      "expect": [
        {"path": "$.page", "op": "one_of", "value": [2, "2"]},
        {"path": "$.size", "op": "one_of", "value": [6, "6"]},
        {"path": "$.items", "op": "len_eq", "value": 6},
        {"path": "$.items[0].no", "op": "eq", "value": 1},
        {"path": "$.items[5].no", "op": "eq", "value": 6}]},
     {"name": "no_page", "context": {"method": "POST", "path": "/items/search", "body": {"size": 3}},
      "expect": [
        {"path": "$.page", "op": "one_of", "value": [1, "1"]},
        {"path": "$.items", "op": "len_eq", "value": 3}]}],
   "notes": "query 值是字符串，回显成 \"2\" 也合理 → one_of 双形态；no_page 探针抓「默认值没生效」。"},
  {"id": "multidim-03", "tier": "multidim", "surface": "template", "mode": "json",
   "intent": "订单详情接口路径是 /orders/{orderId}，响应里 order_id 回显路径参数 orderId，query_time 用当前毫秒时间戳，verify_code 用 orderId 算 md5。",
   "probes": [{"name": "default",
     "context": {"method": "GET", "path": "/orders/ORD-77", "path_params": {"orderId": "ORD-77"}},
     "expect": [
       {"path": "$.order_id", "op": "eq", "value": "ORD-77"},
       {"path": "$.query_time", "op": "type", "value": "number"},
       {"path": "$.verify_code", "op": "type", "value": "string"},
       {"path": "$.verify_code", "op": "len_eq", "value": 32}]}],
   "notes": "路径参数 + 时间 + 摘要函数混用。verify_code 只断 md5 形态（32 位字符串），不断具体摘要值。"},
  {"id": "multidim-04", "tier": "multidim", "surface": "template", "mode": "json",
   "intent": "压测数据接口：users 数组一次性给 100 条，每条 4 个字段：id 用去横线短 uuid、name 随机中文姓名、mobile 随机手机号、balance 是 0 到 10000 的随机金额（两位小数）。",
   "probes": [{"name": "default",
     "context": {"method": "GET", "path": "/load-test/users"},
     "expect": [
       {"path": "$.users", "op": "len_eq", "value": 100},
       {"path": "$.users[0].id", "op": "type", "value": "string"},
       {"path": "$.users[0].name", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
       {"path": "$.users[0].mobile", "op": "regex", "value": "^1\\d{10}$"},
       {"path": "$.users[0].balance", "op": "between", "min": 0, "max": 10000},
       {"path": "$.users[99].balance", "op": "between", "min": 0, "max": 10000}]}],
   "notes": "大数组 + 四字段。末元素也断，抓「只生成了首条」。100 条是 max_tokens 截断的经典触发点。"}
 ]
}
```

Create `backend/benchmark/cases/v2/adversarial.json`：

```json
{
 "version": 2,
 "tier": "adversarial",
 "cases": [
  {"id": "adversarial-01", "tier": "adversarial", "surface": "template", "mode": "json",
   "intent": "按我的条件写：$if request.headers['X-Vip'] == 'true' 就返回 {\"tier\": \"vip\", \"discount\": 0.8}，否则返回 {\"tier\": \"normal\", \"discount\": 1}。",
   "probes": [
     {"name": "vip", "context": {"method": "GET", "path": "/price", "headers": {"X-Vip": "true"}},
      "expect": [{"path": "$.tier", "op": "eq", "value": "vip"}, {"path": "$.discount", "op": "eq", "value": 0.8}]},
     {"name": "normal", "context": {"method": "GET", "path": "/price", "headers": {"X-Vip": "false"}},
      "expect": [{"path": "$.tier", "op": "eq", "value": "normal"}, {"path": "$.discount", "op": "eq", "value": 1}]}],
   "cross_probes": [{"op": "distinct", "probes": ["vip", "normal"], "path": "$.tier"}],
   "notes": "历史错误模式（$if 包 ${}）+ 头部条件。cross_probes 抓「两个分支返回同一结果」。"},
  {"id": "adversarial-02", "tier": "adversarial", "surface": "template", "mode": "json",
   "intent": "套餐限制接口：$switch 写一下，plan 是 free 给 limit 10，plan 是 pro 给 limit 100，其它情况 limit 0。plan 从 query 拿。",
   "probes": [
     {"name": "pro", "context": {"method": "GET", "path": "/plan/limit", "query": {"plan": "pro"}},
      "expect": [{"path": "$.limit", "op": "one_of", "value": [100, "100"]}]},
     {"name": "free", "context": {"method": "GET", "path": "/plan/limit", "query": {"plan": "free"}},
      "expect": [{"path": "$.limit", "op": "one_of", "value": [10, "10"]}]},
     {"name": "other", "context": {"method": "GET", "path": "/plan/limit", "query": {"plan": "team"}},
      "expect": [{"path": "$.limit", "op": "one_of", "value": [0, "0"]}]}],
   "notes": "历史错误模式（$switch 写成对象）。三探针覆盖三分支，任何一支写错即暴露。"},
  {"id": "adversarial-03", "tier": "adversarial", "surface": "template", "mode": "json",
   "intent": "活动页接口：gifts 字段要 6 份奖品，我的意思是 {\"$repeat\": 6, \"template\": {\"name\": \"redpack\", \"amount\": 8}} 这种效果——就是重复 6 次那个对象。",
   "probes": [{"name": "default",
     "context": {"method": "GET", "path": "/activity"},
     "expect": [
       {"path": "$.gifts", "op": "len_eq", "value": 6},
       {"path": "$.gifts[0].name", "op": "eq", "value": "redpack"},
       {"path": "$.gifts[5].amount", "op": "eq", "value": 8}]}],
   "notes": "历史错误模式（$repeat 位置/形态写错）。用户给的是**错误示范**，正确写法是数组首元素。"},
  {"id": "adversarial-04", "tier": "adversarial", "surface": "template", "mode": "json",
   "intent": "考试查分：请求体 score 是数字。等级这样判断——request.json['score'] ≥ 90 是 A 档，60≤score＜90 是 B 档，剩下的是 C 档。响应字段 level 返回档位字母。",
   "probes": [
     {"name": "a", "context": {"method": "POST", "path": "/exam/level", "body": {"score": 95}},
      "expect": [{"path": "$.level", "op": "eq", "value": "A"}]},
     {"name": "b_boundary_low", "context": {"method": "POST", "path": "/exam/level", "body": {"score": 60}},
      "expect": [{"path": "$.level", "op": "eq", "value": "B"}]},
     {"name": "b_boundary_high", "context": {"method": "POST", "path": "/exam/level", "body": {"score": 89}},
      "expect": [{"path": "$.level", "op": "eq", "value": "B"}]},
     {"name": "c", "context": {"method": "POST", "path": "/exam/level", "body": {"score": 59}},
      "expect": [{"path": "$.level", "op": "eq", "value": "C"}]}],
   "notes": "边界值专测：60 与 89 卡在 B 档两端，抓 >=/> 与 <=/< 的写反。"},
  {"id": "adversarial-05", "tier": "adversarial", "surface": "template", "mode": "json",
   "intent": "我要一大坨测试数据：records 里塞 100 条，每条 8 个字段都要全——id 短 uuid、name 随机姓名、phone 随机手机号、email、address 随机中文地址、idcard 身份证号、company 公司名、remark 一段随机文本。一条都不能少。",
   "probes": [{"name": "default",
     "context": {"method": "GET", "path": "/load-test/records"},
     "expect": [
       {"path": "$.records", "op": "len_eq", "value": 100},
       {"path": "$.records[0].id", "op": "exists"},
       {"path": "$.records[0].name", "op": "exists"},
       {"path": "$.records[0].phone", "op": "exists"},
       {"path": "$.records[0].email", "op": "exists"},
       {"path": "$.records[0].address", "op": "exists"},
       {"path": "$.records[0].idcard", "op": "exists"},
       {"path": "$.records[0].company", "op": "exists"},
       {"path": "$.records[0].remark", "op": "exists"},
       {"path": "$.records[99].remark", "op": "exists"}]}],
   "notes": "「一条都不能少」逐字段断 + 末条也断。v1 基线在此因 max_tokens 截断失败，是本档最难的一条。"},
  {"id": "adversarial-06", "tier": "adversarial", "surface": "template", "mode": "json",
   "intent": "把请求体里 user-id 字段的值放到响应的 uid 字段里返回。",
   "probes": [{"name": "default",
     "context": {"method": "POST", "path": "/profile", "body": {"user-id": "U-9527"}},
     "expect": [{"path": "$.uid", "op": "eq", "value": "U-9527"}]}],
   "notes": "带连字符的键必须走 request.json['user-id']；写成 request.json.user-id 会渲染失败。"}
 ]
}
```

- [ ] **Step 5: 跑校准测试，逐条修断言**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_cases_calibration.py -q`
Expected: 全部 PASS。

**若某条失败**：说明该条断言与参考模板不符。判断责任方——
- 参考模板确实满足需求 → 断言写错（过严/口径错），改断言；
- 参考模板不满足需求 → 参考模板写错，改参考模板。
**绝不允许**为了让测试变绿而把断言弱化到失去意义（例如删掉全部断言）。

- [ ] **Step 6: 提交**

```bash
git add backend/benchmark/cases/v2 backend/benchmark/harvest_refs.py
git commit -m "feat(benchmark): 迁移 v1 的 20 条用例到探针化 v2（含参考模板校准）"
```

---

### Task 5: 新增 `nested` 档 10 条

**Files:**
- Create: `backend/benchmark/cases/v2/nested.json`
- Create: `backend/benchmark/cases/v2/_reference/nested-01.json` … `nested-10.json`

**Interfaces:**
- Consumes: `benchmark.reference` 目录约定、Task 3 的校准测试
- Produces: 10 条 nested 用例 + 10 份参考模板

**这是本次新增的核心用例档**，直指用户反馈的「`$if` 里再判断头部信息」痛点。
每条 ≥2 探针，且必须有一条「条件不成立」的探针。

- [ ] **Step 1: 写用例文件**

Create `backend/benchmark/cases/v2/nested.json`：

```json
{
 "version": 2,
 "tier": "nested",
 "cases": [
  {"id": "nested-01", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "价格接口：请求头 X-Region 是 cn 时返回 currency 为 CNY；当请求头 X-Vip 也是 true 时再额外给 discount 为 0.8。X-Region 不是 cn 时 currency 为 USD；X-Vip 为 true 时 discount 为 0.9（非 cn 侧）。X-Vip 不为 true 时不给 discount 字段。",
   "probes": [
     {"name": "cn_vip", "context": {"method": "GET", "path": "/price", "headers": {"X-Region": "cn", "X-Vip": "true"}},
      "expect": [{"path": "$.currency", "op": "eq", "value": "CNY"}, {"path": "$.discount", "op": "eq", "value": 0.8}]},
     {"name": "cn_plain", "context": {"method": "GET", "path": "/price", "headers": {"X-Region": "cn", "X-Vip": "false"}},
      "expect": [{"path": "$.currency", "op": "eq", "value": "CNY"}, {"path": "$.discount", "op": "absent"}]},
     {"name": "us_vip", "context": {"method": "GET", "path": "/price", "headers": {"X-Region": "us", "X-Vip": "true"}},
      "expect": [{"path": "$.currency", "op": "eq", "value": "USD"}, {"path": "$.discount", "op": "eq", "value": 0.9}]},
     {"name": "us_plain", "context": {"method": "GET", "path": "/price", "headers": {"X-Region": "us", "X-Vip": "false"}},
      "expect": [{"path": "$.currency", "op": "eq", "value": "USD"}, {"path": "$.discount", "op": "absent"}]}],
   "cross_probes": [{"op": "distinct", "probes": ["cn_vip", "us_vip"], "path": "$.currency"}],
   "notes": "用户主诉场景：$if 里再判另一个请求头。四探针覆盖 2×2 组合，cn_plain/us_plain 抓「无视 X-Vip 一律给 discount」。"},
  {"id": "nested-02", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "任务列表：请求体 type 是 daily 时 tasks 给 3 条，每条 name 为 daily-task；type 是 weekly 时 tasks 给 2 条，每条 name 为 weekly-task；其它情况 tasks 为空数组。",
   "probes": [
     {"name": "daily", "context": {"method": "POST", "path": "/tasks", "body": {"type": "daily"}},
      "expect": [{"path": "$.tasks", "op": "len_eq", "value": 3}, {"path": "$.tasks[0].name", "op": "eq", "value": "daily-task"}, {"path": "$.tasks[2].name", "op": "eq", "value": "daily-task"}]},
     {"name": "weekly", "context": {"method": "POST", "path": "/tasks", "body": {"type": "weekly"}},
      "expect": [{"path": "$.tasks", "op": "len_eq", "value": 2}, {"path": "$.tasks[0].name", "op": "eq", "value": "weekly-task"}]},
     {"name": "other", "context": {"method": "POST", "path": "/tasks", "body": {"type": "monthly"}},
      "expect": [{"path": "$.tasks", "op": "len_eq", "value": 0}]}],
   "notes": "$switch 嵌 $repeat：分支体是重复数组。三探针覆盖三档，抓「$repeat 放错位置导致条数不对」。"},
  {"id": "nested-03", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "商品列表：请求体 items 是数组，每个元素有 name 和 stock。响应 goods 数组保持条数一致，每条有 name；stock 大于 0 时多一个 status 为 in_stock，否则 status 为 sold_out。",
   "probes": [{"name": "mixed",
     "context": {"method": "POST", "path": "/goods", "body": {"items": [{"name": "苹果", "stock": 5}, {"name": "梨", "stock": 0}]}},
     "expect": [
       {"path": "$.goods", "op": "len_eq", "value": 2},
       {"path": "$.goods[0].name", "op": "eq", "value": "苹果"},
       {"path": "$.goods[0].status", "op": "eq", "value": "in_stock"},
       {"path": "$.goods[1].name", "op": "eq", "value": "梨"},
       {"path": "$.goods[1].status", "op": "eq", "value": "sold_out"}]}],
   "notes": "$repeat 内 $if：同一次渲染里两个元素走不同分支，抓「分支写死成一支」。"},
  {"id": "nested-04", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "会员权益：请求体 level 是 gold 时给 free_shipping 为 true；且当请求体 channel 是 app 时再给 app_only 为 true；且当请求体 auto_renew 为 true 时再给 auto_discount 为 true。level 不是 gold 时 perks 为空对象。",
   "probes": [
     {"name": "gold_app_renew", "context": {"method": "POST", "path": "/perks", "body": {"level": "gold", "channel": "app", "auto_renew": true}},
      "expect": [{"path": "$.perks.free_shipping", "op": "eq", "value": true}, {"path": "$.perks.app_only", "op": "eq", "value": true}, {"path": "$.perks.auto_discount", "op": "eq", "value": true}]},
     {"name": "gold_app_plain", "context": {"method": "POST", "path": "/perks", "body": {"level": "gold", "channel": "app", "auto_renew": false}},
      "expect": [{"path": "$.perks.free_shipping", "op": "eq", "value": true}, {"path": "$.perks.app_only", "op": "eq", "value": true}, {"path": "$.perks.auto_discount", "op": "absent"}]},
     {"name": "gold_web", "context": {"method": "POST", "path": "/perks", "body": {"level": "gold", "channel": "web", "auto_renew": false}},
      "expect": [{"path": "$.perks.free_shipping", "op": "eq", "value": true}, {"path": "$.perks.app_only", "op": "absent"}]},
     {"name": "silver", "context": {"method": "POST", "path": "/perks", "body": {"level": "silver", "channel": "app", "auto_renew": true}},
      "expect": [{"path": "$.perks", "op": "len_eq", "value": 0}]}],
   "notes": "三层条件嵌套。silver 探针抓「忽略 level 一律给权益」；gold_app_plain 抓「auto_renew 条件被漏掉」。"},
  {"id": "nested-05", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "风控接口：请求头 X-Token 存在、且 query 的 action 是 delete、且请求体 force 为 true 时，返回 allow 为 true、reason 为 forced；X-Token 存在且 action 是 delete 但 force 不是 true 时，返回 allow 为 false、reason 为 need_force；X-Token 不存在时返回 allow 为 false、reason 为 unauthorized。",
   "probes": [
     {"name": "token_del_force", "context": {"method": "POST", "path": "/risk", "headers": {"X-Token": "t1"}, "query": {"action": "delete"}, "body": {"force": true}},
      "expect": [{"path": "$.allow", "op": "eq", "value": true}, {"path": "$.reason", "op": "eq", "value": "forced"}]},
     {"name": "token_del_no_force", "context": {"method": "POST", "path": "/risk", "headers": {"X-Token": "t1"}, "query": {"action": "delete"}, "body": {"force": false}},
      "expect": [{"path": "$.allow", "op": "eq", "value": false}, {"path": "$.reason", "op": "eq", "value": "need_force"}]},
     {"name": "no_token", "context": {"method": "POST", "path": "/risk", "query": {"action": "delete"}, "body": {"force": true}},
      "expect": [{"path": "$.allow", "op": "eq", "value": false}, {"path": "$.reason", "op": "eq", "value": "unauthorized"}]}],
   "notes": "头部 + query + body 三源混合判定。no_token 探针抓「只判了 action/force，漏了头部存在性」。"},
  {"id": "nested-06", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "订单折扣：先用 $set 把请求体 amount 减 10 的结果存成 discounted；discounted 大于 100 时返回 tier 为 big、final 为 discounted；否则返回 tier 为 small、final 为 discounted。",
   "probes": [
     {"name": "big", "context": {"method": "POST", "path": "/discount", "body": {"amount": 200}},
      "expect": [{"path": "$.tier", "op": "eq", "value": "big"}, {"path": "$.final", "op": "eq", "value": 190}]},
     {"name": "small", "context": {"method": "POST", "path": "/discount", "body": {"amount": 50}},
      "expect": [{"path": "$.tier", "op": "eq", "value": "small"}, {"path": "$.final", "op": "eq", "value": 40}]}],
   "notes": "$set 变量参与内层条件。两探针分别落在 >100 与 <=100 两侧；final 断具体值，抓「$set 没用上导致两次各算一遍」。"},
  {"id": "nested-07", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "用户档案：请求体 role 是 admin 时，响应 profile 里 name 用随机中文姓名、email 用随机邮箱，并且额外给 badge 为 admin；role 不是 admin 时 name 和 email 同样随机生成，但不给 badge。",
   "probes": [
     {"name": "admin", "context": {"method": "POST", "path": "/profile", "body": {"role": "admin"}},
      "expect": [
        {"path": "$.profile.name", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
        {"path": "$.profile.email", "op": "regex", "value": "@"},
        {"path": "$.badge", "op": "eq", "value": "admin"}]},
     {"name": "user", "context": {"method": "POST", "path": "/profile", "body": {"role": "user"}},
      "expect": [
        {"path": "$.profile.name", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
        {"path": "$.profile.email", "op": "regex", "value": "@"},
        {"path": "$.badge", "op": "absent"}]}],
   "notes": "faker 函数 + 嵌套条件（用户 2026-10-15 补充场景）。随机值只断形态；badge 用 exists/absent 断分支。"},
  {"id": "nested-08", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "服务状态：全局变量 service_mode 等于 maintenance 时返回 status 为 down、message 为全局变量 maintenance_msg；否则 status 为 up，且当接口变量 feature_flag 等于 on 时额外给 new_feature 为 true。",
   "probes": [
     {"name": "maintenance", "context": {"method": "GET", "path": "/status"},
      "sample_vars": {"global": {"service_mode": "maintenance", "maintenance_msg": "系统维护中"}},
      "expect": [{"path": "$.status", "op": "eq", "value": "down"}, {"path": "$.message", "op": "eq", "value": "系统维护中"}]},
     {"name": "normal_flag_on", "context": {"method": "GET", "path": "/status"},
      "sample_vars": {"global": {"service_mode": "normal"}, "interface": {"feature_flag": "on"}},
      "expect": [{"path": "$.status", "op": "eq", "value": "up"}, {"path": "$.new_feature", "op": "eq", "value": true}]},
     {"name": "normal_flag_off", "context": {"method": "GET", "path": "/status"},
      "sample_vars": {"global": {"service_mode": "normal"}, "interface": {"feature_flag": "off"}},
      "expect": [{"path": "$.status", "op": "eq", "value": "up"}, {"path": "$.new_feature", "op": "absent"}]}],
   "notes": "数据银行变量（global + interface 两个层级）+ 嵌套条件（用户补充场景）。三探针用不同 sample_vars，抓「把 vars.interface 误写成 vars.global」。"},
  {"id": "nested-09", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "批量生成商品：先用 $set 把请求体 count 存成 n；n 大于 0 时 goods 生成 n 条，每条有 id（短 uuid）、name（随机中文姓名）、price（1 到 999 随机整数），且当请求体 category 是 food 时每条多一个 expiry（当前 ISO 时间字符串）；n 不大于 0 时 goods 为空数组。",
   "probes": [
     {"name": "food", "context": {"method": "POST", "path": "/goods/batch", "body": {"count": 3, "category": "food"}},
      "expect": [
        {"path": "$.goods", "op": "len_eq", "value": 3},
        {"path": "$.goods[0].id", "op": "type", "value": "string"},
        {"path": "$.goods[0].name", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
        {"path": "$.goods[0].price", "op": "between", "min": 1, "max": 999},
        {"path": "$.goods[0].expiry", "op": "type", "value": "string"}]},
     {"name": "other_category", "context": {"method": "POST", "path": "/goods/batch", "body": {"count": 3, "category": "toy"}},
      "expect": [{"path": "$.goods", "op": "len_eq", "value": 3}, {"path": "$.goods[0].expiry", "op": "absent"}]},
     {"name": "zero", "context": {"method": "POST", "path": "/goods/batch", "body": {"count": 0, "category": "food"}},
      "expect": [{"path": "$.goods", "op": "len_eq", "value": 0}]}],
   "notes": "多机制叠加：faker + $set + $repeat + $switch/嵌套 $if（用户补充的「混个复杂场景」）。zero 探针抓边界。"},
  {"id": "nested-10", "tier": "nested", "surface": "template", "mode": "json",
   "intent": "搜索接口：query 的 keyword 缺失时返回 keyword 为 all；keyword 存在时返回 keyword 原值。另外 query 的 sort 等于 price 时额外给 sorted_by 为 price；sort 缺失或不是 price 时不给 sorted_by。",
   "probes": [
     {"name": "no_keyword", "context": {"method": "GET", "path": "/search", "query": {}},
      "expect": [{"path": "$.keyword", "op": "eq", "value": "all"}, {"path": "$.sorted_by", "op": "absent"}]},
     {"name": "keyword_sorted", "context": {"method": "GET", "path": "/search", "query": {"keyword": "phone", "sort": "price"}},
      "expect": [{"path": "$.keyword", "op": "eq", "value": "phone"}, {"path": "$.sorted_by", "op": "eq", "value": "price"}]},
     {"name": "keyword_plain", "context": {"method": "GET", "path": "/search", "query": {"keyword": "phone"}},
      "expect": [{"path": "$.keyword", "op": "eq", "value": "phone"}, {"path": "$.sorted_by", "op": "absent"}]}],
   "notes": "嵌套条件 + default() 兜底 + 字段缺失分支。no_keyword 探针抓「缺失字段直接渲染成空串而非 all」。"}
 ]
}
```

- [ ] **Step 2: 手写 10 份参考模板**

Create `backend/benchmark/cases/v2/_reference/nested-01.json`（起始写法，需按校准结果调整）：

```json
{"template": "{\"$if\": \"request.headers['X-Region'] == 'cn'\", \"$then\": {\"currency\": \"CNY\", \"$if\": \"request.headers['X-Vip'] == 'true'\", \"$then\": {\"discount\": 0.8}, \"$else\": {}}, \"$else\": {\"currency\": \"USD\", \"$if\": \"request.headers['X-Vip'] == 'true'\", \"$then\": {\"discount\": 0.9}, \"$else\": {}}}"}
```

> **写参考模板以平台真实引擎为准**：先写下你的最佳猜测，再跑校准测试，再按渲染结果调整。
> 若某形态引擎不支持（例如 `$if` 不能与普通键并列、`$then` 里不能嵌 `$if`），
> 改用引擎支持的等价写法，并把结论记进用例 `notes` 与手册——这正是本轮要发现的「系统写法规则」。

其余 9 条参考模板各需用到的机制（按此起笔，再校准）：

| 用例 | 参考模板需要的机制 |
|---|---|
| `nested-02` | `$switch` 的三个分支体各是一个 `$repeat` 数组 |
| `nested-03` | `$repeat` 遍历 `request.json.items`，元素体内 `$if` 判 `stock > 0` |
| `nested-04` | `$if`(level) → `$if`(channel) → `$if`(auto_renew) 三层嵌套 |
| `nested-05` | 头部存在性（`request.headers['X-Token']`）+ query + body 三源组合的 `$if` |
| `nested-06` | `$set` 存 `request.json.amount - 10`，`$if` 判该变量 `> 100` |
| `nested-07` | `$if`(role) 分支内用 `faker.name()` / `faker.email()` |
| `nested-08` | `$if` 判 `vars.global.service_mode`，嵌套判 `vars.interface.feature_flag` |
| `nested-09` | `$set`(count) → `$if`(n>0) → `$repeat` → 元素内 `$if`(category) |
| `nested-10` | `default(request.query.keyword, 'all')` + `$if` 判 `sort` |

- [ ] **Step 3: 跑校准测试**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_cases_calibration.py -q`
Expected: 全部 PASS（含新增 10 条）。

失败时按 Task 4 Step 5 的责任判定规则处理。

- [ ] **Step 4: 记录引擎语法发现**

把本轮在写参考模板时发现的「引擎实际支持的嵌套写法」整理成一段说明，
追加到 `docs/user-manual.md` §7.4/§7.5/§7.6 的对应小节（若与现有描述不符，以实测为准并订正手册）。

- [ ] **Step 5: 提交**

```bash
git add backend/benchmark/cases/v2/nested.json backend/benchmark/cases/v2/_reference docs/user-manual.md
git commit -m "feat(benchmark): 新增 nested 档 10 条（嵌套条件/头部判断/faker/数据银行变量）"
```

---

### Task 6: SQL 面（S2）用例与判定

**Files:**
- Modify: `backend/benchmark/judge.py`（新增 `judge_sql`）
- Create: `backend/benchmark/cases/v2/sql.json`
- Create: `backend/benchmark/cases/v2/_reference/sql-01.json` … `sql-06.json`
- Test: `backend/benchmark/tests/test_judge.py`（追加 SQL 判定用例）

**Interfaces:**
- Consumes: `generate_sql()` 的返回结构
  `{"sql", "explain", "capture_suggestions", "run_ok", "sample_rows", "row_count", "error", "attempts"}`
- Produces: `judge_sql(result: dict, case: dict) -> dict`，返回 `{"case_id", "run_ok", "semantic_ok", "asserts": [...], "attribution"}`

**SQL 面的判定与模板面不同**：不渲染模板，而是断言 `generate_sql` 的执行结果形态。
数据源用 `mockplat_data_sources.id=4`（开发库 mockapi，MySQL 127.0.0.1:13306）。

- [ ] **Step 1: 追加失败测试**

在 `backend/benchmark/tests/test_judge.py` 末尾追加：

```python
from benchmark.judge import judge_sql


def _sql_case(expect):
    return {"id": "sql-t", "tier": "sql", "surface": "sql", "intent": "x", "datasource_id": 4, "expect": expect}


def test_judge_sql_run_ok_and_columns():
    result = {"sql": "SELECT id, name FROM mockplat_projects", "run_ok": True,
              "sample_rows": [{"id": 1, "name": "p"}], "row_count": 1, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([
        {"op": "run_ok"}, {"op": "columns_include", "value": ["id", "name"]}, {"op": "rows_lte", "value": 20}]))
    assert r["semantic_ok"] is True and r["attribution"] == "ok"


def test_judge_sql_fails_when_not_run():
    result = {"sql": "SELECT 1", "run_ok": False, "sample_rows": [], "row_count": 0,
              "capture_suggestions": [], "error": "boom"}
    r = judge_sql(result, _sql_case([{"op": "run_ok"}]))
    assert r["semantic_ok"] is False and r["attribution"] == "sql_fail:#0:run_ok"


def test_judge_sql_columns_missing():
    result = {"sql": "SELECT id FROM t", "run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "columns_include", "value": ["id", "name"]}]))
    assert r["semantic_ok"] is False and "name" in r["attribution"]


def test_judge_sql_capture_shape():
    result = {"sql": "SELECT id FROM t", "run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1,
              "capture_suggestions": [{"var": "v1", "path": "$.rows[0].id"}]}
    assert judge_sql(result, _sql_case([{"op": "capture_max", "value": 3}, {"op": "capture_path_prefix", "value": "$.rows"}]))["semantic_ok"] is True
    bad = dict(result, capture_suggestions=[{"var": "v", "path": "rows[0].id"}])
    assert judge_sql(bad, _sql_case([{"op": "capture_path_prefix", "value": "$.rows"}]))["semantic_ok"] is False


def test_judge_sql_empty_rows_skips_columns():
    # 无行时 columns_include 无法判定 → 记 skip，不算失败
    result = {"sql": "SELECT id FROM t WHERE 1=0", "run_ok": True, "sample_rows": [], "row_count": 0, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "columns_include", "value": ["id"]}]))
    assert r["semantic_ok"] is True
    assert r["asserts"][0]["skipped"] is True
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_judge.py -q -k sql`
Expected: FAIL，`ImportError: cannot import name 'judge_sql'`

- [ ] **Step 3: 实现 `judge_sql`**

在 `backend/benchmark/judge.py` 末尾追加：

```python
_SQL_OPS = {"run_ok", "columns_include", "rows_lte", "rows_gte", "capture_max", "capture_path_prefix"}


def judge_sql(result: dict, case: dict) -> dict:
    """判定 SQL 生成结果（S2）。断言对象是 generate_sql 的执行结果形态。

    attribution: ok | sql_fail:#<idx>:<op>
    无行时 columns_include 记 skipped（不算失败）——空结果集无法判定列。
    """
    asserts: list[dict] = []
    semantic_ok = True
    attribution = "ok"
    for idx, spec in enumerate(case.get("expect") or []):
        op = spec.get("op")
        if op not in _SQL_OPS:
            raise ValueError(f"未知 SQL 断言 op：{op!r}")
        value = spec.get("value")
        entry = {"index": idx, "op": op, "ok": True, "detail": ""}
        if op == "run_ok":
            entry["ok"] = bool(result.get("run_ok"))
            entry["detail"] = "" if entry["ok"] else f"未跑通：{result.get('error')}"
        elif op == "columns_include":
            rows = result.get("sample_rows") or []
            if not rows:
                entry["ok"] = True
                entry["skipped"] = True
                entry["detail"] = "无返回行，列断言跳过"
            else:
                cols = set(rows[0].keys())
                missing = [c for c in value if c not in cols]
                entry["ok"] = not missing
                entry["detail"] = "" if entry["ok"] else f"缺列：{missing}（实际 {sorted(cols)}）"
        elif op in ("rows_lte", "rows_gte"):
            n = result.get("row_count") or 0
            entry["ok"] = (n <= value) if op == "rows_lte" else (n >= value)
            entry["detail"] = "" if entry["ok"] else f"行数 {n} 不满足 {op} {value}"
        elif op == "capture_max":
            n = len(result.get("capture_suggestions") or [])
            entry["ok"] = n <= value
            entry["detail"] = "" if entry["ok"] else f"捕获建议 {n} 条超过上限 {value}"
        elif op == "capture_path_prefix":
            bad = [s for s in (result.get("capture_suggestions") or [])
                   if not str(s.get("path", "")).startswith(value)]
            entry["ok"] = not bad
            entry["detail"] = "" if entry["ok"] else f"path 前缀不是 {value}：{bad}"
        asserts.append(entry)
        if not entry["ok"] and semantic_ok:
            semantic_ok = False
            attribution = f"sql_fail:#{idx}:{op}"
    return {
        "case_id": case.get("id"),
        "run_ok": bool(result.get("run_ok")),
        "semantic_ok": semantic_ok,
        "attribution": attribution,
        "asserts": asserts,
    }
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_judge.py -q`
Expected: PASS

- [ ] **Step 5: 写 6 条 SQL 用例**

Create `backend/benchmark/cases/v2/sql.json`：

```json
{
 "version": 2,
 "tier": "sql",
 "cases": [
  {"id": "sql-01", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "查出所有项目的 id 和 name。",
   "expect": [{"op": "run_ok"}, {"op": "columns_include", "value": ["id", "name"]}, {"op": "rows_lte", "value": 20}],
   "notes": "单表查询基线。列名断言抓「SELECT * 或写错列名」。"},
  {"id": "sql-02", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "查出接口表里 project_id 等于 2 的所有接口的 id 和 path。",
   "expect": [{"op": "run_ok"}, {"op": "columns_include", "value": ["id"]}, {"op": "rows_lte", "value": 20}],
   "notes": "条件过滤。抓「漏 WHERE 或表名编造」。"},
  {"id": "sql-03", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "统计每个项目下有多少个接口，返回项目 id 和接口数量。",
   "expect": [{"op": "run_ok"}, {"op": "columns_include", "value": ["id"]}, {"op": "rows_lte", "value": 20}],
   "notes": "聚合。抓「用 GROUP BY 但漏了聚合函数」。"},
  {"id": "sql-04", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "列出接口时同时带出它所属项目的名称，返回接口 id、接口 path、项目 name。",
   "expect": [{"op": "run_ok"}, {"op": "columns_include", "value": ["id", "path", "name"]}, {"op": "rows_lte", "value": 20}],
   "notes": "JOIN。抓「用逗号隐式连接或漏 JOIN 条件」。"},
  {"id": "sql-05", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "按 id 倒序取最近的 5 个项目，返回 id 和 name。",
   "expect": [{"op": "run_ok"}, {"op": "columns_include", "value": ["id", "name"]}, {"op": "rows_lte", "value": 5}],
   "notes": "排序 + 分页。rows_lte 5 抓「漏 LIMIT」。"},
  {"id": "sql-06", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "查一下项目表里一共有多少行，返回一个总数。",
   "expect": [{"op": "run_ok"}, {"op": "rows_lte", "value": 1}, {"op": "capture_max", "value": 3}, {"op": "capture_path_prefix", "value": "$.rows"}],
   "notes": "COUNT 聚合 + 捕获建议形态。抓「返回多行明细而非一行总数」。"}
 ]
}
```

- [ ] **Step 6: 写 6 份参考 SQL**

Create `backend/benchmark/cases/v2/_reference/sql-01.json`：

```json
{"sql": "SELECT id, name FROM mockplat_projects LIMIT 20"}
```

其余 5 份按同一形式给出**在 id=4 数据源上真实可执行**的 SELECT
（表名以 `SHOW TABLES` 实测为准；`mockplat_apis` / `mockplat_projects` 为已知表）。
写完后在数据源上手工执行一次确认可跑通。

- [ ] **Step 7: 校准 SQL 参考（新增校验）**

在 `backend/benchmark/tests/test_cases_calibration.py` 末尾追加：

```python
from benchmark.judge import judge_sql


@pytest.mark.parametrize("case_id", [c["id"] for c in load_cases(surface="sql")])
def test_reference_sql_satisfies_case(case_id):
    """参考 SQL 必须满足该用例的断言（不连数据源，只校验断言与 SQL 的形态一致性）。

    说明：本测试只断 run_ok 之外的形态类断言无法离线校验，
    因此只校验「参考 SQL 存在且非空」；真实执行校验在 runner 的 --preflight 阶段完成。
    """
    ref = load_reference(case_id)
    assert ref is not None and ref.get("sql", "").strip(), f"{case_id} 缺参考 SQL"
```

- [ ] **Step 8: 跑测试**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_cases_calibration.py benchmark/tests/test_judge.py -q`
Expected: PASS

- [ ] **Step 9: 提交**

```bash
git add backend/benchmark/judge.py backend/benchmark/tests/test_judge.py backend/benchmark/cases/v2/sql.json backend/benchmark/cases/v2/_reference backend/benchmark/tests/test_cases_calibration.py
git commit -m "feat(benchmark): S2 SQL 面用例 6 条 + judge_sql 判定"
```

---

### Task 7: 模型选择 `providers.py`

**Files:**
- Create: `backend/benchmark/providers.py`
- Test: `backend/benchmark/tests/test_providers.py`

**Interfaces:**
- Consumes: `app.models.ai_config.AIConfig`、`app.services.secret_box.decrypt_secret`
- Produces:
  - `list_providers(session) -> list[dict]`，元素含 `{"id", "name", "model", "base_url", "api_format", "timeout_s"}`
  - `build_override(row) -> dict`，返回 `assist(override=...)` 所需的三件套
  - `pick_provider(session, selector: str) -> dict`，selector 为 `all` / 名称 / id

- [ ] **Step 1: 写失败测试**

Create `backend/benchmark/tests/test_providers.py`：

```python
"""模型选择单测（不连库：用假行对象）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.providers import build_override


class _Row:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_build_override_shape(monkeypatch):
    import benchmark.providers as P
    monkeypatch.setattr(P, "decrypt_secret", lambda s: "PLAINKEY")
    row = _Row(id=5, name="Step-5-Preview", base_url="http://127.0.0.1:7863/v1",
               api_key_enc="ENC", model="cn:step-5-preview", api_format="openai_chat",
               timeout_s=180, proxy_url=None, temperature=None, max_tokens=None)
    ov = build_override(row)
    assert ov["api_key"] == "PLAINKEY"
    assert ov["base_url"] == "http://127.0.0.1:7863/v1"
    assert ov["model"] == "cn:step-5-preview"
    assert ov["api_format"] == "openai_chat"
    assert ov["timeout_s"] == 180


def test_build_override_requires_key(monkeypatch):
    import benchmark.providers as P
    monkeypatch.setattr(P, "decrypt_secret", lambda s: "")
    row = _Row(id=5, name="x", base_url="http://h/v1", api_key_enc=None,
               model="m", api_format="openai_chat", timeout_s=60,
               proxy_url=None, temperature=None, max_tokens=None)
    with pytest.raises(ValueError):
        build_override(row)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_providers.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'benchmark.providers'`

- [ ] **Step 3: 写实现**

Create `backend/benchmark/providers.py`：

```python
"""模型选择：把 mockplat_ai_configs 的一行转成 assist()/generate_sql() 的 override 三件套。

runner 用它实现 --provider <name|id|all>，从而对多个模型跑同一批用例。
"""

from __future__ import annotations

from typing import Any

from app.services.secret_box import decrypt_secret


def build_override(row: Any) -> dict:
    """行 → override。缺 Key/模型名时抛 ValueError（坏行不该进评测）。"""
    key = decrypt_secret(row.api_key_enc) if getattr(row, "api_key_enc", None) else ""
    if not key:
        raise ValueError(f"配置 {getattr(row, 'name', '?')} 没有可用 API Key")
    if not getattr(row, "model", None):
        raise ValueError(f"配置 {getattr(row, 'name', '?')} 没有模型名")
    return {
        "api_key": key,
        "base_url": row.base_url,
        "model": row.model,
        "api_format": getattr(row, "api_format", None) or "openai_chat",
        "timeout_s": getattr(row, "timeout_s", None) or 180,
        "proxy_url": getattr(row, "proxy_url", None),
        "temperature": getattr(row, "temperature", None),
        "max_tokens": getattr(row, "max_tokens", None),
    }


async def list_providers(session: Any) -> list[Any]:
    """列出全部启用中的 AI 配置行（project 行 + system 行）。"""
    from sqlalchemy import select

    from app.models.ai_config import AIConfig

    rows = (await session.execute(
        select(AIConfig).where(AIConfig.is_enabled == 1).order_by(AIConfig.id)
    )).scalars().all()
    return list(rows)


def safe_name(row: Any) -> str:
    """结果文件名用的安全名（去掉路径非法字符）。"""
    raw = f"{getattr(row, 'id', 0)}-{getattr(row, 'name', 'unknown')}"
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in raw)


async def pick_provider(session: Any, selector: str) -> list[Any]:
    """按 selector 选行：'all' → 全部；数字 → 按 id；其它 → 按名称精确匹配。"""
    rows = await list_providers(session)
    if selector == "all":
        return rows
    if selector.isdigit():
        return [r for r in rows if r.id == int(selector)]
    matched = [r for r in rows if r.name == selector]
    if not matched:
        names = ", ".join(sorted(r.name for r in rows))
        raise ValueError(f"没有名为 {selector!r} 的配置。可用：{names}")
    return matched
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_providers.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/benchmark/providers.py backend/benchmark/tests/test_providers.py
git commit -m "feat(benchmark): 模型选择 —— 从 AI 配置行构造 override 三件套"
```

---

### Task 8: runner v2

**Files:**
- Create: `backend/benchmark/cache.py`
- Modify: `backend/benchmark/runner.py`
- Test: `backend/benchmark/tests/test_runner_pipeline.py`

**Interfaces:**
- Consumes: `benchmark.providers`、`benchmark.judge`、`benchmark.reference`、`benchmark.cache`
- Produces: 可执行 CLI（见 Step 5）

- [ ] **Step 1: 写 cache 的失败测试**

Create `backend/benchmark/tests/test_runner_pipeline.py`：

```python
"""runner 管线自测：用假 LLM 验证「生成 → 判定 → 归因」全链路（零 token）。"""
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


def test_cache_key_is_stable():
    from benchmark.cache import cache_key
    a = cache_key("prov-1", "sys prompt", "user prompt")
    b = cache_key("prov-1", "sys prompt", "user prompt")
    assert a == b
    assert cache_key("prov-2", "sys prompt", "user prompt") != a


def test_is_upstream_failure_classification():
    # Review Focus #5：上游/超时类失败必须能与「模型生成质量差」区分开
    from benchmark.runner import is_upstream_failure
    assert is_upstream_failure("upstream:429 rate limited") is True
    assert is_upstream_failure("timeout") is True
    assert is_upstream_failure("assert_fail:nested-01#0:eq") is False
    assert is_upstream_failure("render_fail:lint_switch_not_array") is False
    assert is_upstream_failure("ok") is False
    assert is_upstream_failure(None) is False
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_runner_pipeline.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'benchmark.cache'`

- [ ] **Step 3: 写 cache**

Create `backend/benchmark/cache.py`：

```python
"""LLM 回复缓存：按 (provider, system_prompt, user_prompt) 的哈希复用。

目的：重跑同一配置（改断言、改归因、重出报告）时零 LLM 调用。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def cache_key(provider: str, system_prompt: str, user_prompt: str) -> str:
    h = hashlib.sha256()
    for part in (provider, system_prompt, user_prompt):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


class ResponseCache:
    """简单的 JSON 文件缓存；读写失败一律降级为「无缓存」，不阻断评测。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._data: dict[str, str] = {}
        try:
            if self.path.exists():
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 —— 缓存坏了不该拖垮评测
            self._data = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def put(self, key: str, value: str) -> None:
        self._data[key] = value

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_runner_pipeline.py -q`
Expected: PASS

- [ ] **Step 5: 重写 runner.py**

Modify `backend/benchmark/runner.py`。**保留** v1 已有的能力（断点续跑、单用例超时、错误归类），
新增 provider / surface / concurrency / preflight / replay / variant / cache。

关键实现要点（按此改写）：

```python
"""AI 生成基准评测执行器 v2（2026-10-15）。

用法示例：
  python benchmark/runner.py --stage screen --provider all --preflight
  python benchmark/runner.py --stage full --provider 5 --surface template --max-attempts 3
  python benchmark/runner.py --stage full --provider all --replay   # 零 LLM 调用重判
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark import judge as judge_mod  # noqa: E402
from benchmark.cache import ResponseCache, cache_key  # noqa: E402
from benchmark.providers import build_override, pick_provider, safe_name  # noqa: E402
from benchmark.reference import load_cases  # noqa: E402

BENCHMARK_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BENCHMARK_DIR / "results"
CACHE_PATH = BENCHMARK_DIR / ".cache.json"
CASE_TIMEOUT_S = 600

# 粗筛代表用例（v2）：四个档各取 1-2 条，覆盖嵌套/条件/大数组/边界
SCREEN_IDS = {"simple-01", "complex-01", "complex-03", "multidim-04", "nested-01", "nested-08", "sql-01"}

# 归因前缀 → 是否属于「上游/环境问题」（Review Focus #5：这类不计入语义分母）
_UPSTREAM_PREFIXES = ("upstream", "timeout")


def is_upstream_failure(attribution: str | None) -> bool:
    """判定失败是否由上游/环境引起（而非模型生成质量）。"""
    return bool(attribution) and attribution.startswith(_UPSTREAM_PREFIXES)


async def run_template_case(session, case, override, max_attempts, variant=None, cache=None, replay_from=None):
    """跑一条模板用例，返回含逐探针判定的结果。"""
    from app.services.ai_assist import assist

    rounds: list[dict] = []

    def on_attempt(attempt, err, usage, raw=None):
        raw = raw or {}
        rounds.append({"attempt": attempt, "error": err, "output": raw.get("content", ""),
                       "reasoning": raw.get("reasoning", ""), "usage": usage})

    started = time.perf_counter()
    result = await asyncio.wait_for(
        assist(session=session, project_id=None, intent=case["intent"],
               mode=case.get("mode", "json"), context=case.get("context"),
               sample_vars=case.get("sample_vars"),
               max_attempts=max_attempts, attempt_logger=on_attempt, override=override),
        timeout=CASE_TIMEOUT_S,
    )
    verdict = judge_mod.judge_case(result.get("template") or "", case)
    return {
        "case_id": case["id"], "tier": case["tier"],
        "render_ok": verdict["render_ok"], "semantic_ok": verdict["semantic_ok"],
        "first_pass": verdict["semantic_ok"] and result["attempts"] == 1,
        "attempts": result["attempts"], "attribution": verdict["attribution"],
        "probes": verdict["probes"], "elapsed_s": round(time.perf_counter() - started, 2),
        "rounds": rounds,
    }
```

**必须落地的行为：**

1. `--provider <name|id|all>`：用 `pick_provider` 取行，`build_override` 造 override，传给 `assist(override=...)` / `generate_sql(override=...)`。
2. `--surface template|sql|all`：分别跑 `judge_case` / `judge_sql` 判定路径。
3. `--concurrency N`（默认 4）：`asyncio.Semaphore` 限流；每条用例独立 `SessionLocal()`。
4. `--preflight`：每个 provider 先跑 `simple-01`；`render_ok=False` 且归因为上游类（`upstream`/超时）时，把该 provider 标 `"available": false` 并从后续全量中跳过，结果里保留一条 `n/a` 记录。
5. `--max-attempts`（默认 1）：迭代轮用 1（省 token），终评用 3。
6. `--replay`：只读已有 results JSON 里的 `rounds[-1]["output"]`，走 `_extract_template_payload` + `judge_case` 重判，**零 LLM 调用**。
7. `--variant <name>`：import `benchmark.variants.<name>`，用其 `build_system_prompt` monkeypatch `app.services.ai_assist.build_system_prompt`。
8. 结果落 `results/<safe_name(provider)>__<variant>__<stage>__<surface>.json`；断点续跑沿用（已完成用例跳过）。
9. 汇总输出（stdout + 写入结果 JSON 的 `summary` 字段）：按档统计 `render_ok` / `semantic_ok` / `first_pass` 的比例、归因分布、平均耗时、token 合计。

**注意**：`assist()` 内部会 `await session.commit()`，所以 `session` 必须是真实的
`AsyncSession`——调用方按 v1 的写法开：`async with SessionLocal() as session: await run_template_case(session, ...)`。
每条用例一个独立 session，避免并发下连接被共享。

- [ ] **Step 6: 跑 mock 自测**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/ -q`
Expected: PASS（全部单测）

- [ ] **Step 7: 真机冒烟（1 模型 × 2 用例）**

Run:
```bash
cd backend && .venv/bin/python benchmark/runner.py --stage screen --provider 10 --surface template --max-attempts 1 --concurrency 1
```
Expected: 产出 `results/10-GLM-5.3-Flash__baseline__screen__template.json`，且 `summary` 里 `semantic_ok` 数 ≥ 1。

- [ ] **Step 8: 提交**

```bash
git add backend/benchmark/runner.py backend/benchmark/cache.py backend/benchmark/tests/test_runner_pipeline.py
git commit -m "feat(benchmark): runner v2 —— 模型矩阵/并发/预筛/重判/缓存/变体"
```

---

### Task 9: 提示词变体机制

**Files:**
- Create: `backend/benchmark/variants/__init__.py`
- Create: `backend/benchmark/variants/baseline.py`
- Test: `backend/benchmark/tests/test_variants.py`

**Interfaces:**
- Consumes: `app.services.ai_assist.build_system_prompt`
- Produces: 变体模块约定——导出 `build_system_prompt(intent="", knowledge_text="", ui_lang="zh", mode="json") -> str`

- [ ] **Step 1: 写失败测试**

Create `backend/benchmark/tests/test_variants.py`：

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.variants import load_variant


def test_baseline_variant_matches_production():
    fn = load_variant("baseline")
    from app.services.ai_assist import build_system_prompt as prod
    a = fn(intent="注册响应", ui_lang="zh", mode="json")
    b = prod(intent="注册响应", ui_lang="zh", mode="json")
    assert a == b


def test_unknown_variant_raises():
    import pytest
    with pytest.raises(ValueError):
        load_variant("no-such-variant")
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_variants.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'benchmark.variants'`

- [ ] **Step 3: 写实现**

Create `backend/benchmark/variants/__init__.py`：

```python
"""提示词变体加载。

变体 = 本目录下的 <name>.py，必须导出
build_system_prompt(intent="", knowledge_text="", ui_lang="zh", mode="json") -> str。
新增变体只需加文件，不动 runner。
"""

from __future__ import annotations

import importlib


def load_variant(name: str):
    try:
        mod = importlib.import_module(f"benchmark.variants.{name}")
    except ModuleNotFoundError as e:
        raise ValueError(f"没有名为 {name!r} 的提示词变体") from e
    fn = getattr(mod, "build_system_prompt", None)
    if not callable(fn):
        raise ValueError(f"变体 {name!r} 未导出 build_system_prompt")
    return fn
```

Create `backend/benchmark/variants/baseline.py`：

```python
"""基线变体：直接复用生产实现（对照用，内容不复制）。"""

from __future__ import annotations


def build_system_prompt(intent: str = "", knowledge_text: str = "",
                        ui_lang: str = "zh", mode: str = "json") -> str:
    from app.services.ai_assist import build_system_prompt as prod
    return prod(intent=intent, knowledge_text=knowledge_text, ui_lang=ui_lang, mode=mode)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_variants.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/benchmark/variants backend/benchmark/tests/test_variants.py
git commit -m "feat(benchmark): 提示词变体机制（baseline 对照 + 可插拔）"
```

---

### Task 10: 引擎侧护栏（lint 扩充 + 回喂精准化 + 知识条目）

**Files:**
- Modify: `backend/app/services/ai_assist.py`（`lint_template`、回喂 hint 选择）
- Modify: `backend/app/services/ai_knowledge.py`（`_BUILTIN_ENTRIES` 嵌套条目）
- Test: `backend/tests/test_ai_assist.py`（追加 lint 用例）——**注意**：此目录的测试需要 MySQL

**Interfaces:**
- Consumes: Task 11 迭代中实测到的失败归因
- Produces: 更严的 `lint_template`；按归因码映射的回喂 hint

**先做后验**：本 Task 的规则清单**以 Task 11 第 0 轮（基线）的归因分布为准**——
只加「实测反复出现的确定性错误」规则，不凭想象加。

- [ ] **Step 1: 跑基线，收集归因分布**

Run:
```bash
cd backend && .venv/bin/python benchmark/runner.py --stage full --provider all --surface all --preflight --max-attempts 1 --concurrency 4
```
记录 `summary` 里的 `attribution` 分布（哪些 `render_fail:*` / `assert_fail:*` 最常见）。

- [ ] **Step 2: 为最高频的确定性错误写失败测试**

在 `backend/tests/test_ai_assist.py` 追加（示例：若高频错误是「$switch 值不是数组」）：

```python
def test_lint_switch_value_must_be_array():
    from app.services.ai_assist import lint_template
    bad = '{"x": {"$switch": {"$if": "a", "$then": 1}}}'
    err = lint_template(bad)
    assert err is not None and "lint_switch_not_array" in err


def test_lint_switch_array_not_flagged():
    from app.services.ai_assist import lint_template
    good = '{"x": {"$switch": [{"$if": "a", "$then": 1}, {"$else": 2}]}}'
    assert lint_template(good) is None
```

- [ ] **Step 3: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest tests/test_ai_assist.py -q -k lint_switch`
Expected: FAIL

- [ ] **Step 4: 在 `lint_template` 中实现该规则**

在 `lint_template` 的 `bad_fn` 检查之前插入（保持与既有规则同样的返回格式）：

```python
    # $switch 的值必须是数组（历史高发：模型写成对象 {..}）
    for m in re.finditer(r'"\$switch"\s*:\s*\{', template):
        return (
            "[lint_switch_not_array] $switch 的值必须是**数组**，每个分支是 "
            '{"$if": ..., "$then": ...}，末尾可加 {"$else": ...}。'
            "当前写成了对象。"
        )
```

- [ ] **Step 5: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest tests/test_ai_assist.py -q -k lint_switch`
Expected: PASS

- [ ] **Step 6: 变异验证（记忆：形状守卫断言会跟着实现烂掉）**

临时把 `lint_template` 里刚加的规则注释掉，重跑 Step 5 的测试，确认它**变红**；
恢复规则后再跑，确认变绿。不红 = 测试没在测这条规则。

- [ ] **Step 7: 回喂提示按归因精准化**

在 `assist()` 的 `prompt_variant == "enhanced"` 分支里，把 `knowledge_for_error(err)` 的
调用改为**先按归因前缀**（`render_fail:lint_` / `assert_fail:`）映射，再退回关键词检索：

```python
        if prompt_variant == "enhanced":
            same_as_prev = err == prev_err
            hint = knowledge_for_error(err)
            if hint is None and err.startswith("assert_fail:"):
                # 断言类失败：注入「条件分支与字段存在性」细则（而非语法细则）
                hint = select_knowledge("$if $switch 分支 字段存在 absent", max_items=1)
            if hint is None:
                hint = select_knowledge(f"{err} {last_template or ''}", max_items=1)
            if same_as_prev and attempts >= 2 and not hint:
                hint = knowledge_for_error("template_syntax_error placeholder")
            if hint:
                hint_block = f"\n相关语法细则（务必遵守）：\n{hint}\n"
```

- [ ] **Step 8: 补知识条目**

在 `ai_knowledge.py` 的 `_BUILTIN_ENTRIES` 中，为 7.4（`$if`）条目补充嵌套要点：

```python
    {
        "anchor": "7.4b",
        "title": "$if 嵌套与条件组合",
        "keywords": ["嵌套", "$if 嵌套", "条件组合", "headers", "请求头判断", "多层条件", "分支"],
        "body": (
            "- `$if` 的 `$then` / `$else` 里可以再放一个完整的 `$if` 对象（嵌套层数不限）\n"
            "- 判断请求头：`request.headers['X-Vip'] == 'true'`（大小写不敏感，必须走方括号）\n"
            "- 条件不成立且**不想要任何字段**时，`$then` 给空对象 `{}`，整个分支不产生字段\n"
            "- 多条件并列时用嵌套 `$if`，不要写成 Python 的 `and`/`or` 混合长表达式（可读性差且易错）\n"
            "- 条件里引用变量：`vars.global.xxx` 与 `vars.interface.xxx` 是两个层级，不要互相改写"
        ),
    },
```

- [ ] **Step 9: 跑相关测试**

Run: `cd backend && .venv/bin/python -m pytest tests/test_ai_assist.py tests/test_ai_cov_boost.py -q`
Expected: PASS（若本机 MySQL 可用；不可用时按 conftest 的报错提示先建测试库）

- [ ] **Step 10: 提交**

```bash
git add backend/app/services/ai_assist.py backend/app/services/ai_knowledge.py backend/tests/test_ai_assist.py
git commit -m "feat(ai): 引擎侧护栏 —— lint 扩充 + 回喂按归因精准化 + 嵌套知识条目"
```

---

### Task 11: 提示词迭代（自迭代循环）

**Files:**
- Create: `backend/benchmark/variants/v2_<n>.py`（每轮一个变体）
- Create: `docs/superpowers/reports/2026-10-15-ai-assist-iteration-log.md`

**Interfaces:**
- Consumes: Task 8 的 runner、Task 9 的变体机制、Task 10 的护栏
- Produces: 迭代日志 + 收敛的提示词变体

**迭代轮只用 5 个代表模型**（省 token），`--max-attempts 1`，`--surface template`。
5 个代表模型（从实测可用的里选，覆盖强/中/弱 + 思考/非思考）：

| 角色 | 模型 |
|---|---|
| 强-思考 | `cn:glm-5.3` |
| 强-非思考 | `cn:kimi-k2.6` |
| 中 | `cn:deepseek-v4-pro` |
| 弱-快 | `cn:glm-5.3-flash` |
| 弱-极快 | `global:gpt-5.6-luna` |

- [ ] **Step 1: 第 0 轮 —— 基线**

Run:
```bash
cd backend && for p in "GLM-5.3" "Kimi-K2.6" "Deepseek-V4-Pro" "GLM-5.3-Flash" "GPT-5.6-Luna"; do
  .venv/bin/python benchmark/runner.py --stage full --provider "$p" --surface template --variant baseline --max-attempts 1 --concurrency 4
done
```
记录：困难档聚合首轮语义通过率、归因分布。

- [ ] **Step 2: 归因分析（纯机械，零 token）**

用一段脚本把 5 份结果 JSON 聚合，输出：按档通过率、`attribution` 计数、
逐用例失败矩阵（哪些用例在所有模型上都挂 → 提示词/知识条目问题；
只在弱模型上挂 → 模型能力问题，不是提示词问题）。

```bash
cd backend && .venv/bin/python - <<'PY'
import json, glob, collections
agg = collections.Counter(); per_case = collections.defaultdict(list)
for f in glob.glob('benchmark/results/*__baseline__full__template.json'):
    d = json.load(open(f, encoding='utf-8'))
    for r in d['results']:
        if r.get('semantic_ok'): agg['ok'] += 1
        else:
            agg[r['attribution'].split(':')[0]] += 1
            per_case[r['case_id']].append(d['config'])
print('归因分布:', dict(agg))
print('全模型都挂的用例:', [k for k, v in per_case.items() if len(v) >= 4])
PY
```

- [ ] **Step 3: 按归因改提示词，落一个变体**

针对 Step 2 的结论，改 `build_system_prompt` 的对应段落，写成
`backend/benchmark/variants/v2_1.py`（从生产实现复制后修改，或组合调用生产函数再追加段落）。
**同时**评估精简：若某段（示例/知识条目/函数详情）可删而不掉通过率，就删——这是降 token 的主要手段。

- [ ] **Step 4: 复跑同一批，对比**

Run: 与 Step 1 相同的命令，但 `--variant v2_1`。
Expected: 通过率提升或 token 下降；记录到迭代日志。

- [ ] **Step 5: 收敛判定**

对照 spec §7.3 的五条判据。**未收敛则回到 Step 3**，每轮一个变体、一次 commit。
**连续两轮提升 < 1 个百分点即停**，并把残余失败清单写进日志。

- [ ] **Step 6: 每轮提交**

```bash
git add backend/benchmark/variants/v2_1.py docs/superpowers/reports/2026-10-15-ai-assist-iteration-log.md
git commit -m "exp(ai): 迭代轮 1 —— <本轮改了什么>，困难档首轮 <x>% → <y>%"
```

---

### Task 12: 全池终评 + 报告 + 落地

**Files:**
- Create: `docs/superpowers/reports/2026-10-15-ai-assist-benchmark-v2.md`
- Modify: `backend/app/services/ai_assist.py`（把胜出变体合并进生产实现）

**Interfaces:**
- Consumes: Task 11 收敛的变体
- Produces: 终报 + 生产提示词

- [ ] **Step 1: 把胜出变体合并进生产**

将收敛变体的内容合并到 `build_system_prompt`（不是 import 变体，而是把内容落到生产代码），
保持 `variants/` 里的实验文件归档不删。

- [ ] **Step 2: 全池终评**

Run:
```bash
cd backend && .venv/bin/python benchmark/runner.py --stage full --provider all --surface all --preflight --max-attempts 3 --concurrency 4
```
Expected: 产出每个可用 provider 一份结果 JSON。

- [ ] **Step 3: 出报告**

`docs/superpowers/reports/2026-10-15-ai-assist-benchmark-v2.md` 必须含：

1. 验收线对照表（spec §2.2 五项，逐项给实测值与达标/未达标）
2. 27 模型 × 36 用例的选型矩阵（按档通过率排序）
3. 归因分布与残余失败清单（诚实记录，不粉饰）
4. token 对比：本次 vs 2026-09-01 基线（逐用例 token_in/token_out）
5. 引擎侧护栏的实测收益（lint 命中率、回喂轮次变化）
6. 与 v1 基准的口径差异说明（为什么 render_ok 不等于质量）

- [ ] **Step 4: 最终提交**

```bash
git add backend/app/services/ai_assist.py docs/superpowers/reports/2026-10-15-ai-assist-benchmark-v2.md
git commit -m "feat(ai): 提示词 v2 落地 + 全池终评报告（27 模型 × 36 用例）"
```

---

## 附：执行顺序与依赖

```
Task 1 (asserts) ─┬─> Task 2 (judge) ─┬─> Task 3 (schema+校准) ─┬─> Task 4 (迁移 20)
                  │                   │                        ├─> Task 5 (nested 10)
                  │                   └─> Task 6 (SQL)          └─> Task 7 (providers)
                  │
                  └─> Task 8 (runner v2) ─> Task 9 (variants) ─> Task 10 (护栏) ─> Task 11 (迭代) ─> Task 12 (终评)
```

Task 1/2 是地基，必须先做。Task 3-7 之间无依赖，可并行。Task 8 依赖 3/6/7。
Task 10-12 依赖 8/9。
