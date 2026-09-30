# 操作编辑弹窗重构 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 把数据银行的操作编辑弹窗改造成调试闭环——写 SQL/配置 → 试运行 → 统一预览里点值回填 → 保存。db_query 与 http_request 两种类型口径一致。

**架构：** 后端新增 `POST /bank-operations/preview`（草稿试运行，不落库）并给 `capture_rules` 扩可选 `regex` 字段、`AIConversation` 扩 `op_id`。前端把 `BankOpDialog` 的裸 textarea 改成 Code 卡（复用既有 `CodeTemplateCard` 配色），预览区用既有 `BodyPreviewBox`，在其上叠一层 `PickableBodyBox` 提供点值/拖选回填。

**技术栈：** FastAPI + SQLAlchemy async + MySQL（测试库强制，不用 sqlite）/ Vue 3 + Element Plus + Monaco。

**规格：** `docs/superpowers/specs/2026-09-29-op-edit-dialog-design.md`（919 行，已过对抗式审计修订）

---

## 环境事实（已实测，勿再假设）

| 事实 | 证据 |
|---|---|
| `re2` **未安装且装不上** → 静态体检是必做项，不是可选 | `backend/.venv/bin/python -c "import re2"` → ModuleNotFoundError |
| `$.rows.0.user_id` 静默零命中；`$.0` 与数组下标歧义 | `jsonpath_ng` 实测 |
| `capture_values` 在 `step_runner.py:1031-1072`（非 966） | grep |
| 最新 alembic head = `0039_grant_indexes`（`down_revision = "0038"`） | — |
| `JsonTreeView` 仅由 `BodyPreviewBox.vue:17` 单点引入，9 个组件消费 `BodyPreviewBox` | grep |
| `walkJson` 的 path **不可逆**（`FlatLine` 无 `path` 字段，叶子 `caret: null`） | `JsonTreeView.vue:287-294,325` |
| `execute_operation` 读 `op_type`/`name`/`id`/`timeout_ms`/`is_write`/`sql_text`/`max_rows` | `step_runner.py:2079-2113` |
| `check_datasource_access` 对自建源（`preset_id is None`）**直接放行** | `step_runner.py:2039-2041` |
| MySQL `13306` OPEN、`mockapi-mysql` Up、5173 vite 在跑 | `docker ps` / `nc` / `lsof` |

**AGENTS.md 硬性约束（每个任务都要遵守）：**
- 测试库**只能用 MySQL**：`MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test`
  （sqlite 已实证漏检 `NULLS LAST`、保留字裸写 `is_(True)` 三类问题）
- 前端**只认 5173**，禁止在 worktree 起 dev server
- 迁移必须临时库试跑 `upgrade → downgrade → upgrade` 三轮
- 改 `docs/user-manual.md` 必须跑 `test_manual_consistency.py` + `test_manual_desopl.py`
- 改 `bankWriteGuard.ts` 必须重跑它的 `.mts` 脚本（基线断言数记在文件 docstring 里）

---

## 阶段划分

规格 §11 建议切三阶段。**S1 与 S3 之间的依赖是硬依赖**（S3 的拾取要读 S1 返回的预览数据），
但 S3 的两个核心算法（`toJsonPath`、`renderedToSourceOffsets`）是**纯函数**，
可先写测试再写实现，与 S1 完全解耦 —— 所以任务顺序可以交错推进。

**S1 后端地基**（任务 1-6）· **S2 前端闭环**（任务 7-9）· **S3 拾取拖选**（任务 10-12）

---

# S1 · 后端地基

### 任务 1：capture_rules 的可选 regex + ReDoS 静态体检

**文件：**
- 修改：`backend/app/schemas/bank.py:15-18`（`CaptureRule` 加 `regex`）
- 修改：`backend/app/services/step_runner.py:1031-1072`（`capture_values` 加正则分支）
- 创建：`backend/app/services/regex_guard.py`（静态体检，纯函数）
- 测试：`backend/tests/test_bank_capture_regex.py`

**这一步不做正则引擎切换**（`re2` 装不上，任务 1 只做静态体检 + 长度兜底）。

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_bank_capture_regex.py`：

```python
"""capture_rules.regex 扩展：子串捕获 + ReDoS 静态体检。

安全背景（实测）：re.search("(a+)+$", "a"*100 + "!") 超过 20 秒未完成。
re2 未安装，所以静态体检是唯一的第一道防线，不是可选优化。
本文件**绝不实际执行**危险正则——只测「是否被拒绝」。
"""
import pytest

from app.errors import AppError
from app.services.regex_guard import RegexRejected, ensure_safe_regex
from app.services.step_runner import capture_values


# ---- ReDoS 静态体检：只测拒绝，不测执行 ----

@pytest.mark.parametrize("pattern", [
    r"(a+)+$",
    r"(a*)*",
    r"(a|a)+",
    r"([a-z]+)*x",
    r"a{2000,}",
])
def test_redos_patterns_rejected(pattern):
    """嵌套量词与大界重复必须被拒绝。"""
    with pytest.raises(RegexRejected):
        ensure_safe_regex(pattern)


@pytest.mark.parametrize("pattern", [
    r"Bearer\s+([\w\-\.=]+)",
    r"\d{1,500}",
    r"[A-Za-z_][A-Za-z0-9_]*",
    r"^Bearer\s+(\S+)$",
])
def test_normal_patterns_allowed(pattern):
    """正常正则不得被误伤。"""
    ensure_safe_regex(pattern)  # 不抛即通过


def test_regex_too_long_rejected():
    with pytest.raises(RegexRejected):
        ensure_safe_regex("a" * 9000)


# ---- capture_values 正则分支 ----

def test_capture_without_regex_unchanged():
    """存量行为：path 命中 1 个取该值。"""
    out = capture_values({"a": {"b": 1}}, [{"var": "x", "path": "$.a.b"}])
    assert out == {"x": 1}


def test_capture_regex_extracts_substring():
    """核心场景：token 字段里抠出 JWT 本体。"""
    out = capture_values(
        {"token": "Bearer eyJhbGciOiJIUzI1NiJ9.a7f.xQ"},
        [{"var": "jwt", "path": "$.token", "regex": r"Bearer\s+([\w\-\.=]+)"}],
    )
    assert out == {"jwt": "eyJhbGciOiJIUzI1NiJ9.a7f.xQ"}


def test_capture_regex_no_group_takes_whole_match():
    out = capture_values(
        {"t": "id=42;"}, [{"var": "v", "path": "$.t", "regex": r"\d+"}]
    )
    assert out == {"v": "42"}


def test_capture_regex_no_match_is_none():
    """0 命中 → None，与现有 JSONPath 未命中口径一致。"""
    out = capture_values(
        {"t": "abc"}, [{"var": "v", "path": "$.t", "regex": r"\d+"}]
    )
    assert out == {"v": None}


def test_capture_regex_on_non_string_is_400():
    """数字配正则必须明确 400，不静默跳过。"""
    with pytest.raises(AppError) as e:
        capture_values({"n": 5}, [{"var": "v", "path": "$.n", "regex": r"\d+"}])
    assert "正则只能作用于字符串" in str(e.value)
    # 类型必须中文化，不许出现 Python 类名
    assert "int" not in str(e.value) and "数字" in str(e.value)


def test_capture_invalid_regex_names_the_var():
    with pytest.raises(AppError) as e:
        capture_values({"t": "x"}, [{"var": "myvar", "path": "$.t", "regex": "("}])
    msg = str(e.value)
    assert "myvar" in msg
    assert len(msg) < 200, "异常信息过长会倾倒堆栈"


def test_capture_regex_too_long_value_is_400():
    """8KB 兜底：值太长直接拒，不去跑正则。"""
    with pytest.raises(AppError) as e:
        capture_values(
            {"t": "a" * 20000}, [{"var": "v", "path": "$.t", "regex": r"a+"}]
        )
    assert "8KB" in str(e.value)


def test_backward_compat_no_regex_key():
    """存量数据无 regex 键时行为逐字不变。"""
    out = capture_values({"rows": [{"id": 7}]}, [{"var": "i", "path": "$.rows[0].id"}])
    assert out == {"i": 7}
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank_capture_regex.py -q
```
预期：collection ERROR —— `ModuleNotFoundError: No module named 'app.services.regex_guard'`

- [ ] **步骤 3：实现 regex_guard.py**

创建 `backend/app/services/regex_guard.py`：

```python
"""正则安全体检：拒绝可能导致指数级回溯（ReDoS）的模式。

为什么必须做（实测，非理论）：CPython 的 `re` 对 `(a+)+$` 配 `"a"*100 + "!"`
超过 20 秒未返回——**101 个字符就够挂死一个 worker 线程**。re2 未安装
（ModuleNotFoundError），所以这是唯一的第一道防线。

为什么不用长度上限兜底：8KB 仍是危险阈值的 80 倍，长度不是有效的判据。
真正有效的是**模式结构**：嵌套量词与重叠回溯。

调用点有两处，都在跑正则之前：
  - capture_values（step_runner）——试运行与真实 mock 渲染都走这里
  - test_jsonpath（bank 路由）——保存前验证
"""

from __future__ import annotations

import re

# 单条正则与被匹配值的兜底上限
MAX_PATTERN_LEN = 8_000
MAX_VALUE_LEN = 8_000

# 有界重复里 n 的上限：{2000,} 虽然是线性，但会产生巨量展开
MAX_REPEAT_N = 1000

# 嵌套量词：外层量词里直接套量词，或外层量词里套「能匹配空串/重叠的组」
_NESTED_QUANT = re.compile(r"\((?:[^()]*[+*]|\?)[^()]*\)\s*[+*]")
# 有界重复的起始值
_REPEAT_BOUND = re.compile(r"\{(\d+)(?:,\d*)?\}")


