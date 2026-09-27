# 匹配条件改框线列表 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 把「路由匹配条件」四组（Header/Query/Path/Body）的行，从无框 flex 行改成与响应头 `KvEditor` 一致的带框线表格；顺带修掉前端虚报的三个运算符。

**架构：** 抽 `MatchCondRow.vue` 渲染单行，四组共用；子组件不认识分组，差异全走 props。纯逻辑（运算符选项、placeholder、显隐判定、未知值自愈）抽到 `src/utils/matchOps.ts`，可用 esbuild+node 跑真实测试。父级 `ExampleEditor.vue` 保留分组容器、空态、告警条与增删逻辑。

**技术栈：** Vue 3 `<script setup>`、Element Plus、TypeScript、esbuild（仅用于跑纯函数测试，不新增依赖）

**规格：** `docs/superpowers/specs/2026-09-27-match-condition-list-design.md`

---

## 开工前必读

**本仓库前端没有测试框架**（无 `test` 脚本、无 vitest/jest/playwright 配置），且 `AGENTS.md` 明令**不得擅自装依赖**。所以本计划的测试分两类：

1. **纯函数**（`src/utils/matchOps.ts`）→ 写 esbuild+node 测试脚本，脚本放 `/tmp`，跑真模块。这是本计划里唯一能真正「先写失败测试再实现」的部分，所以**把纯逻辑尽量多抽进去**。
2. **组件与样式** → 用 `vue-tsc --noEmit`（能抓 prop 接线错误，这是抽组件最大的风险面）+ `vite build` + 浏览器实测几何。浏览器实测用 `browser.evaluate` 量 `getBoundingClientRect()`，本会话已用这招抓到 3 个真 bug，别用截图代替。

**统一门禁命令**（每个任务结束都要跑）：

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
cd frontend && python3 ../.opencode/skills/deslop/scripts/audit_deslop.py <改动的文件>
cd frontend && ./node_modules/.bin/vite build --mode development
```

**预览服务**：后端 uvicorn 在 `:8001`，前端 vite 在 `:5174`（`vite.config.ts` 的 8001 代理**始终不提交**）。验证页面 `http://localhost:5174/projects/6/workbench/apis/35`，登录 `admin / admin123`。

---

## 文件结构

| 文件 | 动作 | 职责 |
|---|---|---|
| `frontend/src/utils/matchOps.ts` | **创建** | 匹配条件的纯逻辑：运算符选项集、placeholder、显隐判定、未知值自愈。无 Vue 依赖，可被 node 直接测 |
| `frontend/src/utils/matchOps.test.mjs` | **不创建** | 测试脚本按约定放 `/tmp/match-ops-test.mjs`，不进仓库 |
| `frontend/src/components/workbench/MatchCondRow.vue` | **创建** | 渲染一条匹配条件行（表格的一行）。不认识分组，差异全走 props |
| `frontend/src/components/workbench/ExampleEditor.vue` | **修改** | 四组模板换成 `<MatchCondRow>`；删组内标题；删失效 CSS；删已移出的函数 |

**不新建 CSS 文件**：`MatchCondRow.vue` 用 `<style scoped>`，选择器前缀 `.mcr-*`，不与父级的 `.ee-match-*` 混。

---

### 任务 1：抽出纯逻辑 `matchOps.ts` 并测它

先把不依赖 Vue 的判断逻辑抽出来。这一步是后面所有步骤的地基，也是唯一能用真测试驱动的一步。

**文件：**
- 创建：`frontend/src/utils/matchOps.ts`
- 测试：`/tmp/match-ops-test.mjs`（不进仓库）

- [ ] **步骤 1：写失败的测试**

创建 `/tmp/match-ops-test.mjs`：

