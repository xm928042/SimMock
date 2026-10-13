# Code 编辑器 vars.global 动态补全 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让用户在模板编辑器里输入 `${vars.global.` 时，能联想出当前项目的全局变量名（带说明），并顺带修好「补全弹窗从未能显示」这一既有阻塞。

**Architecture:** 三层分离——(1) 后端加一个 names-only 端点，只吐变量名与说明、不吐 value；(2) 前端把补全判据抽成不依赖 monaco 的纯函数模块，用仓里既有的 node 单测打法守住；(3) TemplateEditor 只做薄适配：动态 import suggestController 让弹窗能出现，再在既有 `provideCompletionItems` 里加一个 `vars.` 分支。数据经独立缓存模块注入，规避模块级闭包拿不到 projectId 的问题。

**Tech Stack:** FastAPI + SQLModel（后端）；Vue 3 SFC + monaco-editor 0.52.2（前端，**不新增依赖**）；测试用 `node --experimental-strip-types scripts/*.test.mts` 与 pytest。

**Spec:** 本计划即规格的唯一载体——「规格决策与审计证据」一节的每条结论都带 `file:line`，来自 2026-10-12 的前后端双路审计（前端 agent 另做了 /tmp Playwright 实测）。执行前读那一节；它同时是 Review Focus 的依据。

---

## 规格决策与审计证据（Spec 摘要）

### D1 `vars.global` 的数据源与范围
- 唯一落库源是 `mockplat_bank_variables` 表，**纯项目级**：`_load_global_vars` 只按 `project_id` 过滤，一把全捞、不按 scope/source 筛（`backend/app/routers/mock.py:289-296`）。
- `BankVariable` 模型**没有 api_id 列**（`backend/app/models/bank_variable.py:133-160`），`scope` 被钉死为 `Literal["project"]`（`backend/app/schemas/bank.py:370`）⇒ **补全范围钉死项目级全集**，不做「当前接口范围」。
- 请求期捕获（`scope=bank`）不落库、响应结束即消失，前端执行前无从知晓 ⇒ 不进补全。

### D2 变量元数据与命名约束
- 字段：`name`/`value`/`scope`/`source`/`description`/`updated_at`（`backend/app/models/bank_variable.py:133-160`；读出口 `VariableRead` 在 `backend/app/schemas/bank.py:383-393`）。
- 变量名受 `^[a-zA-Z_][a-zA-Z0-9_]*$` 约束（`backend/app/schemas/bank.py:18`，`max_length=100`）⇒ **可安全直接做补全 label/insertText，无需转义**。
- **没有 type 字段**（值落库前被序列化为字符串，`backend/app/services/project_var_writeback.py:40-46`）⇒ 补全里不得声称类型。
- `value` 常存 token/口令，列表页默认掩码（`frontend/src/views/ProjectVarsView.vue:12-14`；后端 `masked` 参数 `backend/app/routers/bank.py:1198`）⇒ **value 一律不进补全浮层**。

### D3 阻塞性发现：现有补全 provider 是死代码（已实测）
`TemplateEditor.vue:282` 注册了 `registerCompletionItemProvider`，但**全库没有任何一处 import suggest contribution**（monaco 引入点仅 6 处：`editor.api`×3、`hoverContribution`、`folding`、`sql.contribution`、`commands`）。monaco 0.52.2 中 suggest 控制器唯一注册点是 `node_modules/monaco-editor/esm/vs/editor/contrib/suggest/browser/suggestController.js:685`（`registerEditorContribution(..., BeforeFirstInteraction)`），模块不加载 = 控制器不存在 = 弹窗不可能出现。

实测证据（/tmp 临时 vite 工程 + Playwright，三变体对照）：
| 变体 | `getContribution('editor.contrib.suggestController')` | 键入 `he` 后 |
|---|---|---|
| A 仅 `editor.api`（= 现状） | **false** | 无弹窗 |
| B + `hoverContribution` | false（hover=true） | 无弹窗 |
| C + `suggestController` | **true** | `.suggest-widget` 弹出且含预期条目 |

另：`dist/` 产物中搜不到 `acceptSelectedSuggestion` / `hideSuggestWidget` / `toggleSuggestionDetails`，CSS 无 `.suggest-widget`（有 `.monaco-hover`，hover 已随 VarInput 静态引入进包）。

⇒ **Task 2 是一切可见性的公共前置**。在它完成前，往 provider 里加任何东西都看不见。`docs/superpowers/plans/2026-09-18-postman-tabs-var-highlight-plan.md:202` 写的「补全沿用已注册的全局 provider……同 LANG_ID 自动生效」这个假设不成立（漏了控制器加载这一环）。

### D4 注入机制：async 无障碍，数据通道是真空
- `provideCompletionItems` 已是 async（`TemplateEditor.vue:285`），且**现有代码已经在 await 后端数据**：`const functions = await ensureFunctions()`（`TemplateEditor.vue:321`）。hover 侧同样（`:396`）。
- 但 provider 闭包是**模块级**的（`:282`），拿不到 projectId / bankVars；`TemplateEditor` 的 props 只有 `modelValue / language / readonly`（`TemplateEditor.vue:45-49`）⇒ 需要独立数据通道。

### D5 `vars.global.` 前缀会让 monaco 过滤出空集
若只把动态项并进通用列表（`TemplateEditor.vue:342` 的 `[...fnItems, ...varItems]`），用户输入 `vars.global.` 时 word（`:297` 正则含 `.`）= `vars.global.`，monaco 按前缀过滤函数/变量列表得到空集，弹窗不出现。⇒ 必须像 `request.` 那样做**专用分支**（`:308-318` 是现成范式），并用 `filterText` 让匹配锚在全名上。

### D6 缓存缺陷（不能照抄）
`ensureFunctions`（`TemplateEditor.vue:206-220`）：首次成功即永久缓存，无 TTL、无失效入口。两个实证缺陷：
1. **失败即毒化**：`:217` 的 `.catch(() => [])` 只兜住 Promise，`_functionsCache` 不写值，但 `_functionsPromise` 一直是那个已 resolve 为 `[]` 的 Promise ⇒ 此后所有调用走 `:219` 返回同一个空数组，**一次网络失败 = 整个会话函数补全为空且无自愈**。
2. 后端变更不刷新，直到整页刷新。
另：`VarInput.vue:107` 在 `<script setup>` 顶层也调 `listFunctions()`，**每个实例挂载打一次请求、无模块级缓存**。

⇒ 新缓存必须：失败不写缓存（可重试）、按 projectId 键控、提供显式失效入口。

### D7 多实例语义（推广时的约束）
- provider 按 language id 全局注册（`LANG_ID` 在 `TemplateEditor.vue:91`，注册在 `:282`）；monaco 对同 language 的多个 provider 是**合并**语义 ⇒ 多组件各注册不会互相覆盖，但会**堆叠建议列表**，唯一排序手段是 `sortText`。
- `__varInput` 让路**只在 hover 侧存在**（设置 `VarInput.vue:333-334`，检查 `TemplateEditor.vue:359`）；completion provider 没有这个检查。
- `VarInput.vue` 没有自己的 completion provider，它在白嫖 LANG_ID 这套；它自建的 hover 是**每实例注册 + `model !== editor?.getModel()` 过滤 + unmount dispose**（`VarInput.vue:215-221`、`363`），注释 `:212-214` 写明原因：requestCtx/bankVars 是实例 prop，首挂载者闭包会给后挂实例喂过期上下文。**这是动态数据注入要抄的现成范式。**
- `TryRequestCard.vue:173/185/203` 与 `BankOpDialog.vue:238/411/447` 用的是裸 `<textarea class="op-code-input">`，没有 monaco model、没有 language id，语言级 provider 无从附着 ⇒ **不在本计划范围**（`BankOpDialog` 注释 `:35-38` 明确记录了为什么故意不用 TemplateEditor：SQL 会被模板 DSL 高亮）。

### D8 测试基础设施现状（已实证，非引用）
- 跑法：`cd frontend && node --experimental-strip-types scripts/X.test.mts`；整链 `npm test`。
- **实测 `npm test` 退出码 0、23 段「全部通过」、末段 `datetime-timezone` 正常执行**（2026-10-12 跑证）。⇒ 新测试**直接追加到链尾即可被执行**。
- ⚠️ `scripts/function-library-snippet.test.mts:8-12` 的头注声称「`&&` 链在第 13 段 `asset-library-edit.test.mts` 处短路，14~21 段从未被执行」——**该注释已过时**：单独跑第 13 段得 200 断言全绿 / 退出码 0，整链也跑完了末段。计划执行时**不要**复述这个错误结论；如顺手，把那条注释改掉（不属于本计划必需）。
- 仓里**没有 jsdom / 没有 @vue/test-utils**。既有打法（`scripts/function-library-snippet.test.mts:26-40` 头注）：用 `vue/compiler-sfc` 解出真 `<template>` → `compileTemplate` 编成 render → `vue/server-renderer` 渲成 HTML 断言；纯逻辑则直接 `import ... from '../src/utils/X.ts'`（见 `scripts/pick-rule.test.mts:16-21`）。
- 纯 TS 工具的单测脚手架（照 `scripts/pick-rule.test.mts:23-30` 与末行）：`let fails = 0; let checks = 0; function eq(actual, expected, label) {...}`，末行 `if (fails) { console.error(...); process.exit(1) }` + `console.log('全部通过（X：N 条断言）')`。

---

## Global Constraints

