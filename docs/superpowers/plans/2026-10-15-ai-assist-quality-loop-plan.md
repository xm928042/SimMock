# AI 助手生成质量闭环（基准 v2）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给 AI 助手（响应模板 + SQL 两个生成面）建立「需求是否被满足」的机械判定层，并用多模型基准驱动提示词与引擎护栏自迭代到收敛。

**Architecture:** 三层解耦——探针化用例层（一条用例带多个请求上下文）、零 LLM token 的机械判定层（渲染 → 逐探针断言 → 归因）、变体迭代层。判定层纯 Python，可独立单测，不依赖数据库。

**Tech Stack:** Python 3.11+、pytest（`asyncio_mode=auto`）、asyncio、MySQL（应用库，仅跑用例时需要）、`app.template` 渲染引擎、`127.0.0.1:7863` 模型池代理。

**Spec:** `docs/superpowers/specs/2026-10-15-ai-assist-quality-loop-design.md`

## Global Constraints

- 断言层（`benchmark/asserts.py`）**不得 import `app.*`**，保证可独立单测。
  （注意措辞：`asserts.py` 确实零依赖；但 `judge.py`/`providers.py`/`runner.py` 传递依赖
  `app.config`，需要 `backend/.env` 或 `MOCKAPI_*` 环境变量存在——约束是**不依赖数据库连接**，不是「零依赖」。）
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
- **CI 收集**：`backend/pyproject.toml:40` 是 `testpaths = ["tests"]`，裸跑 `pytest` 不会收集
  `benchmark/tests/`。Task 8 必须把它改成 `["tests", "benchmark/tests"]`，否则新测试永不进 CI。
- **禁止对提示词的稳定前缀重排**：前缀缓存已在生效（实测 `cached_tokens 1024/1781`），
  重排会击穿缓存，原始 token 变短但实际账单更高。只允许在**尾部**追加/裁剪整段。
- **不要设 `_benchmark_max_tokens` / `_benchmark_thinking` 全局钩子**：它们会压过
  `override`，静默改变 `max_tokens`。新 runner 一律走 `override`。
- **`temperature` 不可配**：`mockplat_ai_configs` 表**没有**该列，override 传的
  `temperature` 恒为 `None` → 引擎按 0.2 走。不要把它当成可控变量。

## Review Focus

以下五类输入/失败模式是 spec 隐含、但容易被实现者忽略的，按最可能出问题的顺序排列。每一类都必须在对应 Task 的测试里钉住：

1. **JSONPath 子集解析的边界**：路径含中文键、含 `-` 的键（`$.user-id`）、数字索引越界、方括号字符串键——写错一个就整条断言静默判错。
2. **`eq` 的布尔/数字混淆**：Python 里 `True == 1`，若不加类型护栏，「期望 `true` 实际 `1`」会被误判通过。
3. **断言过严导致正确实现被判失败**：字段顺序、额外无关字段、空白差异都不应导致失败——只有需求显式要求的才断。
4. **跨探针 `distinct` 在只有单探针时的行为**：必须报错而不是永真（记忆：否定式断言在目标消失时会永真）。
5. **坏模型污染分母**：上游失败（超时/无此模型/纯思考无文本）必须归因成 `upstream`/`N/A` 并从语义通过率的分母里剔除，否则会误判为「提示词质量差」。
6. **SQL 行数断言的假信号**（审计 C5）：`generate_sql` 传 `max_rows=20`，`step_runner.py:1847` 的 `row_count` 是**截断后**的行数，所以 `rows_lte: 20` **恒真**。SQL 行数断言必须用 `rows_eq`（真实行数 ≤ 20 时）或落在 SQL 文本上（`sql_regex` / `has_limit`）。
7. **前缀缓存被重排击穿**（审计 I2）：缓存是前缀匹配的，重排提示词段落会让原始 token 变短但**实际账单更高**。变异算子只能尾部增删，不得重排稳定前缀。
8. **段落化重构静默改变线上提示词**（Task 9）：这是行为保持重构，必须先用 `golden_prompts.json` 冻结输出再逐字节比对。没有这道守卫，重构会悄悄改掉生产提示词。
9. **迭代「提升」是假的**（Task 12）：断言被弱化、参考模板被改松、归因逻辑改动，都能让 `semantic_ok` 虚高。每轮必须派 subagent 独立抽查（不要给它我的结论）。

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
| `backend/benchmark/variants/sections.py` | **新增**。把 `build_system_prompt` 拆成命名有序段落。 |
| `backend/benchmark/variants/*.json` | **新增**。声明式变体（`{"sections": [...], "order": [...]}`）。 |
| `backend/benchmark/search.py` | **新增**。Hyperband 搜索 + 逐用例帕累托比较。 |
| `backend/benchmark/reflect.py` | **新增**。ProTeGi/GEPA-lite 反思器（一轮 1 次廉价调用）。 |
| `backend/benchmark/gen_refs.py` | **新增**。用最强模型批量生成参考模板/SQL 候选 + 机械校验。 |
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

- [ ] **Step 2: 用最强模型批量生成参考模板候选（取代手写，审计 I9）**

原设计要人写 10 份嵌套参考模板再逐条校准——这是一个**无界的 agent 往返循环**。
改为：最强模型各生成一次 → 机械校验 → **只对失败的少数几条**手写。

Create `backend/benchmark/gen_refs.py`：