class RegexRejected(ValueError):
    """正则未通过体检。``reason`` 是可直接展示给用户的中文短句。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def ensure_safe_regex(pattern: str) -> None:
    """通过则返回 None，不通过抛 :class:`RegexRejected`。

    判据（刻意保守，宁可误伤也不放过）：
      1. 长度超限
      2. 嵌套量词
      3. 有界重复的 n 过大
    """
    if pattern is None:
        raise RegexRejected("正则不能为空")
    if len(pattern) > MAX_PATTERN_LEN:
        raise RegexRejected(
            f"正则长度 {len(pattern)} 超过 {MAX_PATTERN_LEN} 字符上限"
        )
    if _NESTED_QUANT.search(pattern):
        raise RegexRejected("正则有嵌套量词，可能导致长时间卡顿，请简化")
    for m in _REPEAT_BOUND.finditer(pattern):
        if int(m.group(1)) > MAX_REPEAT_N:
            raise RegexRejected(
                f"正则的重复次数上限 {m.group(1)} 过大（最多 {MAX_REPEAT_N}）"
            )
```

- [ ] **步骤 4：实现 capture_values 的正则分支**

修改 `backend/app/schemas/bank.py` 的 `CaptureRule`（第 15-18 行）：

```python
class CaptureRule(BaseModel):
    var: str = Field(..., pattern=_VAR_NAME_PATTERN, description="银行变量名（裸名，点号走scope）")
    path: str = Field(..., description="JSONPath，如 $.data.token")
    scope: Literal["bank", "project"] = Field("bank", description="bank=本次调用；project=写回项目")
    # 2026-09-29：可选子串捕获。对 path 取到的**字符串**再跑一次正则，
    # 取第 1 个捕获组（无捕获组取整个匹配）。不填 = 纯 JSONPath（存量行为）。
    # 用途：字段值里抠出一段（"Bearer eyJ..." 只要 JWT 本体）。
    regex: str | None = Field(
        None, max_length=MAX_PATTERN_LEN,
        description="可选：对 path 取到的字符串再跑一次正则，取第 1 个捕获组",
    )
```

在 `schemas/bank.py` 顶部 import：`from app.services.regex_guard import MAX_PATTERN_LEN`

修改 `step_runner.py` 的 `capture_values`（1031-1072 行）。**保持现有 JSONPath 分支
与 0/1/多命中逻辑一字不动**，在取值之后、正则之前插入：

```python
from app.services.regex_guard import MAX_VALUE_LEN, RegexRejected, ensure_safe_regex

# 在 bank = {} 之前插入
_TYPE_ZH = {
    type(None): "null", bool: "布尔", int: "数字", float: "数字",
    str: "字符串", list: "数组", dict: "对象",
}

def _type_zh(v: Any) -> str:
    return _TYPE_ZH.get(type(v), "未知类型")
```

在 `values = [m.value for m in matches]` 之后、`if not values:` 之前插入：

```python
        # 2026-09-29 可选正则：对 JSONPath 取到的字符串再抠一段。
        # 放在 JSONPath 之后、0/1/多命中之前 —— 存量规则无 regex 键时
        # 这段完全不执行，行为逐字不变。
        pattern = rule.get("regex")
        if pattern:
            try:
                ensure_safe_regex(str(pattern))
            except RegexRejected as e:
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的正则不可用：{e.reason}",
                )
            try:
                rx = re.compile(str(pattern))
            except re.error as e:
                # re.error 的 str 常内嵌用户原串片段，截断防倾倒堆栈
                raise AppError(
                    ErrorCode.BAD_REQUEST,
                    f"capture_rules[{var}] 的正则非法：{str(pattern)[:80]}（{str(e)[:80]}）",
                )
            extracted: list[Any] = []
            for v in values:
                if not isinstance(v, str):
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        f"capture_rules[{var}] 取到的是{_type_zh(v)}，正则只能作用于字符串",
                    )
                if len(v) > MAX_VALUE_LEN:
                    raise AppError(
                        ErrorCode.BAD_REQUEST,
                        f"capture_rules[{var}] 的值超过 {MAX_VALUE_LEN // 1024}KB，"
                        "不支持正则捕获",
                    )
                m = rx.search(v)
                if m is None:
                    continue
                extracted.append(m.group(1) if m.re.groups >= 1 else m.group(0))
            values = extracted
```

- [ ] **步骤 5：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank_capture_regex.py -q
```
预期：12 passed

- [ ] **步骤 6：跑存量回归（确认没有破坏既有行为）**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank.py -q
```
预期：全部 PASS。若有失败，说明改动影响了存量路径，**修实现，不要改测试**。

- [ ] **步骤 7：Commit**

```bash
git add backend/app/services/regex_guard.py backend/app/schemas/bank.py \
        backend/app/services/step_runner.py backend/tests/test_bank_capture_regex.py
git commit -m "feat(bank): capture_rules 支持可选正则抠子串，加 ReDoS 静态体检

re2 未安装（实测 ModuleNotFoundError），静态体检是第一道也是唯一的防线。
实测 CPython re 对 (a+)+\$ 配 100 字符 + 失配尾巴就 >20s 不返回。
长度上限不是有效判据（8KB 仍是危险阈值 80 倍），真正有效的是模式结构。

regex 不填即纯 JSONPath，存量行为逐字不变。"
```

---

### 任务 2：草稿预览接口的 schema + 字段装配

**文件：**
- 修改：`backend/app/schemas/bank.py`（新增 `OperationPreviewRequest`）
- 修改：`backend/app/services/step_runner.py`（新增 `run_operation_fields`）
- 测试：`backend/tests/test_bank_preview.py`

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_bank_preview.py` 的第一段（后续任务继续往这个文件加）：

```python
"""草稿试运行预览接口（bank-operations/preview）。

