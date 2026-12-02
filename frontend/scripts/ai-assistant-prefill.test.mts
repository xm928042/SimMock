/**
 * Task 8 prefill 消费与卡片展示守卫（Ruling 17/18/20/21/23/24/26）。
 *
 * 覆盖三层，全部真跑而非纯源码文本匹配：
 *   1. 纯函数：prefillConsume（模块级一次性消费）、prefillPayload（prefill 结构 →
 *      flat ApplyPayload）、assistantTaskProgress.visibleCompletedStepKeys /
 *      shouldNotifyTaskProgress(prefill 排除)。
 *   2. 行为级：TaskStepCard 对 prefill-only 完成不弹成功 toast、不广播
 *      assistantApplied（假成功抑制），cancelled 不算失败。
 *   3. 编译级（发布闸门）：@vue/compiler-sfc parse + compileTemplate 生成的
 *      render code 里，readonly_code 分支真的产出 <pre> 文本节点、数据源
 *      label 走 optionLabel、clamp 存在 —— 源码文本匹配不是唯一证据。
 *
 * 发布闸门两类字面测试名：`sql_text readonly_code` / `datasource option label`。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ai-assistant-prefill.test.mts
 * ============================ 改这个文件后必须重跑 ============================
 *   cd frontend && node --experimental-strip-types scripts/ai-assistant-prefill.test.mts
 *   cd frontend && node --experimental-strip-types scripts/assistant-task-progress.test.mts
 *   cd frontend && npm test && npm run build
 * ===========================================================================
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { isDeepStrictEqual } from 'node:util'

import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'

import {
  isPrefillConsumed, markPrefillConsumed, resetPrefillConsumed,
  __setPrefillConsumedForTest,
} from '../src/stores/prefillConsume.ts'
import * as prefillConsume from '../src/stores/prefillConsume.ts'
import { shouldHandoffPrefillFailure, toApplyPayload } from '../src/utils/prefillPayload.ts'
import * as prefillPayloadModule from '../src/utils/prefillPayload.ts'
import { createActionPendingGate } from '../src/utils/actionPendingGate.ts'
import { replanPollAction, shouldSyncPolling } from '../src/components/assistant/replanPolling.ts'
import * as taskProgress from '../src/utils/assistantTaskProgress.ts'
import * as taskFocus from '../src/components/assistant/taskFocus.ts'
import {
  diffTaskProgress, shouldNotifyTaskProgress, visibleCompletedStepKeys,
} from '../src/utils/assistantTaskProgress.ts'
import * as stepInputValue from '../src/utils/stepInputValue.ts'
import { optionLabel, optionValue } from '../src/utils/stepInputValue.ts'
import { escapeHtml } from '../src/utils/highlight.ts'
import { SAFE_RENDERERS, auditAssistantVhtml } from './assistant-v-html-audit.mts'
import { bodyOf, countOf, ifBlocks, matchBrace } from './guard-source.mts'

/** 发布闸门用例名（node:test）：必须可单独报告 pass/fail，不能只是章节标题。 */
const gateTests: Array<{ name: string; run: () => void | Promise<void> }> = []
function gateTest(name: string, run: () => void | Promise<void>) {
  gateTests.push({ name, run })
}

interface CardRuntime {
  readonlySqlField: (step: unknown) => unknown
  datasourceName: (step: unknown) => string
  missingDatasource: (step: unknown) => boolean
  approveBlocked: (step: unknown) => boolean
  stepSqlText: (step: unknown) => string
  sqlDisplayText: (step: unknown) => string
  sqlCollapsible: (step: unknown) => boolean
  prefillStatus: (step: unknown) => 'ok' | 'pending' | 'idle'
  retryPrefill: (step: unknown) => Promise<void>
  applyTask: (task: unknown) => Promise<void>
  prefillPendingLabel: (step: { step_key: string }) => string
  retryPrefillKeys: { value: Record<string, boolean> }
  prefillPending: { value: Record<string, string> }
  applyCalls: Array<{ kind: string; mode: string; payload: unknown }>
  task: { value: unknown }
}

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

// F-E：两处 Python 对账共用一个前置探测；venv/interpreter 缺失时不可判定，
// 不能只记一个 fail 后跳过运行期对账断言。显式 EXIT=1 让整套守卫红。
const backendPython = process.env.TASK8_PREFILL_PYTHON ?? `${root}../backend/.venv/bin/python`
const backendCwd = `${root}../backend`
let backendPythonVerified = false
function requireBackendPython(): void {
  if (!existsSync(backendPython)) {
    console.error(`✗ F-E 运行期对账环境不满足：${backendPython} 不存在`)
    console.error('✗ F-E 运行期 TOOL_FORMS / Control AST 对账断言不执行；整套守卫 EXIT=1，不静默跳过')
    process.exit(1)
  }
  if (backendPythonVerified) return
  yes(true, 'F-E 运行期对账前置条件：Python 解释器存在（venv 缺失时运行期对账断言不可判定）')
  backendPythonVerified = true
}
requireBackendPython()
function runBackendPython(script: string) {
  requireBackendPython()
  return spawnSync(backendPython, ['-c', script], {
    cwd: backendCwd, encoding: 'utf8', timeout: 60_000,
  })
}

// ---------------------------------------------------------------------------
// 1. prefillConsume：模块级一次性消费（真跑）
// ---------------------------------------------------------------------------
console.log('\n== prefillConsume：mark/is/reset（真跑）==')
resetPrefillConsumed(1, 's1')
yes(isPrefillConsumed(1, 's1') === false, '初始未消费')
markPrefillConsumed(1, 's1')
yes(isPrefillConsumed(1, 's1') === true, 'mark → true')
yes(isPrefillConsumed(1, 's2') === false, '同任务另一 stepKey → false')
yes(isPrefillConsumed(2, 's1') === false, '另一任务同 stepKey → false（key 必须带 taskId）')
resetPrefillConsumed(1, 's1')
yes(isPrefillConsumed(1, 's1') === false, 'reset → false')
markPrefillConsumed(1, 's1')
yes(isPrefillConsumed(1, 's1') === true, 'reset 后可重新消费（打开并填入重试）')
resetPrefillConsumed(1, 's1')

// ---------------------------------------------------------------------------
// 2. prefillPayload：prefill 结构 → flat ApplyPayload（真跑）
// ---------------------------------------------------------------------------
console.log('\n== prefillPayload：flat 映射（真跑）==')
const PREFILL = {
  kind: 'bank_op',
  identity: { project_id: 7, operation_id: null },
  // R26 前端映射约定 + 未来 Task 10 导航路径样本（后端当前不产该键，不是后端下发字段）。
  page_token_hint: 'tok-abc',
  display: { name: '查询用户', datasource: '本地开发库' },
  fields: {
    name: '查询用户',
    datasource_id: 4,
    sql_text: 'SELECT * FROM users',
    timeout_ms: 5000,
    max_rows: 100,
    description: null,
    capture_rules: [{ var: 'user_id', path: 'data.id', regex: null, scope: 'interface' }],
  },
} as const

const payload = toApplyPayload(PREFILL)
yes(payload !== null, '合法 prefill → 非 null payload')
yes(payload !== null && 'identity' in payload === false, 'flat：无 identity 嵌套（R26）')
yes(payload !== null && payload.page_token === 'tok-abc',
  'R26 前端映射约定 + 未来 Task 10 导航路径样本：page_token_hint 映射为 page_token（后端当前不产该键，不是后端下发字段）')
// kind 不进 payload（R26：flat 契约无 kind 键，bridge.apply 第一参承载）
yes(payload !== null && !('kind' in payload), 'kind 不进 payload（bridge.apply 第一参承载，flat 无 kind 键）')
yes(payload !== null && payload.project_id === 7 && payload.operation_id === null,
  'identity 摊平到顶层：project_id/operation_id')
yes(payload !== null && payload.fields?.datasource_id === 4
  && typeof payload.fields?.datasource_id === 'number',
  'number datasource_id 不被 String 化')
yes(payload !== null && payload.fields?.sql_text === 'SELECT * FROM users'
  && payload.sql === 'SELECT * FROM users',
  'fields.sql_text 同步进顶层 sql（payload.sql）')