```python
"""用最强模型批量生成参考模板/SQL 候选，机械校验后落盘。

用法：
  cd backend && .venv/bin/python benchmark/gen_refs.py --provider "GPT-5.5" --surface template
  cd backend && .venv/bin/python benchmark/gen_refs.py --provider "GPT-5.5" --surface sql
一次调用一条用例，校验全机械——**不消耗 agent token**。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark.judge import judge_case, judge_sql  # noqa: E402
from benchmark.providers import build_override, pick_provider  # noqa: E402
from benchmark.reference import REF_DIR, load_cases  # noqa: E402


async def gen_one_template(session, override, case) -> dict | None:
    from app.services.ai_assist import assist

    r = await assist(session=session, project_id=None, intent=case["intent"],
                     mode=case.get("mode", "json"), context=case.get("context"),
                     sample_vars=case.get("sample_vars"), max_attempts=3,
                     override=override)
    if not r.get("render_ok"):
        return None
    tpl = r["template"]
    return {"template": tpl} if judge_case(tpl, case)["semantic_ok"] else None


async def gen_one_sql(session, override, case) -> dict | None:
    """SQL 参考由 Task 6 补全；此处占位以保持脚本可跑。"""
    from app.services.ai_assist import generate_sql
    from app.models.data_source import DataSource
    from sqlalchemy import select

    ds = (await session.execute(
        select(DataSource).where(DataSource.id == case["datasource_id"]))).scalar_one()
    r = await generate_sql(session=session, datasource=ds, intent=case["intent"],
                           max_attempts=3, override=override)
    if not r.get("run_ok"):
        return None
    return {"sql": r["sql"]} if judge_sql(r, case)["semantic_ok"] else None


async def main_async(args) -> None:
    from app.db import SessionLocal

    cases = load_cases(surface=args.surface,
                       tiers=args.tier.split(",") if args.tier else None)
    REF_DIR.mkdir(parents=True, exist_ok=True)
    ok = fail = 0
    async with SessionLocal() as session:
        rows = await pick_provider(session, args.provider)
        override = build_override(rows[0])
        for case in cases:
            if (REF_DIR / f"{case['id']}.json").exists() and not args.force:
                continue
            ref = (await gen_one_template(session, override, case)
                   if args.surface == "template"
                   else await gen_one_sql(session, override, case))
            if ref:
                (REF_DIR / f"{case['id']}.json").write_text(
                    json.dumps(ref, ensure_ascii=False, indent=1), encoding="utf-8")
                ok += 1
                print(f"OK   {case['id']}")
            else:
                fail += 1
                print(f"FAIL {case['id']}  ← 需手写参考")
    print(f"生成 {ok} 条，失败 {fail} 条（失败的手写）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True)
    ap.add_argument("--surface", choices=["template", "sql"], required=True)
    ap.add_argument("--tier")
    ap.add_argument("--force", action="store_true")
    asyncio.run(main_async(ap.parse_args()))
```

- [ ] **Step 3: 跑生成脚本**

Run: `cd backend && .venv/bin/python benchmark/gen_refs.py --provider "GPT-5.5" --surface template --tier nested`
Expected: 多数条目 `OK`；`FAIL` 的少数几条由你手写。

> **参考模板以平台真实引擎为准**。**已实测的引擎能力**（不需要再猜）：
> - `$if` 的 `$then`/`$else` **可以**嵌套另一个 `$if`（`json_ast.py:229-239` 递归 `_eval_node`）
> - `$switch` 的分支体**可以**是 `$repeat` 数组（`json_ast.py:253-267`）
>
> 三个会「**跑成功但结果错**」的坑：
> 1. `$if` 的值**不能包 `${}`**（`manual.py:208`）
> 2. `$switch` 分支写了 `$if` 但漏 `$then` → **静默渲染成 `{}`，校验器不报错**
>    （`json_ast.py:219` 的 `br.get("$then", {})` 兜底）——这正是「跑成功但结果错」的典型
> 3. `$set` 的值是**表达式**语义
> 4. `nested-08` 引用 `vars.*` 时**一律加 `default()` 兜底**：命名空间整体缺失时
>    `default()` 也兜不住（`manual.py:137-139` 已记录）

手写时各条需要的机制：

| 用例 | 参考模板需要的机制 |
|---|---|
| `nested-01` | `$if`(X-Region) → `$then` 里嵌 `$if`(X-Vip)，`$else` 同理 |
| `nested-02` | `$switch` 的三个分支体各是一个 `$repeat` 数组 |
| `nested-03` | `$repeat` 遍历 `request.json.items`，元素体内 `$if` 判 `stock > 0` |
| `nested-04` | `$if`(level) → `$if`(channel) → `$if`(auto_renew) 三层嵌套 |
| `nested-05` | 头部存在性（`request.headers['X-Token']`）+ query + body 三源组合的 `$if` |
| `nested-06` | `$set` 存 `request.json.amount - 10`，`$if` 判该变量 `> 100` |
| `nested-07` | `$if`(role) 分支内用 `faker.name()` / `faker.email()` |
| `nested-08` | `$if` 判 `vars.global.service_mode`，嵌套判 `vars.interface.feature_flag` |
| `nested-09` | `$set`(count) → `$if`(n>0) → `$repeat` → 元素内 `$if`(category) |
| `nested-10` | `default(request.query.keyword, 'all')` + `$if` 判 `sort` |

- [ ] **Step 4: 跑校准测试**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_cases_calibration.py -q`
Expected: 全部 PASS（含新增 10 条）。

失败时按 Task 4 Step 5 的责任判定规则处理。
**注意**：模型生成的参考模板只证明「断言可满足」，不证明「需求读对了」——
故 spec §11 要求 nested 档另加**双实现校验**（同一需求由第二个独立写法也通过断言）。

- [ ] **Step 5: 记录引擎语法发现**

把本轮发现的「引擎实际支持的嵌套写法」与三个「跑成功但结果错」的坑，
追加到 `docs/user-manual.md` §7.4/§7.5/§7.6 的对应小节（若与现有描述不符，以实测为准并订正手册）。

- [ ] **Step 6: 提交**

```bash
git add backend/benchmark/cases/v2/nested.json backend/benchmark/cases/v2/_reference backend/benchmark/gen_refs.py docs/user-manual.md
git commit -m "feat(benchmark): 新增 nested 档 10 条（参考模板由模型生成 + 机械校验）"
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


def test_judge_sql_run_ok_and_columns_eq():
    result = {"sql": "SELECT id, name FROM mockplat_projects", "run_ok": True,
              "sample_rows": [{"id": 1, "name": "p"}], "row_count": 1, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([
        {"op": "run_ok"}, {"op": "columns_eq", "value": ["id", "name"]}, {"op": "rows_eq", "value": 1}]))
    assert r["semantic_ok"] is True and r["attribution"] == "ok"


def test_judge_sql_fails_when_not_run():
    result = {"sql": "SELECT 1", "run_ok": False, "sample_rows": [], "row_count": 0,
              "capture_suggestions": [], "error": "boom"}
    r = judge_sql(result, _sql_case([{"op": "run_ok"}]))
    assert r["semantic_ok"] is False and r["attribution"] == "sql_fail:#0:run_ok"


def test_judge_sql_columns_eq_catches_extra_column():
    # columns_eq 比 columns_include 严：多选一列也要判失败（SELECT * 的典型后果）
    result = {"sql": "SELECT * FROM t", "run_ok": True,
              "sample_rows": [{"id": 1, "name": "p", "extra": 1}], "row_count": 1, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "columns_eq", "value": ["id", "name"]}]))
    assert r["semantic_ok"] is False and "extra" in r["asserts"][0]["detail"]