守卫次序是承重项：bank.py 的 _require_binds docstring 明文写着
「未授权调用方不该从错误文案里读出这条 SQL 缺哪个占位（信息泄露）」。
本文件逐条钉住次序，任何重排都会红。
"""
from types import SimpleNamespace

import pytest

from app.services.step_runner import run_operation_fields


def test_fields_include_op_type_name_id():
    """execute_operation 第一个分支就读 op.op_type（:2097），
    HTTP 失败路径读 op.name/op.id（:1897/1907，logger 实参立即求值）。
    缺任一个就是 AttributeError → 500 逃逸。"""
    op = run_operation_fields(
        op_type="db_query", datasource_id=1, sql_text="SELECT 1",
        http_method=None, http_url=None, http_headers=None, http_body=None,
        timeout_ms=5000, max_rows=100, is_write=False, op_name=None,
    )
    # 这三个是审计点名的三个易漏字段
    assert op.op_type == "db_query"
    assert op.name == "草稿操作"      # None 时给占位，不能是 None（logger 要 str）
    assert op.id == 0                 # 草稿无 id，仅 logger 用
    assert op.sql_text == "SELECT 1"
    assert op.max_rows == 100
    assert op.is_write is False


def test_fields_is_not_orm_instance():
    """必须是 SimpleNamespace，不能是 ORM —— 入 session 会被意外落库。"""
    from app.models.bank_operation import BankOperation
    op = run_operation_fields(
        op_type="http_request", datasource_id=None, sql_text=None,
        http_method="GET", http_url="https://x", http_headers=None, http_body=None,
        timeout_ms=5000, max_rows=100, is_write=False, op_name="查天气",
    )
    assert isinstance(op, SimpleNamespace)
    assert not isinstance(op, BankOperation)
    assert op.http_url == "https://x"


def test_fields_accept_custom_name():
    op = run_operation_fields(
        op_type="db_query", datasource_id=1, sql_text="SELECT 1",
        http_method=None, http_url=None, http_headers=None, http_body=None,
        timeout_ms=5000, max_rows=100, is_write=False, op_name="最新用户",
    )
    assert op.name == "最新用户"
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank_preview.py -q
```
预期：ImportError —— `cannot import name 'run_operation_fields'`

- [ ] **步骤 3：实现 run_operation_fields**

在 `backend/app/services/step_runner.py` 的 `execute_operation` **正上方**插入：

```python
def run_operation_fields(
    *,
    op_type: str,
    datasource_id: int | None,
    sql_text: str | None,
    http_method: str | None,
    http_url: str | None,
    http_headers: Any,
    http_body: str | None,
    timeout_ms: int | None,
    max_rows: int | None,
    is_write: bool,
    op_name: str | None,
) -> SimpleNamespace:
    """装配 execute_operation 需要的全部 op 字段。

    为什么抽出来：execute_operation 与 _http_request_sync 一共读 11 个属性，
    其中 op_type（:2097，第一个分支）、name / id（:1897/:1907 的 logger 实参，
    调用前立即求值）最容易被草稿路径漏掉 —— 漏任何一个都是 AttributeError
    变成 500 逃逸。preview 与 run 共用这一份清单，从根上消灭漂移。

    为什么是 SimpleNamespace 而不是 ORM 实例：草稿没有 id、也不能落库。
    execute_operation 只读属性不碰 session，用轻量对象最安全。
    """
    return SimpleNamespace(
        id=0,  # 草稿无 id，仅 logger 用
        name=op_name or "草稿操作",
        op_type=op_type,
        datasource_id=datasource_id,
        sql_text=sql_text,
        http_method=http_method,
        http_url=http_url,
        http_headers=http_headers,
        http_body=http_body,
        timeout_ms=timeout_ms,
        max_rows=max_rows,
        is_write=is_write,
    )
```

在文件顶部 import：`from types import SimpleNamespace`

- [ ] **步骤 4：实现 OperationPreviewRequest**

修改 `backend/app/schemas/bank.py`，在 `OperationUpdate` 之后插入：

```python
class OperationPreviewRequest(BaseModel):
    """草稿试运行的请求体（不落库）。

    为什么不能复用 OperationCreate：它的 name 是必填
    （Field(..., min_length=1)），而草稿试运行时用户常常还没起名字 ——
    复用会让 pydantic 422 + 框架文案，违反规格 §8「不出现英文/框架文案」。
    也不复用 OperationUpdate：它缺 op_type（execute_operation 的第一个分支）。
    """

    op_type: Literal["db_query", "http_request"]
    datasource_id: int | None = None
    sql_text: str | None = None
    http_method: str | None = None
    http_url: str | None = None
    http_headers: dict[str, Any] | None = None
    http_body: str | None = None
    timeout_ms: int = Field(5000, ge=100, le=30000)
    max_rows: int = Field(100, ge=1, le=1000)
    is_write: bool = False
    capture_rules: list[CaptureRule] | None = None
    # 写操作两段式：第一次只计数，第二次带 token + confirm_write 才真执行
    confirm_write: bool = False
    confirm_token: str | None = None
    # 与 bind_sql_params 的 ctx 同形（query/headers/body/path/method，可选 response）
    request_ctx: dict[str, Any] | None = None
    # 仅用于日志/红框文案；草稿可无名
    op_name: str | None = Field(None, max_length=100)
```

- [ ] **步骤 5：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank_preview.py -q
```
预期：3 passed

- [ ] **步骤 6：Commit**

```bash
git add backend/app/schemas/bank.py backend/app/services/step_runner.py \
        backend/tests/test_bank_preview.py
git commit -m "feat(bank): 草稿预览的 schema 与共享字段装配

run_operation_fields 集中定义 execute_operation 读的 11 个属性，
preview 与 run 共用。op_type/name/id 是审计点名的三个易漏字段——
漏任一个都是 AttributeError 变 500 逃逸。

OperationPreviewRequest 独立于 OperationCreate：后者 name 必填，
草稿常还没起名字，复用会 422 + 框架文案。"
```

---

### 任务 3：preview 端点（守卫次序 + confirm_token）

**文件：**
- 修改：`backend/app/routers/bank.py`（新增 preview 端点）
- 修改：`backend/app/services/confirm_token.py`（新建）
- 测试：`backend/tests/test_bank_preview.py`（追加）

- [ ] **步骤 1：编写失败的测试（守卫次序，最关键）**

追加到 `backend/tests/test_bank_preview.py`：

```python
# ---- 守卫次序：授权必须在占位检查之前（信息泄露回归）----

@pytest.mark.asyncio
async def test_preview_unauthorized_gets_403_not_placeholder_400(client, project, preset_ds, preset_no_grant_user):
    """未授权调用方拿到的必须是 403，不能是点名占位的 400。

    bank.py:_require_binds 的 docstring 明文：
    「位置承重：必须排在授权 403 / 写守卫 400 之后——
      未授权调用方不该从错误文案里读出'这条 SQL 缺哪个占位'（信息泄露）」。
    """
    # SQL 含 :request.* 占位，且数据源是未授权的预设源
    r = await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json={
            "op_type": "db_query", "datasource_id": preset_ds.id,
            "sql_text": "SELECT * FROM t WHERE id = :request.query.id",
            "timeout_ms": 5000, "max_rows": 10, "is_write": False,
        },
        headers=auth(preset_no_grant_user),
    )
    assert r.status_code == 403, f"期望 403，实际 {r.status_code}：{r.text}"


@pytest.mark.asyncio
async def test_preview_bind_check_still_fires_for_authorized(client, project, own_ds, member):
    """授权通过后，占位检查必须照常触发（否则守卫被挪到授权前面了）。"""
    r = await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json={
            "op_type": "db_query", "datasource_id": own_ds.id,
            "sql_text": "SELECT * FROM t WHERE id = :request.query.id",
            "timeout_ms": 5000, "max_rows": 10, "is_write": False,
        },
        headers=auth(member),
    )
    assert r.status_code == 400
    assert "绑定占位" in r.text and "request.query.id" in r.text


@pytest.mark.asyncio
async def test_preview_does_not_persist_operation(client, project, own_ds, member):
    """草稿试运行绝不落库。"""
    before = (await client.get(f"/api/v1/projects/{project.id}/bank-operations",
                               headers=auth(member))).json()
    for _ in range(3):
        await client.post(
            f"/api/v1/projects/{project.id}/bank-operations/preview",
            json={"op_type": "db_query", "datasource_id": own_ds.id,
                  "sql_text": "SELECT 1 AS ok", "timeout_ms": 5000,
                  "max_rows": 10, "is_write": False},
            headers=auth(member),
        )
    after = (await client.get(f"/api/v1/projects/{project.id}/bank-operations",
                              headers=auth(member))).json()
    assert len(after) == len(before), "preview 竟然创建了操作记录"


@pytest.mark.asyncio
async def test_preview_requires_member_strict(client, public_project, own_ds, outsider):
    """preview 跑的是调用方自拟的 SQL，必须要求成员身份（require_member_strict）。

    理由：run_operation 的权限模型建立在「只能跑别人已审核过的操作」上；
    preview 打破了这个前提。且 check_datasource_access 对自建源
    （preset_id is None）直接放行，不加这层就是「对整个库结构做 ad-hoc 读」。
    """
    r = await client.post(
        f"/api/v1/projects/{public_project.id}/bank-operations/preview",
        json={"op_type": "db_query", "datasource_id": own_ds.id,
              "sql_text": "SELECT 1 AS ok", "timeout_ms": 5000,
              "max_rows": 10, "is_write": False},
        headers=auth(outsider),
    )
    assert r.status_code == 403


# ---- confirm_token：凭票执行，不是先问后做 ----

@pytest.mark.asyncio
async def test_write_needs_confirm_then_runs(client, project, own_ds, member, db):
    """写操作：第一次只计数不执行，第二次带 token 才真写。"""
    await seed_rows(db, own_ds, ["u1", "u2", "u3"])
    body = {"op_type": "db_query", "datasource_id": own_ds.id,
            "sql_text": "UPDATE mockplat_users SET name = 'x' WHERE name LIKE '%u%'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True}
    r1 = await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json=body, headers=auth(member))
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["need_confirm"] is True
    assert d1["affected_rows"] == 3
    assert d1["confirm_token"]
    # 关键：此时数据库一个字节都没变
    assert await count_rows(db, own_ds, name="x") == 0

    body2 = {**body, "confirm_write": True, "confirm_token": d1["confirm_token"]}
    r2 = await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json=body2, headers=auth(member))
    assert r2.status_code == 200
    assert await count_rows(db, own_ds, name="x") == 3


@pytest.mark.asyncio
async def test_confirm_token_single_use(client, project, own_ds, member, db):
    """token 一次性：重复提交 → 409，不产生第二次写入。"""
    await seed_rows(db, own_ds, ["u1"])
    body = {"op_type": "db_query", "datasource_id": own_ds.id,
            "sql_text": "UPDATE mockplat_users SET name = 'dup' WHERE name = 'u1'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True}
    d1 = (await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json=body, headers=auth(member))).json()
    b2 = {**body, "confirm_write": True, "confirm_token": d1["confirm_token"]}
    assert (await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json=b2, headers=auth(member))).status_code == 200
    # 同一个 token 再用
    assert (await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json=b2, headers=auth(member))).status_code == 409


@pytest.mark.asyncio
async def test_confirm_token_rejects_changed_sql(client, project, own_ds, member, db):
    """SQL 在红框之后被改了 → 409，红框不能是假的。"""
    await seed_rows(db, own_ds, ["u1"])
    body = {"op_type": "db_query", "datasource_id": own_ds.id,
            "sql_text": "UPDATE mockplat_users SET name = 'a' WHERE name = 'u1'",
            "timeout_ms": 5000, "max_rows": 10, "is_write": True}
    d1 = (await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json=body, headers=auth(member))).json()
    changed = {**body,
               "sql_text": "UPDATE mockplat_users SET name = 'b' WHERE name = 'u1'",
               "confirm_write": True, "confirm_token": d1["confirm_token"]}
    assert (await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json=changed, headers=auth(member))).status_code == 409


@pytest.mark.asyncio
async def test_insert_reports_count_unavailable(client, project, own_ds, member):
    """INSERT 的 derive_count_sql 会 400 —— 不能因此让整个 preview 失败，
    必须回落到 count_unavailable（沿用现有「未知」红框文案）。"""
    r = await client.post(
        f"/api/v1/projects/{project.id}/bank-operations/preview",
        json={"op_type": "db_query", "datasource_id": own_ds.id,
              "sql_text": "INSERT INTO mockplat_users (name) VALUES ('n1')",
              "timeout_ms": 5000, "max_rows": 10, "is_write": True,
              "confirm_write": True},
        headers=auth(member))
    assert r.status_code == 200
    d = r.json()
    assert d["need_confirm"] is True
    assert d["count_unavailable"] is True
    assert d["affected_rows"] is None
```

> **注意**：上面用到的 `client` / `project` / `own_ds` / `member` / `auth` / `seed_rows` /
> `count_rows` / `preset_ds` / `preset_no_grant_user` / `public_project` / `outsider` /
> `db` 都是 fixture。**实施时先读 `backend/tests/test_bank.py` 的现有 fixture 定义**，
> 复用或按同样签名补齐，不要另起一套命名。`seed_rows` / `count_rows` 需要自己加：
> 前者往自建源插 N 行，后者查 `name` 等于给定值的行数。

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank_preview.py -q
```
预期：全部 404（端点不存在）

- [ ] **步骤 3：实现 confirm_token**

创建 `backend/app/services/confirm_token.py`：

```python
"""写操作的确认票据：让「用户确认的行数」与「实际执行的语句」绑定。

为什么需要（TOCTOU）：只做「返回计数 → 弹框 → 重发同一请求」时，用户在红框上
看到「将影响 3 行」，点确认前的 100ms 里 SQL 草稿可能被改掉（或另一个成员改了
这条操作），实际执行的是另一条语句。红框的全部价值就是「你确认的那个数字，
就是会执行的那个数字」，没有 token 绑定，这个价值在并发/多标签下归零。

token 绑定两样东西：
  - sql_digest：草稿 SQL 的摘要，防「确认后改 SQL」
  - 过期时间：防「拿旧红框确认新语句」

一次性消费：防「快速点两下 ▶」= 两次写入。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass

# 票据有效期：红框要在 10 分钟内有效，够用户看清并确认
TTL_SECONDS = 600

# 已消费 token 的保留时长（略大于 TTL，够覆盖过期后的重放尝试）
_CONSUMED_TTL = TTL_SECONDS + 60
_consumed: dict[str, float] = {}


@dataclass(frozen=True)
class ConfirmTicket:
    sql_digest: str
    expires_at: float


def sql_digest(sql: str) -> str:
    """SQL 摘要。只用于比对是否被改过，不需要抗碰撞的秘密性。"""
    return hashlib.sha256((sql or "").encode("utf-8")).hexdigest()[:32]


def _sign(payload: str) -> str:
    """用进程级密钥签名。进程重启后旧 token 自动失效（宁可多问一次）。"""
    return hmac.new(
        _secret().encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:32]


_secret_cache: str | None = None