```js
import { strict as assert } from 'node:assert'
import {
  MATCH_OPERATOR_OPTIONS,
  resolveOperatorOptions,
  matchValuePlaceholder,
  showsCaseToggle,
  showsRegexTest,
  showsValueInput,
} from '/tmp/match-ops-build/matchOps.mjs'

const O = MATCH_OPERATOR_OPTIONS
let pass = 0, fail = 0
function t(name, fn) {
  try { fn(); pass++; console.log('  PASS ' + name) }
  catch (e) { fail++; console.log('  FAIL ' + name + ' -> ' + e.message) }
}

// ---- 选项集 ----
t('选项集恰好 7 项，等于/不等于/包含/不包含/正则/存在/不存在', () => {
  assert.equal(O.length, 7)
  assert.deepEqual(O.map(o => o.value),
    ['equalTo', 'notEqual', 'contains', 'notContains', 'matches', 'exists', 'absent'])
})
t('选项集不含前端虚报的三个运算符', () => {
  const vs = O.map(o => o.value)
  for (const ghost of ['equalToJson', 'matchesJsonPath', 'equalToXml'])
    assert.ok(!vs.includes(ghost), '不该有 ' + ghost)
})

// ---- 未知值自愈（规格 §6）----
t('正常值原样返回，不追加选项', () => {
  const r = resolveOperatorOptions(O, 'contains')
  assert.equal(r.length, 7)
  assert.equal(r[2].value, 'contains')
})
t('未知值补一个原值选项，label 标「未知」', () => {
  const r = resolveOperatorOptions(O, 'equalToJson')
  assert.equal(r.length, 8)
  assert.deepEqual(r[7], { label: 'equalToJson（未知）', value: 'equalToJson' })
})
t('未知值补出的选项排在最后', () => {
  const r = resolveOperatorOptions(O, 'zzz')
  assert.equal(r[r.length - 1].value, 'zzz')
})
t('operator 为空串时不自愈（新建行的默认态）', () => {
  assert.equal(resolveOperatorOptions(O, '').length, 7)
})

// ---- 值输入框 placeholder（规格 §6：删掉三条虚报）----
t('matches 给正则示例', () => {
  assert.equal(matchValuePlaceholder('matches'), '输入正则表达式，如 ^\\d+$')
})
t('普通算子给通用文案', () => {
  assert.equal(matchValuePlaceholder('equalTo'), '输入匹配值')
})
t('虚报的三个运算符不再有专属 placeholder（回落通用文案）', () => {
  for (const ghost of ['equalToJson', 'matchesJsonPath', 'equalToXml'])
    assert.equal(matchValuePlaceholder(ghost), '输入匹配值', ghost)
})

// ---- 显隐判定（规格 §2）----
// ⚠️⚠️ 下面这条断言**已被 2026-09-27 之后的修正推翻**，照抄会把 bug 原样写回去 ⚠️⚠️
//
// 当时（规格 §2「辅助控件的出现条件沿用现状」）的判定是错的，错的只有 matches 一项：
//   'matches' 那条 assert.equal(showsCaseToggle('matches'), false) 必须是 **true**。
// 真源：frontend/src/utils/matchOps.ts 的 showsCaseToggle（现为
//   `!EXISTENCE_OPS.includes(op)`，注释里记着推翻理由）。
// 为什么当时判错：后端 mock_router._check_condition 的 `if case_insensitive: lower()`
//   位于**所有算子分支之前**，所以 ci 对除 absent/exists 外的每个算子都生效——含 matches
//   （re.search 收到的是已转小写的窗口）与末尾 `return actual_str == expected_str` 的
//   未知算子兜底。用户手册算子表（matches「可开启忽略大小写」）与匹配条件示例 1 的注
//   （「适用于除 exists/absent 外的全部值比较算子，**含正则**」）早已这样承诺，界面
//   给不出入口 = 手册承诺落不了地；且存量数据里 `caseInsensitive: true` 的 matches
//   条件本就会真的忽略大小写，界面上却看不到开关（隐藏状态）。
// 为什么**标注**而不改写：这份 plan 是决策记录，抹掉当时的判定就抹掉了"这个 bug 是
//   怎么来的"这条线索——规格 §2 里「辅助控件的出现条件沿用现状：Aa 仅
//   equalTo/notEqual/contains/notContains」那句至今仍写着同一句错话（那里另有更正注，
//   按内容找、不要按行号找，本注加字时它已经从 35 行漂到 36 行）。若只改 plan 不改 spec，
//   两者对不上且无人能看出原因。
// 现状断言（53 条基线里第 [7] 组 10 条）见 matchOps.ts 文件头的清单。
t('Aa 只在 4 个字面算子出现', () => {
  for (const op of ['equalTo', 'notEqual', 'contains', 'notContains'])
    assert.equal(showsCaseToggle(op), true, op)
  for (const op of ['matches', 'exists', 'absent'])
    assert.equal(showsCaseToggle(op), false, op)
})
t('「测」只在 matches 出现', () => {
  assert.equal(showsRegexTest('matches'), true)
  for (const op of ['equalTo', 'contains', 'exists', 'absent'])
    assert.equal(showsRegexTest(op), false, op)
})
t('值输入框在 exists/absent 时不出现', () => {
  assert.equal(showsValueInput('exists'), false)
  assert.equal(showsValueInput('absent'), false)
  assert.equal(showsValueInput('equalTo'), true)
})

console.log(`\\n${pass} passed, ${fail} failed`)
process.exit(fail ? 1 : 0)
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd frontend && ./node_modules/.bin/esbuild src/utils/matchOps.ts --bundle --format=esm --outfile=/tmp/match-ops-build/matchOps.mjs --log-level=error; node /tmp/match-ops-test.mjs
```

