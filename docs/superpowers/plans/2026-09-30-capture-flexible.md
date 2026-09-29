# 捕获规则灵活性改造 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 让数据银行的结果预览里，点任何一类节点都能得到正确的 JSONPath；支持「只填正则」的捕获规则；拖选推导放宽到任意范围且必须测试通过才能应用；正则的作用对象是用户看到的那段文字。

**架构：** 核心是一份「零缩进规范 JSON 文本 `T`」的契约 —— 预览树渲染的文字逐字等于 `T`（已实测），所以拖选选区就是 `T` 的子串，合成出来的正则必然匹配。后端需要一个与 JS 逐字一致的序列化器（难点在数字格式，实测 6 类分歧）来产出 `T`。前端把「点=路径」「拖=正则」两条路都接到 `T` 上，并给拖选产物加「猜的」标记与测试闸。

**技术栈：** 后端 FastAPI + Pydantic v2 + Python `re`；前端 Vue 3 + TypeScript + Element Plus；测试 pytest（**必须 MySQL 全新空库**）+ `node --experimental-strip-types`（**无 jsdom/test-utils，CI 挂不了真组件**）。

**规格：** `docs/superpowers/specs/2026-09-30-capture-flexible-design.md`（含 §8 全部实测证据、§9 四条被推翻的假设）

---

## 全局硬性约束（每个任务都适用）

```bash
# 后端测试库：必须 MySQL 全新空库，AGENTS.md 禁止 sqlite
docker exec mockapi-mysql mysql -uroot -proot -e "DROP DATABASE IF EXISTS mockapi_cf; CREATE DATABASE mockapi_cf DEFAULT CHARSET utf8mb4 COLLATE utf8mb4_unicode_ci; GRANT ALL ON mockapi_cf.* TO 'mockuser'@'%'; FLUSH PRIVILEGES;"
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_cf .venv/bin/pytest tests/ -q

# 前端
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && npm test

# 浏览器只认 5173（主工作区 dev server）。禁止另起端口、禁止 worktree dev server
```

- **已知存量失败**（不是回归，不要修不要标）：`tests/test_bank.py::test_write_mysql_real_table`（硬编码连 `mockapi_test`、绕过 `MOCKAPI_DB_URL`）
- 临时脚本只放 `/tmp`
- 错误文案 vendor-neutral 中文，不出现 `re` 引擎原文、英文异常类名、500 逃逸
- **不要碰** `JsonTreeView` / `BodyPreviewBox` 在 `pickable=false` 时的任何行为（10 个使用方的护栏）
- **不要碰**其他会话的改动：`backend/tests/test_http_fns_ssrf.py`、`backend/tests/test_outbound_guard.py`

---

## 文件结构

| 文件 | 职责 |
|---|---|
| `backend/app/services/json_canonical.py`（**新建**） | 产出零缩进规范文本 `T`：JS 兼容数字 + JS 字符串转义 + `indent=0` 版式。**唯一真源**，被任务 2 消费 |
| `backend/tests/test_json_canonical.py`（**新建**） | 数字格式与版式的对拍测试 |
| `backend/app/schemas/bank.py` | `CaptureRule.path` 变可选；`max_rows` 默认 100→1000 |
| `backend/app/services/step_runner.py` | 只填正则的取值分支；缺 path 报错改判据；两处 `or 100` 兜底改 1000 |
| `frontend/src/utils/pickRule.ts` | 新增：选区→正则合成（纯函数）。既有 `toJsonPath` / `renderedToSourceOffsets` 不动 |
| `frontend/src/utils/captureTargets.ts`（**新建**） | 拖选目标判定（值内 vs 整段 `T`），纯函数、可单测 |
| `frontend/src/components/common/JsonTreeView.vue` | `pickable` 时给容器与键名挂 `data-jpath`；改正一条已错的注释 |
| `frontend/src/components/common/PickableBodyBox.vue` | 范围随模式；note 条「猜的」标记；「应用」测试闸 |
| `frontend/src/components/workbench/BankOpDialog.vue` | 接线；`max_rows` 初值 100→1000 |
| `frontend/scripts/pick-rule.test.mts` / `capture-targets.test.mts` | 纯函数断言 |
| `docs/user-manual.md` | 手册同步（AGENTS.md 独立门禁项） |