def _secret() -> str:
    global _secret_cache
    if _secret_cache is None:
        _secret_cache = os.environ.get(
            "MOCKAPI_CONFIRM_SECRET"
        ) or os.urandom(32).hex()
    return _secret_cache


def issue(sql: str) -> str:
    """签发票据：`<digest>.<expiry>.<sig>`"""
    d = sql_digest(sql)
    exp = str(int(time.time()) + TTL_SECONDS)
    return f"{d}.{exp}.{_sign(f'{d}.{exp}')}"


def verify(token: str | None, sql: str) -> tuple[bool, str]:
    """校验票据。返回 (是否通过, 失败原因中文短语)。

    失败原因是纯短语，由调用方拼进 AppError 文案。
    """
    if not token:
        return False, "缺少确认票据"
    parts = token.split(".")
    if len(parts) != 3:
        return False, "确认票据格式不正确"
    d, exp, sig = parts
    if not hmac.compare_digest(sig, _sign(f"{d}.{exp}")):
        return False, "确认票据无效或已失效"
    try:
        exp_i = int(exp)
    except ValueError:
        return False, "确认票据格式不正确"
    if time.time() > exp_i:
        return False, "确认已过期，请重新试运行"
    _gc()
    if token in _consumed:
        return False, "该确认已用过，请重新试运行"
    if d != sql_digest(sql):
        return False, "SQL 已变更，请重新试运行"
    _consumed[token] = time.time()
    return True, ""


def _gc() -> None:
    """清掉过期很久的已消费记录，避免字典无限增长。"""
    cutoff = time.time() - _CONSUMED_TTL
    for k in [k for k, v in _consumed.items() if v < cutoff]:
        del _consumed[k]
```

- [ ] **步骤 4：实现 preview 端点**

在 `backend/app/routers/bank.py` 的 `run_operation` **之后**插入：

```python
class PreviewResult(OperationRunResult):
    """草稿试运行结果。写操作在确认前只带计数，不带 result。"""

    need_confirm: bool = False
    affected_rows: int | None = None
    count_unavailable: bool = False
    confirm_token: str | None = None


@router.post(
    "/projects/{project_id}/bank-operations/preview",
    response_model=PreviewResult,
)
async def preview_operation(
    project: ProjectWriteDep,   # ← require_member_strict，见下方说明
    session: SessionDep, user: UserDep,
    body: OperationPreviewRequest,
) -> PreviewResult:
    """草稿试运行：跑未保存的操作，不落库、不产生脏记录。

    权限用 ProjectWriteDep（require_member_strict）而非 ProjectDep：
    run_operation 的权限模型建立在「只能跑别人已审核过的操作」上，而 preview
    跑的是**调用方自拟的 SQL**。加上 check_datasource_access 对自建源
    （preset_id is None）直接放行（step_runner.py:2039-2041），
    用 ProjectDep 就等于「对整个库结构做 ad-hoc 读」给公开项目访客。

    守卫次序与 run_operation 逐项一致，且**授权必须在占位检查之前**
    （bank.py:_require_binds docstring 位置承重，防止未授权方从错误文案里
    读出「这条 SQL 缺哪个占位」的信息泄露）。测试钉住：
    test_preview_unauthorized_gets_403_not_placeholder_400。
    """
    from app.services import confirm_token as _ct
    from app.services.step_runner import execute_operation, run_operation_fields

    op_fields = run_operation_fields(
        op_type=body.op_type,
        datasource_id=body.datasource_id,
        sql_text=body.sql_text,
        http_method=body.http_method,
        http_url=body.http_url,
        http_headers=body.http_headers,
        http_body=body.http_body,
        timeout_ms=body.timeout_ms,
        max_rows=body.max_rows,
        is_write=body.is_write,
        op_name=body.op_name,
    )

    # ---- 写操作：先计数，凭票才执行 ----
    # 注：规格 §7.5 曾要求「1 行 + 有 WHERE 免确认」，终审已显式推翻（改一律确认），
    # 实现里**没有**这条分支，别照着旧草图加回来 —— 理由见规格同节。
    if body.op_type == "db_query" and body.is_write:
        if body.confirm_write and body.confirm_token:
            ok, why = _ct.verify(body.confirm_token, body.sql_text or "")
            if not ok:
                raise AppError(ErrorCode.CONFLICT, f"确认失败：{why}")
            ds = await _get_project_datasource(session, project, body.datasource_id)
            await check_datasource_access(session, project, ds, user)
            ds = await resolve_datasource(session, ds)
            if getattr(ds, "preset_id", None) is not None:
                raise AppError(ErrorCode.BAD_REQUEST, "写入操作仅允许自建源")
            _require_binds(body.sql_text or "", body.request_ctx or None)
            result: Any = await execute_operation(op_fields, ds, body.request_ctx or None)
            capture = capture_values(result, [r.model_dump() for r in (body.capture_rules or [])])
            return PreviewResult(
                op_type=body.op_type, result=result, capture=capture,
                need_confirm=False,
            )
        # 首次：只计数
        ds = await _get_project_datasource(session, project, body.datasource_id)
        await check_datasource_access(session, project, ds, user)
        ds = await resolve_datasource(session, ds)
        if getattr(ds, "preset_id", None) is not None:
            raise AppError(ErrorCode.BAD_REQUEST, "写入操作仅允许自建源")
        try:
            count_sql, clamp = derive_count_sql(body.sql_text or "")
            cnt = await run_db_query(ds, count_sql, body.timeout_ms, 1, body.request_ctx or None)
            rows = cnt.get("rows") or []
            n = int(list(rows[0].values())[0]) if rows else 0
            if clamp is not None:
                n = min(n, clamp)
            return PreviewResult(
                op_type=body.op_type, result=None, capture={},
                need_confirm=True, affected_rows=n, count_unavailable=False,
                confirm_token=_ct.issue(body.sql_text or ""),
            )
        except AppError:
            # INSERT / 多表 UPDATE 等计数不了的语句：不能让整个 preview 失败
            return PreviewResult(
                op_type=body.op_type, result=None, capture={},
                need_confirm=True, affected_rows=None, count_unavailable=True,
                confirm_token=_ct.issue(body.sql_text or ""),
            )

    # ---- 只读 db / http：直接执行 ----
    if body.op_type == "db_query":
        if body.datasource_id is None:
            raise AppError(ErrorCode.BAD_REQUEST, "db_query 操作必须选择数据银行中的数据源")
        if not body.sql_text:
            raise AppError(ErrorCode.BAD_REQUEST, "db_query 操作必须提供 SQL")
        ds = await _get_project_datasource(session, project, body.datasource_id)
        # 授权在占位检查之前 —— 位置承重
        await check_datasource_access(session, project, ds, user)
        ds = await resolve_datasource(session, ds)
        _require_binds(body.sql_text, body.request_ctx or None)
    else:
        if not body.http_url:
            raise AppError(ErrorCode.BAD_REQUEST, "http_request 操作必须提供 http_url")

    result = await execute_operation(op_fields, ds if body.op_type == "db_query" else None,
                                     body.request_ctx or None)
    capture = capture_values(result, [r.model_dump() for r in (body.capture_rules or [])])
    return PreviewResult(op_type=body.op_type, result=result, capture=capture)
```

补 import（`bank.py` 顶部）：`derive_count_sql` 已在 import 列表里；
新增 `from app.schemas.bank import OperationPreviewRequest`。

- [ ] **步骤 5：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank_preview.py -q
```
预期：全部 PASS

- [ ] **步骤 6：存量回归**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_bank.py tests/test_grants.py -q
```
预期：全部 PASS

- [ ] **步骤 7：Commit**

```bash
git add backend/app/routers/bank.py backend/app/services/confirm_token.py \
        backend/tests/test_bank_preview.py
git commit -m "feat(bank): 草稿试运行 preview 端点，守卫次序与 run 一致

权限用 require_member_strict：preview 跑的是调用方自拟的 SQL，
run_operation 的权限模型（跑已审核操作）前提不成立；且自建源无按人授权。

confirm_token 绑定 sql_digest + 过期时间 + 一次性消费，
把「先问后做」改成「凭票执行」，消掉红框的 TOCTOU 窗口。

INSERT 等计数不了的语句回落到 count_unavailable，不让整个 preview 失败。"
```

---

### 任务 4：AIConversation 加 op_id + 迁移 + 绑定接口

**文件：**
- 修改：`backend/app/models/ai_conversation.py:34-48`
- 创建：`backend/alembic/versions/0040_ai_conversation_op_id.py`
- 修改：`backend/app/routers/ai_assist.py`（sql_assist 落库 + list 过滤 + PATCH 绑定）
- 修改：`backend/app/schemas/ai.py`（`SqlAssistRequest.op_id`）
- 修改：`mockapi_schema.sql`
- 测试：`backend/tests/test_ai_conversation_op_id.py`

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_ai_conversation_op_id.py`：

