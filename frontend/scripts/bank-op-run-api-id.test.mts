// 接线守卫：试运行的 api_id 透传（2026-10-14 二期 Task 9 的 4 路径矩阵）。
//
// 这个 task 的后端语义由 tests/test_bank_run_write_interface_vars.py 钉死；**前端
// 这一侧全是"接线"** —— 少一个 :api-id、少一处 options 透传，功能就静默退化成
// 「接口级变量永远不写」，而且不报任何错（后端判据是"没带 api 上下文"，合法）。
// 这类失效正是本仓反复吃亏的形态，所以逐条钉：
//
//   1) runOperation 的 options 契约：api_id 为 null/undefined **都不发键**
//      （发了 "api_id": null 后端也当没带，但排障时 body 里多一条噪音；
//       真正要防的是有人改成 `body.api_id = options.api_id` 无条件发）
//   2) 三个调用点都真的把 api_id 放进 options（不是只改了签名）
//   3) 旧的位置参数形态**一处都不剩**（漏一处 = 那个入口静默降级，且 TS 不报错
//      到运行时才炸 —— 位置参数与 options 对象在 TS 里是两种类型）
//   4) 两个组件都声明了 apiId prop；ExampleEditor 的**两个**挂载点都传
//      （漏一处 = 那一个入口降级，而两个入口在界面上长得一样）
//   5) DataBankDrawer 用**同一个 prop** 分派，不按挂载点分支
//   6) 闸门 approveOperationRun **不透传** api_id（闸门内部不用它）
//   7) WorkbenchView 全局入口**不传**（矩阵第 4 行的降级路径，传了就变成
//      "在项目级入口写某个接口的接口级变量"，语义错）
//   8) 变量行说明的两版：无 apiId 时**不渲染 interface 半句**

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const read = (...p: string[]) => readFileSync(join(here, '..', ...p), 'utf8')

const bankApi = read('src', 'api', 'bank.ts')
const dialog = read('src', 'components', 'workbench', 'BankOpDialog.vue')
const drawer = read('src', 'components', 'workbench', 'DataBankDrawer.vue')
const example = read('src', 'components', 'workbench', 'ExampleEditor.vue')
const workbench = read('src', 'views', 'WorkbenchView.vue')
const guard = read('src', 'utils', 'bankWriteGuard.ts')

let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  if (actual !== expected) {
    fails++
    console.error(`✗ ${label}\n    期望 ${JSON.stringify(expected)}，实得 ${JSON.stringify(actual)}`)
  }
}
function count(re: RegExp, s: string): number {
  return (s.match(re) ?? []).length
}
/** 取一段源码（从 from 到下一个 to）—— 用于把断言局限在函数体内 */
function slice(s: string, from: string, to: string): string {
  const i = s.indexOf(from)
  if (i < 0) return ''
  const j = s.indexOf(to, i + from.length)
  return j < 0 ? s.slice(i) : s.slice(i, j)
}