预期：esbuild 报 `Could not resolve "/tmp/match-ops-build/matchOps.mjs"` 或 `No matching export` —— 文件不存在，测试跑不起来。

- [ ] **步骤 3：写最少实现**

创建 `frontend/src/utils/matchOps.ts`：

```ts
/**
 * 匹配条件（Header/Query/Path/Body 共用）的纯逻辑。
 *
 * 为什么要单独成文件：这段判断被四组模板共用，而 ExampleEditor.vue 已 2383 行；
 * 且这些函数不依赖 Vue，可以直接用 esbuild 打包后由 node 跑真测试
 * （本仓库前端没有测试框架，见实现计划「开工前必读」）。
 */

/** 一条匹配条件。父级 ExampleEditor 与子组件 MatchCondRow 共用此类型，不要各写一份。 */
export interface MatchCond {
  _key: string
  key: string
  operator: string
  value: string
  caseInsensitive?: boolean
}

/** 运算符选项集。7 项，与后端 mock_router._check_condition 实现的算子一一对应。 */
export const MATCH_OPERATOR_OPTIONS: { label: string; value: string }[] = [
  { label: '等于', value: 'equalTo' },
  { label: '不等于', value: 'notEqual' },
  { label: '包含', value: 'contains' },
  { label: '不包含', value: 'notContains' },
  { label: '正则', value: 'matches' },
  { label: '存在', value: 'exists' },
  { label: '不存在', value: 'absent' },
]

/**
 * 未知运算符自愈：存量/导入数据里的 operator 若不在选项集内，下拉会显示空白，
 * 用户看不出这条条件到底在算什么。补一个原值选项，至少不隐藏现状。
 *
 * 刻意**不**把未知值变成可选入口：后端对未知算子一律按 equalTo 处理
 * （mock_router._check_condition 末尾 return actual_str == expected_str），
 * 提供可选项等于允许用户创建会被静默算错的条件。
 */
export function resolveOperatorOptions(
  options: { label: string; value: string }[],
  current: string,
): { label: string; value: string }[] {
  if (!current || options.some(o => o.value === current)) return options
  return [...options, { label: `${current}（未知）`, value: current }]
}

export function matchValuePlaceholder(op: string): string {
  if (op === 'matches') return '输入正则表达式，如 ^\\d+$'
  return '输入匹配值'
}

/**
 * Aa（忽略大小写）只对字面比较算子有意义：存在性判断与它无关
 *
 * ⚠️⚠️ 上面那句 docstring 与这段实现**都已被 2026-09-27 之后的修正推翻** ⚠️⚠️
 * 正确写法是 `return !EXISTENCE_OPS.includes(op)`（除 absent/exists 外全部），不是这份
 * 四算子白名单。这段比同文件里那条断言更危险——它是**待粘贴的实现**，照抄即得原 bug。
 * 推翻理由、真源与手册承诺见上方「显隐判定」小节顶部的更正注，以及
 * frontend/src/utils/matchOps.ts 的 showsCaseToggle。本段按决策记录保留原文。
 */
export function showsCaseToggle(op: string): boolean {
  return ['equalTo', 'notEqual', 'contains', 'notContains'].includes(op)
}

/** 「测」按钮只在正则算子下出现 */
export function showsRegexTest(op: string): boolean {
  return op === 'matches'
}

/** 存在/不存在不比对值，此时不渲染值输入框 */
export function showsValueInput(op: string): boolean {
  return !['absent', 'exists'].includes(op)
}
```