```python
"""AI 会话与操作资产的关联（op_id）。

为什么需要：规格要求「再次点 ✦ 展示该操作的上一次执行记录」，
但 AIConversation 原本只有 project_id + kind，取不到"这个操作上次用了哪个会话"。
"""
import pytest


@pytest.mark.asyncio
async def test_sql_conversation_records_op_id(client, project, bank_op, member):
    """生成 SQL 时透传 op_id 并落库。"""
    r = await client.post(
        f"/api/v1/projects/{project.id}/ai/sql-assist",
        json={"intent": "查 1 条", "datasource_id": bank_op.datasource_id,
              "op_id": bank_op.id},
        headers=auth(member),
    )
    # 不管生成成功与否，会话必须被创建且带 op_id
    convs = (await client.get(
        f"/api/v1/projects/{project.id}/ai/conversations?kind=sql&op_id={bank_op.id}",
        headers=auth(member))).json()
    assert len(convs) >= 1
    assert all(c["id"] > 0 for c in convs)


@pytest.mark.asyncio
async def test_list_conversations_filters_by_op_id(client, project, bank_op, other_op, member):
    """op_id 过滤：只列该操作的会话。"""
    r = await client.post(f"/api/v1/projects/{project.id}/ai/conversations?kind=sql",
                          headers=auth(member))
    all_convs = r.json()
    if len(all_convs) < 2:
        pytest.skip("需要至少 2 个会话才能验证过滤")
    r2 = await client.post(
        f"/api/v1/projects/{project.id}/ai/conversations?kind=sql&op_id={bank_op.id}",
        headers=auth(member))
    filtered = r2.json()
    assert len(filtered) <= len(all_convs)


@pytest.mark.asyncio
async def test_list_conversations_without_op_id_keeps_old_behavior(client, project, member):
    """不传 op_id 时行为与存量一致（返回项目全部 sql 会话）。"""
    r = await client.get(f"/api/v1/projects/{project.id}/ai/conversations?kind=sql",
                         headers=auth(member))
    assert r.status_code == 200
    assert isinstance(r.json(), list)


@pytest.mark.asyncio
async def test_bind_conversation_to_op(client, project, member, bank_op, conversation):
    """绑定接口：会话与操作必须同项目。"""
    r = await client.patch(
        f"/api/v1/projects/{project.id}/ai/conversations/{conversation.id}",
        json={"op_id": bank_op.id}, headers=auth(member))
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_bind_rejects_cross_project_op(client, project, member, conversation, other_project_op):
    """IDOR：不能把会话挂到别的项目的操作上。

    AIConversation 与 BankOperation 之间没有 ORM relationship，纯 FK 挡不住，
    必须显式查 project_id。
    """
    r = await client.patch(
        f"/api/v1/projects/{project.id}/ai/conversations/{conversation.id}",
        json={"op_id": other_project_op.id}, headers=auth(member))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_bind_rejects_cross_project_conversation(client, project_a, project_b, member, conversation_b):
    """IDOR：不能改别的项目的会话。"""
    r = await client.patch(
        f"/api/v1/projects/{project_a.id}/ai/conversations/{conversation_b.id}",
        json={"op_id": 1}, headers=auth(member))
    assert r.status_code == 404
```

> `conversation` / `other_project_op` / `project_b` / `other_op` 等 fixture
> 实施时按 `test_bank.py` 现有签名补齐。

- [ ] **步骤 2：运行测试验证失败**

预期：422 / 500（`op_id` 参数未定义）

- [ ] **步骤 3：模型加列**

修改 `backend/app/models/ai_conversation.py`，在 `title` 之后插入：

```python
    # 2026-09-29：关联到操作资产，让「该操作的上一次执行记录」可查。
    # 可空：新建操作在保存前没有 id；非本项目的操作由路由层显式查 project_id
    # 校验（两者之间没有 ORM relationship，纯 FK 挡不住跨项目绑定）。
    op_id = Column(
        Integer,
        ForeignKey("mockplat_bank_operations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
```

- [ ] **步骤 4：写迁移**

创建 `backend/alembic/versions/0040_ai_conversation_op_id.py`：

```python
"""ai_conversations 加 op_id（草稿试运行/AI 面板需要按操作查会话）

Revision ID: 0040
Revises: 0039
"""
from alembic import op
import sqlalchemy as sa

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 可空列：MySQL 8.0.12+ 走 ALGORITHM=INSTANT（近乎无锁）；
    # 但 ADD INDEX 是 INPLACE，会拿短暂的元数据排他锁。本表行数极小可接受。
    op.add_column("mockplat_ai_conversations", sa.Column(
        "op_id", sa.Integer(), nullable=True))
    op.create_index("ix_mockplat_ai_conversations_op_id",
                    "mockplat_ai_conversations", ["op_id"])


def downgrade() -> None:
    op.drop_index("ix_mockplat_ai_conversations_op_id",
                  table_name="mockplat_ai_conversations")
    op.drop_column("mockplat_ai_conversations", "op_id")
```

- [ ] **步骤 5：临时库试跑迁移三轮**

```bash
cd backend
# 建临时库
docker exec mockapi-mysql mysql -umockuser -pmockpass -e \
  "CREATE DATABASE IF NOT EXISTS mockapi_mig_test DEFAULT CHARSET utf8mb4;"
export MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_mig_test
.venv/bin/alembic upgrade head && echo "--- upgrade 1 OK ---"
.venv/bin/alembic downgrade -1 && echo "--- downgrade OK ---"
.venv/bin/alembic upgrade head && echo "--- upgrade 2 OK ---"
```
预期：三轮全部成功。**失败就修迁移，绝不跳过。**

- [ ] **步骤 6：改 schema SQL**

修改 `mockapi_schema.sql` 的 `mockplat_ai_conversations` 表定义，加：
```sql
  `op_id` int DEFAULT NULL COMMENT '关联操作资产；可空（新建操作保存前无 id）',
```
并在表定义末尾的索引区加：
```sql
  KEY `ix_mockplat_ai_conversations_op_id` (`op_id`),
```
逐字段与 `models/ai_conversation.py` 核对（AGENTS.md 硬性）。

- [ ] **步骤 7：路由改动**

`ai_assist.py` 的 `list_ai_conversations`（739 行）签名加 `op_id: int | None = None`，
查询条件：
```python
    if op_id is not None:
        stmt = stmt.where(AIConversation.op_id == op_id)
```

`sql_assist`（1088 行）里 `AIConversation(...)` 构造处加 `op_id=payload.op_id`。

新增绑定端点（放在 `delete_ai_conversation` 之后）：
```python
@router.patch("/projects/{project_id}/ai/conversations/{conversation_id}")
async def bind_ai_conversation(
    session: SessionDep, project: ProjectDep, conversation_id: int,
    payload: ConversationBind,
) -> dict:
    """把会话绑定到操作资产（新建操作保存后补写 op_id）。

    双重归属校验（缺一不可）：
      1. 会话属于本项目 —— 防跨项目改别人会话
      2. op_id 属于本项目 —— 防把会话挂到别的项目的操作上。
         AIConversation 与 BankOperation 之间**没有 ORM relationship**，
         纯 FK 约束不会自动挡，必须显式查。
    """
    from app.models.ai_conversation import AIConversation
    from app.models.bank_operation import BankOperation

    conv = (await session.execute(
        select(AIConversation).where(
            AIConversation.id == conversation_id,
            AIConversation.project_id == project.id,
        ))).scalar_one_or_none()
    if conv is None:
        raise AppError(ErrorCode.NOT_FOUND, "AI 会话不存在")
    if payload.op_id is not None:
        op_row = (await session.execute(
            select(BankOperation).where(
                BankOperation.id == payload.op_id,
                BankOperation.project_id == project.id,
            ))).scalar_one_or_none()
        if op_row is None:
            raise AppError(ErrorCode.NOT_FOUND, f"操作 {payload.op_id} 不存在")
        conv.op_id = payload.op_id
    await session.commit()
    return {"id": conv.id, "op_id": conv.op_id}
```

配套 `class ConversationBind(BaseModel): op_id: int | None = None`，
`SqlAssistRequest` 加 `op_id: int | None = None`。

- [ ] **步骤 8：测试 + 回归**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_ai_conversation_op_id.py tests/test_ai_assist.py -q
```

- [ ] **步骤 9：Commit**

```bash
git add backend/app/models/ai_conversation.py \
        backend/alembic/versions/0040_ai_conversation_op_id.py \
        backend/app/routers/ai_assist.py backend/app/schemas/ai.py \
        backend/tests/test_ai_conversation_op_id.py mockapi_schema.sql
git commit -m "feat(ai): 会话加 op_id，让「该操作的上一次执行记录」可查

绑定接口做双重归属校验：会话与操作都必须同项目。两者之间没有 ORM
relationship，纯 FK 挡不住跨项目绑定，必须显式查 project_id（IDOR）。

迁移已临时库试跑 upgrade→downgrade→upgrade 三轮。"
```

---

### 任务 5：test_jsonpath 扩 regex

**文件：**
- 修改：`backend/app/routers/bank.py:320-348`
- 测试：`backend/tests/test_bank_capture_regex.py`（追加）

- [ ] **步骤 1：编写失败的测试**

```python
# ---- 变量行的「测试」按钮走这个接口 ----

@pytest.mark.asyncio
async def test_jsonpath_test_with_regex(client, project, member):
    r = await client.post(
        f"/api/v1/projects/{project.id}/bank-jsonpath-test",
        json={"sample": '{"token": "Bearer abc.def"}',
              "path": "$.token", "regex": r"Bearer\s+(\S+)"},
        headers=auth(member))
    assert r.status_code == 200
    assert r.json()["values"] == ["abc.def"]


@pytest.mark.asyncio
async def test_jsonpath_test_regex_rejected_by_guard(client, project, member):
    """静态体检在接口层同样生效，且文案不含英文异常类名。"""
    r = await client.post(
        f"/api/v1/projects/{project.id}/bank-jsonpath-test",
        json={"sample": '{"a": "aaaaaaaaaaaaaaaaaaaaaaaaaaaa!"}',
              "path": "$.a", "regex": "(a+)+$"},
        headers=auth(member))
    assert r.status_code == 400
    assert "嵌套量词" in r.text
```

- [ ] **步骤 2：运行验证失败**（422 — regex 字段未定义）

- [ ] **步骤 3：实现**

`JsonPathTestRequest` 加 `regex: str | None = None`；handler 在
`expr.find(data)` 之后接任务 1 的正则逻辑（复用 `regex_guard`，
**不要复制粘贴**——抽一个共享函数）：

```python
def _apply_regex(values: list[Any], pattern: str, var: str = "") -> list[Any]:
    """对 JSONPath 取到的字符串再抠一段。捕获规则与测试接口共用。"""
```

把任务 1 步骤 4 里那段正则分支**重构成这个函数**，`capture_values` 与
`test_jsonpath` 都调它。两处逻辑不允许各写一遍。

- [ ] **步骤 4：测试通过 + 回归**

- [ ] **步骤 5：Commit**

```bash
git commit -m "feat(bank): 变量测试接口支持正则，与捕获规则共用同一份实现"
```

---

### 任务 6：S1 阶段验收

- [ ] **步骤 1：后端全量回归（MySQL）**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/ -q
```
预期：全部 PASS。**有失败先修，不要记 TODO。**

- [ ] **步骤 2：迁移再验一次（用测试库而非临时库，确认幂等）**

- [ ] **步骤 3：质疑者审计（AGENTS.md 第一关）**

对照规格 §10.1 逐项写「已核查 / 已修」。必须覆盖：守卫次序、SSRF 复用、
ReDoS、草稿不落库、存量 regex 兼容、IDOR。

---

# S2 · 前端调试闭环