def test_judge_sql_sql_regex_catches_missing_where():
    # Review：row_count 被 max_rows=20 截断，rows_lte 是假信号；必须能断言 SQL 文本
    result = {"sql": "SELECT id FROM mockplat_apis", "run_ok": True,
              "sample_rows": [{"id": 1}], "row_count": 20, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "sql_regex", "value": r"\bWHERE\b"}]))
    assert r["semantic_ok"] is False
    ok = dict(result, sql="SELECT id FROM mockplat_apis WHERE project_id = 2")
    assert judge_sql(ok, _sql_case([{"op": "sql_regex", "value": r"\bWHERE\b"}]))["semantic_ok"] is True


def test_judge_sql_has_limit():
    base = {"run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1, "capture_suggestions": []}
    assert judge_sql(dict(base, sql="SELECT id FROM t ORDER BY id DESC LIMIT 5"),
                     _sql_case([{"op": "has_limit"}]))["semantic_ok"] is True
    assert judge_sql(dict(base, sql="SELECT id FROM t ORDER BY id DESC"),
                     _sql_case([{"op": "has_limit"}]))["semantic_ok"] is False


def test_judge_sql_capture_shape():
    result = {"sql": "SELECT id FROM t", "run_ok": True, "sample_rows": [{"id": 1}], "row_count": 1,
              "capture_suggestions": [{"var": "v1", "path": "$.rows[0].id"}]}
    assert judge_sql(result, _sql_case([{"op": "capture_max", "value": 3}, {"op": "capture_path_prefix", "value": "$.rows"}]))["semantic_ok"] is True
    bad = dict(result, capture_suggestions=[{"var": "v", "path": "rows[0].id"}])
    assert judge_sql(bad, _sql_case([{"op": "capture_path_prefix", "value": "$.rows"}]))["semantic_ok"] is False


def test_judge_sql_empty_rows_skips_columns():
    # 无行时列断言无法判定 → 记 skip，不算失败
    result = {"sql": "SELECT id FROM t WHERE 1=0", "run_ok": True, "sample_rows": [], "row_count": 0, "capture_suggestions": []}
    r = judge_sql(result, _sql_case([{"op": "columns_eq", "value": ["id"]}]))
    assert r["semantic_ok"] is True
    assert r["asserts"][0]["skipped"] is True
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_judge.py -q -k sql`
Expected: FAIL，`ImportError: cannot import name 'judge_sql'`

- [ ] **Step 3: 实现 `judge_sql`**

在 `backend/benchmark/judge.py` 末尾追加（文件顶部已有 `import re`；若无则补上）：

```python
_SQL_OPS = {"run_ok", "columns_include", "columns_eq", "rows_eq", "rows_lte", "rows_gte",
            "sql_regex", "has_limit", "capture_max", "capture_path_prefix"}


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
        elif op == "columns_eq":
            rows = result.get("sample_rows") or []
            if not rows:
                entry["ok"] = True
                entry["skipped"] = True
                entry["detail"] = "无返回行，列断言跳过"
            else:
                cols = set(rows[0].keys())
                entry["ok"] = cols == set(value)
                entry["detail"] = "" if entry["ok"] else f"列集不等：期望 {sorted(value)}，实际 {sorted(cols)}"
        elif op == "rows_eq":
            n = result.get("row_count") or 0
            entry["ok"] = n == value
            entry["detail"] = "" if entry["ok"] else f"行数 {n} != {value}"
        elif op == "sql_regex":
            # 断言落在 SQL 文本上：绕开 row_count 被 max_rows 截断的假信号
            sql = result.get("sql") or ""
            entry["ok"] = re.search(value, sql, flags=re.I) is not None
            entry["detail"] = "" if entry["ok"] else f"SQL 未匹配 {value!r}：{sql[:200]}"
        elif op == "has_limit":
            sql = result.get("sql") or ""
            entry["ok"] = re.search(r"\bLIMIT\b", sql, flags=re.I) is not None
            entry["detail"] = "" if entry["ok"] else f"SQL 缺 LIMIT：{sql[:200]}"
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

- [ ] **Step 5: 写 6 条 SQL 用例（断言已按审计重设计）**

**为什么重设计**：原设计的 `rows_lte: 20` **恒真**——`generate_sql` 传 `max_rows=20`，
而 `step_runner.py:1847` 的 `row_count = len(sliced)` 是**截断后**的行数。
所以行数类断言要么用 `rows_eq` 断精确值（仅当真实行数 ≤ 20），
要么把断言落在 **SQL 文本**上（`sql_regex` / `has_limit`），绕开截断假信号。

实测数据源 `id=4`：`mockplat_projects` **15 行**、`mockplat_apis` **121 行**。

Create `backend/benchmark/cases/v2/sql.json`：

```json
{
 "version": 2,
 "tier": "sql",
 "cases": [
  {"id": "sql-01", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "查出项目表里 id 等于 2 的那个项目的 name。",
   "expect": [{"op": "run_ok"}, {"op": "columns_eq", "value": ["name"]}, {"op": "rows_eq", "value": 1}],
   "notes": "单行精确断言：真实行数 1，不受 max_rows=20 截断影响。columns_eq 抓 SELECT *。"},
  {"id": "sql-02", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "查出接口表里 project_id 等于 2 的接口的 id 和 path，最多 10 条。",
   "expect": [{"op": "run_ok"}, {"op": "columns_eq", "value": ["id", "path"]},
              {"op": "sql_regex", "value": "\\bWHERE\\b"}, {"op": "sql_regex", "value": "LIMIT\\s+10"}],
   "notes": "条件过滤 + 显式上限。断言落在 SQL 文本上：漏 WHERE / 漏 LIMIT 都能抓到，不受截断影响。"},
  {"id": "sql-03", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "统计每个项目下有多少个接口，返回项目 id 和接口数量（列名叫 cnt）。",
   "expect": [{"op": "run_ok"}, {"op": "sql_regex", "value": "GROUP\\s+BY"},
              {"op": "sql_regex", "value": "COUNT\\s*\\("}, {"op": "columns_include", "value": ["id", "cnt"]}],
   "notes": "聚合。抓「写了 GROUP BY 但漏聚合函数」与「列名不对」。"},
  {"id": "sql-04", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "列出接口时同时带出它所属项目的名称，返回接口 id、接口 path、项目 name，最多 5 条。",
   "expect": [{"op": "run_ok"}, {"op": "sql_regex", "value": "\\bJOIN\\b"},
              {"op": "columns_include", "value": ["id", "path", "name"]}, {"op": "sql_regex", "value": "LIMIT\\s+5"}],
   "notes": "JOIN。抓「用逗号隐式连接」与「漏 JOIN 条件」。"},
  {"id": "sql-05", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "按 id 倒序取最近的 5 个项目，返回 id 和 name。",
   "expect": [{"op": "run_ok"}, {"op": "columns_eq", "value": ["id", "name"]},
              {"op": "sql_regex", "value": "ORDER\\s+BY"}, {"op": "sql_regex", "value": "LIMIT\\s+5"},
              {"op": "rows_eq", "value": 5}],
   "notes": "排序 + 分页。真实行数 5（表有 15 行），rows_eq 5 是真断言，不是假信号。"},
  {"id": "sql-06", "tier": "sql", "surface": "sql", "datasource_id": 4,
   "intent": "查一下项目表里一共有多少行，返回一个总数。",
   "expect": [{"op": "run_ok"}, {"op": "sql_regex", "value": "COUNT\\s*\\("}, {"op": "rows_eq", "value": 1},
              {"op": "capture_max", "value": 3}, {"op": "capture_path_prefix", "value": "$.rows"}],
   "notes": "COUNT 聚合 + 捕获建议形态。rows_eq 1 抓「返回多行明细而非一行总数」。"}
 ]
}
```

- [ ] **Step 6: 生成参考 SQL（复用 gen_refs，不手写）**

Run: `cd backend && .venv/bin/python benchmark/gen_refs.py --provider "GPT-5.5" --surface sql`
Expected: 多数 `OK`；`FAIL` 的少数手写。

- [ ] **Step 7: 真实执行校准（S2 的「防过严」守卫，审计 C5）**

原设计的 SQL 校准**只校验「参考 SQL 存在且非空」**——S1 享有的「防过严」守卫
在 S2 完全缺失。补一个**真跑**校准脚本：

Create `backend/benchmark/calibrate_sql.py`：

```python
"""SQL 参考校准：把每份参考 SQL 在真实数据源上跑一遍，确认它满足该用例的全部断言。

这是 S2 的「防过严」守卫——参考 SQL 跑不过断言 = 断言写错或需求理解错。
需要数据库与数据源可达（与 benchmark/tests 的纯逻辑单测分开，故做成脚本而非 pytest）。

用法：cd backend && .venv/bin/python benchmark/calibrate_sql.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark.judge import judge_sql  # noqa: E402
from benchmark.reference import load_cases, load_reference  # noqa: E402


async def main_async() -> None:
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.data_source import DataSource
    from app.services.step_runner import run_db_query

    bad = 0
    async with SessionLocal() as session:
        for case in load_cases(surface="sql"):
            ref = load_reference(case["id"])
            if not ref or not ref.get("sql"):
                print(f"SKIP {case['id']}（无参考 SQL）")
                bad += 1
                continue
            ds = (await session.execute(
                select(DataSource).where(DataSource.id == case["datasource_id"]))).scalar_one()
            try:
                r = await run_db_query(ds, ref["sql"], timeout_ms=8000, max_rows=20)
                result = {"sql": ref["sql"], "run_ok": True,
                          "sample_rows": r.get("rows", []), "row_count": r.get("row_count", 0),
                          "capture_suggestions": []}
            except Exception as e:  # noqa: BLE001
                result = {"sql": ref["sql"], "run_ok": False, "sample_rows": [],
                          "row_count": 0, "capture_suggestions": [], "error": str(e)}
            v = judge_sql(result, case)
            mark = "OK  " if v["semantic_ok"] else "FAIL"
            if not v["semantic_ok"]:
                bad += 1
            print(f"{mark} {case['id']}  {v['attribution']}")
            for a in v["asserts"]:
                if not a["ok"]:
                    print(f"       #{a['index']} {a['op']}: {a['detail']}")
    print(f"完成，{bad} 条不达标（不达标 = 断言或参考 SQL 要改）")


if __name__ == "__main__":
    asyncio.run(main_async())
```

- [ ] **Step 8: 跑校准 + 单测**

Run:
```bash
cd backend && .venv/bin/python benchmark/calibrate_sql.py
cd backend && .venv/bin/python -m pytest benchmark/tests/test_cases_calibration.py benchmark/tests/test_judge.py -q
```
Expected: 校准脚本全部 `OK`；单测 PASS。

- [ ] **Step 9: 提交**

```bash
git add backend/benchmark/judge.py backend/benchmark/tests/test_judge.py backend/benchmark/cases/v2/sql.json backend/benchmark/cases/v2/_reference backend/benchmark/calibrate_sql.py
git commit -m "feat(benchmark): S2 SQL 面用例 6 条 + judge_sql 判定 + 真跑校准"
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
    """列出全部**可用**的 AI 配置行（启用 + 有 Key）。

    过滤 api_key_enc 非空：池里有纯模板行（如 id=1 system 行）没有 Key，
    不过滤会让 --provider all 在 build_override 处抛 ValueError 而整轮崩掉。
    """
    from sqlalchemy import select

    from app.models.ai_config import AIConfig

    rows = (await session.execute(
        select(AIConfig)
        .where(AIConfig.is_enabled == 1, AIConfig.api_key_enc.isnot(None))
        .order_by(AIConfig.id)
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


def cache_key(provider: str, system_prompt: str, user_prompt: str,
              max_tokens: int | None = None) -> str:
    """缓存键。必须含 max_tokens——否则改了输出上限会取到陈旧回复。"""
    h = hashlib.sha256()
    for part in (provider, system_prompt, user_prompt, str(max_tokens)):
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
    tok = summarize_tokens(rounds)
    return {
        "case_id": case["id"], "tier": case["tier"],
        "render_ok": verdict["render_ok"], "semantic_ok": verdict["semantic_ok"],
        "first_pass": verdict["semantic_ok"] and result["attempts"] == 1,
        "attempts": result["attempts"], "attribution": verdict["attribution"],
        "probes": verdict["probes"], "elapsed_s": round(time.perf_counter() - started, 2),
        # token 字段（spec §6.4 要求；审计 I3 指出原计划漏了）
        **tok,
        "rounds": rounds,
    }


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
9. 汇总输出（stdout + 写入结果 JSON 的 `summary` 字段）：按档统计 `render_ok` / `semantic_ok` / `first_pass` 的比例、归因分布、平均耗时、token 合计（`token_in`/`token_out`/`cached_tokens`/`effective_input`）。
10. `--budget-tokens N`：累计输入 token 超预算即**硬停**并写部分结果（spec §8.5）。
    累计口径用 `effective_input`，避免缓存命中被重复计费。
11. 结果的 `config` 字段必须记录**本次实际参与的 provider 名单**——
    否则分母随 `--preflight` 漂移，门不可复现（spec §2.2）。
12. **改 `backend/pyproject.toml:40`**：`testpaths = ["tests"]` → `["tests", "benchmark/tests"]`，
    否则新增的 benchmark 测试永不进 CI（审计 I6）。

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

### Task 9: 提示词段落化（把提示词从「函数」变成「数据」）

**Files:**
- Create: `backend/benchmark/snapshot_prompts.py`（一次性：冻结当前提示词快照）
- Create: `backend/benchmark/tests/golden_prompts.json`
- Create: `backend/benchmark/variants/sections.py`
- Modify: `backend/app/services/ai_assist.py`（`build_system_prompt` 改为调用 `sections.py`）
- Modify: `backend/benchmark/variants/__init__.py`（支持 JSON 变体）
- Test: `backend/benchmark/tests/test_variants.py`

**Interfaces:**
- Consumes: `app.services.ai_assist.build_system_prompt`
- Produces:
  - `render_sections(intent, knowledge_text, ui_lang, mode) -> dict[str, str]`（命名段落）
  - `DEFAULT_ORDER: list[str]`
  - `apply_variant(sections: dict, spec: dict) -> list[str]`（按变体 JSON 组装）

**为什么要做这个**：`build_system_prompt` 现在是**命名段落的顺序拼接**，
所以「变异」可以零 LLM 机械枚举（开关段、压缩段、调顺序）。
这是把「自迭代」从人工手写变成机械搜索的**前提**。

**风险控制**：这是对生产提示词的**行为保持重构**，必须有快照守卫——
先用 `golden_prompts.json` 冻结重构前的输出，重构后逐字节比对。
没有这道守卫，重构会静默改变线上提示词。

- [ ] **Step 1: 冻结当前提示词快照（重构前）**

Create `backend/benchmark/snapshot_prompts.py`：

```python
"""一次性脚本：冻结当前 build_system_prompt 的输出，作为段落化重构的守卫。

用法：cd backend && .venv/bin/python benchmark/snapshot_prompts.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from app.services.ai_assist import build_system_prompt  # noqa: E402

OUT = Path(__file__).resolve().parent / "tests" / "golden_prompts.json"

# 覆盖：中/英 × json/text × 有/无函数详情与知识命中
COMBOS = [
    {"intent": "注册响应，返回 username 并拼接欢迎语", "ui_lang": "zh", "mode": "json"},
    {"intent": "按请求体数量生成订单列表", "ui_lang": "zh", "mode": "json"},
    {"intent": "根据请求头 X-Vip 判断会员等级", "ui_lang": "zh", "mode": "json"},
    {"intent": "用 $switch 写套餐限制", "ui_lang": "zh", "mode": "json"},
    {"intent": "做个登录页", "ui_lang": "zh", "mode": "text"},
    {"intent": "register response with username", "ui_lang": "en", "mode": "json"},
    {"intent": "", "ui_lang": "zh", "mode": "json"},
]


def main() -> None:
    out = []
    for c in COMBOS:
        out.append({**c, "prompt": build_system_prompt(
            intent=c["intent"], ui_lang=c["ui_lang"], mode=c["mode"])})
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已冻结 {len(out)} 条快照 → {OUT}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 跑快照脚本**

Run: `cd backend && .venv/bin/python benchmark/snapshot_prompts.py`
Expected: 输出「已冻结 7 条快照」

- [ ] **Step 3: 写快照守卫测试（此时应通过）**

在 `backend/benchmark/tests/test_variants.py` 追加：

```python
import json
from pathlib import Path


def _golden():
    path = Path(__file__).resolve().parent / "golden_prompts.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("combo", _golden(), ids=lambda c: f"{c['ui_lang']}-{c['mode']}-{c['intent'][:8]}")
def test_prompt_snapshot_unchanged(combo):
    """段落化重构不得改变提示词输出（逐字节）。"""
    from app.services.ai_assist import build_system_prompt
    got = build_system_prompt(intent=combo["intent"], ui_lang=combo["ui_lang"], mode=combo["mode"])
    assert got == combo["prompt"], "提示词输出变了——段落化重构必须行为保持"


def test_render_sections_joins_to_same_prompt():
    """sections.py 的默认顺序拼接必须等于 build_system_prompt 的输出。"""
    from app.services.ai_assist import build_system_prompt
    from benchmark.variants.sections import DEFAULT_ORDER, render_sections
    parts = render_sections(intent="注册响应", ui_lang="zh", mode="json")
    joined = "".join(parts[k] for k in DEFAULT_ORDER if parts.get(k))
    assert joined == build_system_prompt(intent="注册响应", ui_lang="zh", mode="json")
```

- [ ] **Step 4: 跑测试确认第一条通过、第二条失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_variants.py -q`
Expected: 快照测试 PASS；`test_render_sections_joins_to_same_prompt` FAIL（`No module named 'benchmark.variants.sections'`）

- [ ] **Step 5: 写 `sections.py` 并把 `build_system_prompt` 改为调用它**

把 `ai_assist.py:745-826` 里 `build_system_prompt` 的文本**原样搬进** `sections.py`，
拆成命名段落，`build_system_prompt` 改为调用 `render_sections` 再按 `DEFAULT_ORDER` 拼接。
**逐字符照搬，不要顺手改措辞**——快照测试会抓住任何改动。

Create `backend/benchmark/variants/sections.py`：

```python
"""把 build_system_prompt 拆成命名有序段落（提示词即数据）。

段落是变异的单位：开关一段、压缩一段、调顺序，都不需要 LLM。
DEFAULT_ORDER 拼接必须与重构前的 build_system_prompt 逐字节一致
（由 benchmark/tests/golden_prompts.json 守卫）。
"""

from __future__ import annotations

from typing import Any

# 默认顺序（= 重构前的拼接顺序）
DEFAULT_ORDER = ["protocol", "fn_details", "knowledge", "tail", "mode_note"]


def render_sections(intent: str = "", knowledge_text: str = "",
                    ui_lang: str = "zh", mode: str = "json") -> dict[str, str]:
    """渲染各命名段落。键与 DEFAULT_ORDER 对应；空段落返回空串。"""
    from app.services.ai_assist import (
        _PROTOCOL_SECTION, _fn_details_section, _knowledge_section,
        _mode_note_section, _tail_section,
    )

    scan = intent + " " + knowledge_text
    mode = (mode or "json").strip().lower()
    if mode not in ("json", "text"):
        mode = "json"
    return {
        "protocol": _PROTOCOL_SECTION(scan, ui_lang),
        "fn_details": _fn_details_section(scan),
        "knowledge": _knowledge_section(scan),
        "tail": _tail_section(),
        "mode_note": _mode_note_section(mode),
    }


def apply_variant(sections: dict[str, str], spec: dict[str, Any]) -> str:
    """按变体 spec 组装提示词。

    spec = {"order": [...], "disable": [...], "compact_fn_catalog": bool}
    - order：段落顺序（缺省 DEFAULT_ORDER）。**只允许尾部增删**——
      重排稳定前缀会击穿前缀缓存（spec §8.4）。
    - disable：要关掉的段落名
    - compact_fn_catalog：函数目录降级（全量签名 → 仅命中 → 仅函数名）
    """
    order = spec.get("order") or DEFAULT_ORDER
    disable = set(spec.get("disable") or [])
    parts = dict(sections)
    if spec.get("compact_fn_catalog"):
        parts["protocol"] = _compact_catalog(parts["protocol"], spec["compact_fn_catalog"])
    return "".join(parts.get(k, "") for k in order if k not in disable)


def _compact_catalog(protocol: str, level: str) -> str:
    """函数目录三档降级。level: 'hits' | 'names'。

    目录在 protocol 段内，以 '## 可用函数（签名一览' 起头、到下一个 '## ' 结束。
    降级后只保留函数名（去掉签名括号与参数），'hits' 档再按 intent 命中裁剪。
    """
    raise NotImplementedError  # 由实现者按 protocol 段的真实结构补全
```

**同时**在 `ai_assist.py` 里把 `build_system_prompt` 拆成上述五个模块级函数
（`_PROTOCOL_SECTION` / `_fn_details_section` / `_knowledge_section` /
`_tail_section` / `_mode_note_section`），并让 `build_system_prompt` 调用它们。
这一步是纯搬运，不改任何字符串内容。

- [ ] **Step 6: 跑测试确认全部通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_variants.py -q`
Expected: PASS（含 7 条快照 + 拼接一致性）

- [ ] **Step 7: 实现 `_compact_catalog` 并加测试**

`_compact_catalog` 是 §8.3 的**第一个消融变体**（函数目录占提示词 86%，是降 token 的最大单点）。

```python
def test_compact_catalog_shrinks_prompt_and_keeps_names():
    from benchmark.variants.sections import apply_variant, render_sections
    from app.services.ai_assist import build_system_prompt
    full = build_system_prompt(intent="注册响应", ui_lang="zh", mode="json")
    parts = render_sections(intent="注册响应", ui_lang="zh", mode="json")
    compact = apply_variant(parts, {"compact_fn_catalog": "names"})
    assert len(compact) < len(full) * 0.5, "函数目录降级应显著缩短提示词"
    assert "random_int" in compact, "降级后函数名必须保留"
```

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_variants.py -q -k compact`
Expected: 先 FAIL（`NotImplementedError`），实现后 PASS。

- [ ] **Step 8: JSON 变体支持**

在 `backend/benchmark/variants/__init__.py` 追加：

```python
def load_json_variant(name: str) -> dict | None:
    """读 variants/<name>.json（声明式变体）；不存在返回 None。"""
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parent / f"{name}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
```

runner `--variant <name>` 时：先试 `load_json_variant`，命中则用 `apply_variant` 组装；
否则回落 `load_variant`（Python 变体，兼容 Task 9 之前的用法）。

- [ ] **Step 9: 提交**

```bash
git add backend/benchmark/variants backend/benchmark/tests/test_variants.py backend/benchmark/tests/golden_prompts.json backend/benchmark/snapshot_prompts.py backend/app/services/ai_assist.py
git commit -m "refactor(ai): 提示词段落化（提示词即数据）+ 快照守卫；函数目录降级消融"
```

---

### Task 10: 机械搜索层（Hyperband + 反思器 + 帕累托）

**Files:**
- Create: `backend/benchmark/search.py`
- Create: `backend/benchmark/reflect.py`
- Test: `backend/benchmark/tests/test_search.py`

**Interfaces:**
- Consumes: `benchmark.variants.sections.apply_variant` / `render_sections`、`benchmark.runner`（跑用例）
- Produces:
  - `generate_variants(base: dict, level: int) -> list[dict]`（机械变异）
  - `pareto_compare(a: dict, b: dict) -> int`（逐用例胜负：>0 表示 a 更好）
  - `successive_halving(...)`（分层淘汰）
  - `reflect(failures: list[dict], section_text: str, llm_call) -> str`（一次廉价调用）

**为什么这是本计划的核心**：审计 Q1 指出原计划的「变异」100% 依赖人。
本 Task 把变异降级为**零 LLM 机械枚举**，是「自迭代」名副其实的唯一路径，
也是唯一能同时达成质量与 token 双目标的路径（消融直接告诉你哪段能删）。

- [ ] **Step 1: 写失败测试**

Create `backend/benchmark/tests/test_search.py`：

```python
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.search import generate_variants, pareto_compare


def test_generate_variants_is_deterministic_and_covers_disable():
    vs = generate_variants({"order": ["protocol", "fn_details", "knowledge", "tail", "mode_note"]}, level=1)
    assert len(vs) >= 4
    assert vs == generate_variants({"order": ["protocol", "fn_details", "knowledge", "tail", "mode_note"]}, level=1)
    # 至少有一个变体关掉了函数详情
    assert any("fn_details" in (v.get("disable") or []) for v in vs)
    # 至少有一个变体压缩函数目录
    assert any(v.get("compact_fn_catalog") for v in vs)


def test_generate_variants_never_reorders_stable_prefix():
    # spec §8.4：重排会击穿前缀缓存，变异算子不得产出重排
    base = {"order": ["protocol", "fn_details", "knowledge", "tail", "mode_note"]}
    for v in generate_variants(base, level=2):
        order = v.get("order")
        if order is None:
            continue
        # order 必须是 base 的子序列（只允许删减，不允许换序）
        it = iter(base["order"])
        assert all(k in it for k in order), f"变体重排了段落：{order}"


def test_pareto_compare_counts_per_case_wins():
    a = {"results": [{"case_id": "c1", "semantic_ok": True}, {"case_id": "c2", "semantic_ok": False}]}
    b = {"results": [{"case_id": "c1", "semantic_ok": False}, {"case_id": "c2", "semantic_ok": False}]}
    assert pareto_compare(a, b) > 0          # a 赢 1 输 0
    assert pareto_compare(b, a) < 0
    assert pareto_compare(a, a) == 0


def test_pareto_compare_ignores_upstream_failures():
    # 上游失败不算任何一方输
    a = {"results": [{"case_id": "c1", "semantic_ok": True}]}
    b = {"results": [{"case_id": "c1", "semantic_ok": False, "attribution": "upstream:429"}]}
    assert pareto_compare(a, b) == 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_search.py -q`
Expected: FAIL，`No module named 'benchmark.search'`

- [ ] **Step 3: 实现 `search.py`**

```python
"""机械搜索：把提示词变异降级为零 LLM 枚举 + 逐用例帕累托选择。

对照审计 Q2：本场景评测信号机械可判定，故不需要 LLM 生成候选。
"""

from __future__ import annotations

from itertools import combinations
from typing import Any


def generate_variants(base: dict, level: int = 1) -> list[dict]:
    """机械生成变体（确定性，无随机）。

    level 1：单段开关 + 函数目录三档压缩
    level 2：额外加入两段组合开关
    所有算子都**只在尾部增删段落**，不重排稳定前缀（spec §8.4）。
    """
    order = list(base.get("order") or [])
    # 可关掉的段落：protocol 是主体不可关，mode_note 太小，故排除两者
    toggleable = [k for k in order if k not in ("protocol", "mode_note")]
    variants: list[dict] = []
    for k in toggleable:
        variants.append({"disable": [k], "order": order})
    for lvl in ("hits", "names"):
        variants.append({"compact_fn_catalog": lvl, "order": order})
    if level >= 2:
        for a, b in combinations(toggleable, 2):
            variants.append({"disable": [a, b], "order": order})
    # 基线自身也作为一个候选（便于帕累托比较时对齐）
    variants.append({"order": order})
    return variants


def pareto_compare(a: dict, b: dict) -> int:
    """逐用例比较两份结果：>0 表示 a 更好，<0 表示 b 更好，0 表示打平。

    上游/超时类失败不计入任何一方（spec §2.2：这类是环境问题，不是生成质量）。
    用逐用例胜负而非标量通过率——后者在 n_eff≈26 时 SE≈5.9pp，低于噪声（审计 C3）。
    """
    from benchmark.runner import is_upstream_failure

    def verdict(r: dict) -> bool | None:
        if is_upstream_failure(r.get("attribution")):
            return None
        return bool(r.get("semantic_ok"))

    amap = {r["case_id"]: verdict(r) for r in a.get("results", [])}
    bmap = {r["case_id"]: verdict(r) for r in b.get("results", [])}
    wins = losses = 0
    for cid, av in amap.items():
        bv = bmap.get(cid)
        if av is None or bv is None:
            continue
        if av and not bv:
            wins += 1
        elif bv and not av:
            losses += 1
    return wins - losses
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/test_search.py -q`
Expected: PASS

- [ ] **Step 5: 实现 `reflect.py`（反思器）**

```python
"""ProTeGi / GEPA-lite 反思器：段落消融改不了的散文措辞，交给一次廉价模型调用。

输入 = 失败探针 + 归因直方图 + 当前段落文本；输出 = 修改后的段落文本。
一轮 1 次调用，成本可忽略。
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

REFLECT_SYSTEM = """你是提示词工程师。下面是一段用于让大模型生成 JSON 模板的系统提示词段落，
以及它在评测中失败的样例。请只输出**修改后的段落原文**，不要解释、不要 markdown 围栏。

约束：
- 只做**最小必要修改**，不要重写整段
- 保持原文的 markdown 结构与小节标题
- 不要引入原文没有的新概念或新函数名"""


def build_reflect_prompt(failures: list[dict], section_text: str) -> str:
    hist: dict[str, int] = {}
    for f in failures:
        key = (f.get("attribution") or "unknown").split(":")[0]
        hist[key] = hist.get(key, 0) + 1
    samples = json.dumps(failures[:5], ensure_ascii=False, indent=1)
    return (
        f"## 失败归因直方图
{json.dumps(hist, ensure_ascii=False)}

"
        f"## 失败样例（最多 5 条）
{samples}

"
        f"## 当前段落原文
{section_text}

"
        "请输出修改后的段落原文。"
    )


async def reflect(failures: list[dict], section_text: str,
                  llm_call: Callable[[str, str], Awaitable[str]]) -> str:
    """一次调用产出改进后的段落。llm_call(system, user) -> 文本。"""
    return await llm_call(REFLECT_SYSTEM, build_reflect_prompt(failures, section_text))
```

加测试（纯逻辑，不打网络）：

```python
def test_build_reflect_prompt_includes_histogram_and_samples():
    from benchmark.reflect import build_reflect_prompt
    p = build_reflect_prompt(
        [{"case_id": "nested-01", "attribution": "assert_fail:a#0:eq"},
         {"case_id": "nested-04", "attribution": "assert_fail:b#1:absent"}],
        "段落原文")
    assert "assert_fail" in p and "nested-01" in p and "段落原文" in p
```

- [ ] **Step 6: 实现 Hyperband 编排（`search.py` 追加）**

```python
async def successive_halving(run_variant, variants, models, case_ids,
                             round_sizes=(8, 26, 36), budget_tokens=None) -> dict:
    """分层淘汰。run_variant(variant, models, case_ids) -> 结果 dict。

    轮 1 用少量模型 + 少量判别性用例筛掉大部分变体；后续轮逐步加宽。
    每轮用 pareto_compare 与当前冠军比较，只有「赢的用例数 > 输的用例数」才换冠军。
    """
    champion: dict | None = None
    survivors = list(variants)
    spent = 0
    for rnd, n_cases in enumerate(round_sizes, start=1):
        results = []
        for v in survivors:
            r = await run_variant(v, models, case_ids[:n_cases])
            spent += r.get("tokens", 0)
            results.append((v, r))
            if budget_tokens and spent > budget_tokens:
                return {"champion": champion, "stopped": "budget", "spent": spent}
        if champion is not None:
            results.append((champion, champion["_result"]))
        results.sort(key=lambda t: (t[1].get("summary", {}).get("semantic_ok", 0)), reverse=True)
        champion = {"variant": results[0][0], "_result": results[0][1]}
        survivors = [v for v, _ in results[: max(1, len(results) // 2)]]
    return {"champion": champion, "stopped": "converged", "spent": spent}
```

- [ ] **Step 7: 跑全部单测**

Run: `cd backend && .venv/bin/python -m pytest benchmark/tests/ -q`
Expected: PASS

- [ ] **Step 8: 提交**

```bash
git add backend/benchmark/search.py backend/benchmark/reflect.py backend/benchmark/tests/test_search.py
git commit -m "feat(benchmark): 机械搜索层 —— 零 LLM 变异枚举 + 帕累托选择 + 反思器"
```

---

### Task 11: 引擎侧护栏（lint 扩充 + 回喂精准化 + 知识条目）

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

### Task 12: 机械搜索驱动的迭代（自迭代循环）

**Files:**
- Create: `backend/benchmark/variants/search_<n>.json`（每轮搜索的冠军变体）
- Create: `docs/superpowers/reports/2026-10-15-ai-assist-iteration-log.md`

**Interfaces:**
- Consumes: Task 8 的 runner、Task 9 的 `apply_variant`、Task 10 的 `search.py`/`reflect.py`、Task 11 的护栏
- Produces: 迭代日志 + 收敛的提示词变体

**这一步才是「自迭代」**：变异由 Task 10 的机械枚举产出，**不再由我手写**。
我的角色是跑脚本 + 读聚合结果，不是逐条改提示词。

**模型与成本**（省 token）：
- 搜索轮：3 个代表模型 × 8 条判别性用例 ≈ **192 次调用探索 8 个变体**
- 终评轮：5 模型 × 36 用例
- 全程 `--max-attempts 1`

| 角色 | 模型 |
|---|---|
| 强-思考 | `cn:glm-5.3` |
| 强-非思考 | `cn:kimi-k2.6` |
| 弱-快 | `cn:glm-5.3-flash` |

- [ ] **Step 1: 第 0 轮 —— 基线（同 harness，审计 C1）**

Run:
```bash
cd backend && for p in "GLM-5.3" "Kimi-K2.6" "GLM-5.3-Flash"; do
  .venv/bin/python benchmark/runner.py --stage full --provider "$p" --surface template \
    --variant baseline --max-attempts 1 --concurrency 4
done
```
记录：**G1**（强模型组困难档首轮语义通过率）、归因分布、token（`token_in` / `effective_input`）。

> **token 基线必须用这一次的结果**，不要用 2026-09-01 那份——
> 那时没有 `faker_doc.py`、`manual.py` 只有 109 行，不可比（spec §8.2）。

- [ ] **Step 2: 机械选出 8 条判别性用例（零 token）**

```bash
cd backend && .venv/bin/python - <<'ANALYZE'
import json, glob, collections
per_case = collections.defaultdict(lambda: [0, 0])
for f in glob.glob('benchmark/results/*__baseline__full__template.json'):
    for r in json.load(open(f, encoding='utf-8'))['results']:
        if (r.get('attribution') or '').startswith(('upstream', 'timeout')):
            continue
        per_case[r['case_id']][0 if r.get('semantic_ok') else 1] += 1
disc = sorted((k for k, (p, f) in per_case.items() if p and f), key=lambda k: -min(per_case[k]))
print('判别性用例:', disc[:8])
print('全挂（提示词/知识缺口）:', [k for k, (p, f) in per_case.items() if not p])
ANALYZE
```

- [ ] **Step 3: 跑机械搜索（变异零 agent token）**

Run:
```bash
cd backend && .venv/bin/python -m benchmark.search --providers "GLM-5.3,Kimi-K2.6,GLM-5.3-Flash" \
  --cases "<Step 2 选出的 8 条>" --rounds 8,26,36 --budget-tokens 3000000
```
Expected: 产出冠军变体 `variants/search_1.json` + 每轮对比表。

> 若 `search.py` 尚未提供 CLI，在 Task 10 里补一个 `__main__` 入口
> （读 `--providers` / `--cases` / `--rounds`），内部调 `successive_halving`。

- [ ] **Step 4: 反思器兜底（1 次廉价调用）**

对消融改不了的散文措辞：
```bash
cd backend && .venv/bin/python -m benchmark.reflect --from-results "benchmark/results/*search_1*" \
  --section protocol --provider "GLM-5.3-Flash" --out variants/search_1_reflected.json
```

- [ ] **Step 5: 复跑冠军 + 反思版，配对比较**

Run: 两个候选各跑一遍 Step 1 的用例集，用 `pareto_compare` 比较（**不比标量**）。
Expected: 记录 `fail→pass` 与 `pass→fail` 的用例数。

- [ ] **Step 6: 收敛判定（spec §7.4 四条）**

1. G1 ≥ 90%
2. G3 能力地板清单为空
3. 配对净变化 ≤ 1
4. token 相对 Step 1 基线下降 ≥ 20%

**未收敛则回到 Step 3**（下一轮搜索的起点是当前冠军）。
**连续两轮配对净变化 ≤ 1 即停**，残余失败清单写进日志。

- [ ] **Step 7: 每轮提交 + 派 subagent 对抗验证（用户硬约束）**

```bash
git add backend/benchmark/variants/search_1.json docs/superpowers/reports/2026-10-15-ai-assist-iteration-log.md
git commit -m "exp(ai): 搜索轮 1 —— <冠军变体改了什么>，G1 <x>% → <y>%，token <a> → <b>"
```

**每轮提交后必须派一个 subagent 做对抗性验证**（用户 2026-10-15 明确要求，
理由：避免我自己的结论污染复核）。让 subagent 独立复核「这一轮的提升是不是真的」：

- 抽查若干条「变体声称通过」的用例，确认断言**没有被弱化**
- 确认参考模板**没有被改松**
- 确认 `semantic_ok` 不是被归因逻辑的改动刷出来的
- **不要把「我认为已经对了」当前提写进它的任务描述**

---

### Task 13: 全池终评 + 报告 + 落地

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
                  └─> Task 8 (runner v2) ─> Task 9 (段落化) ─> Task 10 (机械搜索)
                        └─> Task 11 (护栏) ─> Task 12 (搜索迭代) ─> Task 13 (终评)
```

Task 1/2 是地基，必须先做。Task 3-7 之间无依赖，可并行。Task 8 依赖 3/6/7。
Task 9 依赖 8；Task 10 依赖 9；Task 12 依赖 10/11。

## 附：每轮必须派 subagent 做对抗性验证（用户硬约束）

用户 2026-10-15 明确要求：**每完成一轮改动，都要做审计、测试与对抗性实验；
修复之后再次审计、测试、对抗性实验**，循环往复。

- 审计/测试/对抗性实验**必须用 subagent 派发**——理由是「避免提示词污染」：
  主会话的结论会污染自己的复核。
- 派 subagent 时给**原始产物路径 + 中性任务描述**，不要把「我认为已经对了」写进去。
- 每轮改动独立 commit，改完立刻派验证，结论回来再进下一轮。
- 中途不请求用户确认，按计划推荐的方案执行。