- [ ] **步骤 4：运行测试验证通过**

```bash
cd frontend && ./node_modules/.bin/esbuild src/utils/matchOps.ts --bundle --format=esm --outfile=/tmp/match-ops-build/matchOps.mjs --log-level=error; node /tmp/match-ops-test.mjs
```

预期：`12 passed, 0 failed`，退出码 0。

- [ ] **步骤 5：门禁**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && ./node_modules/.bin/vite build --mode development 2>&1 | tail -2
```

预期：无 tsc 错误，build 输出 `✓ built`。

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/utils/matchOps.ts
git commit -m "refactor(frontend): 抽出匹配条件纯逻辑 matchOps.ts

运算符选项集、值输入框 placeholder、Aa/测/值输入框的显隐判定，以及
未知运算符的下拉自愈。四组模板共用，且不依赖 Vue，可用 esbuild 打包后
由 node 跑真测试（本仓库前端无测试框架）。

顺带修掉前端虚报的三个运算符：equalToJson / matchesJsonPath / equalToXml
从 getMatchValuePlaceholder 移除——后端 _check_condition 只实现 7 个算子，
未知算子落到末尾 return actual_str == expected_str 即静默按 equalTo 处理，
留着只会让人以为存在「JSON 深度相等」这类能力。12 例测试覆盖。"
```

---

### 任务 2：创建 `MatchCondRow.vue`（单行，暂不接线）

先造组件并让父级四组真正用上它——**同一个任务里做完**，因为「造一个没人用的组件」不是可交付物。

**文件：**
- 创建：`frontend/src/components/workbench/MatchCondRow.vue`
- 修改：`frontend/src/components/workbench/ExampleEditor.vue`

- [ ] **步骤 1：创建 `MatchCondRow.vue`**