---

## 任务 1：后端零缩进规范文本 `T` 的序列化器

**文件：**
- 创建：`backend/app/services/json_canonical.py`
- 测试：`backend/tests/test_json_canonical.py`

- [ ] **步骤 1：编写失败的测试**

语料必须覆盖规格 §3.3 的 6 类数字分歧 + 中文 + emoji + 控制字符 + 引号/反斜杠/换行 + 空容器 + 深嵌套。断言是**性质**而非快照：

```python
def test_int_float_renders_without_dot():
    assert js_number(1.0) == "1"

def test_negative_zero_is_plain_zero():
    assert js_number(-0.0) == "0"

def test_small_exponent_uses_js_threshold():
    # JS 阈值是 <1e-6，Python 是 <1e-4 —— 1e-5 是分歧点
    assert js_number(1e-5) == "0.00001"
    assert js_number(1e-7) == "1e-7"

def test_large_exponent_uses_js_threshold():
    # JS 阈值是 >=1e21，Python 是 >=1e16 —— 1e16 是分歧点
    assert js_number(1e16) == "10000000000000000"
    assert js_number(1e21) == "1e+21"

def test_big_int_goes_through_double():
    # JS 的 Number 只有 53 位尾数
    assert js_number(12345678901234567890.0) == "12345678901234567000"

def test_canonical_is_zero_indent():
    assert canonical_text({"rows": [{"a": 1}]}) == '{\n"rows": [\n{\n"a": 1\n}\n],\n"row_count": 0}'.replace(",\n]", "\n]")

def test_empty_containers_inline():
    assert canonical_text({"a": {}, "b": []}) == '{\n"a": {},\n"b": []\n}'

def test_string_escaping_matches_js():
    # JS JSON.stringify 对非 ASCII 不转义
    assert canonical_text({"k": "中文🙂"}) == '{\n"k": "中文🙂"\n}'
    assert canonical_text({"k": 'a"b\\c'}) == '{\n"k": "a\\"b\\\\c"\n}'
    assert canonical_text({"k": "a\nb"}) == '{\n"k": "a\\nb"\n}'
```

再加一个**固定种子的随机对拍**（`random.seed(20260930)`，4000 个 `struct.unpack('<d', …)` 的
double + 边界值），断言 `canonical_text({"v": x})` 的数字段与 Python `repr` 无关、与
规格 §8 证据 1 的期望一致。**把随机语料写进测试而不是只测手挑样本。**

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_cf .venv/bin/pytest tests/test_json_canonical.py -q
```
预期：FAIL，`ModuleNotFoundError: No module named 'app.services.json_canonical'`

- [ ] **步骤 3：编写最少实现代码**

`backend/app/services/json_canonical.py`。数字格式化用 ECMA-262 `Number::toString` 的算法
（最短可回环十进制 + JS 指数阈值）。**以下实现已在 spike 中实跑验证：4011 个随机 double 与
Node `String(v)` 零分歧、600 个随机嵌套文档零分歧**，照抄：

```python
"""零缩进规范 JSON 文本 T（规格 §3）。

为什么需要它：预览树渲染的文字（零缩进）就是用户点选/拖选的对象，而真实 mock 渲染
路径上正则必须跑在**同一段文字**上。JsonTreeView 的缩进是 CSS 不是文字（实测每行
textContent 无前导空格），所以 T 必须是**零缩进**版 —— 带缩进会让跨行选区不再是 T
的子串，据此合成的正则会静默不匹配。
"""
from decimal import Decimal
from typing import Any

_INF_LITERAL = "1e400"        # 与 JsonTreeView.vue 的渲染约定一致
_NEG_INF_LITERAL = "-1e400"