yes(payload !== null && payload.display?.datasource === '本地开发库',
  'display 透传（卡片展示用）')
// F-B：整份 fields 内容完整性（capture_rules / regex:null / scope:'interface'）。
// 变异 fields: {...fields, capture_rules: []} 会让 deepEqual 精确红。
yes(payload !== null && isDeepStrictEqual(payload.fields, PREFILL.fields),
  'F-B payload.fields 与 PREFILL.fields deepEqual：整份字段完整透传（含 capture_rules/regex:null/scope:interface）')
yes(payload !== null && Array.isArray(payload.fields?.capture_rules)
  && payload.fields.capture_rules[0]?.regex === null
  && payload.fields.capture_rules[0]?.scope === 'interface',
  'F-B capture_rules 保留 regex:null / scope:interface 原文')
const SQL_20K = 'x'.repeat(20_000)
const payload20k = toApplyPayload({ ...PREFILL, fields: { ...PREFILL.fields, sql_text: SQL_20K } })
yes(payload20k !== null && payload20k.sql === SQL_20K && payload20k.fields?.sql_text === SQL_20K,
  '20k sql_text 不被截断')
// 非法/缺失 prefill → null（卡片不消费、不弹成功 toast）
yes(toApplyPayload(null) === null, 'null prefill → null')
yes(toApplyPayload(undefined) === null, 'undefined prefill → null')
yes(toApplyPayload('bank_op') === null, '非对象 prefill → null')
yes(toApplyPayload({ kind: 'bank_op' }) === null, '缺 identity → null（无法定位页面不猜）')
yes(toApplyPayload({ kind: 'example_editor', identity: { project_id: 1 } }) === null,
  'kind 不在白名单 → null')
yes(toApplyPayload({ kind: 'bank_op', identity: { project_id: 1 }, fields: 'no' }) === null,
  'fields 非对象 → null（整单代填没有 fields 就是空载荷）')
const noPageToken = toApplyPayload({ ...PREFILL, page_token_hint: undefined })
yes(noPageToken !== null && noPageToken.page_token === null,
  'page_token_hint 缺省 → page_token null（bridge 回落实体匹配）')

// fix round 3（新 P2）：只有「目标弹窗不可用/不匹配」才允许 handoff。
// cancelled/prefill_failed/readonly 等表示弹窗已开或载荷问题——走 handoff 会
// 经抽屉 openOpDialog 关闭再重开目标弹窗，丢弃未保存编辑并再次确认。
const HANDOFF_REASONS = ['no_provider', 'mismatch', 'ambiguous'] as const
const NON_HANDOFF_REASONS = [
  'cancelled', 'prefill_failed', 'readonly', 'apply_failed', 'no_handler', undefined,
] as const
for (const reason of HANDOFF_REASONS) {
  yes(shouldHandoffPrefillFailure(reason) === true,
    `shouldHandoffPrefillFailure(${reason}) → true（白名单恰三项）`)
}
for (const reason of NON_HANDOFF_REASONS) {
  yes(shouldHandoffPrefillFailure(reason) === false,
    `shouldHandoffPrefillFailure(${String(reason)}) → false（弹窗已开/载荷问题不得 handoff）`)
}

// F-D：用 TypeScript 真 AST 读 PREFILL_KINDS 初始化表达式，不靠裸正则计数。
const payloadAst = ts.createSourceFile(
  'prefillPayload.ts', read('src/utils/prefillPayload.ts'),
  ts.ScriptTarget.Latest, true, ts.ScriptKind.TS,
)
const kindDecls: ts.VariableDeclaration[] = []
for (const stmt of payloadAst.statements) {
  if (!ts.isVariableStatement(stmt)) continue
  for (const decl of stmt.declarationList.declarations) {
    if (ts.isIdentifier(decl.name) && decl.name.text === 'PREFILL_KINDS') kindDecls.push(decl)
  }
}
const kindInit = kindDecls[0]?.initializer
const kindArray = kindInit && ts.isNewExpression(kindInit)
  && ts.isIdentifier(kindInit.expression) && kindInit.expression.text === 'Set'
  && kindInit.arguments?.length === 1 && ts.isArrayLiteralExpression(kindInit.arguments[0])
  ? kindInit.arguments[0].elements
  : []
const parsedKinds = kindArray.map((el) => ts.isStringLiteral(el)
  ? el.text
  : `<non-string:${ts.SyntaxKind[el.kind]}>`)
yes(kindDecls.length === 1 && parsedKinds.length === 1 && parsedKinds[0] === 'bank_op',
  `F-D TS AST 真读 PREFILL_KINDS：集合恰为 {bank_op}（实际 ${JSON.stringify(parsedKinds)}；新增 anything 必红）`)
const REJECTED_KINDS: unknown[] = ['example_editor', 'anything', '', null, undefined, 7, {}, ['bank_op']]
for (const kind of REJECTED_KINDS) {
  yes(toApplyPayload({ ...PREFILL, kind }) === null,
    `F-D 非白名单 kind ${Array.isArray(kind) ? JSON.stringify(kind) : String(kind)} → null（白名单扩张必红）`)
}

// F-G：tok-abc 是 R26 前端映射约定 + 未来 Task 10 导航路径样本，不是后端下发字段。
// 轻量后端 grep 钉住「后端当前不产该键」，并自检守卫标签不冒充生产契约。
function backendPyFiles(dir: string): string[] {
  const out: string[] = []
  for (const ent of readdirSync(dir, { withFileTypes: true })) {
    const full = `${dir}/${ent.name}`
    if (ent.isDirectory()) out.push(...backendPyFiles(full))
    else if (ent.isFile() && ent.name.endsWith('.py')) out.push(full)
  }
  return out
}
const backendHintRefs = backendPyFiles(`${root}../backend/app`)
  .filter((file) => readFileSync(file, 'utf8').includes('page_token_hint'))
yes(backendHintRefs.length === 0,
  `F-G 后端 app 当前无 page_token_hint 键（实际引用文件 ${backendHintRefs.length} 个；tok-abc 不是后端下发字段）`)
const guardSrc = read('scripts/ai-assistant-prefill.test.mts')
const tokenAssertionStart = guardSrc.indexOf("yes(payload !== null && payload.page_token === 'tok-abc'")
const tokenAssertionEnd = guardSrc.indexOf('// kind 不进 payload', tokenAssertionStart)
const tokenAssertion = tokenAssertionStart >= 0 && tokenAssertionEnd > tokenAssertionStart
  ? guardSrc.slice(tokenAssertionStart, tokenAssertionEnd)
  : ''
yes(/R26 前端映射约定/.test(tokenAssertion) && /未来 Task 10 导航路径样本/.test(tokenAssertion)
  && /后端当前不产该键/.test(tokenAssertion),
  'F-G tok-abc 样本标签标注 R26 前端映射/未来 Task 10 导航样本（后端当前不产该键）')
yes(!/后端生产字段|后端已下发|生产契约证据/.test(tokenAssertion),
  'F-G tok-abc 样本标签不得声称后端生产字段/已下发/生产契约证据（V7 改回即红）')

// ---------------------------------------------------------------------------
// 3. assistantTaskProgress：prefill 排除（Ruling 19，真跑）
// ---------------------------------------------------------------------------
console.log('\n== assistantTaskProgress：visibleCompletedStepKeys / prefill 排除 ==')
const STEPS_PREFILL = [
  { step_key: 'p1', status: 'completed', output: { prefill: { kind: 'bank_op', identity: {}, fields: {} } } },
  { step_key: 'd1', status: 'completed', output: { created_id: 9 } },
]
const STEPS_PREFILL_NULL = [
  { step_key: 'p2', status: 'completed', output: null },
  { step_key: 'd2', status: 'completed', output: { prefill: null } },
]
const diffMixed = diffTaskProgress(
  { status: 'running', steps: [{ step_key: 'p1', status: 'running' }, { step_key: 'd1', status: 'running' }] },
  { status: 'running', steps: STEPS_PREFILL },
)
yes(JSON.stringify(visibleCompletedStepKeys(diffMixed, STEPS_PREFILL)) === JSON.stringify(['d1']),
  'visibleCompletedStepKeys 剔除 output.prefill 步骤、保持后端顺序')