```vue
<template>
  <tr class="mcr-row">
    <!-- key：联想框或普通输入框，由 keyMode 决定 -->
    <td class="mcr-td mcr-td-key">
      <el-autocomplete
        v-if="keyMode === 'autocomplete'"
        v-model="item.key"
        :disabled="readonly"
        :fetch-suggestions="suggestions"
        :placeholder="keyPlaceholder"
        size="small"
        clearable
        @select="(v: any) => { item.key = v.value }"
      />
      <el-input
        v-else
        v-model="item.key"
        :disabled="readonly"
        :placeholder="keyPlaceholder"
        :title="keyTitle || undefined"
        size="small"
      />
    </td>

    <!-- 运算符 -->
    <td class="mcr-td mcr-td-op">
      <el-select v-model="item.operator" size="small" :disabled="readonly">
        <el-option
          v-for="o in resolvedOptions"
          :key="o.value"
          :label="o.label"
          :value="o.value"
        />
      </el-select>
    </td>

    <!-- 值：存在/不存在时整格留空 -->
    <td class="mcr-td mcr-td-val">
      <VarInput
        v-if="showsValueInput(item.operator)"
        v-model="item.value"
        plain
        :readonly="readonly"
        :placeholder="matchValuePlaceholder(item.operator)"
        :bank-vars="bankVars"
        :bank-var-sources="bankVarSources"
        :request-ctx="requestCtx"
      />
    </td>

    <!-- 操作：Aa/测 在左，删除在右 -->
    <td class="mcr-td mcr-td-act">
      <div class="mcr-acts">
        <el-tooltip v-if="showsCaseToggle(item.operator)" content="忽略大小写" placement="top">
          <button
            type="button"
            class="ci-toggle"
            :class="{ active: item.caseInsensitive }"
            :disabled="readonly"
            @click="item.caseInsensitive = !item.caseInsensitive"
          >Aa</button>
        </el-tooltip>
        <el-tooltip v-if="showsRegexTest(item.operator)" content="测试正则（浏览器端校验，仅供参考）" placement="top">
          <el-button size="small" link type="primary" @click="testMatchRegex">测</el-button>
        </el-tooltip>
        <span v-if="!showsCaseToggle(item.operator) && !showsRegexTest(item.operator)" class="mcr-act-gap" />
        <el-button
          v-if="!readonly"
          size="small"
          class="mp-icon-danger"
          link
          aria-label="删除该条件"
          @click="emit('remove')"
        >
          <el-icon><delete /></el-icon>
        </el-button>
      </div>
    </td>
  </tr>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete } from '@element-plus/icons-vue'
import VarInput from './VarInput.vue'
import type { RequestCtx } from '@/api/template'
import {
  MATCH_OPERATOR_OPTIONS,
  resolveOperatorOptions,
  matchValuePlaceholder,
  showsCaseToggle,
  showsRegexTest,
  showsValueInput,
  type MatchCond,
} from '@/utils/matchOps'

const props = withDefaults(defineProps<{
  item: MatchCond
  readonly?: boolean
  operatorOptions?: { label: string; value: string }[]
  keyMode?: 'autocomplete' | 'input'
  keyPlaceholder?: string
  keyTitle?: string
  suggestions?: (q: string, cb: (r: { value: string }[]) => void) => void
  bankVars?: string[]
  bankVarSources?: Record<string, string>
  // 必须与 VarInput 的同名 prop 保持同一个 union：TypeScript 里 interface 没有
  // 隐式索引签名，RequestCtx 不能赋值给 Record<string, any>，只标后者会报类型错。
  requestCtx?: RequestCtx | Record<string, any>
}>(), {
  readonly: false,
  // 复制一份，避免调用方就地 mutate 共享的选项集常量
  operatorOptions: () => [...MATCH_OPERATOR_OPTIONS],
  keyMode: 'input',
  keyPlaceholder: '',
  keyTitle: '',
})

const emit = defineEmits<{ (e: 'remove'): void }>()

/** 未知运算符补原值选项，避免下拉空白（matchOps.resolveOperatorOptions） */
const resolvedOptions = computed(() =>
  resolveOperatorOptions(props.operatorOptions, props.item.operator),
)

async function testMatchRegex() {
  try {
    const { value } = await ElMessageBox.prompt(
      '输入样例值试匹配（浏览器端校验，仅供参考）',
      '正则测试',
      { confirmButtonText: '测试', cancelButtonText: '取消' },
    )
    let hit = false
    try {
      hit = new RegExp(props.item.value || '', props.item.caseInsensitive ? 'i' : '').test(value || '')
    } catch (e: any) {
      ElMessage.error(`正则非法：${e?.message || e}`)
      return
    }
    if (hit) ElMessage.success('命中：样例符合该正则')
    else ElMessage.warning('未命中：样例不符合该正则')
  } catch { /* 用户取消 */ }
}
</script>

<style scoped>
.mcr-td { padding: 3px 4px; vertical-align: middle; }
.mcr-td :deep(.el-input),
.mcr-td :deep(.el-select),
.mcr-td :deep(.el-autocomplete) { width: 100%; }
/* key 字段名用等宽：header/query/body 的 key 常含 . - _ 等，等宽更好对齐 */
.mcr-td-key :deep(input) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}
.mcr-acts {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
}
.mcr-act-gap { flex: 1 1 auto; }

/* .ci-toggle 从 ExampleEditor.vue 原样搬来（见步骤 5） */
.ci-toggle {
  width: 28px;
  height: 28px;
  border: 1px solid #dcdfe6;
  border-radius: 4px;
  background: #fff;
  color: #c0c4cc;
  font-size: 12px;
  font-weight: 700;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  cursor: pointer;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all .15s;
}
.ci-toggle:hover {
  border-color: #c0c4cc;
  color: #909399;
}
.ci-toggle.active {
  background: #ecf5ff;
  border-color: #409eff;
  color: #409eff;
}
</style>
```