def _digits_exp(x: float) -> tuple[str, int, int]:
    """最短可回环十进制的 (数字串, 位数 k, 十进制指数 n)，值 = 0.s × 10^n。"""
    _, digits, exp = Decimal(repr(x)).as_tuple()
    digits = list(digits)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop(); exp += 1
    while len(digits) > 1 and digits[0] == 0:
        digits.pop(0)
    s = "".join(map(str, digits))
    return s, len(s), len(s) + exp


def js_number(x: float) -> str:
    """ECMA-262 Number::toString。与 JS String(v) 逐字一致（已对拍验证）。"""
    if x != x:
        return "NaN"
    if x == float("inf"):
        return _INF_LITERAL
    if x == float("-inf"):
        return _NEG_INF_LITERAL
    if x == 0:
        return "0"                      # -0.0 也归这里（JS String(-0) === "0"）
    neg = x < 0
    if neg:
        x = -x
    s, k, n = _digits_exp(x)
    if k <= n <= 21:
        out = s + "0" * (n - k)
    elif 0 < n <= 21:
        out = s[:n] + "." + s[n:]
    elif -6 < n <= 0:
        out = "0." + "0" * (-n) + s
    elif k == 1:
        out = s + "e" + ("+" if n - 1 >= 0 else "-") + str(abs(n - 1))
    else:
        out = s[0] + "." + s[1:] + "e" + ("+" if n - 1 >= 0 else "-") + str(abs(n - 1))
    return "-" + out if neg else out
```

再加一个递归的 `canonical_text(obj) -> str`：字符串走 `json.dumps(v, ensure_ascii=False)`
（与 JS 转义一致，已验证）、数字走 `js_number`、容器按 `indent=0` 版式递归、每项之间
`,\n`、缩进恒为空串、`Decimal`/非有限按既有约定处理。

> ⚠️ `Decimal` 实测由 Pydantic 序列化成 JSON **字符串**，到不了这里；但仍要显式处理
> `Decimal`（`str(d)` 当字符串）而不是让它抛 `TypeError` 变 500。

- [ ] **步骤 4：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_cf .venv/bin/pytest tests/test_json_canonical.py -q
```
预期：全 PASS

- [ ] **步骤 5：判别力自证（不可省）**

把 `js_number` 的指数阈值改回 Python 的（`k <= n <= 16` / `-3 < n <= 0`），
**必须有测试变红**。改回来后复跑全绿。若没有测试变红，说明测试钉不住它 —— 补测试。

- [ ] **步骤 6：Commit**

```bash
git add backend/app/services/json_canonical.py backend/tests/test_json_canonical.py
git commit -m "feat(bank): 零缩进规范 JSON 文本 T 的序列化器（与 JS 逐字一致）"
```

---

## 任务 2：后端捕获契约 —— path 可选 + 只填正则 + max_rows 默认 1000

**文件：**
- 修改：`backend/app/schemas/bank.py:23`（`path` 变可选）、`:26`（描述）、`:156` `:202`（`max_rows` 默认）
- 修改：`backend/app/services/step_runner.py:1089-1107`（新增只填正则分支，**不动 search 分支**）、`:1137-1140`（报错判据）、`:1536` `:1614`（`or 100` 兜底）
- 测试：`backend/tests/test_bank_capture_regex.py`（已存在，追加）

- [ ] **步骤 1：编写失败的测试**

```python
# 只填正则：无 path，整段 T 上 finditer，多命中 → 列表
def test_regex_only_multi_match_returns_list():
    rules = [{"var": "names", "regex": r'"username":\s*"([^"]*)"'}]
    result = capture_values(SAMPLE_RESULT, rules)
    assert isinstance(result["names"], list) and len(result["names"]) == 3

# 只填正则：0 / 1 命中
def test_regex_only_zero_match_is_none():
    assert capture_values(SAMPLE, [{"var": "x", "regex": r'"nope":\s*(\S+)'}])["x"] is None

def test_regex_only_single_match_is_scalar():
    out = capture_values(SAMPLE, [{"var": "x", "regex": r'"row_count":\s*(\d+)'}])
    assert out["x"] == 1 and not isinstance(out["x"], list)

# path + 正则：一个字都不变 —— 仍是每值一个结果（search）
def test_path_plus_regex_still_one_per_value():
    rules = [{"var": "t", "path": "$.rows[*].h", "regex": r"Bearer\s+(\S+)"}]
    assert capture_values(THREE_TOKEN_ROWS, rules)["t"] == ["a", "b", "c"]

# 两者都空才报错
def test_neither_path_nor_regex_rejected():
    with pytest.raises(AppError, match="至少"):
        capture_values(SAMPLE, [{"var": "x"}])

# 存量规则逐字不变
def test_existing_rules_unchanged():  # 回归
    ...

# max_rows 默认 1000，且执行器兜底也是 1000（不是 100）
def test_max_rows_zero_falls_back_to_1000(): ...

# 无 path 时坏正则仍在 schema 层被拒（不因缺 path 而绕过体检）
def test_bad_regex_rejected_without_path(): ...
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_cf .venv/bin/pytest tests/test_bank_capture_regex.py -q
```
预期：新用例 FAIL