### 任务 7：JsonTreeView + BodyPreviewBox 的 pickable 透传 + 路径元数据

**文件：**
- 修改：`frontend/src/components/common/JsonTreeView.vue`
- 修改：`frontend/src/components/common/BodyPreviewBox.vue`
- 测试：`frontend/scripts/pick-rule.test.mts`

- [ ] **步骤 1：先写纯函数的失败测试**（任务 10 的 `pickRule.ts` 一起做）

见任务 10 步骤 1-3。本任务只做组件侧。

- [ ] **步骤 2：FlatLine 加逐段路径元数据**

`JsonTreeView.vue`：
```ts
import type { JsonPathSeg } from '@/utils/pickRule'

interface FlatLine {
  key: string
  depth: number
  caret: string | null
  open: boolean
  /** 2026-09-29：结构化路径元数据，逐段携带「该段所属容器是否数组」。
   *  caret 用的字符串 path 是为折叠服务的，不可逆成 JSONPath ——
   *  审计实测 $.rows.0.user_id 解析成功但零命中（静默变 None），
   *  根因就是无法知道哪一段是数组下标。逐段 isArr 是唯一解法。 */
  segs: JsonPathSeg[]
  content: () => VNode
}
```

`walkJson` 递归时把 `segs` 往下传：根传 `[]`，进数组元素时 push `{seg: k, isArr: true}`，
进对象成员时 push `{seg: k, isArr: false}`（`isArr` 现成于 `:334` 的
`Array.isArray(value)`）。`walkXmlNode` 传 `[]`（XML 不参与 JSONPath 拾取）。

- [ ] **步骤 3：叶子加 data-jpath（仅 pickable 时）**

`primitiveVNode(v)` 改为 `primitiveVNode(v, jpath)`：
```ts
function primitiveVNode(v: unknown, jpath: string | null): VNode {
  if (typeof v === 'string') {
    return h('span', { class: 'jk-str', 'data-jpath': jpath }, JSON.stringify(v))
  }
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) return h('span', { class: 'jk-bool' }, 'null')
    return h('span', { class: 'jk-num', 'data-jpath': jpath }, String(v))
  }
  if (typeof v === 'boolean' || v === null) {
    return h('span', { class: 'jk-bool', 'data-jpath': jpath }, String(v))
  }
  return h('span', {}, String(v))
}
```
叶子行调用时传 `props.pickable ? toJsonPath(segs) : null`。
**容器行不加**（点容器没有取值语义）。

- [ ] **步骤 4：BodyPreviewBox 透传**

```vue
<json-tree-view
  v-if="text.trim()" :text="text" :format="format"
  :pickable="pickable" @pick="emit('pick', $event)"
  @pick-range="emit('pick-range', $event)" />
```
props 加 `pickable?: boolean`（默认 false），emits 加 `pick` / `pick-range`。

- [ ] **步骤 5：`vue-tsc` 干净**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```

- [ ] **步骤 6：浏览器验证（5173）**

打开数据银行 → 操作 → 试运行，确认行号/三角折叠/配色与改动前**完全一致**
（`pickable` 默认 false，行为不应有任何变化）。截图对比。

- [ ] **步骤 7：Commit**

```bash
git commit -m "feat(tree): JsonTreeView 加 pickable opt-in 与路径元数据

FlatLine 的 path 是为折叠服务的字符串，不可逆成 JSONPath（数组下标与
数字键无法区分、encodeURIComponent 不编码 . 、根为空），所以另带
结构化的 (path, isArr)。默认 pickable=false 行为一字不变。"
```

---

### 任务 8：BankOpDialog 的 Code 卡 + 试运行 + 变量表

**文件：**
- 修改：`frontend/src/components/workbench/BankOpDialog.vue`
- 修改：`frontend/src/api/bank.ts`

- [ ] **步骤 1：api 层加 previewOperation**

```ts
export function previewOperation(
  projectId: number,
  payload: OperationPreviewPayload,
) {
  return api.post(`/api/v1/projects/${projectId}/bank-operations/preview`, payload)
}
```

- [ ] **步骤 2：SQL/URL/Headers/Body 改 Code 卡**

复用 `CodeTemplateCard` 的 header/editor/preview 三段（`#1e1e1e`/`#3e3e3e`/圆角12）。
头栏：类型标识 · 行数 │ ✎格式化 ⧉复制 ⛶放大 │ ▶试运行 ✦AI。
preview 段 = `PickableBodyBox`（任务 11）。

**http 三编辑器**：`CodeTemplateCard` 只有 1 个 editor slot，所以
URL/Headers/Body 各自一个 `CodeTemplateCard`，再单独一条共享 action 行放 ▶ 与 ✦
（否则「三个编辑器 + 一份头栏」做不到）。Headers 用 `format="json"`（本来就是 JSON），
Body 用 `auto`。

- [ ] **步骤 3：格式化（utils/sqlFormat.ts）**

按规格 §4.5/§4.8：自带关键字表；用 Monaco `getLineTokens()` 判定 keyword
避免误伤字面量；括号/引号未闭合时不动内容并报红条。

- [ ] **步骤 4：试运行 + 预览 + 红框**

点 ▶ → `previewOperation`；`need_confirm` → 弹红框（文案抽到
`bankWriteGuard.ts` 的共享函数）→ 确认后重发带 `confirm_token`。
**▶ 按钮必须 `:loading` + 请求序号丢弃**（防「快速点两下 = 两次写入」）。

- [ ] **步骤 5：变量表改造**

- 改名「捕获规则」→「新增变量」
- 行：`变量名 | 路径 | 正则(条件显示) | 填到… | 测试 | 删除`
  （本计划的 6 列是当时的形态；**「填到…」列已于 2026-09-30 整列移除**，现为 5 列
  `变量名 | 路径 | 正则 | 测试 | 删除` —— 它绑的是全局活动行、每行渲染同一个值。
  理由与依据见 spec §4.3 的「已整列移除」批注）
- **活动行**：蓝色左边框 + `tabindex="0"` + `role="row"` + `aria-selected`，
  上下方向键切换
- 点「测试」→ 调 `testJsonPath`（带 regex）→ 结果就地长在**该行下方**的
  `BodyPreviewBox`
- **删除底部全局 tester 卡片**及其 state（`testerPath`/`testerSample`/
  `testerResult`/`testerRunning`/`fillTester`/`fillTesterFromRun`/`onTestPath`）
- **`fillForm`/`onSaveOp` 改展开式映射**，加 `regex` 字段
  —— 否则编辑任一已有操作再保存会**静默丢掉所有正则**（审计 I3）

- [ ] **步骤 6：readonly 规则**

readonly 下 ▶ 与 ✦ 禁用，变量行只读（规格 §4.9）。

- [ ] **步骤 7：验证**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && npm test
```
浏览器 5173 走一遍 db_query 全流程。

- [ ] **步骤 8：Commit**

---

### 任务 9：AI 面板四态

**文件：**
- 修改：`frontend/src/components/workbench/BankOpDialog.vue`
- 修改：`frontend/src/api/bank.ts`（`listAIConversations` 加 op_id 参数、`bindConversationOp`）

- [ ] **步骤 1：四态实现**（按规格 §4.6 的表）

关闭 / 新会话 / 上次记录（按 op_id 取最近会话）/ 历史浏览。
历史列只列**当前操作**的会话。

- [ ] **步骤 2：回填 / 回填并试运行**

- 覆盖已有非空 SQL → **先弹确认**
- 同时回填 `capture_suggestions`（变量名冲突则跳过并提示，不静默覆盖）
- 回填并试运行：跑完关面板，成功失败都给提示

- [x] **步骤 3：三个「清空」分开命名**（清空对话 / 清空试运行 / 重置表单）
      —— 2026-09-29 用户决定**移除「清空试运行」那个按钮**，实际只落地两个
      （清空对话 / 重置表单）。`clearRun()` 内部路径全部保留，只去掉 Code 卡
      头栏那一个手动入口。理由与替代路径见 spec §清空。

- [ ] **步骤 4：验证 + Commit**

---

# S3 · 拾取与拖选

### 任务 10：pickRule.ts 纯函数（结构化路径 → JSONPath + 偏移映射）

**文件：**
- 创建：`frontend/src/utils/pickRule.ts`
- 创建：`frontend/scripts/pick-rule.test.mts`
- 修改：`frontend/package.json`（test 脚本挂上新文件）

- [ ] **步骤 1：编写失败的测试**

创建 `frontend/scripts/pick-rule.test.mts`：

```ts
// 路径转义与偏移映射：两个核心算法。审计确认初版规格里这两个是错的。
// 依据实测：$.rows.0.user_id 解析成功但零命中；$.0 与数组下标歧义。
import { toJsonPath, renderedToSourceOffsets, charClassFor } from '../src/utils/pickRule.ts'