const diffNullOutput = diffTaskProgress(
  { status: 'running', steps: [{ step_key: 'p2', status: 'running' }, { step_key: 'd2', status: 'running' }] },
  { status: 'running', steps: STEPS_PREFILL_NULL },
)
yes(JSON.stringify(visibleCompletedStepKeys(diffNullOutput, STEPS_PREFILL_NULL)) === JSON.stringify(['p2', 'd2']),
  'output 为 null / output.prefill 为 null 都不算 prefill（可见）')
const diffPrefillOnly = diffTaskProgress(
  { status: 'running', steps: [{ step_key: 'p1', status: 'running' }] },
  { status: 'running', steps: [STEPS_PREFILL[0]] },
)
yes(visibleCompletedStepKeys(diffPrefillOnly, [STEPS_PREFILL[0]]).length === 0,
  '整单全是 prefill 完成 → 可见完成数为 0')
yes(shouldNotifyTaskProgress(diffPrefillOnly, [STEPS_PREFILL[0]]) === false,
  'prefill-only 完成不广播（shouldNotifyTaskProgress 带 steps）')
yes(shouldNotifyTaskProgress(
  { newlyCompletedStepKeys: [], enteredCompleted: true, enteredFailed: false },
  [STEPS_PREFILL[0]],
) === false,
  'enteredCompleted 但全部新完成是 prefill → 不广播成功（假成功抑制）')
yes(shouldNotifyTaskProgress(diffMixed, STEPS_PREFILL) === true,
  '混合批次有非 prefill 完成 → 照常广播')
yes(shouldNotifyTaskProgress(
  { newlyCompletedStepKeys: [], enteredCompleted: true, enteredFailed: false },
  [STEPS_PREFILL[0]],
) === false,
  'enteredCompleted 但全部新完成是 prefill → 不广播成功')
yes(shouldNotifyTaskProgress(
  { newlyCompletedStepKeys: [], enteredCompleted: false, enteredFailed: true },
  [STEPS_PREFILL[0]],
) === true,
  'enteredFailed 不受 prefill 排除影响（失败永远要提示）')
const diffNoSteps = diffTaskProgress(
  { status: 'running', steps: [{ step_key: 'x', status: 'running' }] },
  { status: 'running', steps: [{ step_key: 'x', status: 'completed' }] },
)
yes(shouldNotifyTaskProgress(diffNoSteps) === true && visibleCompletedStepKeys(diffNoSteps, null).length === 1,
  'steps 缺省（旧调用形态）→ 布尔语义不变、全部可见')

// ---------------------------------------------------------------------------
// 4. 行为级：TaskStepCard prefill 消费与假成功抑制（真组件编译 + 运行逻辑）
//    无 jsdom；用 render code 钉模板形状 + 组件源码钉消费链路。
// ---------------------------------------------------------------------------
console.log('\n== TaskStepCard：prefill 消费链路（编译级）==')
const cardSrc = read('src/components/assistant/TaskStepCard.vue')
const cardParsed = parse(cardSrc, { filename: 'TaskStepCard.vue' })
const cardDescriptor = cardParsed.descriptor
yes(cardParsed.errors.length === 0, `TaskStepCard SFC 解析无错误（${cardParsed.errors.length} 条）`)
if (!cardDescriptor.template || !cardDescriptor.scriptSetup) {
  console.error('✗ TaskStepCard.vue 缺 template / script setup')
  process.exit(1)
}
const cardCompiled = compileTemplate({
  source: cardDescriptor.template.content,
  filename: 'TaskStepCard.vue',
  id: 'task-step-card-prefill-guard',
})
yes((cardCompiled.errors ?? []).length === 0,
  `TaskStepCard 模板编译无错误（${(cardCompiled.errors ?? []).length} 条）`)
const cardRender = cardCompiled.code
const cardScript = cardDescriptor.scriptSetup.content

// 发布闸门：「测试名」不是源码注释/章节标题，而是可独立失败的断言组。
// 把编译后的 setup 用 TypeScript 真解析后求值，直接喂真实入口下发的
// step.form.fields，验证卡片主体的运行时取值（不依赖编辑表单展开）。
const cardModule = compileScript(cardDescriptor, {
  id: 'task-step-card-prefill-guard', inlineTemplate: true,
})
const cardJs = ts.transpileModule(cardModule.content, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
}).outputText
const setupMarker = 'setup(__props, { emit: __emit }) {'
const setupStart = cardJs.indexOf(setupMarker)
const setupEnd = cardJs.indexOf('        return (_ctx, _cache) => {', setupStart)
const setupBody = cardJs.slice(setupStart + setupMarker.length, setupEnd)
  .replace(/const props = __props;?/g, '')
  .replace(/const emit = __emit;?/g, '')
// 编译 setup 自带 `const task = ref(null)`；用替换把桩值改成守卫的任务 id，
// 让 prefillStatus 真读模块级消费标记，而不是另造一个同名变量。
  .replace('const task = ref(null)', 'const task = { value: { id: 3, steps: [] } }')
const cardDeps = { ...stepInputValue, ...taskProgress, ...taskFocus, ...prefillPayloadModule, prefillConsume }
const depNames = Object.keys(cardDeps).join(',')
/** 图标桩从组件真实 import 派生：手写清单会随组件新增图标而假红（改分页卡时
 *  新增 CircleCheck/ArrowLeft 等就踩过一次），派生后图标增删不再与守卫漂移。 */
const iconImport = cardScript.match(/import\s*\{([^}]*)\}\s*from\s*'@\/components\/icons'/)
if (!iconImport) {
  console.error('✗ TaskStepCard 未从 @/components/icons 导入图标，求值沙箱无法派生图标桩')
  process.exit(1)
}
const iconNames = iconImport[1].split(',').map((s) => s.trim()).filter(Boolean)
const iconStubLines = iconNames.map((n, i) => `const ${n} = ${i + 1}`).join('\n  ')
/** 编译后 setup 的行为级求值：除了卡片展示 helper，再把真实的 retryPrefill /
 *  applyTask 暴露给守卫，显式重试必须靠组件自己的 retryPrefillKeys 生效。 */
const cardRuntime = new Function('m', 'createActionPendingGate', 'replanPollAction', 'shouldSyncPolling', `
  const { ${depNames} } = m
  const { isPrefillConsumed, markPrefillConsumed, resetPrefillConsumed, __setPrefillConsumedForTest } = m.prefillConsume
  const ref = (x) => ({ value: x })
  const computed = (f) => ({ get value() { return f() } })
  const onMounted = () => {}
  const onUnmounted = () => {}
  const watch = () => {}
  const useI18n = () => ({ t: (k) => k, locale: ref('zh') })
  const useAssistantStore = () => ({})
  const applyCalls = []
  const useAssistantPageBridgeStore = () => ({
    apply: async (kind, mode, payload) => {
      applyCalls.push({ kind, mode, payload })
      return { ok: true }
    },
  })
  const getV2Task = async (id) => taskRuntime.value
  const setInterval = () => 0
  const clearInterval = () => {}
  const props = { taskId: 3 }
  const emit = () => {}
  const copyToClipboard = async () => {}
  const emitAssistantApplied = () => {}
  const impactPartsFromCounts = () => []
  const dependencyTitlesOf = () => []
  const planStepsOf = () => []
  const stepTitleOf = () => ''
  const ElMessage = { success() {}, error() {} }
  ${iconStubLines}
  ${setupBody}
  const taskRuntime = task
  return {
    readonlySqlField, datasourceName, missingDatasource, approveBlocked,
    stepSqlText, sqlDisplayText, sqlCollapsible, prefillStatus,
    retryPrefill, applyTask, prefillPendingLabel,
    retryPrefillKeys: typeof retryPrefillKeys === 'undefined' ? { value: {} } : retryPrefillKeys,
    prefillPending, applyCalls, task,
  }
`)(cardDeps, createActionPendingGate, replanPollAction, shouldSyncPolling) as CardRuntime
const cardHelpers = cardRuntime