- [ ] **步骤 3：编写最少实现代码**

`schemas/bank.py`：
```python
path: str | None = Field(None, description="JSONPath，如 $.data.token；与 regex 至少要填一个")
```

`step_runner.py` 的 `capture_values`：把「缺 path 就抛」改成「path 与 regex 都空才抛」；
`path` 非空走原逻辑（**`rx.search` 分支逐字不动**）；`path` 为空时取 `canonical_text(result_json)`
作为唯一输入值，交给**新的** `finditer` 函数。

新函数要点：
- 顺序仍是承重的：**先 `ensure_safe_regex` 再 `re.compile` 再匹配**（`re2` 装不上，静态体检是唯一防线）
- `finditer` 全取；有捕获组取 group(1)，无捕获组取 group(0)
- **不受 `MAX_VALUE_LEN` 8000 限制**（规格 §6：实测 100 行 ≈ 22000 字符，8000 会挡死真实数据）
- 仍受 `MAX_PATTERN_LEN` 8000 限制
- `RecursionError` 与 `re.error` 都走「正则非法」分支，**不得 500 逃逸**
- 错误文案前缀沿用 `capture_rules[{var}]`，vendor-neutral 中文

`max_rows`：`schemas/bank.py:156` 与 `:202` 默认改 1000；`step_runner.py:1536` 与 `:1614` 的
`or 100` 改 `or 1000`（**漏这两处会让 `max_rows=0` 静默按 100 走**）。

- [ ] **步骤 4：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_cf .venv/bin/pytest tests/test_bank_capture_regex.py tests/test_bank.py tests/test_bank_preview_ep.py -q
```

- [ ] **步骤 5：判别力自证**

把 `finditer` 换回 `search` → 多命中那条测试必须变红；把两处 `or 1000` 改回 `or 100`
→ 兜底那条必须变红。复原后复跑全绿。

- [ ] **步骤 6：Commit**

```bash
git add backend/app/schemas/bank.py backend/app/services/step_runner.py backend/tests/test_bank_capture_regex.py
git commit -m "feat(bank): 捕获规则支持只填正则；max_rows 默认 1000"
```

---

## 任务 3：前端纯函数 —— 选区合成正则 + 拖选目标判定

**文件：**
- 修改：`frontend/src/utils/pickRule.ts`（追加导出，**既有三个函数一字不动**）
- 创建：`frontend/src/utils/captureTargets.ts`
- 测试：`frontend/scripts/pick-rule.test.mts`（已存在，追加）、`frontend/scripts/capture-targets.test.mts`（新建）

- [ ] **步骤 1：编写失败的测试**

```ts
// captureTargets：拖选目标由「本行有没有 path」决定
it('有 path → 目标是对值，范围限值内', () => {
  expect(dragTarget({ path: '$.rows[0].token', regex: '' })).toEqual({ kind: 'value' })
})
it('无 path 有 regex → 目标是整段 T，范围不限', () => {
  expect(dragTarget({ path: '', regex: 'x' })).toEqual({ kind: 'document' })
})
it('两者都空 → 不给推导入口', () => {
  expect(dragTarget({ path: '', regex: '' })).toEqual({ kind: 'none' })
})