- **不新增任何 npm 依赖**（monaco-editor 0.52.2 已在；`vue/compiler-sfc`、`vue/server-renderer` 是 vue 包自己的公开子路径）。
- monaco 的「无 worker」策略不变：`MonacoEnvironment.getWorker` 返回空 shim（`TemplateEditor.vue:69-81`）。
- 主题只由 `TemplateEditor` 统一 `defineTheme`；任何组件不得自带 light 主题（`VarInput.vue:316-317` 实证：自带 light 会在重挂时把全页翻白）。
- 语言注册保持幂等（已存在则连 monarch 都跳过，「先挂载者赢」，`VarInput.vue:66-90`）。
- **`value` 一律不进补全浮层**（D2）。
- 补全范围钉死项目级，不做接口级（D1）。
- 变量名/命名空间标识符才触发补全；出现空格、引号、运算符即让路（避免挡视线）。
- 改 `.vue` 后必须跑 `npm run build`（`vue-tsc` 不编译模板，模板语法错会全绿）。
- 每个 task 独立 commit；不允许批量提交未验证的改动。

## Review Focus

1. **`vars.global.` 键入时变量列表还没拉到**（异步竞态）→ 预期：弹窗出现（可空），不是崩、不是白屏、不是永远不出现。测试落在 Task 5 Step 1。
2. **mock 请求写回冒出补全里没有的新变量名**（`project_var_writeback.py:49-165`，无任何推送信号）→ 预期：不影响已弹出的列表，下次刷新后出现；不得崩溃。测试落在 Task 5 Step 1。
3. **项目 A 切到项目 B**（两个项目的变量 id 会撞车，`ProjectVarsView.vue:747-763` 正是为此清缓存）→ 预期：绝不显示 A 的变量名。测试落在 Task 3 Step 1。
4. **一次网络失败**→ 预期：本次补全为空，但下次重试能恢复（对照 D6 的毒化缺陷）。测试落在 Task 3 Step 1。
5. **多个编辑器实例并存 + VarInput 白嫖同一 provider**（合并语义堆叠；`ExampleEditor.vue:447` 与 `:508` 就有两个 TemplateEditor）→ 预期：同名项不重复出现；切项目后不泄漏上一个项目的数据。测试落在 Task 3 Step 1 与 Task 5 Step 1。

---

## File Structure

| 文件 | 责任 | 归属 Task |
|---|---|---|
| `backend/app/schemas/bank.py` | 新增 `VariableNameItem` / `VariableNamePage`（只含 name/description/source/updated_at，**无 value**） | 1 |
| `backend/app/routers/bank.py` | 新增 `GET /projects/{id}/bank-variables/names` | 1 |
| `backend/tests/test_bank_variable_names.py` | 新端点的 pytest | 1 |
| `frontend/src/components/workbench/TemplateEditor.vue` | 动态 import suggestController（修死代码）；接入 `vars.` 分支；新增 `projectId` prop | 2、5 |
| `frontend/src/utils/tplCompletion.ts` | **纯逻辑**：`vars.` 家族分支判定 + 补全种子构造 + 替换区间计算（不 import monaco） | 3 |
| `frontend/scripts/tpl-completion.test.mts` | 上述纯逻辑的 node 单测 | 3 |
| `frontend/src/utils/bankVarNames.ts` | 数据通道：拉取名名单 + 按 projectId 键控缓存 + 显式失效 + 失败不毒化 | 4 |
| `frontend/scripts/bank-var-names.test.mts` | 缓存语义的 node 单测 | 4 |
| `frontend/src/api/bank.ts` | 新增 `listBankVarNames(projectId)` | 4 |
| `frontend/src/components/workbench/ExampleEditor.vue` | 把 `props.projectId` 透传给两处 `<template-editor>` | 5 |
| `frontend/package.json` | `test` 链尾追加一段 | 3、4 |
| `backend/app/routers/mock.py` | `vars_ctx` 挂 `global` + 白名单加 `vars.global.` | 6 |
| `backend/app/template/context.py` | 保证 `global` 子字典 + 文档 | 6 |
| `frontend/src/utils/varTokens.ts` | `classifyInner` 认 `vars.global.` | 6 |
| `docs/user-manual.md` | §7.4/§6.2 改述 `vars.global` | 6 |

---

## Task 1: 后端 names-only 端点

**Files:**
- Modify: `backend/app/schemas/bank.py`（在 `VariableRead`（`:383-393`）之后追加两个 schema）
- Modify: `backend/app/routers/bank.py`（在 `list_variables`（`:1184`）之后追加端点）
- Create: `backend/tests/test_bank_variable_names.py`