/** 真实 `_v2_task_response` 入口下发过的 step.form.fields 形状。 */
function realEntryStep(options?: unknown[]) {
  return {
    step_key: 's1', status: 'completed', depends_on: [], output: null,
    form: {
      tool: 'bank_operation.create', key_values: [],
      fields: [
        { name: 'sql_text', control: 'readonly_code', value: 'SELECT * FROM users' },
        { name: 'datasource_id', control: 'select', value: 4, options: options ?? [{ value: 4, label: '本地开发库' }] },
        { name: 'response_body', control: 'code', value: '{"ok":true}' },
      ],
    },
  }
}

// 发布闸门 1：卡片主体 SQL 只读块。断言落在**编译产物**：模板里必须有
// readonly_code 的 <pre> 展示分支，且不挂在 formOpen（编辑表单展开）之下。
// 变异「把整个 readonly_code 分支包进合法 HTML 注释」→ 编译产物没有该分支 → 红。
// （readonly_code / optionLabel 等取值写在 script setup 的纯函数里，编译产物
// 只出现函数名调用 —— 分支存在性由 `readonlySqlField` 的 control 判据在
// script + 编译产物两侧同时钉住。）
console.log('\n== 发布闸门：sql_text readonly_code（编译级）==')
gateTest('sql_text readonly_code', () => {
  const readonlyCodeIdx = cardRender.indexOf('readonlySqlField(step)')
  assert.ok(readonlyCodeIdx >= 0, '编译产物引用 readonlySqlField（注释掉该分支即红）')
  const preAfterReadonly = cardRender.indexOf('createElementVNode("pre"', readonlyCodeIdx)
  assert.ok(preAfterReadonly > readonlyCodeIdx,
    'readonly_code 展示分支编译出 <pre> 文本节点（合法注释伪装/源码诱饵都过不了这关）')
  const preAfter = cardRender.slice(preAfterReadonly, preAfterReadonly + 300)
  assert.match(preAfter, /sqlDisplayText\(step\)/, '<pre> 文本节点绑定 sqlDisplayText')
  const preBefore = cardRender.slice(Math.max(0, preAfterReadonly - 300), preAfterReadonly)
  assert.ok(preBefore.length > 0 && !/formOpen\[/.test(preBefore),
    'SQL 只读块不挂在 formOpen 之下（卡片主体不依赖编辑表单展开）')
  assert.match(cardScript, /control === 'readonly_code'/)
  assert.match(cardScript, /name === 'sql_text'/)
  assert.match(cardScript, /copyToClipboard/)
  assert.match(cardScript, /isCodeCollapsible\(/)
  assert.match(cardScript, /foldCode\(/)
  // Ruling 44：sound 白名单由共享总入口负责；这里只保留发布闸门主体所需的
  // 「精确 2 次」计数，并在卡片守卫里用 TS AST 反向钉住它不能写成恒真。
  assert.deepEqual(auditAssistantVhtml(cardSrc), [],
    '发布闸门 v-html/innerHTML 单一总入口零问题（动态属性/重复/修饰符必红）')
  const dynamicHtml = [...cardRender.matchAll(/innerHTML: _ctx\.([^\n,]+)/g)]
    .map((match) => match[1].trim())
  assert.equal(dynamicHtml.length, 2,
    `编译产物中 innerHTML: _ctx. 恰 2 次（实际 ${dynamicHtml.length}；恒真计数/第三处 v-html 必红）`)
  // 允许的渲染器从审计白名单派生（不在这里手写第二份精确表达式清单：摘要改走
  // renderPlanSummaryDoc 时曾漂移假红）。SQL 仍必须走 <pre> 文本节点。
  const unsafeHtml = dynamicHtml.filter((expr) => !SAFE_RENDERERS.some((name) => expr.startsWith(`${name}(`)))
  assert.deepEqual(unsafeHtml, [], '两处动态 innerHTML 都来自白名单 v-html（SQL 仍走 <pre> 文本节点）')
  // 编译后 setup 真跑：form.fields 的 readonly_code 值进入卡片主体 SQL 文本；
  // response_body 的 code 控件仍是可编辑字段，不能被全局只读化。
  const step = realEntryStep()
  assert.ok(cardHelpers.readonlySqlField(step), '卡片主体命中 sql_text readonly_code 字段')
  assert.equal(cardHelpers.stepSqlText(step), 'SELECT * FROM users')
  assert.equal(cardHelpers.sqlDisplayText(step), 'SELECT * FROM users')
  assert.equal(cardHelpers.sqlCollapsible(step), false, '短 SQL 不展示折叠按钮')
  assert.equal(step.form.fields[2].control, 'code', 'response_body 的 code 仍可编辑')
  assert.match(formRender, /field\.control === 'code'/, 'StepInputForm 编译产物保留 code 控件分支')
})

console.log('\n== 发布闸门：datasource option label（编译级）==')
gateTest('datasource option label', () => {
  // 数据源下拉/名称必须显示 label 而非裸 id：script 的取名函数走 optionLabel；
  // 变异「optionLabel 换 optionValue」→ 渲染裸 id → 红。
  assert.match(cardScript, /optionLabel\(/)
  const dsLabelFn = cardScript.match(/function datasourceName[\s\S]*?\n\}/)?.[0] ?? ''
  assert.match(dsLabelFn, /optionLabel\(hit\)/, 'datasourceName 用 optionLabel 取 label（换 optionValue 必红）')
  assert.match(cardScript, /optionLabelForValue|findDataSourceLabel|datasourceLabel|datasourceName/)
  // 空 options 阻断批准：approve 按钮 disabled 判据里出现数据源缺失。
  assert.match(cardScript, /function missingDatasource[\s\S]*?\n\}/)
  // 把三个编译后函数按源码求值（depsReady 依赖 task.value → 用桩替代）。
  const stripTypes = (fn: string): string => fn
    .replace(/\(step: V2Step\)/g, '(step)')
    .replace(/: boolean/g, '')
    .replace(/: V2Step/g, '')
  const depsBody = stripTypes(cardScript.match(/function depsReady[\s\S]*?\n\}/)?.[0] ?? '')
  const mdsBody = stripTypes(cardScript.match(/function missingDatasource[\s\S]*?\n\}/)?.[0] ?? '')
  const blockedBody = stripTypes(cardScript.match(/function approveBlocked[\s\S]*?\n\}/)?.[0] ?? '')
  const sandbox = new Function(`
    const task = { value: { steps: [] } }
    ${depsBody}
    ${mdsBody}
    ${blockedBody}
    return [
      approveBlocked({ depends_on: [], form: { fields: [{ name: 'datasource_id', options: [] }] } }),
      approveBlocked({ depends_on: [], form: { fields: [{ name: 'datasource_id', options: [{ value: 4, label: '库' }] }] } }),
    ]
  `)
  const [blockedEmpty, blockedNonEmpty] = sandbox() as [boolean, boolean]
  assert.equal(blockedEmpty, true, '空 options 时 approveBlocked 为 true（步骤不可批准）')
  assert.equal(blockedNonEmpty, false, '非空 options 时 approveBlocked 为 false（正常批准）')
  const approveBtn = cardRender.match(/v2Approve[\s\S]{0,300}disabled/)?.[0]
    ?? cardRender.match(/disabled[\s\S]{0,300}v2Approve/)?.[0]
  assert.ok(approveBtn !== undefined && /approveBlocked/.test(cardRender),
    '编译产物中批准按钮 disabled 绑定 approveBlocked')
  // 编译后 setup 真跑：真实入口下发的 {value:4,label:'本地开发库'} 显示名称而非裸 4；
  // 空 options 时 approve disabled 且 missingDatasource 为 true。
  const step = realEntryStep([{ value: 4, label: '本地开发库' }])
  assert.equal(cardHelpers.datasourceName(step), '本地开发库')
  assert.ok(!cardHelpers.datasourceName(step).includes('4'), '不显示裸 id 4')
  assert.equal(cardHelpers.approveBlocked(step), false)
  const empty = realEntryStep([])
  assert.equal(cardHelpers.datasourceName(empty), '')
  assert.equal(cardHelpers.missingDatasource(empty), true)
  assert.equal(cardHelpers.approveBlocked(empty), true)
})