// 合成正则：键值对 → 锚在键上
it('框住 "username": "viewer1" 生成锚键正则', () => {
  const r = synthRegexFromSelection('"username": "viewer1"')
  expect(r.regex).toBe('"username"\\s*:\\s*"([^"]*)"')
  expect(new RegExp(r.regex).test('{\n"username": "viewer1",\n}')).toBe(true)
})
it('键名里的正则元字符被转义', () => {
  const r = synthRegexFromSelection('"a.c": "v"')
  expect(new RegExp(r.regex).test('{"a.c": "v"}')).toBe(true)
  expect(new RegExp(r.regex).test('{"abc": "v"}')).toBe(false)  // 未转义就会误命中
})
// 合成正则：字面量
it('非键值对 → 字面量转义', () => {
  expect(synthRegexFromSelection('viewer1').regex).toBe('(viewer1)')
})
it('单符号也支持', () => {
  const r = synthRegexFromSelection('-')
  expect(r.regex).toBe('(-)')
  expect(new RegExp(r.regex).test('2026-09-14')).toBe(true)
})
it('跨行字面量能匹配零缩进 T（规格 §3.2 的直接收益）', () => {
  const T = '{\n"a": 1,\n"b": 2\n}'
  const sel = '"a": 1,\n"b": 2'
  const r = synthRegexFromSelection(sel)
  expect(new RegExp(r.regex).test(T)).toBe(true)
})
it('超长选区 → 明确报上限，不静默截断', () => {
  expect(() => synthRegexFromSelection("x".repeat(9000))).toThrow(/8000/)
})
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd frontend && node --experimental-strip-types scripts/capture-targets.test.mts
```
预期：FAIL，`synthRegexFromSelection is not a function`

- [ ] **步骤 3：编写最少实现代码**

`captureTargets.ts`：`dragTarget(rule)` 返回 `{kind:'value'|'document'|'none'}`，
**纯函数、无 Vue 依赖**（可被 `PickableBodyBox` 与测试共用）。

`pickRule.ts` 追加：
- `synthRegexFromSelection(sel: string)`：先试 `/^\s*("(?:[^"\\]|\\.)*")\s*:\s*(.+?)\s*[,}\]]?\s*$/`
  匹配键值对 → 用 `escapeRegex(key)` + `\s*:\s*` + 值模式（字符串值 `"([^"]*)"` /
  裸值 `([^\s,}\]]+)`）；否则 `(${escapeRegex(sel)})`。`escapeRegex` 要转义
  `.*+?^$()[]{}|\/` —— **不转义点号就会让 `"a.c"` 误命中 `"abc"`**（测试里已钉）。
- 长度超上限抛带「8000 字符」字样的错误。上限从 `pickRule.ts` **导出**为
  `export const MAX_CAPTURE_PATTERN_LEN = 8000`（与后端 `regex_guard.py:54` 的
  `MAX_PATTERN_LEN` 同值），测试 import 它 —— **不要在测试里写字面量 8000**，
  否则两处魔数会各自漂移。
- 追加到 `scripts/pick-rule.test.mts` 的断言清单表头，**并把该表的数字与实际条数对齐**
  （上一轮出现过三套对不上的计数数字）。

- [ ] **步骤 4：运行测试验证通过**

```bash
cd frontend && node --experimental-strip-types scripts/pick-rule.test.mts && node --experimental-strip-types scripts/capture-targets.test.mts
```

- [ ] **步骤 5：判别力自证**