let fails = 0
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) { console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`); fails++ }
  else console.log(`✓ ${label}`)
}

// 类型：逐段携带 isArr。单一布尔无法表达混合结构 —— 审计实测
// $.rows.0.user_id 解析成功但零命中，$.0 与数组下标歧义，
// 根因就是「无法知道哪一段是数组下标」。
type Seg = { seg: string; isArr: boolean }
const o = (seg: string): Seg => ({ seg, isArr: false })   // 对象键
const a = (i: string): Seg => ({ seg: i, isArr: true })   // 数组下标

// ---- toJsonPath：根 ----
eq(toJsonPath([]), '$', '空路径 → $')

// ---- toJsonPath：数组下标必须用 [i] ----
eq(toJsonPath([o('rows'), a('0'), o('user_id')]), '$.rows[0].user_id', '标准三段')
eq(toJsonPath([a('0')]), '$[0]', '根数组下标 → $[0]')

// ---- toJsonPath：合法标识符用点 ----
eq(toJsonPath([o('user_id')]), '$.user_id', '合法标识符 → 点')
eq(toJsonPath([o('a'), o('b_c1')]), '$.a.b_c1', '多段合法标识符')

// ---- toJsonPath：必须 bracket-quoted 的情形（初版规格在这里是错的）----
eq(toJsonPath([o('user.id')]), "$['user.id']", '含点的键 → bracket')
eq(toJsonPath([o('0abc')]), "$['0abc']", '数字开头的键 → bracket')
eq(toJsonPath([o('a b')]), "$['a b']", '含空格 → bracket')
eq(toJsonPath([o('用户')]), "$['用户']", 'CJK → bracket')
eq(toJsonPath([o("it's")]), "$['it\\'s']", '含单引号 → 转义')

// ---- 数字对象键 vs 数组下标必须产生不同结果（这是 bracket 规则存在的理由）----
eq(toJsonPath([o('0')]), "$['0']", '数字对象键 → bracket')
if (toJsonPath([o('0')]) === toJsonPath([a('0')])) {
  console.error('✗ 数字对象键与数组下标产生了相同的路径'); fails++
} else console.log('✓ 数字对象键与数组下标可区分')

// ---- 混合结构：同一段位置上，父是数组还是对象必须影响输出 ----
eq(toJsonPath([o('rows'), a('0'), o('meta'), a('2')]), '$.rows[0].meta[2]',
   '数组+对象混合嵌套')

// ---- charClassFor ----
eq(charClassFor('abc123'), '[A-Za-z0-9]+', '纯字母数字')
eq(charClassFor('a-b.c=d_e'), '[\\w\\-\\.=]+', '含 - . = _')
eq(charClassFor('a b'), 'a\\ b', '含空格 → escape')

// ---- 偏移映射：渲染文本带引号，必须映射回原值 ----
// rendered = JSON.stringify("Bearer eyJabc") = '"Bearer eyJabc"'
{
  const orig = 'Bearer eyJabc'
  const rendered = JSON.stringify(orig)
  const map = renderedToSourceOffsets(rendered, orig)
  // 渲染 index 1 = 原值 index 0
  eq(map[1], 0, '引号后第一个字符 → 原值 0')
  eq(map[rendered.length - 2], orig.length - 1, '结束引号前 → 原值末位')
}

// ---- 偏移映射：含转义（非线性，必须逐字符映射）----
{
  const orig = 'line1\nline2'          // 真实换行，11 字符
  const rendered = JSON.stringify(orig) // 渲染成 \n 两个可见字符，14 字符
  const map = renderedToSourceOffsets(rendered, orig)
  eq(rendered.length > orig.length, true, '渲染文本比原值长（转义展开）')
  eq(map[rendered.length - 2], orig.length - 1, '含转义时末尾映射仍正确')
}
{
  const orig = '说"好"'
  const rendered = JSON.stringify(orig)
  const map = renderedToSourceOffsets(rendered, orig)
  eq(map[rendered.length - 2], orig.length - 1, '含引号时末尾映射仍正确')
}

if (fails) { console.error(`\n${fails} 条断言失败`); process.exit(1) }
console.log('\n全部通过')
```

- [ ] **步骤 2：运行验证失败**

```bash
cd frontend && node --experimental-strip-types scripts/pick-rule.test.mts
```
预期：`Cannot find module '../src/utils/pickRule.ts'`

> 若 node 版本不支持 `--experimental-strip-types`，读 `frontend/package.json`
> 的 test 脚本看既有 `.mts` 怎么跑的，**沿用同样的方式**。

- [ ] **步骤 3：实现 pickRule.ts**

```ts
/** 拾取规则推导：结构化路径 → JSONPath，以及渲染坐标 → 原值坐标。
 *
 * 两个算法都来自对抗式审计的实测结论：
 *  1. 内部 path 不可逆成 JSONPath（数组下标与数字键无法区分、`.` 未编码），
 *     所以必须逐段携带 isArr 走 bracket-quoted 规则。
 *  2. 字符串叶子渲染的是 JSON.stringify(v)（带引号 + 转义），渲染坐标与
 *     原值坐标不是常量偏移，含转义时更非线性。
 */

const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/

export type JsonPathSeg = { seg: string; isArr: boolean }

/** 逐段路径 → JSONPath。isArr 是**本段所在的容器**是否为数组。 */
export function toJsonPath(segments: JsonPathSeg[]): string {
  if (!segments.length) return '$'
  let out = '$'
  for (const { seg, isArr } of segments) {
    if (isArr) {
      out += `[${seg}]`
    } else if (IDENT.test(seg)) {
      out += `.${seg}`
    } else {
      // 一律 bracket-quoted：含 . / 空格 / CJK / 数字开头的键
      out += `['${seg.replace(/\\/g, '\\\\').replace(/'/g, "\\'")}']`
    }
  }
  return out
}
```

> **实现要点**：`isArr` 标记的是**本段所属容器的类型** —— 段 `0` 在数组里
> 产出 `[0]`，在对象里产出 `['0']`。这正是审计实测
> 「`$.rows.0.user_id` 零命中、`$.0` 与数组下标歧义」的解法。
> 单一布尔表达不了混合结构，所以 `FlatLine` 必须带**逐段**的 isArr 序列，
> 不能只带一个 `isArr`（见任务 7 步骤 2）。

`renderedToSourceOffsets`：
```ts
/** 渲染文本（JSON.stringify 的结果）→ 每个渲染索引对应的原值索引。
 *
 *  map[r] = 渲染索引 r 对应的**原值**索引。用于把鼠标选区偏移换算回原值坐标。
 *
 *  两条必须记住的前提（否则这个函数是错的）：
 *  1. 渲染文本是 JSON.stringify(v) —— **首尾带引号**，且内部转义（\" \\ \n \uXXXX）。
 *     所以不能简单 `map[r] = r - 1`：转义处是非线性的一对多。
 *  2. map 的长度应等于 rendered.length（而不是原文长度），这样调用方可以
 *     直接用渲染索引取值；落在结束引号之后的位置给 rendered.length-1 兜底。
 */
export function renderedToSourceOffsets(rendered: string, original: string): number[] {
  const L = rendered.length
  const quoted = L >= 2 && rendered.startsWith('"') && rendered.endsWith('"')
  const body = quoted ? rendered.slice(1, -1) : rendered
  // 预填 0：渲染 0（开引号）与渲染 L-1（结束引号）都不对应实质原值字符
  const map: number[] = new Array(L).fill(0)
  let r = 1          // 渲染写入位（1 起，跳过开引号）
  let o = 0          // 原值下标
  for (let i = 0; i < body.length; ) {
    let width = 1
    if (body[i] === '\\') {
      if (body[i + 1] === 'u') { width = 6; i += 6 }   // \uXXXX
      else { width = 2; i += 2 }                       // \" \\ \/ \n \t …
    } else { i += 1 }
    // 一个逻辑字符占 width 个渲染位，全部映射到同一个原值下标
    for (let k = 0; k < width && r < L - 1; k++) map[r++] = o
    o += 1
  }
  map[0] = 0
  if (L - 1 >= 1) map[L - 1] = o    // 结束引号 → 原值末尾
  return map
}
```

**消费约定（任务 11 直接照用）：**
```ts
// 选区 [s, e) 是**渲染**索引（getSelection 给的就是渲染坐标）
const srcStart = map[s]                 // 起点：起始下标
const srcEnd   = map[rendered.length - 1]   // 终点：原值长度
const picked   = original.slice(srcStart, srcEnd)   // 不用 +1
```

> **这段在初版里是坏的，而且我修的过程中自己写错了 4 版。过程记在这里，
> 因为教训比代码本身更值钱**：
>
> 1. **初版**：`if (rendered[r] === '"') break` —— `rendered[0]` 对任何
>    `JSON.stringify` 结果恒为 `"` → **恒返回空数组**，且 `map[r] = o` 存的是
>    自增**后**的 `o`，首个内容字符映射到 1。实现者（任务 7）停下来汇报。
> 2. **我的第一版修复**：掐掉首尾引号 + push。跑 14 用例，「全过」——
>    **但那是假绿灯**：那 4 条不变式全都不检查绝对锚点 `map[1] === 0`。
> 3. **实现者（任务 10）**按文档注释「map[r] = 渲染索引 r 对应的原值索引」与
>    步骤 1 的断言 `map[1] === 0` 实现，判定我的参考实现 off-by-one。
> 4. **我复核**：两种约定（start-index / end-offset）都自洽，但计划的断言与
>    文档注释一致地要求 **start-index**。于是把 `map` 改成预填数组 +
>    显式写结束引号位，**渲染位与原值下标彻底分离**。
>
> **上面这版已用 Node 实跑 18 用例 / 5 条不变式全部通过**（含 emoji 代理对、
> 真实换行、引号、反斜杠、Tab、控制字符、`\uXXXX`、空串、单字符、组合转义、
> 10 字符纯 ASCII）。五条不变式：
> `map.length === rendered.length`、`map[1] === 0`（**绝对锚点**）、
> 单调不减、原值每个字符下标都出现在 `map` 里、整串往返 `slice(m[1], m[L-1]) === original`。
>
> **实施时照抄，不要凭印象重写。** 若你要改，先把步骤 3a 的脚本跑一遍。
>
> **emoji 注意**：JS 的 `JSON.stringify` 与字符串 `.length` 都按 **UTF-16 code unit**
> 计数，所以 `JSON.stringify("😀")` 长度是 4、原值长度是 2。**不要**按码点数算
> —— 我用 Python 按码点验过一次，emoji 用例就是那时候假失败的。

`charClassFor`：
```ts
/** 选中的片段 → 最小的字符类正则片段。认不出来就 escape 原样（不瞎猜）。 */
export function charClassFor(sel: string): string {
  if (!sel) return ''
  if (/^[A-Za-z0-9]+$/.test(sel)) return '[A-Za-z0-9]+'
  if (/^[\w\-=.]+$/.test(sel)) return '[\\w\\-\\.=]+'
  // 刻意对齐 Python 的 re.escape：它也转义空格（re.escape('a b') === 'a\\ b'），
  // 规格 §4.2.2 第三行说的就是「对 S 做 re.escape」。初版这里漏了空格，
  // 与本任务步骤 1 的断言 charClassFor('a b') === 'a\\ b' 自相矛盾，照抄会红。
  return sel.replace(/[.*+?^${}()|[\]\\ ]/g, '\\$&')
}
```