// ---------------------------------------------------------------------------
// 5. 消费与抑制（Ruling 17/22/24）：组件 script 的消费链路
// ---------------------------------------------------------------------------
console.log('\n== TaskStepCard：prefill 消费与抑制（script 级）==')
// applyTask 是唯一状态更新入口；消费只发生在 applyTask 的 diff 之后
const applyTaskBody = (() => {
  const marker = 'async function applyTask'
  const start = cardScript.indexOf(marker)
  if (start < 0) return ''
  const open = cardScript.indexOf('{', start)
  let depth = 0
  for (let i = open; i < cardScript.length; i++) {
    if (cardScript[i] === '{') depth++
    else if (cardScript[i] === '}') { depth--; if (depth === 0) return cardScript.slice(start, i + 1) }
  }
  return ''
})()
yes(applyTaskBody.includes('toApplyPayload'), 'applyTask 内经 toApplyPayload 摊平（唯一映射真源）')
yes(applyTaskBody.includes("bridge.apply(") || /pageBridge\.apply|assistantPageBridge\.apply|useAssistantPageBridgeStore\(\)\.apply/.test(applyTaskBody),
  'applyTask 内调用 bridge.apply(kind, fill, payload)')
yes(applyTaskBody.includes('markPrefillConsumed'), 'applyTask 成功后 markPrefillConsumed')
const pendingLabelBody = cardScript.match(/function prefillPendingLabel[\s\S]*?\n\}/)?.[0] ?? ''
yes(/reason === 'cancelled'/.test(pendingLabelBody)
  && /aiAssistant\.prefill\.cancelled/.test(pendingLabelBody),
  "TaskStepCard 的 cancelled reason 单独处理（不渲染红色失败）")

// F-A：文本判据保留作形状线索，但主证据必须是编译后 setup 的行为级求值：
// 把 cancelled 分支删掉、只留一条双子串死字符串诱饵时，下面第一条必红。
cardRuntime.prefillPending.value = { s1: 'cancelled' }
yes(cardRuntime.prefillPendingLabel({ step_key: 's1' }) === 'aiAssistant.prefill.cancelled',
  'F-A 行为级：prefillPendingLabel(cancelled) 返回 cancelled 文案键（死字符串诱饵必红）')
cardRuntime.prefillPending.value = { s1: 'apply_failed' }
yes(cardRuntime.prefillPendingLabel({ step_key: 's1' }) === 'aiAssistant.prefill.pending',
  'F-A 行为级：prefillPendingLabel(apply_failed) 返回 pending 文案键')
cardRuntime.prefillPending.value = {}
// pending 不得 mark consumed：mark 调用必须在 ok 判定之后（同一块里先判 ok 再 mark）
yes(/ok === true|result\.ok|\.ok\b/.test(applyTaskBody) && applyTaskBody.indexOf('markPrefillConsumed') > applyTaskBody.search(/\.ok\b/),
  'markPrefillConsumed 在 ok 判定之后（pending/失败不记消费）')

// F-C：位置断言挡不住「失败 else 分支也 mark」的等价写法；复用 guard-source
// 的现有块抽取/计数机制，钉死调用次数与 if (result.ok === true) 块归属。
const okBlocks = ifBlocks(applyTaskBody).filter((block) => block.cond === 'result.ok === true')
const markCount = countOf(applyTaskBody, 'markPrefillConsumed(')
const okMarkCount = okBlocks.length === 1 ? countOf(okBlocks[0].body, 'markPrefillConsumed(') : -1
yes(markCount === 1,
  `F-C applyTaskBody 内 markPrefillConsumed( 调用次数恰为 1（实际 ${markCount}；else 追加必红）`)
yes(okMarkCount === 1 && markCount === 1,
  'F-C 唯一 markPrefillConsumed 调用文本位于 if (result.ok === true) 块体内（失败分支追加/提前到判定前都红）')
// prefillPending：失败置 pending，按钮 reset 后重试
yes(/prefillPending/.test(cardScript), '失败置 prefillPending（不假成功）')
yes(/resetPrefillConsumed/.test(cardScript), '「打开并填入/重试」调 resetPrefillConsumed')
// 最终审查 fix round 1（P1-1 + P2-2）：显式重试必须自己打开目标弹窗，
// 不得再走「先清状态 → getV2Task → applyTask」的旧路径；轮询与重试共享
// per-step in-flight 锁，同一步不得并发 apply。
const retryPrefillBody = bodyOf(cardScript, 'async function retryPrefill')
yes(retryPrefillBody.includes('openBankOpSettings('),
  'P1-1 retryPrefill 调 openBankOpSettings（弹窗已关时点击必须能打开目标）')
yes(!retryPrefillBody.includes('getV2Task('),
  'P2-2a retryPrefill 不再 getV2Task（不得先清状态再 GET）')