把 `escapeRegex` 里的 `\.` 去掉 → 「键名里的元字符被转义」那条与「`a.c` 不误命中 `abc`」
必须变红。复原后复跑。

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/utils/pickRule.ts frontend/src/utils/captureTargets.ts frontend/scripts/pick-rule.test.mts frontend/scripts/capture-targets.test.mts frontend/package.json
git commit -m "feat(bank): 选区合成正则 + 拖选目标判定（纯函数）"
```

---

## 任务 4：JsonTreeView —— 可点节点从 1 类扩到 4 类

**文件：**
- 修改：`frontend/src/components/common/JsonTreeView.vue:331`（改正已错的注释）、`:370` 附近（容器与键名挂 `data-jpath`）

- [ ] **步骤 1：写失败的前端断言**

在 `frontend/scripts/` 新建或追加一组断言（纯 DOM 逻辑用 `walkJson` 的路径推导函数
`containerPathAt(depth)` 之类做单测；组件层靠任务 6 的浏览器差分）。

```ts
it('容器行在 pickable 时落 data-jpath，键名落自己值的路径', () => { ... })
it('根节点路径是 $', () => { expect(toJsonPath([])).toBe('$') })   // 已存在，防回归
```

- [ ] **步骤 2：运行验证失败**

- [ ] **步骤 3：实现**

只允许在 `props.pickable` 为真时新增属性。键名点击 → 其**值**的路径；容器点击 → 容器自己的
路径。**改正 `:331` 那条注释**（现在写着「容器行一律不落（点容器没有取值语义）」，是错的，
不改会让下一个人把功能删回去）。

- [ ] **步骤 4：`pickable=false` 的逐字节一致复验（不可省）**

这是 10 个使用方的护栏。必须有一条测试：对同一段文本，`pickable=false` 与
「加这个 prop 之前」的 DOM 快照逐字节一致。既有基线在
`frontend/scripts/pick-rule.test.mts` 或 JsonTreeView 自己的测试里，**复用它，不要另造**。

- [ ] **步骤 5：判别力自证**

把 `props.pickable ?` 的条件去掉（变成无条件落属性）→ 逐字节一致那条必须变红。

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/components/common/JsonTreeView.vue frontend/scripts
git commit -m "feat(bank): 预览树可点节点扩到键名/容器/根"
```

---

## 任务 5：PickableBodyBox + BankOpDialog 接线

**文件：**
- 修改：`frontend/src/components/common/PickableBodyBox.vue`
- 修改：`frontend/src/components/workbench/BankOpDialog.vue:745` `:949`（`max_rows` 初值 100→1000）

- [ ] **步骤 1-6**：实现 → 验证 → 自证 → commit，要点：

- `dragTarget(rule)` 决定框选范围：`value` 限值内（`renderedToSourceOffsets` 既有映射
  **一字不动**）、`document` 允许跨行（恒等映射，规格 §3.2/§5.2）
- note 条给推导产物加**「猜的」**标记；**「应用」在测试跑过之前禁用**（不可绕过的闸）
- **截断闸保留并扩展**：`PickableBodyBox.vue:213-220` 现有的「正文已截断，拖选推导已禁用」
  必须在 `document` 模式下同样生效 —— 否则用户拿截断视图推导、匹配的是全文
- 回填分派仍必须判 `kind`（`kind:'text'` 的 path 恒为 `$.body`、value 是整段正文，
  在 db 侧不是合法 `capture_rules`）
- `max_rows` 初值 100 → 1000，与后端默认一致
- **不得**改 `apply_capture_regex` 的 `path+正则` 语义

```bash
git add frontend/src/components/common/PickableBodyBox.vue frontend/src/components/workbench/BankOpDialog.vue
git commit -m "feat(bank): 拖选范围随模式、回填接线、max_rows 默认 1000"
```

---

## 任务 6：门禁与端到端验收

- [ ] **步骤 1：Node 不动点门禁（跨语言对拍，规格 §3.4）**

新建 `frontend/scripts/canonical-fixed-point.test.mts`：调用**真实后端**
（`POST /projects/{id}/bank-operations/preview`，`mockapi` MySQL 数据源）取 `T`，
在 Node 里断言「零缩进规范化(JSON.parse(T)) === T」。

语料必须覆盖规格 §3.3 的 6 类数字分歧 + 中文 + emoji + 控制字符 + 引号/反斜杠/换行 +
空容器 + 深嵌套。**探针跑在 5173、临时脚本放 /tmp；后端若需自起进程，验完关掉，
不许动别人那个 8000。**

- [ ] **步骤 2：浏览器差分 —— 树文字 == `T`**