- [ ] **步骤 2：父级改用组件（四组各一处）**

在 `ExampleEditor.vue` 的 `<script setup>` 里改 import：

```ts
import MatchCondRow from './MatchCondRow.vue'
```

并**删掉父级本地的 `interface MatchCondition`（约 929 行），改为从 `matchOps.ts` 导入同一个类型**——同一个形状不要两处各写一份：

```ts
import { type MatchCond as MatchCondition } from '@/utils/matchOps'
```

`createMatchCondition()`、`matchConditions`、`removeMatchCondition` 里的 `MatchCondition` 引用因此不用动。

把四组里那一整块 `<div v-for=... class="ee-match-item">…</div>` 换成组件调用。**headers 组改完的样子**（另外三组只换 `v-for` 的数据源与 key 相关 props）：

```vue
<div v-show="activeMatch === 'headers'">
<div class="ee-match-group">
  <div v-if="!matchConditions.headers.length" class="ee-match-empty">暂无 Header 条件，不限制请求头</div>
  <table v-else class="ee-match-tbl">
    <colgroup>
      <col style="width: 30%" /><col style="width: 92px" /><col /><col style="width: 66px" />
    </colgroup>
    <thead>
      <tr><th>key</th><th>运算符</th><th>value</th><th></th></tr>
    </thead>
    <tbody>
      <MatchCondRow
        v-for="(item, idx) in matchConditions.headers"
        :key="item._key"
        :item="item"
        :readonly="readonly"
        key-mode="autocomplete"
        key-placeholder="Header 名（联想）"
        :suggestions="headerNameSuggestions"
        :bank-vars="captureVarNames"
        :bank-var-sources="bankVarSources"
        :request-ctx="requestCtx"
        @remove="removeMatchCondition('headers', idx)"
      />
    </tbody>
  </table>
  <el-button v-if="!readonly" size="small" class="ee-match-add" @click="addMatchCondition('headers')"><el-icon><plus /></el-icon>新增</el-button>
</div>
</div>
```

**四组各自要传的差异**（照抄这张表，其余 props 四组完全相同）：

| 组 | `key-mode` | `key-placeholder` | `suggestions` | `key-title` | `@remove` |
|---|---|---|---|---|---|
| headers | `autocomplete` | `Header 名（联想）` | `headerNameSuggestions` | — | `removeMatchCondition('headers', idx)` |
| query | `input` | `Query 参数名` | 不传 | — | `removeMatchCondition('query', idx)` |
| path | `autocomplete` | `路径参数名` | `pathParamSuggestions` | — | `removeMatchCondition('path', idx)` |
| body | `input` | `字段路径：JSON 点号 / 表单 key / XML 标签 / $raw 整文` | 不传 | 见下 | `removeMatchCondition('body', idx)` |

body 组 `key-title` 的完整取值（原样照抄，含全角分号）：

```
Body 字段路径：JSON 点号访问嵌套（user.address.city），数组下标（items[0]），也支持 JSONPath（$.data.id）；表单 body 直接写 key 名；XML 写标签路径（order.id，属性用 @id）；纯文本用 $raw 对整个原文做包含/正则匹配
```

四组都要传的四项：`:item="item"` `:readonly="readonly"` `:bank-vars="captureVarNames"` `:bank-var-sources="bankVarSources"` `:request-ctx="requestCtx"` `:key="item._key"`

**同时做掉的三件事**：
- 删掉四组里的 `<div class="ee-match-group-title">…</div>`（规格 §2：页签已写明分组）
- 「+ 添加 Header」等四个按钮的文案统一改成 `新增`，去掉 `<el-icon><plus /></el-icon>`（与响应头的 `+ 新增` 一致）
- 空态时 `<table>` 不渲染（`v-else`），只留 `.ee-match-empty` + 新增按钮

- [ ] **步骤 3：删掉已失效的模板与函数**

在 `ExampleEditor.vue` 里删：
- `getMatchValuePlaceholder`（已移入 `matchOps.ts`）
- `testMatchRegex`（已移入 `MatchCondRow.vue`）
- 删完后跑 `grep -n "getMatchValuePlaceholder\|testMatchRegex" src/components/workbench/ExampleEditor.vue` 应无输出