// ---- 1) runOperation options 契约 ----
eq(
  /api_id\?: number \| null/.test(bankApi), true,
  '★ runOperation 的 options 声明了 api_id?: number | null',
)
eq(
  /if \(options\?\.api_id != null\) body\.api_id = options\.api_id/.test(bankApi), true,
  '★ api_id 为 null/undefined 都不发这个键（判据是 != null，不是真值判断）',
)
eq(
  /if \(options\?\.write_project_vars\) body\.write_project_vars = true/.test(bankApi), true,
  '★ write_project_vars 仍是"显式传 true 才发"（默认不发）',
)
eq(
  /options\?: \{\s*\n\s*request_ctx\?:/.test(bankApi), true,
  '★ runOperation 第三个形参是 options 对象（旧的位置参数形态已删）',
)
// 响应两字段：不声明的话 `data.interface_written_vars` 直接 TS 编译错，
// 但**只声明不消费**同样要防（消费点在下面第 8 组）
eq(
  /interface_written_vars\?: Record<string, unknown>/.test(bankApi), true,
  '★ OperationRunResult 声明了 interface_written_vars',
)
eq(
  /interface_skipped_vars\?: \{ name: string; reason: string \}\[\]/.test(bankApi), true,
  '★ OperationRunResult 声明了 interface_skipped_vars',
)

// ---- 2) 三个调用点都真的带了 api_id ----
const dialogRun = slice(dialog, 'async function onRunAndWrite()', 'const aiTip = computed')
eq(
  /runOperation\(props\.projectId, opId, \{/.test(dialogRun), true,
  '★ BankOpDialog 的写入按钮走 options 形态',
)
eq(
  /api_id: props\.apiId \?\? undefined/.test(dialogRun), true,
  '★ BankOpDialog 把 props.apiId 透传（undefined 时 runOperation 不发键）',
)
eq(
  /write_project_vars: true/.test(dialogRun), true,
  '★ BankOpDialog 的写入按钮显式勾 write_project_vars（矩阵第 1 行）',
)

const drawerRun = slice(drawer, 'async function onRunOp(', '// ---- 变量 ----')
eq(
  /runOperation\(props\.projectId, row\.id, \{/.test(drawerRun), true,
  '★ DataBankDrawer 的「运行」走 options 形态',
)
eq(
  /api_id: props\.apiId \?\? undefined/.test(drawerRun), true,
  '★ DataBankDrawer 的「运行」透传 props.apiId（矩阵第 3 行）',
)
// 判据取代码行 `write_project_vars: true`（不能只搜词：注释里就写着"不勾
// write_project_vars"，搜词会被自己的注释骗红）
eq(
  count(/write_project_vars: true/g, drawerRun), 0,
  '★ DataBankDrawer 的「运行」**不勾** write_project_vars（只想看结果）',
)

const exampleRun = slice(example, 'async function onTestStep(', '/** 同一步重跑覆盖旧结果')
eq(
  /runOperation\(pid, opId, \{/.test(exampleRun), true,
  '★ ExampleEditor 的「测试这一步」走 options 形态',
)
eq(
  /api_id: props\.modelValue\?\.api_id \?\? undefined/.test(exampleRun), true,
  '★ ExampleEditor 的「测试这一步」透传当前接口 id（矩阵第 2 行）',
)
eq(
  count(/write_project_vars: true/g, exampleRun), 0,
  '★ ExampleEditor 的「测试这一步」**不勾** write_project_vars',
)

// ---- 3) 旧位置参数形态一处都不剩 ----
// 逐个钉旧形态的**原文**：正则扫"第 3 个实参不是 {"那种写法会误伤注释与文档
// （bank.ts 的 docstring 里就写着签名），逐个原文比对既准又能被变异打中。
eq(
  /runOperation\(props\.projectId, opId, null, true\)/.test(dialog), false,
  '★ BankOpDialog 没有残留 `runOperation(pid, opId, null, true)` 旧形态',
)
eq(
  /runOperation\(props\.projectId, row\.id, approval\.requestCtx\)/.test(drawer), false,
  '★ DataBankDrawer 没有残留 `runOperation(pid, id, ctx)` 旧形态',
)
eq(
  /runOperation\(pid, opId, approval\.requestCtx\)/.test(example), false,
  '★ ExampleEditor 没有残留 `runOperation(pid, opId, ctx)` 旧形态',
)
eq(
  count(/runOperation\(/g, dialog + drawer + example), 3,
  '★ runOperation 的调用点正好 3 个（新增/删除调用点都要同步这份守卫）',
)

// ---- 4) props 声明 + ExampleEditor 两个挂载点都传 ----
eq(
  /apiId\?: number \| null/.test(slice(dialog, 'const props = defineProps', 'const emit = defineEmits')),
  true, '★ BankOpDialog 声明了 apiId?: number | null prop',
)
eq(
  /apiId\?: number \| null/.test(slice(drawer, 'const props = defineProps', 'const emit = defineEmits')),
  true, '★ DataBankDrawer 声明了 apiId?: number | null prop',
)
// 逐个挂载点钉（不是数总数）：ExampleEditor 里还有第三处 `:api-id`（AI 助手
// 抽屉，Task 7 接的），数总数会把"漏了抽屉那一处"变成仍然通过。
eq(
  /:api-id="props\.modelValue\?\.api_id"/.test(slice(example, '<data-bank-drawer', '/>')),
  true, '★ ExampleEditor 的抽屉挂载点传了 api-id（矩阵第 3 行的入口）',
)
eq(
  /:api-id="props\.modelValue\?\.api_id"/.test(slice(example, '<bank-op-dialog', '/>')),
  true, '★ ExampleEditor 的直挂弹窗挂载点传了 api-id（矩阵第 1/2 行的入口）',
)
eq(
  /:api-id="props\.apiId"/.test(drawer), true,
  '★ DataBankDrawer 把它收到的 apiId 转给抽屉里的 BankOpDialog',
)

// ---- 5) 同一个 prop 分派，不按挂载点分支 ----
// 反例形态：props.fromExample ? props.apiId : undefined / 传一个 apiContext 对象。
// 判据取"props.apiId 只在一处出现且不带任何条件修饰"。
eq(
  count(/props\.apiId/g, drawer), 2,
  '★ DataBankDrawer 里 props.apiId 恰好 2 处消费（转给弹窗 + 运行透传）',
)
eq(
  /api_id: props\.apiId \?\? undefined/.test(drawerRun), true,
  '★ 运行时的 api_id 判据只有 `?? undefined` 一层（没有按挂载点的 if 分支）',
)

// ---- 6) 闸门不透传 api_id ----
const guardSig = slice(guard, 'export async function approveOperationRun(', '): Promise<')
eq(
  /api_id/.test(guardSig), false,
  '★ approveOperationRun 的签名里没有 api_id（闸门不用它——最小改动）',
)

// ---- 7) WorkbenchView 全局入口不传（降级） ----
eq(
  /:api-id/.test(slice(workbench, '<data-bank-drawer', '/>')), false,
  '★ WorkbenchView 的全局入口**不传** api-id（矩阵第 4 行：降级为只写全局）',
)

// ---- 8) 变量行说明两版 ----
const hint = slice(dialog, '<p class="op-var-global-hint">', '</p>')
eq(
  /不勾 = 写入当前接口的接口级变量（立即落库）｜勾 = 写项目级/.test(hint), true,
  '★ 有 apiId 版文案点明"不勾 = 写当前接口的接口级变量（立即落库）"',
)
eq(
  /<template v-if="hasApiId">/.test(hint) && /<template v-else>/.test(hint), true,
  '★ 说明是两版（v-if/v-else），不是一版硬写死',
)
const elseHalf = hint.slice(hint.indexOf('<template v-else>'))
eq(
  /vars\.interface/.test(elseHalf), false,
  '★ 无 apiId 版**不渲染** interface 半句（渲染了用户会以为接口变量也写进去了）',
)
eq(
  /勾「全局」= 写回全局变量/.test(elseHalf), true,
  '★ 无 apiId 版保留了 global 半句',
)
eq(
  /vars\.interface/.test(hint.slice(0, hint.indexOf('<template v-else>'))), true,
  '★ 有 apiId 版提到了 vars.interface 的引用形态',
)
// 两个命名空间分别回报（合成一句用户分不清哪个变量落在哪一层）
eq(
  /data\.interface_written_vars/.test(dialogRun) && /data\.written_vars/.test(dialogRun), true,
  '★ BankOpDialog 分别消费 interface_written_vars 与 written_vars',
)

if (fails) {
  console.error(`\n接线守卫失败：${fails} / ${checks} 条`)
  process.exit(1)
}
console.log(`全部通过（bank-op-run-api-id：${checks} 条断言）`)