在 5173 的真实组件里渲染同一段文本，取全部 `.jt-code` 的 `textContent` 按 `\n` 拼接，
与后端 `T` **逐行比对**。必须 0 不一致。

- [ ] **步骤 3：三种模式端到端（sqlite + MySQL 两个数据源各一遍）**

`只填 JSONPath` / `只填正则` / `两者都填`，各验证：点四类节点、跨行拖选、
「应用」在测试前禁用、命中多个得到列表、0 命中得到空、1 命中得到单值。

- [ ] **步骤 4：全量门禁**

```bash
docker exec mockapi-mysql mysql -uroot -proot -e "DROP DATABASE IF EXISTS mockapi_cf2; CREATE DATABASE mockapi_cf2 DEFAULT CHARSET utf8mb4 COLLATE utf8mb4_unicode_ci; GRANT ALL ON mockapi_cf2.* TO 'mockuser'@'%'; FLUSH PRIVILEGES;"
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_cf2 .venv/bin/pytest tests/ -q
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && npm test
```

- [ ] **步骤 5：复核上一轮的分页上限改动（不要采信它的报告）**

`67ce46a` 改了 4 处 `le=100→200` 并给 `client.ts` 加了 29 个 pydantic `type` 的中文映射。
**自己重跑**：项目列表选「200条/页」应真的加载 200 行且无提示；越界请求的提示应是中文
且点名 `page_size`、**不得出现** `less_than_equal` / `Input should be`。

- [ ] **步骤 6：Commit**

```bash
git add frontend/scripts
git commit -m "test(bank): 规范文本不动点门禁 + 树文字差分探针"
```

---

## 任务 7：用户手册同步（AGENTS.md 独立门禁项）

**文件：** `docs/user-manual.md`

- [ ] **步骤 1**：§7.10 补写：可点的四类节点（叶子/键名/容器/根）、点容器给容器自己的路径、
  只填正则、正则跑在预览那段文字上（所见即所得）、任意范围拖选 + 「猜的」+ 测试闸、
  截断时禁用推导、行数上限默认 1000
- [ ] **步骤 2**：§7.9「新增变量」条目补一句 path 可选
- [ ] **步骤 3**：跑门禁

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_t9 .venv/bin/pytest tests/test_manual_consistency.py tests/test_manual_deslop.py -q
```

⚠️ 这两个测试**不覆盖**本次新增内容（此前已核实），所以要**逐句核对描述与代码行为**，
并把每句的 `file:line` 依据写进报告。

- [ ] **步骤 4**：Commit

```bash
git add docs/user-manual.md
git commit -m "docs(bank): 手册补写点击/拖选/只填正则与行数上限默认 1000"
```

---

## 自检（写完计划后对照规格逐条过）

**规格覆盖度**

| 规格章节 | 对应任务 |
|---|---|
| §2 三种填法 + §2.1 契约变更 + §2.3 finditer 范围 | 任务 2 |
| §3 `T` 的定义 + §3.3 序列化 + §3.4 门禁 + §3.5 截断闸 | 任务 1、2、6 |
| §4 四类可点节点 + §4.2 爆炸半径 + §4.3 注释 | 任务 4 |
| §5 拖选范围随模式 + §5.2 两种映射 + §5.3 合成 + §5.4 猜的闸 | 任务 3、5 |
| §6 上限表 + §6.1 `or 100` 连带点 + §6.2 取舍 | 任务 2、5 |
| §7 契约变更清单 | 任务 2、4、5 |
| §10 测试策略 | 任务 1-6 各自的测试步骤 |
| §11 错误文案 | 任务 2、3 |

**无遗漏**：§1 非目标、§8 证据（作为任务的实现依据而非交付物）、§9 推翻记录（写进规格即可）、
§12 明确不做。

**类型一致性**：`dragTarget` / `synthRegexFromSelection` / `escapeRegex` / `js_number` /
`canonical_text` 五个新符号在计划里各有唯一定义处，后续任务引用一致。
前端上限统一走 `MAX_CAPTURE_PATTERN_LEN`（任务 3 在 `pickRule.ts` 导出），
**计划中不得再出现字面量 8000 的前端断言**。