- [ ] **步骤 4：加表格样式，删旧行样式**

在 `ExampleEditor.vue` 的 `<style scoped>` 里，**替换**掉 `.ee-match-items` 与 `.ee-match-item` 相关的所有规则（当前约 2155–2198 行，含 `.ee-match-item`、`:hover`、`:deep()` 下的 `.ee-match-key`/`.ee-match-op`/`.ee-match-val`/`.el-select__wrapper`），以及 `.ee-match-group-title`，改为：

```css
/* 匹配条件表：与响应头 KvEditor 的 .kv-table 同一套框线语言
 * （border-collapse + 每格 1px solid #ebeef5 + 表头 #fafafa） */
.ee-match-tbl {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  font-size: 12.5px;
  background: #fff;
}
.ee-match-tbl th {
  border: 1px solid #ebeef5;
  padding: 3px 4px;
  background: #fafafa;
  font-weight: 500;
  color: #606266;
  text-align: left;
}
```

保留不动：`.ee-match-group`、`.ee-match-group + .ee-match-group`、`.ee-match-empty`、`.ee-match-add`、`.ee-body-hidden-warn`。`.ci-toggle` 三条**要删掉**（步骤 5 搬到子组件了）。

- [ ] **步骤 5：把 `.ci-toggle` 的样式搬到子组件（易漏，必做）**

`.ci-toggle` / `.ci-toggle:hover` / `.ci-toggle.active` 三条规则原本定义在 `ExampleEditor.vue` 的 `<style scoped>` 里。scoped 样式只作用于**本组件的模板元素**，而这个按钮现在渲染在 `MatchCondRow.vue` 内——父级的 scoped 规则**不会**命中它，Aa 按钮会掉成浏览器默认样式（无边框、无圆角）。

处理：三条规则**已在步骤 1 的 `MatchCondRow.vue` `<style scoped>` 里写好**（照搬原文，只把 `flex-shrink: 0` 的缩进修正），此步只需**从 `ExampleEditor.vue` 删掉原来那三条**。

```bash
cd frontend && grep -n "^\.ci-toggle" src/components/workbench/ExampleEditor.vue
```

预期：删完后无输出。

验证：步骤 7 的断言 4 会检查 Aa 按钮的 `getComputedStyle`，若搬运漏了会当场暴露。

- [ ] **步骤 6：门禁**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
cd frontend && python3 ../.opencode/skills/deslop/scripts/audit_deslop.py src/components/workbench/MatchCondRow.vue src/components/workbench/ExampleEditor.vue
cd frontend && ./node_modules/.bin/vite build --mode development 2>&1 | tail -2
```

预期：三者全过。`vue-tsc` 是这一步的主要防线——四组各 10 个 prop 接线，漏传或多传都会在这里报出来。

- [ ] **步骤 7：浏览器实测四组（回归重点，规格 §5）**

打开 `http://localhost:5174/projects/6/workbench/apis/35` → 「匹配条件」页签，逐组核对。

**四组是 `v-show` 切换的，隐藏组的表格照样在 DOM 里且结构完全正确——不切组就断言会得到「假通过」。** 所以每组都要先点分段控件（Header(1) / Query(0) / Path(0) / Body(0)）切过去，并断言目标表格 `!!el.offsetParent === true` 再继续。

用 `browser.evaluate` 取真实值，不要只看渲染：

```js
// 逐组跑：对 headers / query / path / body 各测一遍
// 断言 1：表格存在且四列
document.querySelectorAll('.ee-match-tbl thead th').length === 4
// 断言 2：每行四格
Array.from(document.querySelectorAll('.ee-match-tbl tbody tr'))
  .every(tr => tr.querySelectorAll('td').length === 4)
// 断言 3：列宽按 colgroup 生效（value 格最宽）
const cells = document.querySelector('.ee-match-tbl tbody tr').querySelectorAll('td')
cells[0].getBoundingClientRect().width < cells[2].getBoundingClientRect().width
// 断言 4：Aa 按钮拿到了 ci-toggle 样式（步骤 5 的回归）
const aa = document.querySelector('.ci-toggle')
getComputedStyle(aa).borderRadius === '4px'
// 断言 5：值格的数据银行变量联想没断——点开值输入框应能列出 captureVarNames
// 断言 6：headers 组 key 有联想下拉，query 组没有
// 断言 7：把运算符切到「存在」，值格应变空、Aa 与「测」都消失
```