**Interfaces:**
- Consumes: `ProjectDep` / `SessionDep`（`backend/app/deps.py`）、`BankVariable`（`backend/app/models/bank_variable.py:133-160`）、`select`（`bank.py:17` 已导入）
- Produces: `GET /api/v1/projects/{project_id}/bank-variables/names` → `VariableNamePage{ items: VariableNameItem[] }`；`VariableNameItem{ name: str, description: str | None, source: str, updated_at: datetime | None }`。前端 Task 4 消费它。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_bank_variable_names.py`：

```python
"""names-only 端点：补全数据源。三条不变式——
   1) 只吐名字不吐 value（value 常存 token，掩码口径）
   2) 项目隔离（A 的变量不出现在 B 的名册里）
   3) 不分页也不截断（补全要的是全集，>200 也不能墙）
"""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _mk_project():
    r = client.post("/api/v1/projects", json={"name": "names-probe"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _mk_var(pid: int, name: str, value: str, desc: str | None = None):
    payload = {"name": name, "value": value, "scope": "project"}
    if desc is not None:
        payload["description"] = desc
    r = client.post(f"/api/v1/projects/{pid}/bank-variables", json=payload)
    assert r.status_code == 201, r.text


def test_names_endpoint_omits_value_and_keeps_description():
    pid = _mk_project()
    _mk_var(pid, "auth_token", "sk-SECRET-SHOULD-NEVER-LEAK", desc="登录态 token")

    r = client.get(f"/api/v1/projects/{pid}/bank-variables/names")
    assert r.status_code == 200, r.text
    body = r.json()

    # 1) value 不在响应里（这是本端点存在的全部理由）
    assert "value" not in body["items"][0]
    assert "sk-SECRET" not in r.text

    # 名字与说明在，补全浮层要靠它们
    item = body["items"][0]
    assert item["name"] == "auth_token"
    assert item["description"] == "登录态 token"
    assert item["source"] in {"手动", "自动写入"}


def test_names_endpoint_is_project_scoped():
    pid_a = _mk_project()
    pid_b = _mk_project()
    _mk_var(pid_a, "only_in_a", "1")

    r = client.get(f"/api/v1/projects/{pid_b}/bank-variables/names")
    assert r.status_code == 200, r.text
    assert [i["name"] for i in r.json()["items"]] == []


def test_names_endpoint_returns_full_set_beyond_page_cap():
    """落库 205 个：list_variables 的 page_size 上限是 200，会被墙；
    names 端点服务于补全，必须一把全给。"""
    pid = _mk_project()
    for i in range(205):
        _mk_var(pid, f"v{i:03d}", "x")

    r = client.get(f"/api/v1/projects/{pid}/bank-variables/names")
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 205


def test_names_endpoint_requires_member():
    """非成员 403（与 list_variables 的 require_member 口径一致）。"""
    r = client.get("/api/v1/projects/999999/bank-variables/names")
    assert r.status_code in (403, 404), r.text
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && python -m pytest tests/test_bank_variable_names.py -x -q`
Expected: FAIL，报 404 Not Found（路由不存在）。

- [ ] **Step 3: 加 schema**

在 `backend/app/schemas/bank.py` 的 `VariableRead`（`:383-393`）之后追加：

```python
class VariableNameItem(BaseModel):
    """补全用的变量元数据。**刻意没有 value**：变量常存 token/口令，
    列表页默认就是掩码口径（见 ProjectVarsView 头部约定），
    补全浮层更不该把它显示出来。
    """

    name: str
    description: str | None = None
    source: str = "手动"
    updated_at: datetime | None = None


class VariableNamePage(BaseModel):
    items: list[VariableNameItem]
```

- [ ] **Step 4: 加端点**

在 `backend/app/routers/bank.py` 的 `list_variables`（`:1184`）之后追加：

```python
@router.get("/projects/{project_id}/bank-variables/names", response_model=VariableNamePage)
async def list_variable_names(project: ProjectDep, session: SessionDep):
    """本项目全局变量名册（**只含名字与说明，不含 value**）。

    服务对象是模板编辑器的自动补全：用户输入 ``${vars.global.`` 时联想变量名。
    与 ``list_variables`` 的差别只有两点，都是为这个用途服务的：

    - **不返回 value**（见 ``VariableNameItem`` 的 docstring）
    - **不分页**：``list_variables`` 的 ``page_size`` 上限 200，变量多的项目
      会被墙；补全要的是全集，墙掉的那批恰好是用户想引用的。

    权限与 ``list_variables`` 一致：项目成员（require_member，非成员 403）。
    """
    rows = (
        await session.execute(
            select(BankVariable)
            .where(BankVariable.project_id == project.id)
            .order_by(BankVariable.name)
        )
    ).scalars().all()
    return VariableNamePage(
        items=[
            VariableNameItem(
                name=r.name,
                description=r.description,
                source=r.source,
                updated_at=r.updated_at,
            )
            for r in rows
        ]
    )
```

把 `VariableNameItem, VariableNamePage` 加进 `bank.py` 里 `from app.schemas.bank import (...)` 的导入列表（与 `VariablePage`/`VariableRead` 同一处）。

- [ ] **Step 5: 跑测试确认通过**

Run: `cd backend && python -m pytest tests/test_bank_variable_names.py -q`
Expected: PASS，4 passed。

- [ ] **Step 6: 回归**

Run: `cd backend && python -m pytest tests/test_bank.py tests/test_bank_variable_source.py tests/test_bank_variable_size.py -q`
Expected: 与改动前同数（SQLite 上约 50 条既有失败属基线，见 CLAUDE.md；按失败函数体归因，确认无新增）。

- [ ] **Step 7: Commit**

```bash
git add backend/app/schemas/bank.py backend/app/routers/bank.py backend/tests/test_bank_variable_names.py
git commit -m "feat(bank): 加 names-only 变量名册端点，供模板补全使用"
```

---

## Task 2: 加载 suggestController，让补全弹窗能显示（修死代码）

> 这是 D3 的修复，也是后续所有可见性验证的公共前置。改动极小，但**没有它 Task 5 全都不见**。

**Files:**
- Modify: `frontend/src/components/workbench/TemplateEditor.vue:513-527`（monaco 动态 import 区段）

**Interfaces:**
- Consumes: 既有 `await import('monaco-editor/esm/vs/editor/editor.api')`（`:513`）与 folding contribution 的 try/catch 降级范式（`:524`）
- Produces: suggest 控制器就位 ⇒ `monaco.languages.registerCompletionItemProvider`（`:282`）注册的 provider 从死代码变为活的；Task 5 的分支随之可见。

- [ ] **Step 1: 写守卫测试（防回归被删）**

`frontend/scripts/suggest-contrib-loaded.test.mts`：

```ts
// 守卫：suggest contribution 必须被加载。
//
// 为什么值得一个文件：2026-10-12 审计 + /tmp Playwright 实测发现，本仓的
// registerCompletionItemProvider（TemplateEditor.vue:282）注册的 provider
// **从来没能被调用过** —— 全库没有一处 import suggest contribution，
// monaco 0.52.2 的 suggest 控制器唯一注册点是
// contrib/suggest/browser/suggestController.js:685，模块不加载 = 控制器不存在
// = 补全弹窗不可能出现。实测三变体对照：仅 editor.api → getContribution
// ('editor.contrib.suggestController') 为 false；+suggestController → true
// 且键入后 .suggest-widget 真弹出。
//
// 本守卫只断「导入语句还在」（真正的弹出效果要浏览器，见计划文档的
// 「人工验收」节）。去掉这行 import 会让所有补全静默失效——正是本次要防的。
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const src = readFileSync(
  join(here, '..', 'src', 'components', 'workbench', 'TemplateEditor.vue'),
  'utf8',
)

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}

// 1) suggest contribution 的动态 import 必须在
eq(
  /contrib\/suggest\/browser\/suggestController(\.js)?['"]/.test(src),
  true,
  'TemplateEditor 必须动态引入 suggestController',
)

// 2) 且必须是「失败不阻断」的降级写法（与 folding 同范式）：
//    包一层 try/catch，加载失败只告警、不让编辑器整体挂掉
const suggestImportIdx = src.search(/contrib\/suggest\/browser\/suggestController/)
const around = src.slice(Math.max(0, suggestImportIdx - 400), suggestImportIdx + 200)
eq(/try\s*\{/.test(around), true, 'suggestController 的 import 外层有 try（降级不阻断）')
eq(/catch/.test(around), true, '且有对应 catch（与 folding 同范式）')

// 3) 不得退回静态 import：那会把 suggest 打进首屏 chunk，
//    而本文件的策略是「编辑器相关一律动态 import」
eq(/^import .*suggestController/m.test(src), false, '不得改成静态 import（避免进首屏 chunk）')

if (fails) {
  console.error(`\nsuggest-contrib-loaded：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（suggest-contrib-loaded：${checks} 条断言）`)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && node --experimental-strip-types scripts/suggest-contrib-loaded.test.mts`
Expected: FAIL，第 1 条断言失败（`false !== true`）。

- [ ] **Step 3: 加载 suggestController**

在 `frontend/src/components/workbench/TemplateEditor.vue` 的 folding contribution 那段（`:518-527`）之后紧接插入：

```ts
  // suggest contribution：**补全弹窗的渲染部件**。
  // editor.api 精简入口只带 format/folding 这类，不含 suggest 控制器。
  // 2026-10-12 实证（/tmp vite + Playwright 三变体对照）：只引 editor.api 时
  //   getContribution('editor.contrib.suggestController') === false，
  //  registerCompletionItemProvider 注册的 provider 是**死代码**（provider 在，
  // 但调用它并渲染列表的部件不存在，弹窗不可能出现）；补引 suggestController
  // 后为 true，键入 'he' 后 .suggest-widget 实际弹出。
  // 动态引入（与 editor.api 同模块图），失败不阻断编辑器（降级为无补全）。
  try {
    await import('monaco-editor/esm/vs/editor/contrib/suggest/browser/suggestController.js')
  } catch (e) {
    console.warn('[TemplateEditor] suggest contribution 加载失败，补全不可用', e)
  }
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd frontend && node --experimental-strip-types scripts/suggest-contrib-loaded.test.mts`
Expected: PASS，`全部通过（suggest-contrib-loaded：3 条断言）`。

- [ ] **Step 5: 确认真的进了包（不能只看源码）**

Run:
```bash
cd frontend && npm run build && grep -c "acceptSelectedSuggestion" dist/assets/*.js && grep -c "suggest-widget" dist/assets/*.css
```
Expected: 两个 grep 都 ≥1（控制器命令 ID 与弹窗 CSS 都在产物里）。若为 0，说明 import 没进模块图，回 Step 3 检查路径。

- [ ] **Step 6: 记录包体增量**

Run: `cd frontend && du -sk dist/assets | tail -1`
Expected: 记录数值写进 commit message（本项目在意包体，注释 `TemplateEditor.vue:11-13` 记录了省 +3MB 的决策，要有对照）。

- [ ] **Step 7: 入链**

在 `frontend/package.json` 的 `test` 脚本**末尾**（`&& node --experimental-strip-types scripts/datetime-timezone.test.mts` 之后）追加：
`&& node --experimental-strip-types scripts/suggest-contrib-loaded.test.mts`

- [ ] **Step 8: Commit**

```bash
git add frontend/src/components/workbench/TemplateEditor.vue frontend/scripts/suggest-contrib-loaded.test.mts frontend/package.json
git commit -m "fix(editor): 加载 suggestController，修掉补全弹窗从未能显示的死代码"
```

---

## Task 3: 纯逻辑模块 tplCompletion.ts + TDD

**Files:**
- Create: `frontend/src/utils/tplCompletion.ts`
- Create: `frontend/scripts/tpl-completion.test.mts`

**Interfaces:**
- Consumes: 无（不 import monaco、不 import api）——这是它能在 node 里单测的前提
- Produces:
  - `type VarsMatch = { level: 'namespace'; typed: string } | { level: 'members'; typed: string }`
  - `matchVarsPrefix(inner: string): VarsMatch | null`
  - `buildVarsNamespaceSeeds(token: string): CompletionSeed[]`
  - `buildGlobalVarSeeds(vars: BankVarMeta[], typed: string): CompletionSeed[]`
  - `typedReplaceRange(lineNumber: number, column: number, typed: string): PlainRange`
  - `interface BankVarMeta { name: string; description?: string | null; source?: string | null }`
  - `interface CompletionSeed { label; kind; insertText; detail?; documentation?; filterText?; sortText? }`
  - `interface PlainRange { startLineNumber; startColumn; endLineNumber; endColumn }`
  - 常量 `GLOBAL_VAR_PREFIX = 'vars.global.'`

- [ ] **Step 1: 写失败测试**

`frontend/scripts/tpl-completion.test.mts`：

```ts
// vars. 家族补全的纯逻辑。判据全是字符串运算，抽出来才能在没有 jsdom /
// 没有 monaco 的 node 里守住（本仓 scripts/*.test.mts 的既有打法）。
//
// 跑法：cd frontend && node --experimental-strip-types scripts/tpl-completion.test.mts
// 预期末行「全部通过（tpl-completion：N 条断言）」，退出码 0。
//
// ============================ 断言清单 ============================
//   matchVarsPrefix       分支判定 22 条（root / namespace / members / 让路）
//   buildVarsNamespaceSeeds  6 条（含 token==='vars' 必须补点的陷阱）
//   buildGlobalVarSeeds   14 条（过滤 / 说明回退 / sortText 分组 / value 不出现）
//   typedReplaceRange      6 条（区间算术，含 1-based 列边界）
// =================================================================
import {
  matchVarsPrefix,
  buildVarsNamespaceSeeds,
  buildGlobalVarSeeds,
  typedReplaceRange,
  GLOBAL_VAR_PREFIX,
  type BankVarMeta,
} from '../src/utils/tplCompletion.ts'

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  const a = JSON.stringify(actual)
  const b = JSON.stringify(expected)
  if (a !== b) {
    fails++
    console.error(`✗ ${label}\n    期望 ${b}\n    实得 ${a}`)
  }
}

// ---- matchVarsPrefix：分支判定 ----
{
  const m = (s: string) => matchVarsPrefix(s)
  // root / namespace 级：还在打命名空间
  eq(m('vars'), { level: 'namespace', typed: '' }, "'vars' → namespace")
  eq(m('vars.'), { level: 'namespace', typed: '' }, "'vars.' → namespace")
  eq(m('vars.g'), { level: 'namespace', typed: 'g' }, "'vars.g' → namespace typed=g")
  eq(m('vars.gl'), { level: 'namespace', typed: 'gl' }, "'vars.gl' → namespace")
  eq(m('vars.global'), { level: 'namespace', typed: 'global' }, "'vars.global'（无点）→ 仍是 namespace")
  eq(m('vars.globalX'), { level: 'namespace', typed: 'globalX' }, "'vars.globalX' → namespace")
  // members 级：该列变量名了
  eq(m('vars.global.'), { level: 'members', typed: '' }, "'vars.global.' → members 空 typed")
  eq(m('vars.global.a'), { level: 'members', typed: 'a' }, "'vars.global.a' → members typed=a")
  eq(m('vars.global.auth_to'), { level: 'members', typed: 'auth_to' }, "部分变量名 → members")
  // 让路：不是 vars 家族 / 标识符已断
  eq(m('myvars.global.'), null, "'myvars.' 不是 vars 家族")
  eq(m('varsx.global.'), null, "'varsx' 不是 vars 家族")
  eq(m('request.vars'), null, "表达式中间的不算")
  eq(m('vars.global.au '), null, "typed 含空格 → 表达式已往下走，让路")
  eq(m('vars.global.au + 1'), null, "含运算符 → 让路")
  eq(m('vars.global.au"'), null, "含引号 → 让路")
  eq(m(''), null, "空串 → null")
  // 末尾 token 语义：与既有 request. 分支一致（TemplateEditor.vue:297 取末尾词）
  eq(m('x + vars.global.au'), { level: 'members', typed: 'au' }, "表达式末尾的 vars.global.au 仍命中")
  eq(m('json_parse(b).vars'), null, "函数调用链尾部的 vars 不是命名空间")
}

// ---- buildVarsNamespaceSeeds：含「token==='vars' 必须补点」的陷阱 ----
{
  const one = (token: string) => {
    const s = buildVarsNamespaceSeeds(token)
    eq(s.length, 1, `token=${token} 只提示一项`)
    return s[0]
  }
  // 陷阱：token 正好是 'vars'（还没打点）时，插进去必须自带点，
  // 否则会得到 'varsglobal' 这种坏串
  eq(one('vars').insertText, '.global', "token='vars' → insertText 必须补点")
  eq(one('vars.').insertText, 'global', "token='vars.' → 不补点")
  eq(one('vars.g').insertText, 'global', "token='vars.g' → 不补点（g 会被区间替换掉）")
  eq(one('vars.').label, 'global', "label 是 global")
  eq(one('vars.g').filterText, 'global', "filterText 锚在全名上")
}

// ---- buildGlobalVarSeeds ----
{
  const VARS: BankVarMeta[] = [
    { name: 'auth_token', description: '登录态 token', source: '手动' },
    { name: 'auth_expired', description: null, source: '手动' },
    { name: 'user_id', description: '当前用户', source: '自动写入' },
  ]
  const labels = (typed: string) => buildGlobalVarSeeds(VARS, typed).map((s) => s.label)

  eq(labels(''), ['auth_expired', 'auth_token', 'user_id'], "空 typed → 全量（排序后）")
  eq(labels('auth'), ['auth_expired', 'auth_token'], "前缀过滤")
  eq(labels('auth_t'), ['auth_token'], "更短前缀")
  eq(labels('nope'), [], "无匹配 → 空列表（不是崩）")

  // 排序：手动维护的排在接口写回的前面（写回项是运行时副产品）
  const sorted = buildGlobalVarSeeds(VARS, '')
  eq(sorted[0].sortText?.startsWith('0_'), true, "首位是手动的（sortText 0_ 前缀）")
  eq(sorted[sorted.length - 1].sortText?.startsWith('1_'), true, "末位是自动写入的（1_ 前缀）")

  // detail 回退链：有 description 用它；没有则按 source 给一句话
  const byName = Object.fromEntries(buildGlobalVarSeeds(VARS, '').map((s) => [s.label, s]))
  eq(byName['auth_token'].detail, '登录态 token', "有 description → 用作 detail")
  eq(byName['auth_expired'].detail, '全局变量', "无 description + 手动 → 回退「全局变量」")
  eq(byName['user_id'].detail, '全局变量（来自接口写回）', "无 description + 自动写入 → 标注来源")
  eq(byName['auth_token'].documentation, '登录态 token', "documentation 同步给（hover 也吃它）")
  eq(byName['auth_expired'].documentation, undefined, "无 description 时 documentation 为 undefined")

  // filterText 必须是全名：monaco 默认按光标处单词过滤，而区间只覆盖 typed
  eq(byName['auth_token'].filterText, 'auth_token', "filterText 锚全名，规避前缀过滤空集")
  eq(byName['auth_token'].insertText, 'auth_token', "insertText 是全名（区间只替换 typed 那段）")
  eq(byName['auth_token'].kind, 'Variable', "kind=Variable")

  // 安全：value 永不进种子（本结构里根本没有 value 字段）
  eq(JSON.stringify(buildGlobalVarSeeds(VARS, '')).includes('sk-'), false, "种子里不出现 value")

  // 常量
  eq(GLOBAL_VAR_PREFIX, 'vars.global.', "前缀常量")
}

// ---- typedReplaceRange：区间算术 ----
{
  // monaco 列是 1-based；光标在第 10 列时，前 3 个字符占 7/8/9 列
  eq(typedReplaceRange(3, 10, 'abc'), { startLineNumber: 3, startColumn: 7, endLineNumber: 3, endColumn: 10 }, "typed='abc' → 替换 7..10")
  eq(typedReplaceRange(3, 10, ''), { startLineNumber: 3, startColumn: 10, endLineNumber: 3, endColumn: 10 }, "空 typed → 零宽区间")
  eq(typedReplaceRange(1, 1, ''), { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 1 }, "行首零宽")
  eq(typedReplaceRange(1, 2, 'a'), { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 2 }, "单字符 → 起点不低于 1")
  // 防御：typed 比列还长（理论上不该发生）时不允许算出 0 或负列
  eq(typedReplaceRange(1, 1, 'abc').startColumn, 1, "越界时起点钳到 1")
}

if (fails) {
  console.error(`\ntpl-completion：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（tpl-completion：${checks} 条断言）`)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && node --experimental-strip-types scripts/tpl-completion.test.mts`
Expected: FAIL，模块不存在（`ERR_MODULE_NOT_FOUND`）。

- [ ] **Step 3: 写实现**

`frontend/src/utils/tplCompletion.ts`：

```ts
/**
 * 模板编辑器补全的**纯逻辑层**——不 import monaco、不 import api。
 *
 * 为什么必须抽出来：补全的判据（光标是否在 `${}` 内、是否该弹变量名、该替换
 * 哪一段）全是字符串运算，而 monaco 的 provider 注册 / Range / 编辑器实例都是
 * 副作用。混在一个 SFC 里就只能靠浏览器手测——本仓没有 jsdom、没有
 * @vue/test-utils，`scripts/*.test.mts` 的既有打法也碰不到 monaco 运行时。
 * 于是这一层独立成文件，判据由 node 单测守住，SFC 只做薄适配。
 */

/** 一条全局变量的补全元数据。**刻意不带 value**：变量常存 token/口令，
 *  列表页默认就是掩码口径（ProjectVarsView 头部约定），补全浮层更不该显示。 */
export interface BankVarMeta {
  name: string
  description?: string | null
  source?: string | null
}

/** 纯区间（不依赖 monaco.Range，适配层再转）。 */
export interface PlainRange {
  startLineNumber: number
  startColumn: number
  endLineNumber: number
  endColumn: number
}

export type SeedKind = 'Function' | 'Field' | 'Variable'

/** 一条补全种子。字段与 monaco CompletionItem 同名同义，适配层只做透传 + 补 range。 */
export interface CompletionSeed {
  label: string
  kind: SeedKind
  insertText: string
  detail?: string
  documentation?: string
  filterText?: string
  sortText?: string
}

/** `vars.global.` 字面前缀。后端口径见 routers/mock.py::_load_global_vars（按 project_id 全量）。 */
export const GLOBAL_VAR_PREFIX = 'vars.global.'

export type VarsMatch =
  | { level: 'namespace'; typed: string }
  | { level: 'members'; typed: string }

/**
 * 取 `${` 之后到光标这段文本的**末尾 token**（可能带点）及其起始下标。
 * 与 TemplateEditor 里 request. 分支取词的正则同源，保证两条分支口径一致。
 * 下标用于排除「属性访问」：`json_parse(b).vars` 的末尾 token 也是 `vars`，
 * 但它取的是某个对象的 vars 属性，不是 vars 命名空间。
 */
function trailingTokenAt(inner: string): { token: string; start: number } {
  const m = /([a-zA-Z_][a-zA-Z0-9_.]*)$/.exec(inner)
  return m ? { token: m[1], start: m.index } : { token: '', start: -1 }
}

/** 标识符片段（可能为空串）。出现空格/引号/运算符即算「表达式已往下走」。 */
function isIdentFragment(s: string): boolean {
  return s === '' || /^[a-zA-Z0-9_]*$/.test(s)
}

/**
 * `vars.` 家族的分支判定。
 *
 * - `vars` / `vars.` / `vars.g` / `vars.global` → **namespace** 级：提示 `global`
 * - `vars.global.` / `vars.global.au` → **members** 级：提示变量名
 * - 其它（`myvars.` / `varsx` / 含空格运算符）→ null，交回通用分支
 *
 * 为什么 `vars.global`（无点）算 namespace 而不是 members：此刻用户还没打点，
 * 若直接给变量名，选中后会插入成 `vars.globalauth_token`。
 */
export function matchVarsPrefix(inner: string): VarsMatch | null {
  const { token, start } = trailingTokenAt(inner)
  // 必须是独立的 vars 标识符：后面跟点或直接结束
  if (!/^vars(\.|$)/.test(token)) return null
  // 且前面不能是点：`json_parse(b).vars` 是属性访问，不是命名空间
  if (start > 0 && inner[start - 1] === '.') return null

  const rest = token.slice(4) // 去掉 'vars'

  // 已深入到 global 之后
  if (rest.startsWith('.global')) {
    const tail = rest.slice(7) // 去掉 '.global'
    if (tail === '') {
      // 'vars.global' —— 还没打点，仍是命名空间级
      return { level: 'namespace', typed: 'global' }
    }
    if (tail[0] !== '.') {
      // 'vars.globalX' —— 还在打命名空间
      return { level: 'namespace', typed: tail }
    }
    const typed = tail.slice(1) // 'vars.global.au' → 'au'
    if (!isIdentFragment(typed)) return null
    return { level: 'members', typed }
  }

  // 命名空间级：'vars' / 'vars.' / 'vars.g' / 'vars.gl'
  const typed = rest.startsWith('.') ? rest.slice(1) : rest
  if (!isIdentFragment(typed)) return null
  return { level: 'namespace', typed }
}

/**
 * namespace 级的种子：提示 `global`。
 *
 * `token === 'vars'` 时 insertText 必须自带点：此时光标紧跟在 `vars` 之后，
 * 区间是零宽的，插 `global` 会得到 `varsglobal`。
 */
export function buildVarsNamespaceSeeds(token: string): CompletionSeed[] {
  return [
    {
      label: 'global',
      kind: 'Field',
      insertText: token === 'vars' ? '.global' : 'global',
      detail: '全局变量 dict（数据银行 → 全局变量）',
      documentation: '本项目的数据银行全局变量。变量名由 `^[a-zA-Z_][a-zA-Z0-9_]*$` 约束。',
      filterText: 'global',
    },
  ]
}

/**
 * members 级的种子：由变量元数据造补全项。
 *
 * `filterText` 用全名而非 typed：monaco 的默认过滤是对「光标处单词」做前缀
 * 匹配，而我们算的区间只覆盖 typed 那一段，两者口径不一致时会出现「列表空了」。
 * 显式给 filterText 让匹配锚在全名上，typed 只当过滤条件。
 *
 * `sortText` 让「手动维护的」排在「接口写回的」前面：写回项是 mock 请求链路的
 * 运行时副产品，用户真正想引用的多是手动建的那批。
 */
export function buildGlobalVarSeeds(vars: BankVarMeta[], typed: string): CompletionSeed[] {
  const out: CompletionSeed[] = []
  for (const v of vars) {
    if (typed && !v.name.startsWith(typed)) continue
    const desc = v.description?.trim()
    out.push({
      label: v.name,
      kind: 'Variable',
      insertText: v.name,
      detail: desc || (v.source === '自动写入' ? '全局变量（来自接口写回）' : '全局变量'),
      documentation: desc || undefined,
      filterText: v.name,
      sortText: `${v.source === '自动写入' ? '1' : '0'}_${v.name}`,
    })
  }
  return out
}

/**
 * 算「替换 typed 那段」的区间。
 *
 * monaco 列 1-based：光标在第 C 列时，前 L 个字符占 [C-L, C-1] 列，
 * 所以区间是 [C-L, C]。空 typed 得零宽区间（纯插入）。
 */
export function typedReplaceRange(
  lineNumber: number,
  column: number,
  typed: string,
): PlainRange {
  const startColumn = Math.max(1, column - typed.length)
  return {
    startLineNumber: lineNumber,
    startColumn,
    endLineNumber: lineNumber,
    endColumn: column,
  }
}
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd frontend && node --experimental-strip-types scripts/tpl-completion.test.mts`
Expected: PASS，`全部通过（tpl-completion：48 条断言）`（条数按实际增删改后重数，README/注释同步）。

- [ ] **Step 5: 入链**

`frontend/package.json` 的 `test` 末尾追加：`&& node --experimental-strip-types scripts/tpl-completion.test.mts`

- [ ] **Step 6: Commit**

```bash
git add frontend/src/utils/tplCompletion.ts frontend/scripts/tpl-completion.test.mts frontend/package.json
git commit -m "refactor(editor): 抽出 vars. 补全纯逻辑层并用 node 单测守住"
```

---

## Task 4: 数据通道 bankVarNames.ts（含缓存不毒化）

**Files:**
- Create: `frontend/src/utils/bankVarNames.ts`
- Create: `frontend/scripts/bank-var-names.test.mts`
- Modify: `frontend/src/api/bank.ts`（追加 `listBankVarNames`）

**Interfaces:**
- Consumes: Task 1 的 `GET /api/v1/projects/{id}/bank-variables/names`；`api` 单例（`api/bank.ts` 顶部）
- Produces:
  - `getCachedBankVars(projectId: number): BankVarMeta[] | null`
  - `loadBankVars(projectId: number, opts?: { force?: boolean }): Promise<BankVarMeta[]>`
  - `invalidateBankVars(projectId?: number): void`
  - `listBankVarNames(projectId: number)` in `api/bank.ts` → `{ items: VariableNameItem[] }`

- [ ] **Step 1: 写失败测试**

`frontend/scripts/bank-var-names.test.mts`：

```ts
// 缓存语义。这一组守的不是「能不能拉到」，而是 D6 列出的三个会真咬人的性质：
//   1) 失败不毒化（对照 ensureFunctions 的既有缺陷）
//   2) 按 projectId 键控（两个项目的变量 id 会撞车）
//   3) 提供显式失效入口（mock 写回会改集合，无推送信号）
// 跑法：cd frontend && node --experimental-strip-types scripts/bank-var-names.test.mts
let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  const a = JSON.stringify(actual)
  const b = JSON.stringify(expected)
  if (a !== b) {
    fails++
    console.error(`✗ ${label}\n    期望 ${b}\n    实得 ${a}`)
  }
}

// 缓存在模块作用域（进程内），无法用目录隔离；改为同一文件内按顺序跑，
// 每节开头 invalidateBankVars() 清干净。
const {
  loadBankVars,
  getCachedBankVars,
  invalidateBankVars,
} = await import('../src/utils/bankVarNames.ts')

// ---- 1) 失败不毒化：第一次失败后，重试要能成功 ----
{
  invalidateBankVars()
  const calls: number[] = []
  // 用依赖注入替掉网络层：第一次抛，第二次给数据
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  setBankVarFetcher(async (pid: number) => {
    calls.push(pid)
    if (calls.length === 1) throw new Error('network down')
    return [{ name: 'auth_token', description: '登录态', source: '手动' }]
  })

  const first = await loadBankVars(7)
  eq(first, [], '第一次失败 → 返回空数组（调用方不崩）')
  eq(getCachedBankVars(7), null, '失败不写缓存（这是与 ensureFunctions 毒化缺陷的分界）')

  const second = await loadBankVars(7)
  eq(second.map((v) => v.name), ['auth_token'], '重试能成功（毒化缺陷下这里会永远是 []）')
  eq(calls.length, 2, '确实重发了请求')
  setBankVarFetcher(null)
}

// ---- 2) projectId 键控：切项目必须换数据 ----
{
  invalidateBankVars()
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  const seen: number[] = []
  setBankVarFetcher(async (pid: number) => {
    seen.push(pid)
    return [{ name: `var_of_${pid}`, description: null, source: '手动' }]
  })

  const a = await loadBankVars(1)
  eq(a.map((v) => v.name), ['var_of_1'], '项目 1 的数据')

  // 不 force：同项目走缓存，不再发请求
  const a2 = await loadBankVars(1)
  eq(seen.length, 1, '同项目第二次不发请求')

  const b = await loadBankVars(2)
  eq(b.map((v) => v.name), ['var_of_2'], '项目 2 拿到自己的数据（不是 A 的残留）')
  eq(getCachedBankVars(1), null, '切到 B 后 A 的缓存视同失效（id 撞车的防护）')
  eq(getCachedBankVars(2).map((v) => v.name), ['var_of_2'], 'B 的缓存可用')
  setBankVarFetcher(null)
}

// ---- 3) 显式失效 + force ----
{
  invalidateBankVars()
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  let n = 0
  setBankVarFetcher(async () => {
    n++
    return [{ name: `v${n}`, description: null, source: '手动' }]
  })

  await loadBankVars(3)
  await loadBankVars(3, { force: true })
  eq(n, 2, 'force=true 绕过缓存重拉')

  invalidateBankVars(3)
  eq(getCachedBankVars(3), null, 'invalidateBankVars(pid) 清掉该项目缓存')

  await loadBankVars(3)
  eq(n, 3, '失效后重新拉取')
  setBankVarFetcher(null)
}

// ---- 4) projectId 为 0 / 空：不发请求 ----
{
  invalidateBankVars()
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  let called = false
  setBankVarFetcher(async () => {
    called = true
    return []
  })
  eq(await loadBankVars(0), [], 'projectId=0（未选中项目）→ 空数组')
  eq(called, false, '且不发请求')
  setBankVarFetcher(null)
}

if (fails) {
  console.error(`\nbank-var-names：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（bank-var-names：${checks} 条断言）`)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && node --experimental-strip-types scripts/bank-var-names.test.mts`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 加 API 封装**

在 `frontend/src/api/bank.ts` 的 `listVariables`（`:422-436`）之后追加：

```ts
/** 补全用的变量名册：只要名字与说明，**不带 value**。
 *
 *  与 listVariables 的两点差别都是为补全服务的：不返回 value（掩码口径，
 *  变量常存 token），且不分页（list_variables 的 page_size 上限 200，会被墙）。
 *  后端见 routers/bank.py::list_variable_names。
 */
export function listBankVarNames(projectId: number) {
  return api.get<{ items: { name: string; description: string | null; source: string; updated_at: string | null }[] }>(
    `/api/v1/projects/${projectId}/bank-variables/names`,
  )
}
```

- [ ] **Step 4: 写数据通道**

`frontend/src/utils/bankVarNames.ts`：

```ts
/**
 * 全局变量名册的数据通道：拉取 + 缓存 + 失效。
 *
 * 为什么单独一个文件而不是塞进 TemplateEditor：补全 provider 的闭包是**模块级**
 * 的（TemplateEditor.vue:282），拿不到 projectId 这类实例信息。数据必须有一条
 * 独立通道，provider 才能读到「当前项目」的变量名。
 *
 * 缓存语义刻意与 ensureFunctions（TemplateEditor.vue:206-220）不同，因为那个实现
 * 有两个实证缺陷，照抄会把问题放大——函数列表是静态的，变量名是用户实时维护的：
 *   1) 失败即毒化：.catch(() => []) 只兜住 Promise，_functionsPromise 一直是那个
 *      已 resolve 为 [] 的 Promise，此后所有调用返回同一个空数组，一次网络失败
 *      = 整个会话补全为空且无自愈。
 *   2) 无失效入口：后端变更直到整页刷新才可见。
 */
import { listBankVarNames } from '@/api/bank'
import type { BankVarMeta } from './tplCompletion'

type Fetcher = (projectId: number) => Promise<BankVarMeta[]>

/** 测试注入点：默认走真网络；测试里 setBankVarFetcher(fn) 换掉，用完传 null 还原。 */
let fetcher: Fetcher | null = null

export function setBankVarFetcher(fn: Fetcher | null): void {
  fetcher = fn
}

async function defaultFetcher(projectId: number): Promise<BankVarMeta[]> {
  const resp = await listBankVarNames(projectId)
  return (resp.items ?? []).map((i) => ({
    name: i.name,
    description: i.description,
    source: i.source,
  }))
}

interface CacheEntry {
  projectId: number
  vars: BankVarMeta[]
}
let cache: CacheEntry | null = null

/** 同步读缓存。projectId 不匹配即视同没有（两个项目的变量 id 会撞车，
 *  ProjectVarsView.vue:747-763 正是为此清缓存）。 */
export function getCachedBankVars(projectId: number): BankVarMeta[] | null {
  if (!projectId) return null
  return cache && cache.projectId === projectId ? cache.vars : null
}

export async function loadBankVars(
  projectId: number,
  opts: { force?: boolean } = {},
): Promise<BankVarMeta[]> {
  if (!projectId) return []
  if (!opts.force) {
    const hit = getCachedBankVars(projectId)
    if (hit) return hit
  }
  try {
    const vars = await (fetcher ?? defaultFetcher)(projectId)
    cache = { projectId, vars }
    return vars
  } catch {
    // 刻意不写缓存：失败要可重试，不能毒化成永久空列表
    return []
  }
}

/** 显式失效。传 pid 只清该项目；不传清全部。
 *  调用时机：数据银行变量增删改成功后、项目切换时。 */
export function invalidateBankVars(projectId?: number): void {
  if (projectId === undefined || (cache && cache.projectId === projectId)) {
    cache = null
  }
}
```

- [ ] **Step 5: 跑测试确认通过**

Run: `cd frontend && node --experimental-strip-types scripts/bank-var-names.test.mts`
Expected: PASS，`全部通过（bank-var-names：N 条断言）`。

- [ ] **Step 6: 入链**

`frontend/package.json` 的 `test` 末尾追加：`&& node --experimental-strip-types scripts/bank-var-names.test.mts`

- [ ] **Step 7: Commit**

```bash
git add frontend/src/api/bank.ts frontend/src/utils/bankVarNames.ts frontend/scripts/bank-var-names.test.mts frontend/package.json
git commit -m "feat(editor): 加全局变量名册数据通道，缓存按项目键控且失败不毒化"
```

---

## Task 5: TemplateEditor 接线 + projectId 透传

**Files:**
- Modify: `frontend/src/components/workbench/TemplateEditor.vue`（props 加 `projectId`；`provideCompletionItems` 加 `vars.` 分支；挂载时预热）
- Modify: `frontend/src/components/workbench/ExampleEditor.vue:447` 与 `:508`（两处 `<template-editor>` 透传 `:project-id`）

**Interfaces:**
- Consumes: Task 3 的 `matchVarsPrefix` / `buildVarsNamespaceSeeds` / `buildGlobalVarSeeds` / `typedReplaceRange`；Task 4 的 `loadBankVars` / `invalidateBankVars`
- Produces: `TemplateEditor` 新 prop `projectId?: number`；`vars.` 补全分支生效；`expose` 增加 `refreshBankVars()` 供父组件在变量变更后调用

- [ ] **Step 1: 写守卫测试（源码级，防接线被改坏）**

`frontend/scripts/tpl-vars-completion-wiring.test.mts`：

```ts
// 接线守卫。provider 的真实弹出要浏览器（见计划「人工验收」），这里守的是
// 四件「改坏了不会立刻红、但功能静默失效」的事：
//   1) vars. 分支真的接进了 provideCompletionItems
//   2) 分支用的区间是 typedReplaceRange 算的（不是 getWordUntilPosition——
//      默认 wordPattern 不含点，vars.global.au 会被切成 au）
//   3) 变量数据走 bankVarNames 通道（不是模块级硬编码）
//   4) ExampleEditor 两处 template-editor 都透传了 projectId（漏一处 =
//      放大编辑器里补全不到变量）
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const tpl = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'TemplateEditor.vue'), 'utf8')
const ee = readFileSync(join(here, '..', 'src', 'components', 'workbench', 'ExampleEditor.vue'), 'utf8')

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}

// 1) vars. 分支接入
eq(/matchVarsPrefix\(/.test(tpl), true, 'provideCompletionItems 里调用了 matchVarsPrefix')
eq(/buildGlobalVarSeeds\(/.test(tpl), true, 'members 级走 buildGlobalVarSeeds')
eq(/buildVarsNamespaceSeeds\(/.test(tpl), true, 'namespace 级走 buildVarsNamespaceSeeds')
eq(
  /from '@\/utils\/tplCompletion'/.test(tpl),
  true,
  '从 utils/tplCompletion 引入纯逻辑（不重复实现判据）',
)

// 2) 区间算法
eq(/typedReplaceRange\(/.test(tpl), true, '用 typedReplaceRange 算替换区间')
// 分支内部不得退回 getWordUntilPosition（那条路会把 vars.global.au 切成 au）
// 锚调用点（带 inner 实参）而不是 import 行：import 里是 `matchVarsPrefix,`
const branchStart = tpl.search(/matchVarsPrefix\(inner\)/)
const branch = tpl.slice(branchStart, branchStart + 900)
eq(/getWordUntilPosition/.test(branch), false, 'vars. 分支内不用 getWordUntilPosition')

// 3) 数据通道
eq(/from '@\/utils\/bankVarNames'/.test(tpl), true, '变量数据走 bankVarNames 通道')
eq(/loadBankVars\(/.test(tpl), true, '调 loadBankVars')

// 4) projectId 透传（两处 template-editor）
const editorTags = ee.match(/<template-editor\b[^>]*>/g) ?? []
eq(editorTags.length, 2, 'ExampleEditor 里有两个 template-editor')
for (const [i, tag] of editorTags.entries()) {
  eq(/:project-id=/.test(tag), true, `第 ${i + 1} 个 template-editor 透传了 project-id`)
}
// props 声明
eq(/projectId\?: number/.test(tpl), true, 'TemplateEditor 声明了 projectId prop')

if (fails) {
  console.error(`\ntpl-vars-completion-wiring：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（tpl-vars-completion-wiring：${checks} 条断言）`)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && node --experimental-strip-types scripts/tpl-vars-completion-wiring.test.mts`
Expected: FAIL（首批断言即失败，分支尚未接入）。

- [ ] **Step 3: 加 projectId prop 与导入**

在 `frontend/src/components/workbench/TemplateEditor.vue`：

props（`:45-49`）改为：

```ts
const props = defineProps<{
  modelValue: string
  language?: string
  readonly?: boolean
  /** 项目 id：补全据此拉「当前项目」的全局变量名（0 = 未选中项目，不拉） */
  projectId?: number
}>()
```

在 `import { listFunctions, type FunctionMeta } from '@/api/template'`（`:43`）之后加：

```ts
import {
  matchVarsPrefix,
  buildVarsNamespaceSeeds,
  buildGlobalVarSeeds,
  typedReplaceRange,
  type BankVarMeta,
} from '@/utils/tplCompletion'
import { loadBankVars, invalidateBankVars } from '@/utils/bankVarNames'
```

- [ ] **Step 4: 接 vars. 分支**

在 `provideCompletionItems` 内，`request.` 分支（`:308-318`）之后、通用分支（`:320`）之前插入：

```ts
      // vars. 家族：命名空间级提示 global，members 级提示变量名。
      // 必须单独分支：若只并进下面的通用列表，用户输入 vars.global. 时 word
      // 就是 'vars.global.'，monaco 按它前缀过滤函数/变量列表得空集，弹窗不出现。
      const varsMatch = matchVarsPrefix(inner)
      if (varsMatch) {
        const seeds =
          varsMatch.level === 'members'
            ? buildGlobalVarSeeds(bankVars, varsMatch.typed)
            : buildVarsNamespaceSeeds(word)
        if (!seeds.length) return { suggestions: [] }
        const r = typedReplaceRange(position.lineNumber, position.column, varsMatch.typed)
        return {
          suggestions: seeds.map((s) => ({
            ...s,
            range: new monaco.Range(
              r.startLineNumber,
              r.startColumn,
              r.endLineNumber,
              r.endColumn,
            ),
          })),
        }
      }
```

并在模块级（`_completionRegistered` 附近，`:241` 之后）加数据槽与同步读取：

```ts
/** 当前项目的全局变量元数据。由 refreshBankVars 写入；provider 闭包是模块级的，
 *  拿不到实例 prop，所以数据经这条通道进来。 */
let bankVars: BankVarMeta[] = []

/**
 * 拉取（或复用缓存）当前项目的全局变量名。
 * 调用时机：编辑器挂载、projectId 变化、父组件在变量增删改后显式调用。
 */
async function refreshBankVars(force = false) {
  const pid = props.projectId || 0
  if (!pid) {
    bankVars = []
    return
  }
  bankVars = await loadBankVars(pid, { force })
}
```

在 `watch` 区（与 `props.modelValue` 的 watch 同处）加：

```ts
// 项目切换：旧项目的变量名必须立刻失效，不能留着被联想出来
watch(
  () => props.projectId,
  () => {
    invalidateBankVars()
    refreshBankVars(true)
  },
)
```

在 `onMounted` 的 `ensureFunctions()`（`:533`）之后加 `refreshBankVars()`。

在 `defineExpose`/`expose` 区（与 `focus` / `getValue` / `insert` 同处，`:614-635` 附近）加：

```ts
    /** 供父组件在「数据银行变量增删改」成功后调用，让补全立刻拿到新名单 */
    refreshBankVars: (force = true) => refreshBankVars(force),
```

- [ ] **Step 5: 跑测试确认通过**

Run: `cd frontend && node --experimental-strip-types scripts/tpl-vars-completion-wiring.test.mts`
Expected: PASS，`全部通过（tpl-vars-completion-wiring：12 条断言）`。

- [ ] **Step 6: 透传 projectId**

`frontend/src/components/workbench/ExampleEditor.vue` 两处 `<template-editor>`（`:447` 卡内、`:508` 放大抽屉内）都加 `:project-id="props.projectId || 0"`。改完确认 `:447` 那行形如：

```vue
<template-editor ref="editorRef" :model-value="form.response_body || ''" class="tpl-monaco" :project-id="props.projectId || 0" :readonly="readonly" @update:model-value="onResponseBodyChange" />
```

- [ ] **Step 7: 入链**

`frontend/package.json` 的 `test` 末尾追加：`&& node --experimental-strip-types scripts/tpl-vars-completion-wiring.test.mts`

- [ ] **Step 8: 类型与构建**

Run: `cd frontend && npm run build`
Expected: `vue-tsc` 与 `vite build` 均通过（`vue-tsc` 不编译模板，模板错要靠 Step 9 的浏览器验收兜住）。

- [ ] **Step 9: 人工验收（浏览器，不可跳过）**

起服务后打开任一接口的「响应模板」编辑器，逐条确认：

| 操作 | 预期 |
|---|---|
| 输入 `${vars` | 弹窗出现，含 `global` |
| 输入 `${vars.` | 仍只提示 `global` |
| 选中 `global`（或继续打点到 `${vars.global.`） | 得到 `${vars.global.` |
| 输入 `${vars.global.` | 弹出本项目全部全局变量名；手动维护的排在接口写回前面 |
| 继续键入变量名前几个字母 | 列表按前缀收窄 |
| 选中一项 | 插入完整变量名，光标停在其后 |
| 输入 `${request.` | 仍弹原有 7 个属性（**回归**：不能因新分支失效） |
| 输入 `${` 后随便打个函数名 | 仍弹函数列表（**回归**） |
| 切到另一个项目再回来 | 变量名换成新项目的，不残留上一个项目的 |
| 在数据银行新建一个变量，回到编辑器输入 `${vars.global.` | 新变量出现（若未出现，检查 `refreshBankVars` 的调用时机是否漏了 CRUD 成功回调） |

- [ ] **Step 10: 全链回归**

Run: `cd frontend && npm test`
Expected: 退出码 0；段数比改动前多 4。

- [ ] **Step 11: Commit**

```bash
git add frontend/src/components/workbench/TemplateEditor.vue frontend/src/components/workbench/ExampleEditor.vue frontend/scripts/tpl-vars-completion-wiring.test.mts frontend/package.json
git commit -m "feat(editor): 模板补全支持 vars.global 变量名联想"
```

---

---

## Task 6: 后端迁移 vars.project → vars.global（补完未完成的迁移）

> **执行顺序约束**：本 Task 必须在 **Task 5 的 Step 9（人工验收）之前**完成，
> 否则验收里「输入 `${vars.global.` 弹出变量名」即使补全对了，插进模板也求值不了。
> Task 6 与 Task 3/4/5 无文件重叠，可与它们之间的空隙并行排产（但不可与任何
> implementer 同时跑）。

**Files:**
- Modify: `backend/app/routers/mock.py`（`vars_ctx` 初始化 `:540`、三处重载点 `:541`/`:591`/`:769`、白名单 `:305`）
- Modify: `backend/app/template/context.py`（docstring `:101-102`、保证子字典的循环 `:137-139`）
- Modify: `frontend/src/utils/varTokens.ts`（`classifyInner` `:41`）
- Modify: `docs/user-manual.md`（§7.4 变量段 `:708` 附近、§6.2 命名空间清单 `:442` 附近）
- Modify: `backend/tests/test_template_vars_namespace.py`（追加用例，既有用例不删不减弱）

**Interfaces:**
- Consumes: `_load_project_vars`（`mock.py:289`，读 `bank_variables` 全量）；`build_default_context`（`context.py`）
- Produces（供 Task 5 与全部模板用户依赖）：
  - `${vars.global.<name>}` 解析到 `bank_variables` 里该项目的变量值
  - `${vars.project.<name>}` **继续可用**，与 `vars.global` 同值（deprecated 别名）
  - `_HEADER_KNOWN_NS` 含 `"vars.global."`
  - `classifyInner` 把 `vars.global.` 判为可渲染（不再是 unknown）

### 背景（为什么有这个 Task）

`vars.global` 的迁移**只做了一半**：前端已把用户可见文案迁过去并落库
（`BankOpDialog.vue` 在 HEAD 里就有 3 处，含「模板里用 `${vars.global.变量名}` 引用」
和「全局」复选框，见 commit `9eceb20`/`8ed758c`/`9b4439f`），但后端仍只认
`vars.project`/`vars.bank`（`mock.py:305` 白名单、`context.py:101-102` 文档、
`varTokens.ts:36-37`）。**线上现状是 UI 教用户写引擎不求值的写法。**

### ⚠️ 本 Task 最大的坑：别名不能「赋一次同一对象」

`context.py:137-139` 的循环会把 `project` 替换成一份新 `dict(...)` copy；而 mock 链路
在前后置步骤写回后会**重载**（`:591`/`:769`）。所以：

- ❌ 错：`vars_ctx["global"] = vars_ctx["project"]` 只做一次 —— 之后 `:591` 把
  `vars_ctx["project"]` 换成新 dict，`global` 仍持旧对象，**写回产生的新变量在
  `vars.global` 里看不见**。
- ✅ 对：每个装载/重载点都同时赋两个键。用一个 helper 把「必须同时赋」变成结构性的，
  防止后来人只改一处。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_template_vars_namespace.py` 末尾追加（用例名与既有风格一致）：

```python
# ---- vars.global 迁移（2026-10-12）：规范名落地，vars.project 退为别名 ----

async def test_vars_namespace_always_has_global_when_vars_none():
    """vars=None 时 global 也必须存在（与 bank/project 同理）。

    否则 ${vars.global.x} 会在空 dict 上取属性那一步炸出 CPython 原文
    "'dict object' has no attribute 'global'"，与 bank/project 曾有的缺陷同源。
    """
    ns = build_default_context(vars=None)
    assert "global" in ns["vars"], f"global 子字典缺失：{sorted(ns['vars'])}"
    assert ns["vars"]["global"] == {}


async def test_global_and_project_resolve_to_the_same_value():
    """规范名与 deprecated 别名必须同值——迁移不能让旧模板静默改变行为。"""
    ns = build_default_context(vars={"project": {"env_name": "staging"}})
    assert ns["vars"]["global"]["env_name"] == "staging"
    assert ns["vars"]["project"]["env_name"] == "staging"


async def test_global_sees_writeback_after_reload():
    """写回后重载：global 不能停留在旧 dict。

    这是「别名逐点同步赋」的回归守卫。若实现图省事只赋一次同一对象，
    重载后 vars.global 会看不到新写回的变量，而 vars.project 看得到——
    用户按 UI 教的 ${vars.global.x} 写法取不到值。
    """
    # 直接模拟 mock 链路：构造 ctx → 重载 → 再取
    vars_ctx: dict = {"bank": {}, "project": {}, "global": {}}
    _set_global_vars(vars_ctx, {"a": "1"})
    assert vars_ctx["global"]["a"] == "1"
    # 重载（对应 mock.py:591/:769 的写回后重载）
    _set_global_vars(vars_ctx, {"a": "1", "b": "2"})
    assert vars_ctx["global"] == {"a": "1", "b": "2"}, (
        f"重载后 global 未同步：{vars_ctx['global']}"
    )


def test_header_known_ns_includes_vars_global():
    """响应头自动识别白名单必须认 vars.global（与前端 varTokens 对账）。"""
    from app.routers.mock import _HEADER_KNOWN_NS

    assert "vars.global." in _HEADER_KNOWN_NS, _HEADER_KNOWN_NS
    assert "vars.project." in _HEADER_KNOWN_NS, "旧名不能因迁移被删"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && python3 -m pytest tests/test_template_vars_namespace.py -q -k "global or header_known"`
Expected: FAIL（`global` 不在 `ns["vars"]` / `_HEADER_KNOWN_NS` 里没有 `vars.global.`）。

- [ ] **Step 3: 加 helper 并改三处装载点**

在 `backend/app/routers/mock.py` 的 `_load_project_vars`（`:289`）之后追加：

```python
def _set_global_vars(vars_ctx: dict, values: dict) -> None:
    """把项目级变量同时挂到 `global`（规范名）与 `project`（deprecated 别名）。

    为什么要一个函数而不是在调用处写两行赋值：mock 链路在前后置步骤写回后会
    **重载**（见下面两处 `_set_global_vars` 调用）。若只在初始化时
    `vars_ctx["global"] = vars_ctx["project"]` 赋一次同一对象，重载把 `project`
    换成新 dict 后，`global` 仍持旧对象 —— 写回产生的新变量在 `${vars.global.x}`
    里取不到，而 `${vars.project.x}` 取得到。用户按 UI 教的写法反而失效。
    收进函数后，「两个键必须一起动」是结构性的，后来人漏改一处也编译不过。
    """
    vars_ctx["project"] = values
    vars_ctx["global"] = values
```

然后改三处（**按代码内容定位，勿信行号**）：

初始化处（原 `vars_ctx: dict = {"bank": {}, "project": {}}` 紧随其后的那行赋值）：
```python
    vars_ctx: dict = {"bank": {}, "project": {}, "global": {}}
    _set_global_vars(vars_ctx, await _load_project_vars(session, project.id))
```

两处写回后重载（原 `vars_ctx["project"] = await _load_project_vars(session, project.id)`）：
```python
                _set_global_vars(vars_ctx, await _load_project_vars(session, project.id))
```

白名单（`:305`）：
```python
_HEADER_KNOWN_NS = (
    "request.",
    "faker.",
    "path.",
    "vars.bank.",
    "vars.project.",
    "vars.global.",
)
```

- [ ] **Step 4: context.py 保证 global 子字典**

`backend/app/template/context.py` 的循环（`:137-139`）改为：

```python
    for _ns in ("bank", "project", "global"):
```

并把 `:101-102` 的 docstring 改为：

```python
    vars：数据银行变量命名空间 {"bank": {...捕获...}, "project": {...手动...},
    "global": 与 project 同一份（2026-10-12 迁移后的规范名）}，
    模板里用 ${vars.bank.token} / ${vars.global.base_url} 引用；
    ${vars.project.*} 是 deprecated 别名，与 global 等价，继续可用。
```

同时更新 `:123-126` 那段注释里「必须带 bank / project 两个子字典」为「三个」，
并说明 `global` 与 `project` 同源。

- [ ] **Step 5: 前端识别守卫跟上**

`frontend/src/utils/varTokens.ts` 的 `classifyInner`（`:41` 附近）：

```ts
  // vars.global 是 2026-10-12 迁移后的规范名，与 vars.project 同值；
  // 复用 'project' 这个 kind（同色同渲染），不新增 kind。
  if (s.startsWith('vars.project.') || s.startsWith('vars.global.')) return 'project';
```

- [ ] **Step 6: 手册**

`docs/user-manual.md`：
- §7.4「**变量（${vars.project.*}）**」标题改为「**变量（${vars.global.*}）**」，
  正文首例改为 `${vars.global.env_name}`，并加一行：
  「`${vars.project.*}` 是旧写法（deprecated 别名），与 `${vars.global.*}` 完全等价，继续可用。」
- §6.2（`:442` 附近）命名空间清单里，在 `vars.project.` 后补 `vars.global.`。

- [ ] **Step 7: 跑测试确认通过**

Run: `cd backend && python3 -m pytest tests/test_template_vars_namespace.py -q`
Expected: 新增 4 条全过，既有用例一条不红。

- [ ] **Step 8: 端到端证明 `vars.global` 真能求值**

Run: `cd backend && python3 -m pytest tests/test_bank.py -q -k "var"` 
Expected: 与改动前同数（既有失败按函数体归因，确认无新增）。

再加一条**端到端**验证（写进报告，不必留作测试）：起一个项目、建一个变量、
用 `render_text` 或既有渲染入口渲染 `{"env": "${vars.global.<那个变量名>}"}`，
确认输出是该变量的值，且同一模板把 `global` 换回 `project` 输出相同。

- [ ] **Step 9: 订正两处假指针**

- `frontend/src/utils/tplCompletion.ts:40` 的注释写着「后端口径见
  `routers/mock.py::_load_global_vars`」——**该符号不存在**。改为指向真实位置：
  `_load_project_vars`（`backend/app/routers/mock.py`）+ 说明 `vars.global` 是它的
  迁移后规范名（本 Task 落地）。
- `backend/app/routers/bank.py:1189` 的 docstring 提到 `${vars.global.` —— 本 Task 之后
  它变为正确，**不改**。

- [ ] **Step 10: Commit**

```bash
git add backend/app/routers/mock.py backend/app/template/context.py \
        frontend/src/utils/varTokens.ts docs/user-manual.md \
        backend/tests/test_template_vars_namespace.py \
        frontend/src/utils/tplCompletion.ts
git commit -m "fix(template): 补完 vars.global 迁移，后端认规范名且旧名 project 退为别名"
```

## Self-Review

**1. Spec coverage（D1–D8 → Task）**

| 规格决策 | 落点 |
|---|---|
| D1 项目级全集 | Task 1 端点（不分页、按 project_id）；Task 4 缓存按 pid 键控 |
| D2 元数据、无 type、value 不进浮层 | Task 1 schema 无 value；Task 3 种子无 value 字段且有断言 |
| D3 suggestController 死代码 | Task 2（含实测门与包体核对） |
| D4 async 注入无障碍、模块级闭包拿不到 pid | Task 4 数据通道；Task 5 props + watch |
| D5 `vars.global.` 前缀空集 | Task 3 专用分支 + `filterText`；Task 5 接线 |
| D6 缓存毒化/无失效 | Task 4（失败不写缓存、显式 invalidate） |
| D7 多实例/让路/textarea 够不着 | Task 5 watch 失效；textarea 明确排除并记录理由 |
| D8 测试基础设施 | Task 3/4/5 全部用 node 单测；Task 2 Step 5 核对产物 |

**2. Placeholder scan**：无 TBD/TODO；每个 code step 都有完整代码；无「类似 Task N」式引用。

**3. Type consistency**：`BankVarMeta` 定义在 `tplCompletion.ts`，被 `bankVarNames.ts` import 并复用于返回值；`CompletionSeed` 的字段与 Task 5 适配层透传的字段一一对应；`PlainRange` 四字段与适配层 `new monaco.Range(...)` 的四个实参同序。`projectId` 在 props、watch、`refreshBankVars`、ExampleEditor 透传四处同名同型。

**4. Review Focus 覆盖**

| Focus | 测试落点 |
|---|---|
| 1 异步竞态（列表未拉到） | Task 5 Step 9 人工验收第 4 行 + Task 3 `labels('')` 空列表断言 |
| 2 mock 写回新名字 | Task 5 Step 9 末行（`refreshBankVars` 调用时机） |
| 3 项目切换不残留 | Task 4 第 2 节 `getCachedBankVars(1) === null` |
| 4 失败可恢复 | Task 4 第 1 节重试成功 |
| 5 多实例不堆叠/不泄漏 | Task 4 第 2 节 + Task 5 Step 9 切项目行；`sortText` 全量给定序 |

**已知不在本计划内（诚实记录）**：
- `TryRequestCard.vue` / `BankOpDialog.vue` 的裸 textarea 不做补全（D7：没有 monaco model；BankOpDialog 有明确的反向决策）。
- hover 侧对动态变量无文档：`TemplateEditor.vue:410-415` 的 hover 只查 `CTX_VARS`，`vars.global` 在 TemplateEditor 里 hover 不到说明（`VarInput.vue:247-252` 反而有）。属一致性缺口，单独条目。
- `CTX_VARS`（`:223-228`）仍未含 `vars`，故输入 `${var` 不会提示 `vars` 这个词本身。若在意，在该数组加一条即可（不阻塞本计划）。
- mock 写回造成的新变量名要下次刷新才进补全（D1：无推送信号，无法消除）。
- `ensureFunctions` 的毒化缺陷本身未修（Task 4 只保证新通道不犯同样错）。它是独立缺陷，建议单独条目。