for (const [label, body] of [['retryPrefill', retryPrefillBody], ['applyTask', applyTaskBody]] as const) {
  yes(/prefillInFlight\.has\(/.test(body) && /prefillInFlight\.add\(/.test(body)
    && /prefillInFlight\.delete\(/.test(body),
    `P2-2b ${label} 使用 prefillInFlight.has/add/delete（同一步不并发 apply）`)
}
const prefillFailureGate = applyTaskBody.match(
  /if \(result\.ok === true\)[\s\S]*?else if \(!isPrefillConsumed\(next\.id, step\.step_key\)\)/,
)?.[0] ?? ''
yes(prefillFailureGate !== '',
  'P2-2b applyTask 失败分支带 !isPrefillConsumed 门（成功消费后不得回写失败状态）')
// fix round 2（P2-2a 同类形态）：handoff 失败/抛异常也必须保留「打开并填入」，
// 所以删除 pending 只能发生在导航成功判定之后，且 openBankOpSettings 必须被
// try/catch 包裹（catch 不得清 pending，否则回执块和按钮一起消失）。
yes(retryPrefillBody.includes('if (!shouldHandoffPrefillFailure(result.reason))'),
  'P2（round 3）retryPrefill 仅白名单 reason 走 handoff（删判断必红）')
const navRecoveryIdx = retryPrefillBody.indexOf('navigationNeedsRecovery(')
const handoffPendingDelete = retryPrefillBody.match(
  /navigationNeedsRecovery\([\s\S]*?delete pending\[step\.step_key\]/,
)?.[0] ?? ''
yes(navRecoveryIdx >= 0 && handoffPendingDelete !== '',
  'P2-2a retryPrefill 仅在 navigationNeedsRecovery 判定后才删除 pending（失败保留入口）')
// re-review P3-1：仅靠「删除在判定之后」会被「把删除塞进判定块内」绕过；
// 直接提取 if 块体，钉死错误提示块内只允许提示/清 draft/return。
const navBlockOpen = navRecoveryIdx >= 0 ? retryPrefillBody.indexOf('{', navRecoveryIdx) : -1
const navBlockClose = navBlockOpen >= 0 ? matchBrace(retryPrefillBody, navBlockOpen) : -1
const navBlockBody = navBlockOpen >= 0 && navBlockClose > navBlockOpen
  ? retryPrefillBody.slice(navBlockOpen + 1, navBlockClose) : ''
yes(navBlockBody.trim() !== ''
  && !/delete\s+pending\[/.test(navBlockBody)
  && !/prefillPending\.value\s*=/.test(navBlockBody),
  'P2-2a navigationNeedsRecovery 块内只提示/清 draft，不得删除 pending')
const openCallIdx = retryPrefillBody.indexOf('openBankOpSettings(')
const openTryIdx = openCallIdx >= 0 ? retryPrefillBody.lastIndexOf('try {', openCallIdx) : -1
const openTryOpen = openTryIdx >= 0 ? retryPrefillBody.indexOf('{', openTryIdx) : -1
const openTryClose = openTryOpen >= 0 ? matchBrace(retryPrefillBody, openTryOpen) : -1
const afterOpenTry = openTryClose >= 0 ? retryPrefillBody.slice(openTryClose + 1) : ''
const catchHead = /^\s*catch\s*(?:\([^)]*\))?\s*\{/.exec(afterOpenTry)?.[0] ?? ''
const catchOpen = catchHead ? openTryClose + 1 + catchHead.lastIndexOf('{') : -1
const catchClose = catchOpen >= 0 ? matchBrace(retryPrefillBody, catchOpen) : -1
const catchBody = catchOpen >= 0 && catchClose > catchOpen
  ? retryPrefillBody.slice(catchOpen + 1, catchClose) : ''
yes(openCallIdx > openTryOpen && openTryOpen >= 0 && openTryClose > openCallIdx
  && catchBody.trim() !== ''
  && !/delete\s+pending\[/.test(catchBody)
  && !/prefillPending\.value\s*=/.test(catchBody),
  'P2-2a retryPrefill 的 openBankOpSettings 被 try/catch 包裹且 catch 不清 pending')
// 成功提示与广播只对非 prefill 步骤计数（不得手写第二份计数）
yes(/visibleCompletedStepKeys\(/.test(cardScript), '组件调 visibleCompletedStepKeys（不手写计数）')
// 任务完成 toast 的判据由 shouldNotifyTaskProgress 单一真源决定（ai-assistant-card
// 的 AST 守卫精确钉住条件，Task 8 fix round 1）；这里钉「步骤完成 toast 的计数
// 仍来自 visibleCompletedStepKeys」——不得手写第二份 prefill 计数。
const toastSegment = applyTaskBody.match(/else if \(visibleKeys\.length > 0\)[\s\S]{0,160}?v2StepCompleted/)?.[0] ?? ''
yes(toastSegment !== '',
  '步骤完成 toast 计数来自 visibleCompletedStepKeys helper（raw newlyCompletedStepKeys.length 不再驱动 toast）')
// toast 判据：v2TaskCompleted/v2StepCompleted 必须包在「有可见完成」的条件下
const toastIf = cardScript.match(/if \((diff\.enteredCompleted|hasVisibleCompleted)[\s\S]{0,420}?v2TaskCompleted/)?.[0] ?? ''
yes(toastIf !== '', '成功 toast 在「任务完成或可见完成」条件下（prefill-only 不弹）')
const emitBlocksCard = applyTaskBody.match(/if \([\s\S]{0,120}\) \{\s*emitAssistantApplied/)?.[0] ?? ''
yes(/shouldNotifyTaskProgress\(diff/.test(emitBlocksCard) || /shouldNotifyTaskProgress\(diff, /.test(cardScript),
  '广播条件走 shouldNotifyTaskProgress(diff, steps)（prefill-only 不广播）')
// 历史会话恢复不重放，但「打开并填入」必须能显式重跑：用编译产物抽出
// applyTask 的候选步骤表达式，喂「已完成、无 newlyCompleted、未消费」的场景。
const candidateExpr = applyTaskBody.match(
  /for \(const step of ([\s\S]+?)\) \{\s*if \(!step \|\| !diff\.newlyCompletedStepKeys\.includes\(step\.step_key\)/,
)?.[1] ?? ''
// 显式重试的真实行为：retryPrefill 必须设组件自己的标记；接着用组件自己的
// applyTask 再消费一次已完成的旧 prefill。纯源码文本匹配不算证据。
gateTest('prefill retry re-applies already-completed step', async () => {
  assert.ok(candidateExpr.length > 0, '能抽出 applyTask 的候选步骤表达式')
  assert.doesNotMatch(candidateExpr, /^\s*next\.steps\s*$/,
    'applyTask 的候选集合不能只认 diff.newlyCompletedStepKeys（重试已完成步骤会失效）')
  const candidateFn = new Function('task', 'diff', 'ref', 'next', `
    const retryPrefillKeys = ref({ s1: true })
    const retry = { value: { id: 3, steps: [] } }
    return ${candidateExpr || '[]'}
  `)
  const completedStep = {
    step_key: 's1', status: 'completed', depends_on: [],
    output: {
      prefill: {
        kind: 'bank_op', identity: { project_id: 3 },
        fields: { sql_text: 'SELECT * FROM users', datasource_id: 4 },
      },
    },
    form: { tool: 'bank_operation.create', key_values: [], fields: [] },
  }
  const candidates = candidateFn(
    { value: { id: 3, steps: [completedStep] } },
    { newlyCompletedStepKeys: [] },
    (x: unknown) => ({ value: x }),
    { id: 3, steps: [completedStep] },
  ) as unknown[]
  assert.deepEqual(candidates, [completedStep],
    '显式重试后的已完成 prefill 步骤仍在 apply 候选集合里')

  // 行为级：先模拟历史恢复（prev=null 不重放），再点「打开并填入」，
  // 组件自己的 retryPrefillKeys 必须让 getV2Task 回来的旧步骤重新 apply。
  const historical = {
    id: 3, project_id: 3, status: 'completed', steps: [completedStep],
    clarifications: [],
  }
  __setPrefillConsumedForTest(3, 's1', false)
  cardRuntime.applyCalls.length = 0
  cardRuntime.prefillPending.value = {}
  cardRuntime.retryPrefillKeys.value = {}
  cardRuntime.task.value = null
  await cardRuntime.applyTask(historical)
  assert.equal(cardRuntime.applyCalls.length, 0, '历史会话恢复不静默重放 prefill')
  await cardRuntime.retryPrefill(completedStep)
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(cardRuntime.retryPrefillKeys.value.s1, undefined,
    '一次性重试标记用完即清（3s 轮询不会再次重放）')
  assert.equal(cardRuntime.applyCalls.length, 1,
    '组件 retryPrefill → applyTask 真跑一次 bridge.apply（删声明/删设标记即红）')
  assert.equal(cardRuntime.applyCalls[0]?.kind, 'bank_op')
  assert.equal(cardRuntime.applyCalls[0]?.mode, 'fill')
  assert.equal(cardRuntime.prefillStatus(completedStep), 'ok',
    'ok === true 后才显示已填入回执')
  __setPrefillConsumedForTest(3, 's1', false)
  cardRuntime.applyCalls.length = 0
  cardRuntime.prefillPending.value = {}
  cardRuntime.retryPrefillKeys.value = {}
})
gateTest('restored prefill does not show false filled receipt', () => {
  const step = realEntryStep()
  step.output = { prefill: { kind: 'bank_op', identity: { project_id: 3 }, fields: {} } }
  __setPrefillConsumedForTest(3, 's1', false)
  assert.equal(cardHelpers.prefillStatus(step), 'idle',
    '历史恢复且未消费时不显示「已填入当前弹窗」假回执')
  __setPrefillConsumedForTest(3, 's1', true)
  assert.equal(cardHelpers.prefillStatus(step), 'ok',
    '本次会话确实 ok === true 后才显示已填入回执')
  __setPrefillConsumedForTest(3, 's1', false)
})
// 回执文案与待填入/打开并填入
// Vue 会把合法 HTML 注释原样编进 _createCommentVNode("...")：判「已消费」
// 不能只看字符串存在。按编译产物的 JS 字符串边界逐段剥注释节点，再查键；
// 不然把整块文案注释掉仍是假绿（Ruling 18 的注释伪装形状）。
const cardRenderLive = cardRender.replace(
  /_createCommentVNode\("(?:\\.|[^"\\])*"\)/g,
  '',
)
const statusFns = ['prefillPendingLabel', 'prefillCopyLabel']
  .map((name) => cardScript.match(new RegExp(`function ${name}[\\s\\S]*?\\n\\}`))?.[0] ?? '')
  .join('\n')
for (const key of ['prefill.filled', 'prefill.pending', 'prefill.openAndFill', 'prefill.noDatasource', 'prefill.sqlLabel', 'prefill.typeReadonlySql', 'prefill.copied', 'prefill.copyFailed']) {
  yes(cardRenderLive.includes(`aiAssistant.${key}`) || statusFns.includes(`aiAssistant.${key}`),
    `文案键 aiAssistant.${key} 被编译产物或状态函数体消费（HTML 注释不算）`)
}

// ---------------------------------------------------------------------------
// 6. StepInputForm 编译级：readonly_code 分支 + clamp（Ruling 18 P2-1/P2-2）
// ---------------------------------------------------------------------------
console.log('\n== StepInputForm：编译级 readonly_code 与 clamp ==')
const formSrc = read('src/components/assistant/StepInputForm.vue')
const formParsed = parse(formSrc, { filename: 'StepInputForm.vue' })
const formDescriptor = formParsed.descriptor
yes(formParsed.errors.length === 0, `StepInputForm SFC 解析无错误（${formParsed.errors.length} 条）`)
if (!formDescriptor.template || !formDescriptor.scriptSetup) {
  console.error('✗ StepInputForm.vue 缺 template / script setup')
  process.exit(1)
}
const formCompiled = compileTemplate({
  source: formDescriptor.template.content,
  filename: 'StepInputForm.vue',
  id: 'step-input-form-prefill-guard',
})
yes((formCompiled.errors ?? []).length === 0,
  `StepInputForm 模板编译无错误（${(formCompiled.errors ?? []).length} 条）`)
const formRender = formCompiled.code
const formScript = formDescriptor.scriptSetup.content
// 变异「readonly_code 分支包进 HTML 注释」→ 编译产物无该分支 → 这两条红
const formReadonlyIdx = formRender.indexOf("field.control === 'readonly_code'")
assert.ok(formReadonlyIdx >= 0,
  'StepInputForm 编译产物含 readonly_code 分支（合法注释伪装必红）')
const formPreIdx = formRender.indexOf('"pre"', formReadonlyIdx)
assert.ok(formPreIdx > formReadonlyIdx,
  'StepInputForm readonly_code 分支编译出 <pre>（合法注释伪装必红）')
// clamp（P2-2）：展开态受 collapsible 钳制，删 `&& collapsible` 必红。
// 两道证据：① 编译产物里「展开/收起按钮」整支收在 view.collapsible 条件下
// （折叠按钮在折叠态消失）；② script 侧 expandedForText 计算显式带
// && collapsible —— 把展开文本钳回 folded（等价变异删 clamp 必红）。
const clampRender = /view\.collapsible\)\s*\?\s*\(_openBlock\(\), _createBlock\(_component_el_button[\s\S]{0,200}view\.expanded/.exec(formRender)?.[0] ?? ''
yes(clampRender !== '',
  '编译产物中展开按钮整支收在 collapsible 之下（折叠态无展开按钮）')
const clampSetup = /expandedForText\s*=.*&&\s*collapsible/.exec(formScript)?.[0] ?? ''
yes(clampSetup !== '', 'script 展开态计算含 && collapsible clamp（P2-2）')
// response_body 的 code 控件仍是可编辑 el-input（不能全局只读化）
yes(/field\.control === 'code'/.test(formRender),
  'StepInputForm 编译产物含 code 控件分支（response_body 仍可编辑）')
const formCodeBranch = /v-else-if="field\.control === 'code'"[\s\S]*?el-input/.exec(formDescriptor.template.content)?.[0] ?? ''
yes(formCodeBranch !== '', "code 分支仍是 el-input（response_body 可编辑）")

// ---------------------------------------------------------------------------
// 7. 选项纯函数与安全转义（真跑）
// ---------------------------------------------------------------------------
console.log('\n== 选项与转义纯函数 ==')
yes(optionLabel({ value: 4, label: '本地开发库' }) === '本地开发库'
  && optionValue({ value: 4, label: '本地开发库' }) === 4,
  'optionLabel/optionValue 真跑：label 是名称、value 保持 number')
yes(escapeHtml('<img src=x onerror=alert(1)>').includes('&lt;img'),
  'escapeHtml 转义 <（SQL 注入 HTML 的安全面）')
yes(escapeHtml('<script>').includes('&lt;script&gt;'), 'escapeHtml 转义 </> 全量')

// ---------------------------------------------------------------------------
// 8. 运行期 TOOL_FORMS 对账（Ruling 20 P2-2：真跑 build_step_form）
//    后端 control 集合 ⊆ 前端 union；联合集合非空；sql_text=readonly_code、
//    timeout_ms=number。变异「timeout_ms.control='numeric'/'code_block'」必红。
// ---------------------------------------------------------------------------
console.log('\n== 运行期 TOOL_FORMS 对账（真跑 build_step_form）==')
const backendPy = [
  'import asyncio, json',
  'from datetime import datetime, timezone',
  'from types import SimpleNamespace',
  'from typing import get_args',
  'from app.models.project import Project',
  'from app.routers import ai_assistant as router',
  'from app.services.ai_assistant.v2.tool_forms import build_step_form, Control, TOOL_FORMS',
  'runtime_controls = set()',
  'for tool in ("bank_operation.create", "bank_operation.update"):',
  '    form = build_step_form(tool, {"sql_text": "SELECT 1", "name": "n", "datasource_id": 4})',
  '    assert form is not None',
  '    for f in form["fields"]:',
  '        runtime_controls.add(f["control"])',
  '# Ruling 21：真跑生产入口 _v2_task_response -> _step_form，而非只复用同工厂。',
  'class _Result:',
  '    def all(self):',
  '        return [(4, "本地开发库")]',
  'class _Session:',
  '    async def get(self, model, pk):',
  '        if model is Project:',
  '            return SimpleNamespace(id=pk, owner_id=1, name="P")',
  '        return SimpleNamespace(id=pk, is_admin=False, owner_id=1)',
  '    async def execute(self, stmt):',
  '        return _Result()',
  'def _task():',
  '    now = datetime.now(timezone.utc)',
  '    return SimpleNamespace(id=1, request_text="r", plan_json={"clarifications": [], "steps": []}, goal="g", summary="s", status="completed", project_id=1, user_id=1, created_at=now, updated_at=now, plan_version=2, revision=3, proposed_plan_json=None, replan_feedback=None)',
  'def _step(tool, sql):',
  '    inp = {"project_id": 1, "operation_id": 9, "name": "n", "datasource_id": 4}',
  '    if sql is not None:',
  '        inp["sql_text"] = sql',
  '    return SimpleNamespace(step_key="s1", tool_name=tool, status="completed", input_json=inp, dependency_keys=[], output_json=None, error_code=None, error_detail=None, attempts=0, schema_version=1, body_text=None, body_truncated=False)',
  'async def _route_forms():',
  '    forms = {}',
  '    for name, tool, sql in (("create", "bank_operation.create", "SELECT 1"), ("update", "bank_operation.update", None)):',
  '        async def fake_steps(session, *, task_id, _step=_step(tool, sql)):',
  '            return [_step]',
  '        router.v2_task_steps = fake_steps',
  '        out = await router._v2_task_response(_Session(), _task())',
  '        forms[name] = out.steps[0].form',
  '    return forms',
  'route_forms = asyncio.run(_route_forms())',
  'route_controls = set()',
  'for form in route_forms.values():',
  '    route_controls.update(f["control"] for f in form["fields"])',
  'route_create_fields = {f["name"]: f for f in route_forms["create"]["fields"]}',
  'route_update_fields = {f["name"]: f for f in route_forms["update"]["fields"]}',
  'sql_field = next(f for f in build_step_form("bank_operation.create", {"sql_text": "SELECT 1"})["fields"] if f["name"] == "sql_text")',
  'timeout_field = next(f for f in build_step_form("bank_operation.create", {"timeout_ms": 5000})["fields"] if f["name"] == "timeout_ms")',
  'maxrows_field = next(f for f in build_step_form("bank_operation.create", {"max_rows": 100})["fields"] if f["name"] == "max_rows")',
  'print(json.dumps({"literal": sorted(get_args(Control)), "runtime": sorted(runtime_controls), "route_runtime": sorted(route_controls), "route_create_sql_control": route_create_fields["sql_text"]["control"], "route_create_sql_value": route_create_fields["sql_text"]["value"], "route_create_datasource": route_create_fields["datasource_id"], "route_update_sql_value": route_update_fields["sql_text"]["value"], "sql_control": sql_field["control"], "timeout_control": timeout_field["control"], "maxrows_control": maxrows_field["control"], "tools": sorted(TOOL_FORMS.keys())}))',
].join('\n')
let runtime = null
try {
  // cwd 指到 backend/：pydantic Settings 的 env_file=".env" 相对进程 cwd 解析，
  // 不 -I 也读不到 shell 泄漏变量；仓库配置来自 backend/.env（与 pytest 同口径）。
  const proc = runBackendPython(backendPy)
  if (proc.status !== 0) {
    console.error(`✗ build_step_form 真跑失败（exit=${proc.status}）`)
    console.error((proc.stderr ?? '').slice(-800))
    fails++
  } else {
    runtime = JSON.parse(proc.stdout.trim().split('\n').pop() ?? '{}')
    yes(runtime?.runtime?.length > 0, `运行期 build_step_form 产出 control 集合非空（${runtime.runtime.join('/')}）`)
    const literal = new Set(runtime.literal ?? [])
    const runtimeSet = new Set(runtime.runtime ?? [])
    const unionMissing = [...runtimeSet].filter((c) => !literal.has(c))
    yes(unionMissing.length === 0,
      `运行期 control ⊆ Control Literal（越界：${unionMissing.join('/') || '无'}）`,
    )
    const routeSet = new Set(runtime.route_runtime ?? [])
    yes(routeSet.size > 0 && [...routeSet].every((c) => runtimeSet.has(c)),
      `真实 _v2_task_response → _step_form 的 control 集合与工厂同口径（${[...routeSet].join('/')}；同工厂≠同入口）`)
    yes(runtime.route_create_sql_control === 'readonly_code',
      `真实路由入口的 sql_text = readonly_code（实际 ${runtime.route_create_sql_control}）`)
    yes(runtime.route_create_sql_value === 'SELECT 1',
      `真实路由入口把 SQL 原文下发到 form.fields（实际 ${runtime.route_create_sql_value}）`)
    const routeDs = runtime.route_create_datasource
    yes(routeDs?.value === 4 && routeDs.options?.[0]?.label === '本地开发库',
      '真实路由入口下发 {value:number,label:string} 数据源选项（R20 P3① 展示链路证据）')
    // Ruling 20 P3①：update 的现值不在 current_values，故意不写成「已修复」；
    // 钉住真实缺口，避免卡片把 None/空串冒充 SQL 现值。
    yes(runtime.route_update_sql_value === null,
      `P3①：bank_operation.update 未带 SQL 现值进 current_values（实际 ${runtime.route_update_sql_value}），Task 8 不用旧值/空串冒充`)
    yes(runtime.sql_control === 'readonly_code',
      `sql_text 运行期 control = readonly_code（实际 ${runtime.sql_control}）`)
    yes(runtime.timeout_control === 'number',
      `timeout_ms 运行期 control = number（实际 ${runtime.timeout_control}；M10 变异必红）`)
    yes(runtime.maxrows_control === 'number',
      `max_rows 运行期 control = number（实际 ${runtime.maxrows_control}）`)
    // 联合集合非空断言（禁 []===[] 假绿）：至少含 readonly_code/number/select
    for (const need of ['readonly_code', 'number', 'select']) {
      yes(runtimeSet.has(need), `运行期集合含 ${need}`)
      yes(literal.has(need), `Control Literal 含 ${need}`)
    }
    // 前端 union（真解析源码行：整行而非前两段，避免把 'text' | 截断）
    const apiSrc = read('src/api/aiAssistantV2.ts')
    const unionLine = apiSrc.match(/control:\s*([^\n]+)/)?.[0] ?? ''
    const unionControls = new Set([...unionLine.matchAll(/'([a-z_]+)'/g)].map((m) => m[1]))
    yes(unionControls.size > 0, `前端 union 解析非空（${[...unionControls].join('/')}）`)
    const feMissing = [...runtimeSet].filter((c) => !unionControls.has(c))
    yes(feMissing.length === 0,
      `运行期 control ⊆ 前端 V2FormField.control union（越界：${feMissing.join('/') || '无'}；M2b 新增 notes=code_block 必红）`)
  }
} catch (err) {
  console.error(`✗ 运行期对账异常：${err}`)
  fails++
}

// ---------------------------------------------------------------------------
// 9. 后端守卫反例形状覆盖（Ruling 23）：类型别名扩展 / 诱饵补计数
//    用 AST 展开而非字面量匹配：Control = Literal[_BASE + (...)] 形态也能展开。
// ---------------------------------------------------------------------------
console.log('\n== Control Literal 真解析（类型别名/星号扩展免疫）==')
{
  const astPy = [
    'import ast, json',
    'from pathlib import Path',
    'src = Path("app/services/ai_assistant/v2/tool_forms.py").read_text(encoding="utf-8")',
    'tree = ast.parse(src)',
    'names = {}',
    'for node in ast.walk(tree):',
    '    if isinstance(node, ast.Assign):',
    '        for t in node.targets:',
    '            if isinstance(t, ast.Name):',
    '                names[t.id] = node.value',
    'def expand(value):',
    '    # Literal[...] / 别名 / BinOp（_BASE + (...)）/ Tuple 星号合并全部展开',
    '    if isinstance(value, ast.Constant) and isinstance(value.value, str):',
    '        return {value.value}',
    '    if isinstance(value, ast.Name):',
    '        return expand(names[value.id]) if value.id in names else set()',
    '    if isinstance(value, ast.Subscript):',
    '        return expand(value.slice)',
    '    if isinstance(value, ast.BinOp):',
    '        return expand(value.left) | expand(value.right)',
    '    if isinstance(value, (ast.Tuple, ast.List, ast.Set)):',
    '        out = set()',
    '        for elt in value.elts:',
    '            if isinstance(elt, ast.Starred):',
    '                out |= expand(elt.value)',
    '            else:',
    '                out |= expand(elt)',
    '        return out',
    '    return set()',
    'controls = sorted(expand(names.get("Control")))',
    'assert controls, "Control 展开为空"',
    'print(json.dumps(controls))',
  ].join('\n')
  const proc = runBackendPython(astPy)
  if (proc.status !== 0) {
    console.error(`✗ Control AST 展开失败（exit=${proc.status}）`)
    console.error((proc.stderr ?? '').slice(-600))
    fails++
  } else {
    const controls: string[] = JSON.parse(proc.stdout.trim().split('\n').pop() ?? '[]')
    yes(controls.length > 0 && controls.includes('readonly_code'),
      `真 AST 展开的 Control 集合非空且含 readonly_code（${controls.join('/')}）`)
    const apiSrc2 = read('src/api/aiAssistantV2.ts')
    const unionLine2 = apiSrc2.match(/control:\s*([^\n]+)/)?.[0] ?? ''
    const union2 = new Set([...unionLine2.matchAll(/'([a-z_]+)'/g)].map((m) => m[1]))
    const drift = controls.filter((c) => !union2.has(c))
    yes(drift.length === 0,
      `展开后的后端 control ⊆ 前端 union（漂移：${drift.join('/') || '无'}）`)
  }
}

console.log('\n== ActionCard：cancelled reason 终态（Ruling 24 / §12）==')
{
  const actionSrc = read('src/components/assistant/ActionCard.vue')
  const actionParsed = parse(actionSrc, { filename: 'ActionCard.vue' })
  const actionScript = actionParsed.descriptor.scriptSetup?.content ?? ''
  const applyFn = actionScript.match(/async function applyToPage[\s\S]*?\n\}/)?.[0] ?? ''
  yes(applyFn.includes("reason === 'cancelled'"),
    "applyToPage 单独处理 reason === 'cancelled'（不渲染红色失败）")
  yes(applyFn.includes('actionApplyCancelled'),
    'cancelled 走专用文案键 aiAssistant.actionApplyCancelled（双语）')
  const zhMsgs = read('src/locales/zh-CN/aiAssistant.ts')
  const enMsgs = read('src/locales/en/aiAssistant.ts')
  yes(zhMsgs.includes('actionApplyCancelled'), 'zh 有 actionApplyCancelled')
  yes(enMsgs.includes('actionApplyCancelled'), 'en 有 actionApplyCancelled')
}

const { test } = await import('node:test')
for (const { name, run } of gateTests) test(name, run)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