- [ ] **步骤 8：Commit**

```bash
git add frontend/src/components/workbench/MatchCondRow.vue frontend/src/components/workbench/ExampleEditor.vue
git commit -m "refactor(frontend): 匹配条件四组改带框线表格，抽出 MatchCondRow

行的模板在四组间高度重复共 111 行（ExampleEditor 已 2383 行），且只有
key 控件有差异（autocomplete/input、联想源、placeholder）。抽成
MatchCondRow.vue 渲染单行，差异全走 props，子组件不认识分组。

表格形态对齐响应头 KvEditor：每格 1px solid #ebeef5、表头 #fafafa、
table-layout: fixed + colgroup 固定列宽（key 30% / 运算符 92px /
value 剩余 / 操作 66px）。四列，末列用 space-between 把 Aa/测 与删除
顶到两端。空态不渲染表格，只留空态文案与「+ 新增」。

组内「Header 条件」等标题删除——分段控件已写明分组。四个「+ 添加 X」
按钮统一为「+ 新增」，与响应头一致。

.ci-toggle 的样式从父级 scoped 移到子组件：scoped 只作用于本组件模板，
否则 Aa 按钮会掉成浏览器默认样式。"
```

---

### 任务 3：收尾核对

**文件：** 无新增，仅核对。

- [ ] **步骤 1：确认死代码已清干净**

```bash
cd frontend
grep -n "ee-match-items\|ee-match-item\b\|ee-match-group-title\|getMatchValuePlaceholder\|testMatchRegex\|ee-match-op-help" src/components/workbench/ExampleEditor.vue
```

预期：`.ee-match-op-help` 是**改动前就存在的死样式**（规格 §7 已记录，本次不修），其余应无输出。若 `.ee-match-items` / `.ee-match-group-title` 仍有命中，说明模板没删干净。

- [ ] **步骤 2：确认 git 没带入预览专用改动**

```bash
git status --short
```

预期：`frontend/vite.config.ts` 仍是未暂存的 `M`（指向 `:8001` 的代理，**始终不提交**），其余无意外文件。若误 add，用 `git restore --staged frontend/vite.config.ts`。

- [ ] **步骤 3：全量门禁 + 手册同步核对**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && \
  python3 ../.opencode/skills/deslop/scripts/audit_deslop.py src/components/workbench/MatchCondRow.vue src/components/workbench/ExampleEditor.vue src/utils/matchOps.ts && \
  ./node_modules/.bin/vite build --mode development 2>&1 | tail -2
```

```bash
grep -rn "匹配条件" docs/user-manual.md | head -5
```

预期：手册里关于匹配条件的描述仍准确——本次**只改呈现不动语义**（规格 §1），手册无需改。确认无「运算符下拉有 7 个选项」这类会因本次改动而失真的描述即可。

- [ ] **步骤 4：Commit**

```bash
git add -A frontend/src
git commit -m "chore(frontend): 匹配条件改框线列表的收尾核对

死代码清理确认、预览专用 vite.config.ts 未入库确认、全量门禁通过。"
```

若步骤 1–3 都没发现问题、本步无文件变更，则跳过 commit。

---

## 不要做的事

- **不要**把 `equalToJson` / `matchesJsonPath` / `equalToXml` 补成可选项（规格 §6：后端会静默按 `equalTo` 算错）
- **不要**给 `VarInput` 加 suffix 插槽——定稿是末列合并，不是把 Aa 塞进值输入框
- **不要**提交 `frontend/vite.config.ts`（预览专用代理）
- **不要**为了表格去改 `KvEditor.vue`——本次只让匹配条件向它看齐，不反向改它
- **不要**顺手删 `.ee-match-op-help`（改动前就存在的死样式，规格 §7 明确本次不修）