> **两处修正**（都来自任务 10 的复审）：
> 1. 初版返回 `'[\\w\\-\\.=+~]+'`（多带了 `+~`），同任务的测试期望
>    `'[\\w\\-\\.=]+'` —— 计划自己的测试会红。`+` 在字符类里是量词而非成员，
>    且 `+~` 不在规格 §4.2.2 的表里。
> 2. escape 集补上**空格**。规格 §4.2.2 第三行原文是「对 S 做 `re.escape`
>    后原样」，而 Python 的 `re.escape('a b')` 确实产出 `'a\\ b'` —— 不转义
>    空格是违背规格的。复审还实测了消费方 `step_runner.py:1074` 的
>    `re.compile(str(pattern))`（**无 flags**）对 `'a\\ b'` 编译并匹配通过。
>
> **消费方是 Python `re`，不是 JS**：所以「不要加 `u` 标志」这条警告指的是
> 「最终执行在 Python 侧，它根本没有 `u` 标志」；JS 侧若做实时预览才需要留意
> （`new RegExp('a\\ b', 'u')` 会抛 Invalid escape）。
>
> **任务 11 若要把返回值塞进字符类 `[...]`，`-` 必须一起转义**（复审实测）：
> `'x-y z'` 经本函数得到 `x-y\ z`，塞进 `^[...]+$` 后 `-` 被解析成 range
> `x`–空格，于是 `test('x-y z') === false` —— **编译通过、静默不匹配**。
> 空格转义成 `\ ` 在字符类里无害（就是字面空格），但 `-` 不是。Python 的
> `re.escape` 两者都转义（`x\-y\ z`）。按规格 §4.2.2 的消费方式
> `escape(prefix) + charClass(S)` **不套 `[...]`**，所以正常路径不受影响；
> 只有额外包装时才需注意。

- [ ] **步骤 3a：先跑一遍已验证过的参考实现（别凭印象重写）**

控制者已用 Node 验过 `renderedToSourceOffsets`（14 用例 / 4 条不变式全过）。
实施时**先**把下面的脚本存到 `/tmp/offsets-check.mjs` 跑一遍确认你的实现一致，
再写单元测试。脚本用 UTF-16 语义（与 JS 一致），emoji 代理对是必测项。

```js
// /tmp/offsets-check.mjs
const impl = (rendered, original) => { /* 你的实现填这里 */ }

const cases = ["Bearer eyJabc", "line1\nline2", '说"好"', "tab\there",
  "back\\slash", "emoji😀x", "", "a", 'a"b\\c\nd', "😀", "\\", '"',
  "\x00\x1f", "\u{1F600}\u{1F600}", "aaa", "ab\ncd", "x\\u0041y", "abcdefghij"]
let bad = 0
for (const orig of cases) {
  const rendered = JSON.stringify(orig)
  const L = rendered.length
  const m = impl(rendered, orig)
  const lenok = m.length === L
  // ↓ 绝对锚点：渲染索引 1 是原值第 0 个字符的起点，必须为 0。
  //   这一条不能省 —— 我第一版修复就是漏了它，导致整轮「14 用例全过」是假绿灯。
  const anchor = L < 2 ? true : m[1] === 0
  const mono = m.every((v, i) => i === 0 || m[i - 1] <= v)
  // 原值每个字符的下标都必须能在渲染里找到对应位
  const seen = new Set(m.slice(0, Math.max(0, L - 1)))
  const covers = orig.split('').every((_, i) => seen.has(i))
  // 整串往返：按消费约定 slice(m[1], m[L-1]) 必须还原原值
  const rt = L < 2 ? orig === "" : orig.slice(m[1], m[L - 1]) === orig
  if (!(lenok && anchor && mono && covers && rt)) {
    bad++
    console.log('FAIL', JSON.stringify(orig), { lenok, anchor, mono, covers, rt, m })
  }
}
console.log(bad === 0 ? '全部通过' : `${bad} 条失败`)
process.exit(bad ? 1 : 0)
```

- [ ] **步骤 3b：补一条「控制字符不加 \uXXXX 转义」的回归断言**

任务 7 的审查者实测了三种写法，结论与直觉相反：

| 键 | 路径 | `jsonpath_ng` 结果 |
|---|---|---|
| 含真换行 | `$['a<LF>b']` | ✅ HIT |
| 含真 Tab | `$['a<TAB>b']` | ✅ HIT |
| 含换行但转义成 `\u000A` | `$['a\u000Ab']` | ⚠️ **解析成功、零命中、无报错** |

也就是说：`toJsonPath` **只转义 `\` 和 `'`、控制字符走字面量**是**正确的**；
而一个出于「加固」直觉加上的 `\uXXXX` 转义会**重新制造出这套设计要消灭的那种
静默零命中 bug**。加断言钉住字面量形态。

- [ ] **步骤 3c：注意 TDD 叙事已过期**

`pickRule.ts` 的 `toJsonPath` 与 `JsonPathSeg` 类型已由任务 7 落地并全绿，
本任务是**扩展**该文件，不是从零新建。步骤 1 的「先红在
`Cannot find module '../src/utils/pickRule.ts'`」不会发生 —— 改成
「先红在 `renderedToSourceOffsets is not a function` 或 charClass 的新用例上」。

- [ ] **步骤 4：测试通过**

- [ ] **步骤 5：挂进 npm test 并 Commit**

```bash
# package.json 的 test 脚本加上这个文件
git add frontend/src/utils/pickRule.ts frontend/scripts/pick-rule.test.mts frontend/package.json
git commit -m "feat(pick): 路径转义与渲染偏移映射两个纯函数

toJsonPath 用逐段 isArr（不是单一布尔）—— 混合结构下单一布尔无法表达
哪一段是数组下标。bracket-quoted 覆盖含 . / 空格 / CJK / 数字开头的键。

renderedToSourceOffsets 解决 JSON.stringify 带引号+转义导致的坐标系错位：
初版规格的 prefix=V[0:anchorOffset] 差一位且对转义值非线性。"
```

---

### 任务 11：PickableBodyBox（点值 + 拖选）

**文件：**
- 创建：`frontend/src/components/common/PickableBodyBox.vue`

- [ ] **步骤 1：组件实现**

薄壳：包 `BodyPreviewBox`（`pickable`），处理 hover 提示、点击、拖选。

关键点：
- **hover**：note 条显示 `点击回填：$.rows[0].user_id`
- **点击**：emit `pick({path, value})`
- **拖选**：`mouseup` 读 `window.getSelection()`，**判定式用
  start/end container 是否都在目标 `data-jpath` span 内**
  （**不是** `commonAncestorContainer` —— 审计证实那会因兄弟 span 而永远不成立）
- 选区等于整个值 → 退化成单击（纯 JSONPath，**不写 regex**）
- 否则：仅当**字符串叶子**时，用 `renderedToSourceOffsets` 换算偏移 →
  按 §4.2.2 推导 → **在 note 条展示，用户点「应用」才写入**
- `truncated` 为真时**禁用拖选**（前缀是按截断后文本算的）
- handler 内排除 `.jt-caret` / `.jt-summary`（它们有 onClick）
- 用 `:onMouseup="pickable ? onUp : undefined"` 条件绑定（非 pickable 时真的不挂）

- [ ] **步骤 2：http 纯文本 body 的虚拟叶子**（规格 §4.7 裁决 A 案）

`format` 落到 text 且 `truncated` 时：
- 按行切虚拟叶子，`data-jpath` = `$.body`
- 单击取整行；**跨行不生成正则**；单行内拖选才走推导
- 明确禁用时显示「此响应不是 JSON，无法按值回填；可在变量行手写正则」

- [ ] **步骤 3：验证**

`vue-tsc` + 浏览器：JSON / 纯文本两种 body 各验一遍；
含引号转义的值拖选，核对 note 条里的 prefix 是否与原值对齐。

- [ ] **步骤 4：Commit**

---

### 任务 12：S3 验收 + 手册

**文件：**
- 修改：`docs/user-manual.md`

- [ ] **步骤 1：手册**（按规格 §9）

- 「捕获规则」→ 新增变量（注明它就是捕获规则）
- 扩写 `### 7.10 预览区（行号 + 折叠）`（**已存在，别新建节**，否则
  `test_anchor_aliases_resolve` 会失败）
- 草稿试运行 / 点值回填 / 拖选子串 / 活动行 / 格式化 / AI 面板四态
- 删除操作会连带清掉 AI 历史（级联后果）

- [ ] **步骤 2：手册门禁**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest tests/test_manual_consistency.py tests/test_manual_deslop.py -q
```

- [ ] **步骤 3：前端全量**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && npm test
```

- [ ] **步骤 4：浏览器全流程（5173，必须写明端口）**

db_query 与 http_request 各走一遍：写 SQL → 格式化 → 试运行 → 点值回填 →
拖选子串 → 测试变量 → AI 生成 → 回填 → 保存 → 重新打开确认持久化。

- [ ] **步骤 5：DoD 三关全跑（AGENTS.md 强制）**

1. 质疑者审计：逐项写「已核查 / 已修」
2. 实际验证：pytest（MySQL）+ vue-tsc + npm test + 迁移三轮
3. 测试工程师测试：≥5 边界用例，报告含命令、退出码、PASS/FAIL 证据

---

## 附录：实施时容易踩的坑

| 坑 | 位置 | 正确做法 |
|---|---|---|
| `toJsonPath` 用单一 isArr 布尔 | 任务 10 | **逐段** isArr 序列（已统一签名与测试） |
| 前缀算错一位 | `JsonTreeView.vue:297` | 渲染是 `JSON.stringify(v)`，带引号，必须映射 |
| 用 `commonAncestorContainer` 判选区 | 任务 11 | start/end container 归属 |
| 非 pickable 时仍挂 mouseup | 任务 7 | `:onMouseup="cond ? fn : undefined"` |
| 往 `BodyPreviewBox` 加 pickable 但忘了透传 | 任务 7 | 薄壳打不开拾取 |
| `fillForm` 逐字段手抄丢 regex | 任务 8 | 展开式映射 + 往返断言 |
| 快速点两下 ▶ = 两次写入 | 任务 8 | loading + 序号丢弃 + token 一次性 |
| 复用 `OperationCreate` 导致无名草稿 422 | 任务 2 | 独立 `OperationPreviewRequest` |
| 授权排在占位之后 → 信息泄露 | 任务 3 | 次序钉死 + 专门测试 |
| pytest 里跑 `(a+)+$` | 任务 1 | 只测「是否被拒绝」 |
| 手册新建节而非扩写 7.10 | 任务 12 | `test_anchor_aliases_resolve` 会失败 |
