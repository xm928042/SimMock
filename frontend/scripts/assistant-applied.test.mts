/**
 * 助手应用后的页面刷新信号（2026-11-01 UI 实测缺陷的守卫）。
 *
 * 缺陷：dock 应用模板 / SQL 后当前页不重新拉取 example——编辑器与
 * 「Pre-steps」页签停在旧数据，Save 仍可点。后端已落 ai_apply 版本兜住
 * 覆盖（旧编辑器保存会 409），但显示仍骗人。这里跑真函数，钉住：
 * - 广播 → 订阅者收到完整 detail（capability / project_id / example_id）
 * - 取消订阅后不再收到
 * - 非浏览器环境（window 未定义）不抛
 *
 * 接线守卫用**花括号配对**取函数体、按函数体数调用、按 if 块取条件：
 * 2026-11-01 三轮审计 P2-1 发现旧版用 indexOf 切片 + 全局计数，6 个变异
 * 里 5 个假绿（把 emit 挪到 return 后、把 gate 条件改掉都能过）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-applied.test.mts
 */
import { readFileSync } from 'node:fs'
import {
  apiAppliedDetail,
  apiStepsAppliedDetail,
  appliedDetailForStep,
  assetAppliedDetail,
  bankOpAppliedDetail,
  bankVariableAppliedDetail,
  checkpointAppliedDetail,
  deletedResourceIds,
  directoryAppliedDetail,
  emitAssistantApplied,
  exampleAppliedDetail,
  isApiDeletedEvent,
  isProjectDeletedEvent,
  lastResourceIdInPage,
  onAssistantApplied,
  projectAppliedDetail,
  requestLogAppliedDetail,
  shouldAutoOpenBankOp,
  shouldRefreshBankApiOptions,
  shouldRefreshProjectDetail,
  shouldReloadAssets,
  shouldReloadBankOps,
  shouldReloadBankVariables,
  shouldReloadProjectList,
  shouldReloadRequestLogs,
  shouldReloadWorkbenchTree,
  type AssistantAppliedDetail,
} from '../src/utils/assistantApplied.ts'
import {
  getCachedBankVars,
  invalidateBankVars,
  loadBankVarNames,
  onBankVarsInvalidated,
  setBankVarFetcher,
} from '../src/utils/bankVarNames.ts'
import { bodyOf, countOf, ifBlocks, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function eq(actual: unknown, expected: unknown, label: string) {
  const ok = JSON.stringify(actual) === JSON.stringify(expected)
  if (!ok) console.error(`  实际=${JSON.stringify(actual)} 期望=${JSON.stringify(expected)}`)
  yes(ok, label)
}

console.log('\n== 无 window（Node 默认）：emit 静默、订阅返回 no-op ==')
eq(typeof globalThis.window, 'undefined', '前置：Node 下没有 window')
let threw = false
try {
  emitAssistantApplied({ capability: 'response_template', project_id: 1, example_id: 2 })
  const off = onAssistantApplied(() => {})
  off()
} catch {
  threw = true
}
yes(!threw, '没有 window 时 emit / subscribe / unsubscribe 都不抛')

console.log('\n== 有 window：广播送达完整 detail ==')
const target = new EventTarget()
;(globalThis as any).window = target
const seen: AssistantAppliedDetail[] = []
const off = onAssistantApplied((d) => seen.push(d))
const detail: AssistantAppliedDetail = {
  capability: 'sql',
  project_id: 40,
  example_id: 241,
}
emitAssistantApplied(detail)
eq(seen, [detail], '订阅者收到同一份 detail')

console.log('\n== 取消订阅后不再收到 ==')
off()
emitAssistantApplied({ capability: 'response_template', project_id: 40, example_id: 241 })
eq(seen.length, 1, 'off() 之后广播不再进入回调')

delete (globalThis as any).window

// ---------------------------------------------------------------------------
// Task 10：事件扩展的纯函数（真跑，不靠源码字符串）。
// ---------------------------------------------------------------------------
const BANK_OP_DETAIL: AssistantAppliedDetail = {
  capability: 'v2_task',
  project_id: 7,
  example_id: null,
  resource_kind: 'bank_op',
  resource_id: 42,
  action: 'create',
  name: 'demo_op',
}

console.log('\n== Task 10：shouldReloadBankOps（项目 + 类别 + 动作）==')
eq(shouldReloadBankOps(BANK_OP_DETAIL, 7), true, '同项目 bank_op create → true')
eq(shouldReloadBankOps({ ...BANK_OP_DETAIL, action: 'update' }, 7), true,
  '同项目 bank_op update → true（详情/列表都要刷新）')
eq(shouldReloadBankOps({ ...BANK_OP_DETAIL, project_id: 8 }, 7), false, '跨项目 → false')
eq(shouldReloadBankOps({ ...BANK_OP_DETAIL, action: 'prefill' }, 7), false,
  'prefill 只是载荷生成，不刷新列表')
eq(shouldReloadBankOps({ capability: 'v2_task', project_id: 7, example_id: null }, 7), false,
  '旧事件（无 resource_kind）→ false（不误刷新银行列表）')
eq(shouldReloadBankOps({ ...BANK_OP_DETAIL, resource_kind: 'api' }, 7), false,
  '缺 bank_op 类别 → false')
eq(shouldReloadBankOps({ ...BANK_OP_DETAIL, project_id: null }, 7), false,
  'project_id=null → false')

console.log('\n== Task 10：shouldReloadWorkbenchTree（目录树只随目录/接口变化刷新）==')
eq(shouldReloadWorkbenchTree(BANK_OP_DETAIL), false, 'bank_op 事件 → 不重拉接口目录树')
eq(shouldReloadWorkbenchTree({ capability: 'v2_task', project_id: 7, example_id: null }), true,
  '旧事件（无 resource_kind）→ 保持原行为，重拉目录树')
eq(shouldReloadWorkbenchTree({ ...BANK_OP_DETAIL, resource_kind: 'api' }), true,
  'api 资源 → 仍重拉目录树')
eq(shouldReloadWorkbenchTree({ ...BANK_OP_DETAIL, resource_kind: 'bank_variable' }), false,
  'bank_variable 事件 → 不重拉目录树（抽屉自己消费；10 个变量不应 10 次 getProjectTree）')
eq(shouldReloadWorkbenchTree({ ...BANK_OP_DETAIL, resource_kind: 'api_steps' }), false,
  'api_steps 事件 → 不重拉目录树（只改前后置步骤）')

console.log('\n== Task 10：bankOpAppliedDetail（只认 bank_operation.create/update）==')
eq(
  bankOpAppliedDetail({ tool_name: 'bank_operation.create', output: { id: 42, name: 'demo_op' } }, 7),
  BANK_OP_DETAIL,
  'create → 完整 detail（capability 保持 v2_task）',
)
eq(
  bankOpAppliedDetail({ tool_name: 'bank_operation.update', output: { id: 42, name: 'demo_op' } }, 7),
  { ...BANK_OP_DETAIL, action: 'update' },
  'update → action=update',
)
eq(bankOpAppliedDetail({ tool_name: 'api.create', output: { id: 42 } }, 7), null,
  '非银行操作 → null')
eq(bankOpAppliedDetail({ output: { id: 42 } }, 7), null, '缺 tool_name → null')
eq(bankOpAppliedDetail({ tool_name: 'bank_operation.create', output: { id: '42', name: 'demo_op' } }, 7),
  { ...BANK_OP_DETAIL, resource_id: null },
  'id 不是 number → resource_id=null（字符串 id 会拼错 URL）')
eq(bankOpAppliedDetail({ tool_name: 'bank_operation.create', output: { name: 'demo_op' } }, 7),
  { ...BANK_OP_DETAIL, resource_id: null },
  '缺 id → resource_id=null')
eq(bankOpAppliedDetail({ tool_name: 'bank_operation.create', output: { id: Number.NaN } }, 7),
  { ...BANK_OP_DETAIL, resource_id: null, name: null },
  'NaN id → resource_id=null')
eq(bankOpAppliedDetail({ tool_name: 'bank_operation.create', output: { id: 42, name: 123 } }, 7),
  { ...BANK_OP_DETAIL, name: null },
  'name 不是 string → name=null')
eq(bankOpAppliedDetail({ tool_name: 'bank_operation.create', output: null }, 7),
  { ...BANK_OP_DETAIL, resource_id: null, name: null },
  'output 为 null → id/name 都是 null')
eq(bankOpAppliedDetail({ tool_name: 'bank_operation.create', output: { id: 42 } }, null),
  { ...BANK_OP_DETAIL, project_id: null, name: null },
  'projectId 为 null → 原样透传（详情页没有项目上下文）')

// ---------------------------------------------------------------------------
// 2026-11-24 用户实拍：接口详情页批准「修改响应」步骤后，步骤成功、目录树也
// 刷新了，但当前页编辑器仍是旧响应体。根因：v2 完成广播只派生 bank_op，
// api_example.* 落进 example_id=null 的旧形态事件，详情页监听器直接忽略。
// ---------------------------------------------------------------------------
const EXAMPLE_UPDATE_DETAIL: AssistantAppliedDetail = {
  capability: 'response_template',
  project_id: 7,
  example_id: 241,
  api_id: 12,
  resource_kind: 'example',
  resource_id: 241,
  action: 'update',
  name: 'demo_template',
}

console.log('\n== 2026-11-24：exampleAppliedDetail（api_example.create/update）==')
eq(
  exampleAppliedDetail(
    { tool_name: 'api_example.update', output: { id: 241, api_id: 12, name: 'demo_template' } },
    7,
  ),
  EXAMPLE_UPDATE_DETAIL,
  'update → 带 example_id/api_id 的完整 detail（详情页据此重拉）',
)
eq(
  exampleAppliedDetail(
    { tool_name: 'api_example.create', output: { id: 241, api_id: 12, name: 'demo_template' } },
    7,
  ),
  { ...EXAMPLE_UPDATE_DETAIL, action: 'create' },
  'create → action=create（详情页据此决定是否追加列表）',
)
for (const [badId, label] of [
  ['241', '字符串'],
  [Number.NaN, 'NaN'],
  [Number.POSITIVE_INFINITY, 'Infinity'],
  [0, '0'],
  [-1, '负数'],
  [1.5, '小数'],
] as const) {
  eq(
    exampleAppliedDetail({ tool_name: 'api_example.update', output: { id: badId, api_id: 12 } }, 7),
    null,
    `example id=${label} → null（退回旧形态事件，目录树仍刷新）`,
  )
}
eq(
  exampleAppliedDetail({ tool_name: 'api_example.update', output: { id: 241 } }, 7),
  { ...EXAMPLE_UPDATE_DETAIL, api_id: null, name: null },
  '缺 api_id → 仍是 update 事件（api_id=null 只影响 create 追加）',
)
eq(
  exampleAppliedDetail({ tool_name: 'api_example.create', output: { id: 241, api_id: '12' } }, 7),
  { ...EXAMPLE_UPDATE_DETAIL, action: 'create', api_id: null, name: null },
  'api_id 非正整数 → api_id=null',
)
eq(
  exampleAppliedDetail({ tool_name: 'api_example.update', output: { id: 241, api_id: 12, name: 123 } }, 7),
  { ...EXAMPLE_UPDATE_DETAIL, name: null },
  'name 不是 string → name=null',
)
eq(exampleAppliedDetail({ tool_name: 'api_example.update', output: null }, 7), null,
  'output 为 null → null')
eq(exampleAppliedDetail({ tool_name: 'api.update', output: { id: 241 } }, 7), null,
  '非响应模板工具 → null')
eq(
  exampleAppliedDetail({ tool_name: 'api_example.update', output: { id: 241, api_id: 12 } }, null),
  { ...EXAMPLE_UPDATE_DETAIL, project_id: null, name: null },
  'projectId 为 null → 原样透传',
)

console.log('\n== 2026-11-24：appliedDetailForStep（单一派生入口）==')
eq(
  appliedDetailForStep({ tool_name: 'bank_operation.create', output: { id: 42, name: 'demo_op' } }, 7),
  BANK_OP_DETAIL,
  '银行步骤 → bank 事件（既有行为不变）',
)
eq(
  appliedDetailForStep(
    { tool_name: 'api_example.update', output: { id: 241, api_id: 12, name: 'demo_template' } },
    7,
  ),
  EXAMPLE_UPDATE_DETAIL,
  '响应模板步骤 → example 事件',
)
eq(
  appliedDetailForStep(
    { tool_name: 'api_example.delete', output: { target_type: 'example', target_ids: [241], deleted_ids: [241] } },
    7,
  ),
  {
    capability: 'response_template', project_id: 7, example_id: 241, api_id: null,
    resource_kind: 'example', resource_id: 241, action: 'delete', name: null,
  },
  '删除模板步骤 → delete 事件（详情页从列表移除）',
)
eq(appliedDetailForStep({ tool_name: 'api.update', output: { id: 9 } }, 7), {
  capability: 'project',
  project_id: 7,
  example_id: null,
  api_id: 9,
  resource_kind: 'api',
  resource_id: 9,
  action: 'update',
  name: null,
}, 'api.update → api 事件')
eq(appliedDetailForStep({ tool_name: 'unknown.tool', output: { id: 9 } }, 7), null,
  '未登记工具 → null（调用方补旧形态事件）')

console.log('\n== 2026-11-24：api_example.delete 的 id 校验 ==')
eq(
  exampleAppliedDetail({ tool_name: 'api_example.delete', output: { target_ids: [] } }, 7),
  null, '空 target_ids → null')
eq(
  exampleAppliedDetail({ tool_name: 'api_example.delete', output: { target_ids: ['241'] } }, 7),
  null, '字符串 id → null')
eq(
  exampleAppliedDetail({ tool_name: 'api_example.delete', output: { target_ids: [0] } }, 7),
  null, '0 → null')
eq(
  exampleAppliedDetail({ tool_name: 'api_example.delete', output: null }, 7),
  null, 'output 为 null → null')
eq(shouldReloadBankOps(EXAMPLE_UPDATE_DETAIL, 7), false,
  'example 事件不触发数据银行刷新')
eq(shouldReloadWorkbenchTree(EXAMPLE_UPDATE_DETAIL), true,
  'example 事件仍重拉接口目录树')

// ---------------------------------------------------------------------------
// 2026-11-24：数据银行变量 / 操作删除 / API 前后置步骤的事件派生。
// 用户追问「修改数据银行、前置步骤会刷新吗」——这三类之前都落进
// example_id=null 的旧事件，页面/抽屉都忽略了。
// ---------------------------------------------------------------------------
console.log('\n== 2026-11-24：bank_operation.delete ==')
eq(
  bankOpAppliedDetail({ tool_name: 'bank_operation.delete', output: { target_ids: [42], deleted_ids: [42] } }, 7),
  {
    capability: 'v2_task', project_id: 7, example_id: null,
    resource_kind: 'bank_op', resource_id: 42, action: 'delete', name: null,
  },
  '删除操作 → bank_op delete（抽屉 reload 后自然移除）',
)
eq(bankOpAppliedDetail({ tool_name: 'bank_operation.delete', output: { target_ids: [] } }, 7), null,
  '空 target_ids → null')

console.log('\n== 2026-11-24：bankVariableAppliedDetail ==')
const VAR_DETAIL: AssistantAppliedDetail = {
  capability: 'variables', project_id: 7, example_id: null, api_id: null,
  resource_kind: 'bank_variable', resource_id: 31, action: 'create', name: 'demo_var',
}
eq(
  bankVariableAppliedDetail({ tool_name: 'bank_variable.create', output: { id: 31, name: 'demo_var', scope: 'global', api_id: null } }, 7),
  VAR_DETAIL,
  'create → bank_variable 事件',
)
eq(
  bankVariableAppliedDetail({ tool_name: 'bank_variable.update', output: { id: 31, name: 'demo_var', scope: 'global', api_id: null } }, 7),
  { ...VAR_DETAIL, action: 'update' },
  'update → action=update',
)
eq(
  bankVariableAppliedDetail({ tool_name: 'bank_variable.delete', output: { id: 31, deleted: true } }, 7),
  { ...VAR_DETAIL, action: 'delete', name: null },
  'delete → action=delete（输出只有 id/deleted）',
)
eq(
  bankVariableAppliedDetail({ tool_name: 'bank_variable.create', output: { id: 31, api_id: 577 } }, 7),
  { ...VAR_DETAIL, api_id: 577, name: null },
  '接口变量 → 带 api_id（消费者可据此刷新接口变量列表）',
)
eq(bankVariableAppliedDetail({ tool_name: 'bank_variable.create', output: { id: '31' } }, 7), null,
  '字符串 id → null')
eq(bankVariableAppliedDetail({ tool_name: 'bank_variable.create', output: null }, 7), null,
  'output 为 null → null')
eq(bankVariableAppliedDetail({ tool_name: 'bank_operation.create', output: { id: 31 } }, 7), null,
  '操作不是变量 → null')
eq(shouldReloadBankVariables(VAR_DETAIL, 7), true, '同项目变量事件 → 刷新变量列表')
eq(shouldReloadBankVariables(VAR_DETAIL, 8), false, '跨项目 → 不刷新')
eq(shouldReloadBankVariables({ ...VAR_DETAIL, resource_kind: 'bank_op' }, 7), false,
  '操作事件不触发变量刷新（两条链路独立）')
eq(shouldReloadBankVariables({ capability: 'v2_task', project_id: 7, example_id: null }, 7), false,
  '旧事件 → 不刷新变量')
eq(appliedDetailForStep({ tool_name: 'bank_variable.create', output: { id: 31, name: 'demo_var' } }, 7),
  { ...VAR_DETAIL, name: 'demo_var' }, 'appliedDetailForStep 覆盖变量')

console.log('\n== 2026-11-24：apiStepsAppliedDetail ==')
const API_STEPS_DETAIL: AssistantAppliedDetail = {
  capability: 'pre_steps', project_id: 7, example_id: null, api_id: 577,
  resource_kind: 'api_steps', resource_id: 577, action: 'update', name: null,
}
eq(
  apiStepsAppliedDetail({ tool_name: 'api_steps.update', output: { target: 'api_pre', api_id: 577, before: [], after: [] } }, 7),
  API_STEPS_DETAIL,
  'api_pre → api_steps 事件（example_id=null，详情页只更新前后置字段）',
)
eq(
  apiStepsAppliedDetail({ tool_name: 'api_steps.update', output: { target: 'api_post', api_id: 577 } }, 7),
  API_STEPS_DETAIL,
  'api_post → 同一事件形状',
)
eq(
  apiStepsAppliedDetail({ tool_name: 'api_steps.update', output: { target: 'example_pre', api_id: 577, example_id: 998 } }, 7),
  {
    capability: 'pre_steps', project_id: 7, example_id: 998, api_id: 577,
    resource_kind: 'example', resource_id: 998, action: 'update', name: null,
  },
  'example_pre → example 事件（复用按 id 重拉，编辑器一并更新）',
)
eq(apiStepsAppliedDetail({ tool_name: 'api_steps.update', output: { target: 'example_pre', api_id: 577 } }, 7), null,
  'example_pre 缺 example_id → null')
eq(apiStepsAppliedDetail({ tool_name: 'api_steps.update', output: { target: 'api_pre' } }, 7), null,
  '缺 api_id → null')
eq(apiStepsAppliedDetail({ tool_name: 'api_steps.update', output: { target: 'other', api_id: 577 } }, 7), null,
  '未知 target → null')
eq(apiStepsAppliedDetail({ tool_name: 'api.update', output: { api_id: 577 } }, 7), null,
  '非 api_steps.update → null')
eq(appliedDetailForStep({ tool_name: 'api_steps.update', output: { target: 'api_pre', api_id: 577 } }, 7),
  API_STEPS_DETAIL, 'appliedDetailForStep 覆盖前后置步骤')

console.log('\n== 2026-11-24：全量 25 个 V2 工具派生与多 id 删除契约 ==')
eq(
  deletedResourceIds({
    capability: 'response_template', project_id: 7, example_id: 11,
    resource_kind: 'example', resource_id: 11, resource_ids: [11, 12, 11], action: 'delete',
  }),
  [11, 12],
  'deletedResourceIds 支持批量 resource_ids 并去重',
)
eq(
  deletedResourceIds({
    capability: 'response_template', project_id: 7, example_id: 11,
    resource_kind: 'example', resource_id: 11, action: 'delete',
  }),
  [11],
  'deletedResourceIds 单条时回落 resource_id',
)
eq(
  exampleAppliedDetail(
    { tool_name: 'api_example.delete', output: { target_ids: [11, 12], deleted_ids: [] } },
    7,
  ),
  null,
  '显式 deleted_ids=[]（零删除）→ null（绝不回落 target_ids 误删界面行）',
)
eq(
  exampleAppliedDetail(
    { tool_name: 'api_example.delete', output: { target_ids: [11, 12], deleted_ids: [11, 12] } },
    7,
  ),
  {
    capability: 'response_template', project_id: 7, example_id: 11, api_id: null,
    resource_kind: 'example', resource_id: 11, resource_ids: [11, 12], action: 'delete', name: null,
  },
  '批量 api_example.delete → 携带 resource_ids=[11, 12]',
)
eq(
  bankOpAppliedDetail(
    { tool_name: 'bank_operation.delete', output: { target_ids: [41, 42], deleted_ids: [] } },
    7,
  ),
  null,
  'bank_operation.delete 显式 deleted_ids=[] → null',
)

// api.*
eq(
  apiAppliedDetail(
    { tool_name: 'api.create', output: { id: 577, project_id: 9, name: '订单详情' } },
    7,
  ),
  {
    capability: 'project', project_id: 9, example_id: null, api_id: 577,
    resource_kind: 'api', resource_id: 577, action: 'create', name: '订单详情',
  },
  'api.create → 优先采用 output.project_id=9',
)
eq(
  apiAppliedDetail({ tool_name: 'api.delete', output: { target_ids: [577, 578], deleted_ids: [577, 578] } }, 7),
  {
    capability: 'project', project_id: 7, example_id: null, api_id: 577,
    resource_kind: 'api', resource_id: 577, resource_ids: [577, 578], action: 'delete', name: null,
  },
  'api.delete → 携带多 id resource_ids',
)
eq(apiAppliedDetail({ tool_name: 'api.delete', output: { target_ids: [577], deleted_ids: [] } }, 7), null,
  'api.delete deleted_ids=[] → null')

// directory.*
eq(
  directoryAppliedDetail({ tool_name: 'directory.update', output: { id: 33, project_id: 7, name: '用户域' } }, 7),
  {
    capability: 'project', project_id: 7, example_id: null,
    resource_kind: 'directory', resource_id: 33, action: 'update', name: '用户域',
  },
  'directory.update → directory 事件',
)
eq(
  directoryAppliedDetail({ tool_name: 'directory.delete', output: { target_ids: [33], deleted_ids: [33] } }, 7),
  {
    capability: 'project', project_id: 7, example_id: null,
    resource_kind: 'directory', resource_id: 33, action: 'delete', name: null,
  },
  'directory.delete → directory delete 事件',
)

// project.*：必须取目标项目 id，绝不用调用方上下文 projectId 串台
eq(
  projectAppliedDetail({ tool_name: 'project.update', output: { id: 99, name: '新项目名' } }, 7),
  {
    capability: 'project', project_id: 99, example_id: null,
    resource_kind: 'project', resource_id: 99, action: 'update', name: '新项目名',
  },
  'project.update → project_id 取目标项目 99（不串到调用方项目 7）',
)
eq(
  projectAppliedDetail({ tool_name: 'project.undo_delete', output: { id: 105, name: '恢复项目' } }, 7),
  {
    capability: 'project', project_id: 105, example_id: null,
    resource_kind: 'project', resource_id: 105, action: 'restore', name: '恢复项目',
  },
  'project.undo_delete → action=restore 且带新项目 id',
)
eq(
  projectAppliedDetail({ tool_name: 'project.delete', output: { target_ids: [88], deleted_ids: [88] } }, 7),
  {
    capability: 'project', project_id: 88, example_id: null,
    resource_kind: 'project', resource_id: 88, action: 'delete', name: null,
  },
  'project.delete → project_id=88（不误删项目 7）',
)

// asset.*
eq(
  assetAppliedDetail({ tool_name: 'asset.update', output: { id: 15, name: 'avatar' } }, 7),
  {
    capability: 'assets', project_id: 7, example_id: null,
    resource_kind: 'asset', resource_id: 15, action: 'update', name: 'avatar',
  },
  'asset.update → asset 事件',
)
eq(
  assetAppliedDetail({ tool_name: 'asset.delete', output: { id: 15, deleted: true } }, 7),
  {
    capability: 'assets', project_id: 7, example_id: null,
    resource_kind: 'asset', resource_id: 15, action: 'delete', name: null,
  },
  'asset.delete → action=delete',
)

// api.try_send / workflow.manual_checkpoint
eq(
  requestLogAppliedDetail({ tool_name: 'api.try_send', output: { api_id: 577, project_id: 7 } }, null),
  {
    capability: 'project', project_id: 7, example_id: null, api_id: 577,
    resource_kind: 'request_log', resource_id: null, action: 'create', name: null,
  },
  'api.try_send → request_log 事件',
)
eq(requestLogAppliedDetail({ tool_name: 'api.try_send', output: {} }, null), null,
  'api.try_send 缺 api_id 且缺 project_id → null')
eq(
  checkpointAppliedDetail({ tool_name: 'workflow.manual_checkpoint', output: { checkpoint: true, project_id: 7 } }, null),
  {
    capability: 'manual_checkpoint', project_id: 7, example_id: null,
    resource_kind: 'checkpoint', resource_id: null, action: 'noop', name: null,
  },
  'workflow.manual_checkpoint → checkpoint noop 事件',
)

// 全量 25 个 V2 工具矩阵全覆盖
const ALL_25_V2_TOOL_STEPS: Array<[string, Record<string, unknown>, string, string]> = [
  ['project.create', { id: 1, name: 'p' }, 'project', 'create'],
  ['project.update', { id: 1, name: 'p' }, 'project', 'update'],
  ['project.delete', { target_ids: [1], deleted_ids: [1] }, 'project', 'delete'],
  ['project.undo_delete', { id: 2, name: 'p' }, 'project', 'restore'],
  ['api.create', { id: 10, project_id: 1, name: 'a' }, 'api', 'create'],
  ['api.update', { id: 10, project_id: 1, name: 'a' }, 'api', 'update'],
  ['api.delete', { target_ids: [10], deleted_ids: [10] }, 'api', 'delete'],
  ['api.try_send', { api_id: 10, project_id: 1 }, 'request_log', 'create'],
  ['directory.create', { id: 20, project_id: 1, name: 'd' }, 'directory', 'create'],
  ['directory.update', { id: 20, project_id: 1, name: 'd' }, 'directory', 'update'],
  ['directory.delete', { target_ids: [20], deleted_ids: [20] }, 'directory', 'delete'],
  ['api_example.create', { id: 30, api_id: 10, name: 'e' }, 'example', 'create'],
  ['api_example.update', { id: 30, api_id: 10, name: 'e' }, 'example', 'update'],
  ['api_example.delete', { target_ids: [30], deleted_ids: [30] }, 'example', 'delete'],
  ['bank_operation.create', { id: 40, name: 'op' }, 'bank_op', 'create'],
  ['bank_operation.update', { id: 40, name: 'op' }, 'bank_op', 'update'],
  ['bank_operation.delete', { target_ids: [40], deleted_ids: [40] }, 'bank_op', 'delete'],
  ['api_steps.update', { target: 'api_pre', api_id: 10 }, 'api_steps', 'update'],
  ['bank_variable.create', { id: 50, name: 'v' }, 'bank_variable', 'create'],
  ['bank_variable.update', { id: 50, name: 'v' }, 'bank_variable', 'update'],
  ['bank_variable.delete', { id: 50, deleted: true }, 'bank_variable', 'delete'],
  ['asset.create', { id: 60, name: 'img' }, 'asset', 'create'],
  ['asset.update', { id: 60, name: 'img' }, 'asset', 'update'],
  ['asset.delete', { id: 60, deleted: true }, 'asset', 'delete'],
  ['workflow.manual_checkpoint', { checkpoint: true, project_id: 1 }, 'checkpoint', 'noop'],
]
for (const [toolName, output, expectedKind, expectedAction] of ALL_25_V2_TOOL_STEPS) {
  const derived = appliedDetailForStep({ tool_name: toolName, output }, 1)
  eq(
    derived ? `${derived.resource_kind}:${derived.action}` : null,
    `${expectedKind}:${expectedAction}`,
    `25 工具全覆盖：${toolName} → ${expectedKind}:${expectedAction}`,
  )
}

// 全部 11 种 resource_kind + 旧事件对目录树刷新的判定
for (const [kind, expectedTree] of [
  ['api', true],
  ['directory', true],
  ['example', true],
  [undefined, true],
  ['bank_op', false],
  ['bank_variable', false],
  ['api_steps', false],
  ['project', false],
  ['asset', false],
  ['request_log', false],
  ['checkpoint', false],
] as const) {
  eq(
    shouldReloadWorkbenchTree({ capability: 'v2_task', project_id: 7, example_id: null, ...(kind ? { resource_kind: kind } : {}) }),
    expectedTree,
    `shouldReloadWorkbenchTree(${kind ?? 'legacy'}) === ${expectedTree}`,
  )
}

// 新谓词：资产 / 日志 / 项目列表 / 项目详情 / 删除判定 / 数据银行接口下拉
const ASSET_EV: AssistantAppliedDetail = {
  capability: 'assets', project_id: 7, example_id: null, resource_kind: 'asset', resource_id: 15, action: 'update',
}
eq(shouldReloadAssets(ASSET_EV, 7), true, 'shouldReloadAssets 同项目 → true')
eq(shouldReloadAssets(ASSET_EV, 8), false, 'shouldReloadAssets 跨项目 → false')
eq(shouldReloadAssets({ ...ASSET_EV, action: 'prefill' }, 7), false, 'shouldReloadAssets prefill → false')

const LOG_EV: AssistantAppliedDetail = {
  capability: 'project', project_id: 7, example_id: null, api_id: 577, resource_kind: 'request_log', resource_id: null, action: 'create',
}
eq(shouldReloadRequestLogs(LOG_EV, 7), true, 'shouldReloadRequestLogs 同项目 → true')
eq(shouldReloadRequestLogs(LOG_EV, 8), false, 'shouldReloadRequestLogs 跨项目 → false')

const PROJ_EV: AssistantAppliedDetail = {
  capability: 'project', project_id: 7, example_id: null, resource_kind: 'project', resource_id: 7, action: 'update',
}
eq(shouldReloadProjectList(PROJ_EV), true, 'shouldReloadProjectList project update → true')
eq(shouldReloadProjectList({ ...PROJ_EV, action: 'delete' }), true, 'shouldReloadProjectList project delete → true')
eq(shouldReloadProjectList({ ...PROJ_EV, action: 'noop' }), false, 'shouldReloadProjectList noop → false')
eq(shouldRefreshProjectDetail(PROJ_EV, 7), true, 'shouldRefreshProjectDetail 同项目 update → true')
eq(shouldRefreshProjectDetail({ ...PROJ_EV, action: 'restore' }, 7), true, 'shouldRefreshProjectDetail restore → true')
eq(shouldRefreshProjectDetail({ ...PROJ_EV, action: 'delete' }, 7), false, 'shouldRefreshProjectDetail delete → false（改走删除退避）')
eq(shouldRefreshProjectDetail(PROJ_EV, 8), false, 'shouldRefreshProjectDetail 跨项目 → false')

eq(isProjectDeletedEvent({ ...PROJ_EV, action: 'delete' }, 7), true, 'isProjectDeletedEvent 命中单 id → true')
eq(isProjectDeletedEvent({ ...PROJ_EV, action: 'delete', resource_ids: [7, 8] }, 8), true, 'isProjectDeletedEvent 命中批量 id → true')
eq(isProjectDeletedEvent({ ...PROJ_EV, action: 'delete' }, 9), false, 'isProjectDeletedEvent 未命中 → false')
eq(isProjectDeletedEvent({ ...PROJ_EV, action: 'update' }, 7), false, 'isProjectDeletedEvent 非 delete → false')

const API_DEL_EV: AssistantAppliedDetail = {
  capability: 'project', project_id: 7, example_id: null, api_id: 577, resource_kind: 'api', resource_id: 577, resource_ids: [577, 578], action: 'delete',
}
eq(isApiDeletedEvent(API_DEL_EV, 578), true, 'isApiDeletedEvent 命中批量 id → true')
eq(isApiDeletedEvent(API_DEL_EV, 579), false, 'isApiDeletedEvent 未命中 → false')
eq(isApiDeletedEvent({ ...API_DEL_EV, action: 'update' }, 577), false, 'isApiDeletedEvent 非 delete → false')

eq(shouldRefreshBankApiOptions({ ...API_DEL_EV, action: 'create' }, 7), true, 'shouldRefreshBankApiOptions api create → true')
eq(shouldRefreshBankApiOptions({ capability: 'project', project_id: 7, example_id: null, resource_kind: 'directory', resource_id: 3, action: 'delete' }, 7), true,
  'shouldRefreshBankApiOptions directory delete → true（级联删接口）')
eq(shouldRefreshBankApiOptions({ capability: 'project', project_id: 7, example_id: null, resource_kind: 'directory', resource_id: 3, action: 'update' }, 7), false,
  'shouldRefreshBankApiOptions directory update → false（apiLabel 不含目录名）')
eq(shouldRefreshBankApiOptions(API_DEL_EV, 8), false, 'shouldRefreshBankApiOptions 跨项目 → false')

console.log('\n== Task 10：shouldAutoOpenBankOp（单条 create 且各门全开）==')
const AUTO_CTX = {
  projectId: 7,
  visible: true,
  readonly: false,
  dirty: false,
  inCurrentPage: false,
  batchSize: 1,
}
eq(shouldAutoOpenBankOp(BANK_OP_DETAIL, AUTO_CTX), true,
  '单条 create + 可见/可写/无 dirty/不在当前页 → true')
eq(shouldAutoOpenBankOp({ ...BANK_OP_DETAIL, action: 'update' }, AUTO_CTX), false,
  'update 永远不自动打开（spec §5.6）')
eq(shouldAutoOpenBankOp({ ...BANK_OP_DETAIL, action: 'prefill' }, AUTO_CTX), false,
  'prefill 不自动打开')
eq(shouldAutoOpenBankOp({ ...BANK_OP_DETAIL, resource_id: null }, AUTO_CTX), false,
  'resource_id=null 不自动打开（无法 getOperation）')
eq(shouldAutoOpenBankOp({ ...BANK_OP_DETAIL, project_id: 8 }, AUTO_CTX), false,
  '跨项目不打开')
eq(shouldAutoOpenBankOp(BANK_OP_DETAIL, { ...AUTO_CTX, visible: false }), false,
  'visible=false（隐藏实例）不打开')
eq(shouldAutoOpenBankOp(BANK_OP_DETAIL, { ...AUTO_CTX, readonly: true }), false,
  'readonly 不打开')
eq(shouldAutoOpenBankOp(BANK_OP_DETAIL, { ...AUTO_CTX, dirty: true }), false,
  'dirty 不打开（不覆盖用户未保存表单）')
eq(shouldAutoOpenBankOp(BANK_OP_DETAIL, { ...AUTO_CTX, inCurrentPage: true }), false,
  '已在当前页 → 只高亮，不自动打开')
eq(shouldAutoOpenBankOp(BANK_OP_DETAIL, { ...AUTO_CTX, batchSize: 2 }), false,
  '批量（batchSize=2）不自动打开')
eq(
  shouldAutoOpenBankOp(
    { capability: 'v2_task', project_id: 7, example_id: null, resource_kind: 'bank_op', resource_id: 42, action: 'create' },
    AUTO_CTX,
  ),
  true,
  '缺 name 不影响自动打开',
)
// P3-3：导出的契约函数必须拒绝非法 id（NaN/Infinity/负数/小数/0）。
for (const [badId, label] of [
  [Number.NaN, 'NaN'],
  [Number.POSITIVE_INFINITY, 'Infinity'],
  [-1, '负数'],
  [0, '0'],
  [1.5, '小数'],
] as const) {
  eq(
    shouldAutoOpenBankOp({ ...BANK_OP_DETAIL, resource_id: badId }, AUTO_CTX),
    false,
    `resource_id=${label} 不自动打开（非法 id 会拼出错误 URL）`,
  )
}

console.log('\n== Task 10 fix1：lastResourceIdInPage（先求当前页命中再取最后一条）==')
eq(lastResourceIdInPage([5, 100], [5]), 5,
  '最后一条不在当前页、前面命中 → 取命中的 5（P2-1 回归用例）')
eq(lastResourceIdInPage([100, 5], [5]), 5, '命中项在末尾 → 5')
eq(lastResourceIdInPage([5, 7], [5, 7]), 7, '多条命中 → 取最后一条 7')
eq(lastResourceIdInPage([5, 7], []), null, '当前页为空 → null')
eq(lastResourceIdInPage([], [5]), null, '无资源 id → null')
eq(lastResourceIdInPage([100, 200], [5, 7]), null, '无命中 → null')

// ---------------------------------------------------------------------------
// Task 10 接线（TaskStepCard / WorkbenchView）放在文件末尾：那里已有 read()
// 与 workbench 源码常量。
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// 接线守卫：工具本身对了，但没人调用 / 调用点被删也会让修复失效。
// 先剥注释再匹配：把调用挪进注释里也必须红（否则注释里的字样能骗过守卫）。
// ---------------------------------------------------------------------------
console.log('\n== 源码解析工具（花括号配对） ==')
const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8')

console.log('\n== 接线：store 三处应用/撤销都广播 ==')
const store = stripComments(read('../src/stores/assistant.ts'))
const tplBody = bodyOf(store, 'async function applyTemplateCard(')
const sqlBody = bodyOf(store, 'async function applySqlCard(')
const undoBody = bodyOf(store, 'async function undoAction(')
yes(tplBody.length > 0 && sqlBody.length > 0 && undoBody.length > 0,
  '三个函数体都能取到（花括号配对成功）')

eq(countOf(tplBody, 'emitAssistantApplied('), 1,
  'applyTemplateCard 恰好广播一次')
eq(countOf(sqlBody, 'emitAssistantApplied('), 1,
  'applySqlCard 恰好广播一次')
eq(countOf(undoBody, 'emitAssistantApplied('), 1,
  'undoAction 恰好广播一次')
for (const [name, body] of [['applyTemplateCard', tplBody], ['applySqlCard', sqlBody]] as const) {
  const appliedAt = body.indexOf("card.kind = 'applied'")
  const emitAt = body.indexOf('emitAssistantApplied(')
  const returnAt = body.indexOf("return 'applied'")
  yes(appliedAt >= 0 && appliedAt < emitAt,
    `${name}：先置 applied 再广播（失败路径不会误刷新）`)
  yes(emitAt >= 0 && returnAt >= 0 && emitAt < returnAt,
    `${name}：广播在 return 'applied' 之前（放到 return 后是死代码）`)
}
for (const [name, body] of [['applyTemplateCard', tplBody], ['applySqlCard', sqlBody], ['undoAction', undoBody]] as const) {
  eq(countOf(body, 'example_id: card.example_id ?? null'), 1,
    `${name}：广播带 example_id（否则详情页不知道刷新谁）`)
}

// C8 gate：emit 必须在正确的 if 块里，条件逐字匹配（旧版 `[\s\S]{0,200}?`
// 只能证明「附近出现过这些字样」，把 gate 改成恒真也能过）。
const sqlEmitBlocks = ifBlocks(sqlBody).filter((b) => b.body.includes('emitAssistantApplied('))
eq(sqlEmitBlocks.length, 1, 'applySqlCard 的广播在且只在一个 if 块里')
eq(sqlEmitBlocks[0]?.cond, 'card.operation_id == null',
  'C8 update 不广播（条件必须是 operation_id == null）')

const undoEmitBlocks = ifBlocks(undoBody).filter((b) => b.body.includes('emitAssistantApplied('))
eq(undoEmitBlocks.length, 1, 'undoAction 的广播在且只在一个 if 块里')
eq(undoEmitBlocks[0]?.cond, '!sqlUpdateUndo', 'C8 update 的撤销也不广播')
const flagAt = undoBody.indexOf('const sqlUpdateUndo')
yes(flagAt >= 0 && flagAt < undoBody.indexOf('emitAssistantApplied('),
  'sqlUpdateUndo 在广播前定义（否则判定用了 undefined）')
yes(/=== 'sql'[\s\S]{0,80}?card\.operation_id != null/.test(undoBody),
  'sqlUpdateUndo 判据 = capability 为 sql 且 operation_id 非空')

console.log('\n== 接线：详情页订阅、await 后复检、内容与版本一起落地 ==')
const view = stripComments(read('../src/views/ApiDetailView.vue'))
yes(/onAssistantApplied\(/.test(view), '详情页订阅 mp-assistant-applied')
yes(/onBeforeUnmount\(stopAssistantApplied\)/.test(view), '卸载时取消订阅')
const refreshBody = bodyOf(view, 'async function refreshAfterAssistantApply(')
yes(refreshBody.length > 0, 'refreshAfterAssistantApply 函数体取到')
yes(/const assistantRefreshSeq = new Map<number, number>\(\)/.test(view),
  '刷新序号按示例 id 分槽（Map）')
yes(/function beginAssistantRefresh\(exampleId: number\): number/.test(view),
  '序号自增走单一入口 beginAssistantRefresh')
const seqAt = refreshBody.indexOf('beginAssistantRefresh(detail.example_id)')
const firstDirtyAt = refreshBody.indexOf('hasUnsavedChanges?.()')
yes(seqAt >= 0 && firstDirtyAt > seqAt,
  '序号在任何提前返回之前自增（前一次在途刷新必须被作废）')
const preDirtyIf = ifBlocks(refreshBody).find(
  (b) => b.body.includes('assistantAppliedDirty') && b.cond.includes('isCurrent'),
)
yes(Boolean(preDirtyIf && preDirtyIf.cond.includes('isCurrent') && preDirtyIf.cond.includes('hasUnsavedChanges?.()')),
  'pre-await 脏检查限定为 isCurrent（编着 A 模板时 AI 改 B 模板不能误报或跳过 B，审计 A1）')
const versionAt = refreshBody.indexOf('fetchLatestVersion')
const getAt = refreshBody.indexOf('await getExample(detail.example_id)')
yes(versionAt >= 0 && getAt >= 0 && versionAt < getAt,
  '先取版本、后取内容（顺序反过来会静默覆盖并发写）')
const dirtyAfterAwait = refreshBody.indexOf('hasUnsavedChanges?.()', getAt)
yes(getAt >= 0 && dirtyAfterAwait > getAt,
  'await getExample 之后再次检查未保存修改（防刷新期间输入被覆盖）')
const postDirtyIf = ifBlocks(refreshBody).find(
  (b) => b.body.includes('assistantAppliedDirty')
    && b.cond.includes('currentExampleId.value === detail.example_id')
    && b.cond.includes('hasUnsavedChanges?.()'),
)
yes(Boolean(postDirtyIf),
  'await 后脏检查同样限定 currentExampleId === detail.example_id（审计 A1）')
const seqGuards = [...refreshBody.matchAll(/if \(assistantRefreshSeq\.get\(detail\.example_id\) !== seq\) return/g)]
yes(seqGuards.length >= 2 && (seqGuards[1].index ?? -1) > getAt
  && refreshBody.indexOf('if (apiDetailUnmounted) return', getAt) > getAt,
  '两次 await 后都有序号复检及卸载复检（同一模板的旧响应按序号丢弃）')
yes(!/if \(seq !== assistantRefreshSeq\)/.test(refreshBody),
  '序号复检按示例 id 取槽（不同模板的刷新不能相互作废）')
const spliceAt = refreshBody.indexOf('examples.value.splice(at, 1, data)')
const syncDefaultAt = refreshBody.indexOf('if (data.is_default) clearOtherDefaults(examples.value, data.id)', getAt)
yes(syncDefaultAt > getAt && syncDefaultAt < spliceAt,
  'update 覆盖列表项前同样同步清掉其它默认标记（避免双默认标签，审计 A2）')
const setVersionAt = refreshBody.indexOf('setLatestVersion')
yes(spliceAt >= 0 && setVersionAt > spliceAt,
  '替换列表项后才落 latestVersion（否则下一次保存必 409）')

// 版本落地必须被完整条件包住：isCurrent + 当前示例未变 + version 有值。
// 旧版只 grep `version !== undefined` 是否**出现过**，把条件改成恒真也绿。
const versionBlocks = ifBlocks(refreshBody).filter((b) => b.body.includes('setLatestVersion'))
eq(versionBlocks.length, 1, 'setLatestVersion 只在且只在一个 if 块里')
const vCond = versionBlocks[0]?.cond ?? ''
yes(vCond.includes('isCurrent'), `版本落地的 if 条件含 isCurrent（实际：${vCond}）`)
yes(vCond.includes('currentExampleId.value === detail.example_id'),
  '版本落地的 if 条件含「当前示例未变」')
yes(vCond.includes('version !== undefined'),
  '版本落地的 if 条件含 version !== undefined（取版本失败不落）')
eq(countOf(refreshBody, 'setLatestVersion'), 1,
  'setLatestVersion 只调用一次（块外再调会绕过守卫）')
yes(/setLatestVersion\?\.\(version \?\? null\)/.test(refreshBody),
  '落版本用 version ?? null（undefined 已在条件里排除）')

// ---------------------------------------------------------------------------
// 2026-11-24：新建响应模板（action=create）不在当前列表里，必须追加；
// 只动列表、不碰编辑器，跨接口的新建忽略。
// ---------------------------------------------------------------------------
console.log('\n== 2026-11-24：缺失模板追加到当前接口列表（create/update）==')
const createdBody = bodyOf(view, 'async function addMissingExample(')
yes(createdBody.length > 0, 'addMissingExample 函数体取到')
yes(/\(detail\.action !== 'create' && detail\.action !== 'update'\) \|\| detail\.example_id == null/.test(createdBody),
  '只有 create/update 才追加；update 也兜住 create 未落地的竞态')
yes(countOf(createdBody, 'if (apiDetailUnmounted || loading.value || examplesForApiId.value !== apiId.value) return') >= 2,
  'addMissingExample 在 await 前后都检查卸载、loading 与 examplesForApiId（审计 A3/F8）')
yes(/const targetApiId = detail\.api_id[\s\S]{0,80}targetApiId !== apiId\.value/.test(createdBody),
  '只追加属于当前接口的模板（api_id 门，先钉住目标接口）')
const createdGetAt = createdBody.indexOf('await getExample(detail.example_id)')
const apiRecheckAt = createdBody.indexOf('if (targetApiId !== apiId.value) return')
yes(createdGetAt >= 0 && apiRecheckAt > createdGetAt
  && apiRecheckAt < createdBody.indexOf('examples.value.push(data)'),
  'await 后复检接口再 push（期间切走接口不会串列表）')
yes(!/assistantRefreshSeq/.test(createdBody),
  'create 不与 update 共用请求序号（同一批多个 create 都要落地，不能相互作废）')
yes(/!examples\.value\.some\(\(e\) => e\.id === data\.id\)/.test(createdBody),
  'push 前按 id 去重（两次广播不产生重复项）')
yes(/if \(data\.is_default\) clearOtherDefaults\(examples\.value, data\.id\)/.test(createdBody),
  '新模板为默认时同步清掉其它默认标记（否则列表出现两个「默认」）')
yes(/import \{[^}]*clearOtherDefaults[^}]*\} from '@\/utils\/effectiveDefault'/.test(view),
  '详情页从有效默认单一真源引入 clearOtherDefaults')
const missingBlocks = ifBlocks(refreshBody).filter((b) => b.body.includes('addMissingExample(detail)'))
eq(missingBlocks.length, 1, 'addMissingExample 只在且只在一个 if 块里')
yes(/!examples\.value\.some\(\(e\) => e\.id === detail\.example_id\)/.test(missingBlocks[0]?.cond ?? ''),
  '仅在「当前列表没有这条模板」时追加')
const missingBranchAt = refreshBody.indexOf('await addMissingExample(detail)')
const updateGetAt = refreshBody.indexOf('await getExample(detail.example_id)')
yes(missingBranchAt >= 0 && missingBranchAt < updateGetAt,
  '追加分支在 update 的 getExample 之前（新建不走进编辑器替换路径）')

// ---------------------------------------------------------------------------
// 2026-11-24：删除模板（action=delete）从列表移除，当前模板被删回落默认。
// 删除步骤只输出 target_ids，没有 api_id/name；详情页按 id 在本地列表定位。
// ---------------------------------------------------------------------------
console.log('\n== 2026-11-24：删除模板从列表移除 ==')
const deleteAt = refreshBody.indexOf("if (detail.action === 'delete')")
yes(deleteAt >= 0 && deleteAt < missingBranchAt,
  '删除分支在新建/更新分支之前')
const deleteBlocks = ifBlocks(refreshBody).filter((b) => b.cond === "detail.action === 'delete'")
eq(deleteBlocks.length, 1, '删除分支在且只在一个 if 块里')
const deleteBody = deleteBlocks[0]?.body ?? ''
yes(/deletedResourceIds\(detail\)/.test(deleteBody)
  && /examples\.value\.findIndex\(\(e\) => e\.id === id\)/.test(deleteBody)
  && /examples\.value\.splice\(at, 1\)/.test(deleteBody),
  '支持多 id 删除并从列表移除所有被删模板')
yes(/checkedStubIds\.value = checkedStubIds\.value\.filter/.test(deleteBody),
  '被删模板若在批量勾选里也要清掉')
yes(/if \(wasCurrent && hasStubChanges\(\)\)[\s\S]{0,120}assistantDeletedCurrentStubDirty/.test(deleteBody),
  '正在编辑带草稿的模板被删时先提示草稿已丢弃（审计 A4）')
yes(/if \(wasCurrent\) currentExampleId\.value = resolveEffectiveDefaultId\(examples\.value\)/.test(deleteBody),
  '正在看的模板被删 → 回落到有效默认（不继续显示已删数据）')
yes(/const qStub = requestedExampleId\(\)[\s\S]{0,180}delete nextQuery\.exampleId[\s\S]{0,80}router\.replace/.test(deleteBody),
  '清理 URL 上指向已删模板的 ?exampleId=（审计 A4）')

// ---------------------------------------------------------------------------
// 2026-11-06：AI 新增 API 已落库，但工作台目录树只监听 api-basic-saved，
// 页面看着"执行成功却没有新增项"。WorkbenchView 必须订阅并重拉目录树。
// ---------------------------------------------------------------------------
console.log('\n== 接线：工作台订阅并重拉接口目录 ==')
const workbench = stripComments(read('../src/views/WorkbenchView.vue'))
yes(/import \{[^}]*\bonAssistantApplied\b[^}]*\} from '@\/utils\/assistantApplied'/.test(workbench),
  '工作台引入 onAssistantApplied')
const wbListener = bodyOf(workbench, 'const stopAssistantApplied = onAssistantApplied(')
yes(wbListener.length > 0, '工作台订阅回调函数体取到')
const reloadBlocks = ifBlocks(wbListener).filter((b) => b.body.includes('treeRef.value?.reload()'))
eq(reloadBlocks.length, 1, 'treeRef.reload 在且只在一个 if 块里')
const reloadCond = reloadBlocks[0]?.cond ?? ''
yes(
  reloadCond === 'detail.project_id == null || detail.project_id === projectId.value',
  `按项目过滤广播（实际条件：${reloadCond}）`,
)
eq(countOf(wbListener, 'treeRef.value?.reload()'), 1,
  '重拉目录树恰好一次（块外再调会绕过项目过滤）')
yes(/onBeforeUnmount\(stopAssistantApplied\)/.test(workbench),
  '工作台卸载时取消订阅')

// 同一轮 AI 执行可能连续广播（每完成一步一次），工作台会并发重拉目录树。
// 没有请求序号时，先发的旧响应晚到会覆盖新树——用户看到"刚建的接口又没了"。
console.log('\n== 目录树重拉有请求序号（旧响应不覆盖新树） ==')
const tree = stripComments(read('../src/components/workbench/DirectoryTree.vue'))
const reloadBody = bodyOf(tree, 'async function reload()')
yes(reloadBody.length > 0 && /const sequence = \+\+reloadSequence/.test(reloadBody),
  'reload 自增请求序号')
eq(countOf(reloadBody, 'if (sequence !== reloadSequence) return'), 1,
  '旧响应在写 treeData 前被丢弃（恰好一处）')
yes(reloadBody.indexOf('if (sequence !== reloadSequence) return') < reloadBody.indexOf('treeData.value ='),
  '序号检查在 treeData 赋值之前')
yes(/if \(sequence === reloadSequence\) loading\.value = false/.test(reloadBody),
  'loading 只由最新请求收尾')

// ---------------------------------------------------------------------------
// Task 10 接线：TaskStepCard 按可见步骤逐条派生资源事件。
// ---------------------------------------------------------------------------
console.log('\n== 接线：TaskStepCard 逐条广播资源事件（bank_op + example）==')
const taskCard = stripComments(read('../src/components/assistant/TaskStepCard.vue'))
yes(/import \{ appliedDetailForStep \} from '@\/utils\/assistantApplied'/.test(taskCard),
  'TaskStepCard 引入单一派生入口 appliedDetailForStep')
eq(countOf(taskCard, 'bankOpAppliedDetail('), 0,
  '组件不直接调用 bankOpAppliedDetail（银行与模板共用派生入口）')
const applyTaskBody = bodyOf(taskCard, 'async function applyTask(')
yes(applyTaskBody.length > 0, '（前提）applyTask 函数体取到')
const resourceDeriveBlocks = ifBlocks(applyTaskBody)
  .filter((block) => block.body.includes('appliedDetailForStep('))
eq(resourceDeriveBlocks.length, 1, 'appliedDetailForStep 只在且只在一个 if 块里')
eq(resourceDeriveBlocks[0]?.cond, 'shouldNotifyTaskProgress(diff, next.steps)',
  '资源事件派生在 shouldNotifyTaskProgress 门内')
const visibleKeysAt = applyTaskBody.indexOf('visibleCompletedStepKeys(diff, next.steps)')
const resourceDeriveAt = applyTaskBody.indexOf('appliedDetailForStep(')
yes(visibleKeysAt >= 0 && resourceDeriveAt > visibleKeysAt,
  '按 visibleCompletedStepKeys 的可见步骤派生（prefill 已被剔除）')
eq(countOf(applyTaskBody, 'emitAssistantApplied(detail)'), 1,
  '每个可见步骤逐条广播（恰一处循环调用）')
yes(/visibleSteps\.length > appliedDetails\.length[\s\S]{0,80}diff\.enteredFailed/.test(applyTaskBody),
  '旧形态仅在「还有非 bank_op 可见步骤」或「可见步骤为 0 且失败」时补发')
const prefillLoopSlice = applyTaskBody.slice(
  applyTaskBody.indexOf('const prefill = stepPrefill(step)'),
  applyTaskBody.indexOf("emit('task-updated', next)"),
)
yes(prefillLoopSlice.length > 0 && !prefillLoopSlice.includes('emitAssistantApplied'),
  'prefill 消费循环里不广播（不得在 prefill 循环里发事件）')

// ---------------------------------------------------------------------------
// Task 10 接线：WorkbenchView 对 bank_op 事件提前 return，不重拉目录树。
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// 2026-11-24：数据银行变量事件 → 抽屉只刷新两个变量列表。
// ---------------------------------------------------------------------------
console.log('\n== 2026-11-24：数据银行变量事件刷新两个变量列表 ==')
const drawer = stripComments(read('../src/components/workbench/DataBankDrawer.vue'))
yes(/shouldReloadBankVariables/.test(drawer), '抽屉引入变量事件判据')
const drawerHandler = bodyOf(drawer, 'function handleAssistantApplied(')
yes(drawerHandler.length > 0, 'handleAssistantApplied 函数体取到')
const varBranch = ifBlocks(drawerHandler).filter((b) => b.body.includes('scheduleVarsReload()'))
eq(varBranch.length, 1, '变量分支在且只在一个 if 块里')
yes(/shouldReloadBankVariables\(detail, props\.projectId\)/.test(varBranch[0]?.cond ?? ''),
  '按项目 + 变量类别过滤')
yes(/if \(props\.visible\) scheduleVarsReload\(\)/.test(varBranch[0]?.body ?? ''),
  '抽屉隐藏时不刷新（下次打开重拉）')
yes(drawerHandler.indexOf('shouldReloadBankVariables') < drawerHandler.indexOf('shouldReloadBankOps'),
  '变量分支必须先于 bank_op 判据（放到它后面会让变量事件全部不可达）')
const scheduler = bodyOf(drawer, 'function scheduleVarsReload(')
yes(scheduler.length > 0, 'scheduleVarsReload 取到')
yes(/const epoch = varsEpoch/.test(scheduler)
  && /epoch !== varsEpoch \|\| !props\.visible \|\| props\.projectId !== pid/.test(scheduler)
  && /const runEpoch = \+\+varsEpoch/.test(scheduler),
  '微任务使用独立 varsEpoch 并同时复检代际号、可见性与项目（审计 F2）')
yes(/reloadVariablesAfterAssistant\(pid, runEpoch\)/.test(scheduler), '刷新动作走单一入口且透传 pid/epoch')
yes(!/activeTab\.value = 'operations'/.test(scheduler), '变量刷新不切到操作页签')
const resetAppliedBody = bodyOf(drawer, 'function resetAppliedState(')
yes(/varsReloadScheduled = false/.test(resetAppliedBody)
  && /varsEpoch \+= 1/.test(resetAppliedBody)
  && /apiOptionsEpoch \+= 1/.test(resetAppliedBody),
  '重置时清理批处理标记并递增独立通道 epoch（审计 F2）')
const varsReloadBody = bodyOf(drawer, 'async function reloadVariablesAfterAssistant(')
yes(varsReloadBody.length > 0, 'reloadVariablesAfterAssistant 取到')
yes(/await loadVariables\(\)/.test(varsReloadBody) && /await loadInterfaceVars\(\)/.test(varsReloadBody),
  '同时刷新全局与接口变量两个列表')
yes(countOf(varsReloadBody, 'epoch !== varsEpoch || !props.visible || props.projectId !== projectId') >= 3,
  'reloadVariablesAfterAssistant 每次 await 后复检 varsEpoch/visible/projectId（审计 F2）')
yes(/variables\.value\.length === 0 && varTotal\.value > 0\)[\s\S]{0,60}await loadVariables\(\)/.test(varsReloadBody),
  '末页删空/页码夹逼后补拉全局变量（否则空表但 total>0）')
yes(/ifaceApiFilter\.value && interfaceVars\.value\.length === 0 && ifaceTotal\.value > 0/.test(varsReloadBody),
  '接口变量同样补拉')
yes(/if \(batch\.some\(\(item\) => item\.action !== 'delete'\)\) activeTab\.value = 'operations'/.test(drawer),
  '纯 delete 批次不把用户从变量页拽到操作页')
yes(!/appliedEpoch/.test(scheduler)
  && !/appliedEpoch/.test(bodyOf(drawer, 'function scheduleBankApiOptionsReload('))
  && !/appliedEpoch/.test(bodyOf(drawer, 'async function reloadBankApiOptionsAfterAssistant(')),
  'ops 通道 flushAppliedBatch 与 vars/apiOptions 通道 epoch 完全隔离（审计 F2）')

// ---------------------------------------------------------------------------
// 2026-11-24（审计 P1/P2）：AI 写银行后，页面自己的派生数据也要失效——
// 操作名册（步骤标签）与变量补全名册；抽屉关着时它的 @changed 不会发。
// ---------------------------------------------------------------------------
console.log('\n== 2026-11-24：AI 写银行后操作名册/变量补全失效 ==')
const editorSrc = stripComments(read('../src/components/workbench/ExampleEditor.vue'))
yes(/import \{[^}]*onAssistantApplied[^}]*\} from '@\/utils\/assistantApplied'/.test(editorSrc),
  '示例编辑器引入全局事件订阅')
yes(/shouldReloadBankOps\(detail, pid\)[\s\S]{0,140}loadBankOps\(\)/.test(editorSrc),
  'bank_op 事件重拉操作名册（步骤标签不再显示「已删除」/旧名）')
const editorVarsTask = bodyOf(editorSrc, "queueEditorTask('vars'")
yes(/shouldReloadBankVariables\(detail, pid\)[\s\S]{0,260}refreshBankVars/.test(editorSrc)
  && /invalidateBankVars\(pid\)/.test(editorVarsTask)
  && editorVarsTask.indexOf('invalidateBankVars(pid)') < editorVarsTask.indexOf('refreshBankVars'),
  '变量事件先清共享缓存 invalidateBankVars(pid) 再重拉补全（覆盖懒加载/二进制页签及 VarInput，审计 F3）')
yes(/onBeforeUnmount\(\(\) => \{\s*stopAssistantApplied\?\.\(\)/.test(editorSrc),
  '示例编辑器卸载时取消订阅')
const varsPageSrc = stripComments(read('../src/views/ProjectVarsView.vue'))
yes(/onAssistantApplied\(\(detail\) => \{[\s\S]{0,400}shouldReloadBankVariables\(detail, projectId\.value\)/.test(varsPageSrc),
  '全局变量页订阅变量事件并按项目过滤')
yes(/invalidateBankVars\(\)[\s\S]{0,120}void reload\(page\.value\)/.test(varsPageSrc),
  '变量事件后失效补全名册并重拉当前页')
yes(/onBeforeUnmount\(\(\) => \{\s*stopAssistantApplied\?\.\(\)/.test(varsPageSrc),
  '全局变量页卸载时取消订阅')

// ---------------------------------------------------------------------------
// 2026-11-24：API 级前后置步骤事件 → 只更新 form.pre_steps/post_steps。
// 示例级 pre_steps 走 example 事件（上面的 exampleAppliedDetail 测试覆盖）。
// ---------------------------------------------------------------------------
console.log('\n== 2026-11-24：API 级前后置步骤刷新 ==')
yes(/detail\.resource_kind === 'api_steps'/.test(refreshBody),
  '事件入口按 resource_kind=api_steps 分流')
yes(refreshBody.indexOf("detail.resource_kind === 'api_steps'") < refreshBody.indexOf('detail.example_id == null'),
  'api_steps 分流在 example_id 首行返回之前')
const apiStepsBody = bodyOf(view, 'async function refreshApiStepsAfterAssistantApply(')
yes(apiStepsBody.length > 0, 'refreshApiStepsAfterAssistantApply 取到')
yes(/detail\.api_id == null \|\| detail\.api_id !== apiId\.value/.test(apiStepsBody),
  '只处理当前接口')
yes(countOf(apiStepsBody, 'hasBasicChanges()') >= 2,
  'await 前后都复查未保存修改（不覆盖用户草稿）')
yes(/ElMessage\.warning\(t\('apiDetail\.assistantAppliedStepsDirty'\)\)/.test(apiStepsBody)
  && /ElMessage\.warning\(t\('apiDetail\.assistantAppliedApiDirty'\)\)/.test(apiStepsBody),
  '脏草稿给出专用的前后置/接口元信息提示')
yes(/const seq = \+\+apiStepsRefreshSeq/.test(apiStepsBody), '有自己的请求序号')
yes(/if \(apiDetailUnmounted \|\| seq !== apiStepsRefreshSeq \|\| detail\.api_id !== apiId\.value\) return/.test(apiStepsBody),
  'await 后按卸载、序号 + 接口三重复检（审计 F8）')
yes(/applyApiToForm\(api as ApiItem\)/.test(apiStepsBody),
  '刷新复用 API→表单单一映射（含元数据 + 前后置步骤）')
yes(!/Object\.assign\(form/.test(apiStepsBody) && !/examples\.value\s*=/.test(apiStepsBody),
  '刷新函数不直接拼字段、不碰示例列表')
const mappingBody = bodyOf(view, 'function applyApiToForm(')
yes(mappingBody.length > 0, 'applyApiToForm 取到')
yes(/pre_steps: normalizeApiSteps\(api\.pre_steps\)/.test(mappingBody)
  && /post_steps: normalizeApiSteps\(api\.post_steps\)/.test(mappingBody),
  '映射包含前后置步骤')
yes(/name: api\.name \|\| ''/.test(mappingBody) && /path: api\.path/.test(mappingBody),
  '映射包含 api.update 可能改的元数据（否则旧元数据会被标记为已保存）')
eq(countOf(view, 'applyApiToForm(api as ApiItem)'), 2,
  'load 与 AI 刷新共用同一映射')
const firstDirty = apiStepsBody.indexOf('hasBasicChanges()')
const getApiAt = apiStepsBody.indexOf('await getApi')
const secondDirty = apiStepsBody.indexOf('hasBasicChanges()', firstDirty + 1)
yes(getApiAt >= 0 && secondDirty > getApiAt,
  '第二次脏检查在 await getApi 之后（审计 P2：移到 await 前会覆盖草稿）')
yes(/if \(apiDetailUnmounted \|\| loading\.value\) return/.test(apiStepsBody),
  '页面卸载或 load 期间跳过刷新（避免旧响应覆盖新值，审计 F8）')
const applyAt = apiStepsBody.indexOf('applyApiToForm(')
const baselineAt = apiStepsBody.indexOf('savedBasicSnapshot = JSON.stringify(form)')
const matchSyncAt = apiStepsBody.indexOf("prevMatchType.value = api.match_type || 'exact'")
yes(applyAt >= 0 && baselineAt > applyAt && matchSyncAt > baselineAt,
  '先写回表单再同步干净基线与 prevMatchType（审计 A6）')

console.log('\n== 接线：WorkbenchView 过滤 bank_op 事件 ==')
const workbenchListener = bodyOf(workbench, 'const stopAssistantApplied = onAssistantApplied(')
yes(workbenchListener.length > 0, '（前提）工作台订阅回调取到')
yes(/if \(!shouldReloadWorkbenchTree\(detail\)\) return/.test(workbenchListener),
  'bank_op 事件提前 return（不重拉接口目录树）')
const treeFilterAt = workbenchListener.indexOf('shouldReloadWorkbenchTree')
const treeReloadAt = workbenchListener.indexOf('treeRef.value?.reload()')
yes(treeFilterAt >= 0 && treeReloadAt > treeFilterAt,
  '过滤在 treeRef.reload 之前（否则白拉一次再返回）')

console.log('\n== 2026-11-24：全量覆盖接线守卫（API/目录/项目/资产/日志/C8）==')
// 1) ApiDetailView：api.update / api.delete / directory.delete / project.delete / request_log / 离开绕过
yes(/detail\.resource_kind === 'api' && detail\.action === 'update'/.test(refreshBody),
  'ApiDetailView：api.update 走 refreshApiStepsAfterAssistantApply 整表刷新')
yes(refreshBody.indexOf("detail.resource_kind === 'api' && detail.action === 'update'") < refreshBody.indexOf('detail.example_id == null'),
  'ApiDetailView：api.update 分流在 example_id 首行返回之前')
const projDelBlock = ifBlocks(refreshBody).find((b) => b.cond.includes('isProjectDeletedEvent('))
yes(Boolean(projDelBlock && projDelBlock.body.includes('bypassDirtyLeaveGuard = true')),
  'ApiDetailView：project.delete 同步置 bypassDirtyLeaveGuard（防被脏提示卡在已删项目，审计 A10）')
const apiDelBlock = ifBlocks(refreshBody).find((b) => b.cond.includes('isApiDeletedEvent('))
yes(Boolean(apiDelBlock && apiDelBlock.body.includes("leaveDeletedApi('apiDetail.assistantDeletedApi')")),
  'ApiDetailView：api.delete 调用 leaveDeletedApi 安全退回工作台')
const dirDelBlock = ifBlocks(refreshBody).find((b) => b.cond.includes("detail.resource_kind === 'directory' && detail.action === 'delete'"))
yes(Boolean(
  dirDelBlock
  && /await getApi\(targetApiId, \{ silent: true \}\)/.test(dirDelBlock.body)
  && /err\?\.response\?\.status === 404/.test(dirDelBlock.body)
  && /leaveDeletedApi\('apiDetail\.assistantDeletedApi'\)/.test(dirDelBlock.body),
), 'ApiDetailView：directory.delete 探查当前接口且仅 404 时离开（审计 A9）')
const reqLogBlock = ifBlocks(refreshBody).find((b) => b.cond.includes("detail.resource_kind === 'request_log'"))
yes(Boolean(reqLogBlock && /loadExampleHits\(\)/.test(reqLogBlock.body)),
  'ApiDetailView：api.try_send 刷新示例命中数')
const leaveBody = bodyOf(view, 'onBeforeRouteLeave(')
const updateRouteBody = bodyOf(view, 'onBeforeRouteUpdate(')
const leaveBypass = ifBlocks(leaveBody).find((b) => b.cond === 'bypassDirtyLeaveGuard')
const updateBypass = ifBlocks(updateRouteBody).find((b) => b.cond === 'bypassDirtyLeaveGuard')
const sameApiAt = updateRouteBody.indexOf('to.params.apiId === from.params.apiId')
const updateBypassAt = updateRouteBody.indexOf('if (bypassDirtyLeaveGuard)')
yes(Boolean(leaveBypass && /bypassDirtyLeaveGuard = false\s+next\(true\)\s+return/.test(leaveBypass.body)),
  'ApiDetailView：onBeforeRouteLeave 在 bypassDirtyLeaveGuard 时重置并放行')
yes(Boolean(updateBypass && /bypassDirtyLeaveGuard = false\s+next\(true\)\s+return/.test(updateBypass.body))
  && sameApiAt >= 0 && updateBypassAt > sameApiAt,
  'ApiDetailView：onBeforeRouteUpdate 先放行同 apiId 切换，再在 bypassDirtyLeaveGuard 时重置并放行（审计 F8）')
yes(/\.then\(\(failure\) => \{\s*if \(failure\) bypassDirtyLeaveGuard = false\s*\}\)/.test(bodyOf(view, 'function leaveDeletedApi(')),
  'ApiDetailView：leaveDeletedApi 处理 Router NavigationFailure 时还原 bypassDirtyLeaveGuard（审计 F8）')

// 2) projectLoader & railRuntime 缓存作废导出
const loaderSrc = stripComments(read('../src/utils/projectLoader.ts'))
const invBody = bodyOf(loaderSrc, 'export function invalidateProjectCache(id: number): void')
const sharedBody = loaderSrc.slice(loaderSrc.indexOf('export function loadProjectShared('))
yes(/done\.delete\(id\)/.test(invBody)
  && /inflight\.delete\(id\)/.test(invBody)
  && /invEpoch\.set\(id/.test(invBody)
  && /const invAtCall = invEpoch\.get\(id\) \?\? 0/.test(sharedBody)
  && /epochAtCall === navEpoch && \(invEpoch\.get\(id\) \?\? 0\) === invAtCall/.test(sharedBody),
  'projectLoader 导出 invalidateProjectCache 清空 done/inflight 并用 invEpoch 阻断失效前在途响应回写（审计 A11/F5）')
const railSrc = stripComments(read('../src/utils/railRuntime.ts'))
yes(/export function clearRailProjectCache\(id: number\): void[\s\S]{0,120}projectCache\?\.id === id\) projectCache = null/.test(railSrc),
  'railRuntime 导出 clearRailProjectCache 清空侧栏项目展示快照（审计 A11）')

// 3) AppShell：project.update 强刷与 project.delete 清缓存 + 微任务导航
const appShell = stripComments(read('../src/components/AppShell.vue'))
const appShellMountStart = appShell.indexOf('onMounted(', appShell.indexOf('let projectRefreshSeq'))
const appShellMount = appShellMountStart >= 0 ? bodyOf(appShell.slice(appShellMountStart), 'onMounted(') : ''
const appShellUnmountStart = appShell.lastIndexOf('onUnmounted(')
const appShellUnmount = appShellUnmountStart >= 0 ? bodyOf(appShell.slice(appShellUnmountStart), 'onUnmounted(') : ''
yes(/onAssistantApplied\(\(detail\) =>/.test(appShellMount)
  && /invalidateBankVars\(detail\.project_id\)/.test(appShellMount)
  && /appShellUnmounted = true/.test(appShellUnmount)
  && /projectRefreshSeq \+= 1/.test(appShellUnmount)
  && /stopAssistantApplied\?\.\(\)/.test(appShellUnmount),
  'AppShell 挂载时订阅（含 bank_variable 全局失效），卸载时置态、递增序号且取消订阅（审计 F6/R2-2）')
yes(/invalidateProjectCache\(delId\)[\s\S]{0,80}clearRailProjectCache\(delId\)[\s\S]{0,80}clearRailRoleCache\(delId\)[\s\S]{0,80}clearSelection\(delId\)/.test(appShell),
  'AppShell project.delete 清掉全部项目级缓存与记忆')
yes(/queueMicrotask\(\(\) => \{[\s\S]{0,120}router\.replace\(\{ name: 'projects' \}\)/.test(appShell),
  'AppShell project.delete 推迟到微任务再跳 /projects（让 ApiDetailView 先置 bypassDirtyLeaveGuard，审计 A10）')
yes(/shouldRefreshProjectDetail\(detail, targetId\)[\s\S]{0,200}invalidateProjectCache\(targetId\)[\s\S]{0,120}loadProjectShared\(targetId, \{ force: true \}\)/.test(appShell),
  'AppShell project.update 作废共享缓存并强刷侧栏项目卡')

// 4) WorkbenchView：project.update 使用独立 projectRefreshSeq + 目录树微任务合并
const wbProjRefreshBlock = ifBlocks(workbenchListener).find((b) => b.cond.includes('shouldRefreshProjectDetail('))
yes(Boolean(wbProjRefreshBlock
  && /const seq = \+\+projectRefreshSeq/.test(wbProjRefreshBlock.body)
  && !/projectLoadSeq/.test(wbProjRefreshBlock.body)
  && /invalidateProjectCache\(pid\)/.test(wbProjRefreshBlock.body)
  && /loadProjectShared\(pid, \{ force: true \}\)/.test(wbProjRefreshBlock.body)
  && /workbenchUnmounted \|\| seq !== projectRefreshSeq \|\| projectId\.value !== pid/.test(wbProjRefreshBlock.body)),
  'WorkbenchView project.update 使用独立 projectRefreshSeq，不打断 membersLoaded（审计 F1）')
yes(/projectRefreshSeq \+= 1/.test(bodyOf(workbench, 'async function loadProjectAndMembers('))
  && /treeReloadQueued = true/.test(workbenchListener)
  && /queueMicrotask\(\(\) => \{[\s\S]{0,120}workbenchUnmounted \|\| projectId\.value !== pid[\s\S]{0,80}treeRef\.value\?\.reload\(\)/.test(workbenchListener),
  'WorkbenchView 切项目失效刷新并用微任务合并目录树 reload（审计 F1/F9）')
yes(workbenchListener.indexOf('shouldRefreshProjectDetail') < workbenchListener.indexOf('shouldReloadWorkbenchTree'),
  'WorkbenchView 先处理项目更新再过滤目录树')

// 5) ProjectSettingsView：project.update 事件挂载 + 双重脏检查（第 2 次在 await 后）+ seq/unmounted
const projSettings = stripComments(read('../src/views/ProjectSettingsView.vue'))
const projMount = bodyOf(projSettings, 'onMounted(async () =>')
const projUnmount = bodyOf(projSettings, 'onBeforeUnmount(() =>')
const projRefreshBody = bodyOf(projSettings, 'async function refreshProjectAfterAssistantApply(')
yes(projRefreshBody.length > 0 && /onAssistantApplied\(\(detail\) => \{\s*void refreshProjectAfterAssistantApply\(detail\)/.test(projMount),
  'ProjectSettingsView 订阅入口确实调用 refreshProjectAfterAssistantApply（审计 F6）')
const psLoadAt = projRefreshBody.indexOf('await loadProjectShared(')
const psFirstDirty = projRefreshBody.indexOf('hasProjectDraft()')
const psSecondDirty = projRefreshBody.indexOf('hasProjectDraft()', psFirstDirty + 1)
yes(/shouldRefreshProjectDetail\(detail, pid\)/.test(projRefreshBody)
  && /loading\.value \|\| saving\.value/.test(projRefreshBody)
  && psLoadAt >= 0 && psFirstDirty >= 0 && psFirstDirty < psLoadAt && psSecondDirty > psLoadAt
  && /projectSettingsUnmounted \|\| seq !== projectRefreshSeq \|\| projectId\.value !== pid/.test(projRefreshBody)
  && /invalidateProjectCache\(pid\)/.test(projRefreshBody)
  && /projects\.settings\.assistantAppliedDirty/.test(projRefreshBody),
  'ProjectSettingsView：project.update await 前后双重草稿复检 + 卸载/序号守卫（审计 F6）')
yes(/projectSettingsUnmounted = true/.test(projUnmount) && /projectRefreshSeq \+= 1/.test(projUnmount) && /stopAssistantApplied\?\.\(\)/.test(projUnmount),
  'ProjectSettingsView 卸载时置态、作废序号并取消订阅（审计 F6）')

// 6) ProjectListView：事件合并 + projectsLoadSeq + unmount 守卫
const projList = stripComments(read('../src/views/ProjectListView.vue'))
const projListMount = bodyOf(projList, 'onMounted(async () =>')
const projListUnmount = bodyOf(projList, 'onBeforeUnmount(() =>')
const projListLoad = bodyOf(projList, 'async function loadProjects()')
yes(/onAssistantApplied\(\(detail\) => \{[\s\S]{0,120}shouldReloadProjectList\(detail\)[\s\S]{0,80}scheduleProjectListReload\(\)/.test(projListMount)
  && /const seq = \+\+projectsLoadSeq/.test(projListLoad)
  && countOf(projListLoad, 'if (projectListUnmounted || seq !== projectsLoadSeq) return') >= 2
  && /if \(seq === projectsLoadSeq\) loading\.value = false/.test(projListLoad),
  'ProjectListView 订阅 project 事件、微任务合并并按 projectsLoadSeq + 卸载态防并发错乱（审计 F4）')
yes(/projectListUnmounted = true/.test(projListUnmount)
  && /projectsLoadSeq \+= 1/.test(projListUnmount)
  && /stopAssistantApplied\?\.\(\)/.test(projListUnmount),
  'ProjectListView 卸载时置态、递增 projectsLoadSeq 并取消订阅（审计 F4/F6）')

// 7) AssetLibraryView / AssetPicker / ExampleEditor / VarInput / VarTextArea / tplCompletionProvider
const assetLib = stripComments(read('../src/views/AssetLibraryView.vue'))
const assetMount = bodyOf(assetLib, 'onMounted(() =>')
const assetUnmount = bodyOf(assetLib, 'onBeforeUnmount(() =>')
const assetReload = bodyOf(assetLib, 'async function reload(')
const assetMicro = bodyOf(assetMount, 'queueMicrotask(() =>')
yes(/shouldReloadAssets\(detail, projectId\.value\)/.test(assetMount)
  && /editDialog\.value[\s\S]{0,140}detail\.resource_id === editRow\.value\.id[\s\S]{0,160}assetsWarnOpenEdit = true/.test(assetMount)
  && /assets\.assistantEditedOpenRow/.test(assetMicro)
  && /if \(epoch !== assetsEpoch \|\| projectId\.value !== pid\) return/.test(assetMicro)
  && /void reload\(page\.value\)/.test(assetMicro)
  && /const seq = \+\+assetsLoadSeq/.test(assetReload)
  && countOf(assetReload, 'if (epoch !== assetsEpoch || seq !== assetsLoadSeq || projectId.value !== pid) return') >= 2
  && /if \(seq === assetsLoadSeq\) loading\.value = false/.test(assetReload),
  'AssetLibraryView：订阅 asset 事件、微任务内去重告警与刷新，并带 assetsEpoch/assetsLoadSeq 防并发错乱（审计 F4/F9）')
yes(/assetsEpoch \+= 1/.test(assetUnmount) && /assetsLoadSeq \+= 1/.test(assetUnmount) && /stopAssistantApplied\?\.\(\)/.test(assetUnmount),
  'AssetLibraryView 卸载时递增 assetsEpoch/assetsLoadSeq 并取消订阅（审计 F4/F6）')
const pickerSrc = stripComments(read('../src/components/workbench/AssetPicker.vue'))
const pickerMount = bodyOf(pickerSrc, 'onMounted(() =>')
const pickerUnmount = bodyOf(pickerSrc, 'onBeforeUnmount(() =>')
yes(/shouldReloadAssets\(detail, props\.projectId\)/.test(pickerMount)
  && /!visible\.value \|\| pickerReloadQueued/.test(pickerMount)
  && /queueMicrotask\([\s\S]{0,180}void load\(page\.value\)/.test(pickerMount)
  && /data\.items\.length === 0 && target > 1/.test(pickerSrc)
  && /stopAssistantApplied\?\.\(\)/.test(pickerUnmount),
  'AssetPicker：打开态微任务合并刷新 + 末页删空退页（审计 F6）')
const editorListener = bodyOf(editorSrc, 'stopAssistantApplied = onAssistantApplied(')
const editorAssetBlock = ifBlocks(editorListener).find((b) => b.cond === 'shouldReloadAssets(detail, pid)')
yes(/queueEditorTask\(/.test(editorSrc)
  && Boolean(editorAssetBlock
    && /queueEditorTask\('asset'/.test(editorAssetBlock.body)
    && /loadReferencedAsset\(\)/.test(editorAssetBlock.body)),
  'ExampleEditor：银行/变量/资源订阅微任务合并，asset 变更重拉 referencedAsset（审计 A8/A12）')

// F3：bankVarNames + VarInput + VarTextArea + tplCompletionProvider 全链路缓存失效
const varInputSrc = stripComments(read('../src/components/workbench/VarInput.vue'))
const varTextAreaSrc = stripComments(read('../src/components/workbench/VarTextArea.vue'))
const tplProvSrc = stripComments(read('../src/utils/tplCompletionProvider.ts'))
yes(/onBankVarsInvalidated/.test(varInputSrc) && /cachedGlobalNames\.value = \[\]/.test(bodyOf(varInputSrc, 'onBankVarsInvalidated('))
  && /seq !== plainRosterSeq/.test(varInputSrc)
  && /onBankVarsInvalidated/.test(varTextAreaSrc) && /cachedGlobalNames\.value = \[\]/.test(bodyOf(varTextAreaSrc, 'onBankVarsInvalidated('))
  && /seq !== rosterSeq/.test(varTextAreaSrc)
  && /onBankVarsInvalidated/.test(tplProvSrc) && /bankVarsStale = true/.test(tplProvSrc) && /bankVarsStale \|\| getCachedBankVars\(pid\) === null/.test(tplProvSrc),
  'VarInput / VarTextArea / tplCompletionProvider 订阅 onBankVarsInvalidated 且带 rosterSeq 防晚到响应回填（审计 F3/R2-2）')

// 8) ProjectVarsView：微任务合并 + varsEpoch + pid + varsLoadSeq（审计 F4/F6）
const varsMount = bodyOf(varsPageSrc, 'onMounted(() =>')
const varsUnmount = bodyOf(varsPageSrc, 'onBeforeUnmount(() =>')
const varsMicro = bodyOf(varsMount, 'queueMicrotask(() =>')
const varsReload = bodyOf(varsPageSrc, 'async function reload(')
yes(/const epoch = varsEpoch/.test(varsMount)
  && /const pid = projectId\.value/.test(varsMount)
  && /if \(epoch !== varsEpoch \|\| projectId\.value !== pid\) return/.test(varsMicro)
  && /invalidateBankVars\(\)[\s\S]{0,60}void reload\(page\.value\)/.test(varsMicro)
  && /const seq = \+\+varsLoadSeq/.test(varsReload)
  && countOf(varsReload, 'if (epoch !== varsEpoch || seq !== varsLoadSeq || projectId.value !== pid) return') >= 2
  && /if \(seq === varsLoadSeq\) loading\.value = false/.test(varsReload)
  && /varsEpoch \+= 1/.test(varsUnmount)
  && /varsLoadSeq \+= 1/.test(varsUnmount),
  'ProjectVarsView：微任务合并带 varsEpoch/pid 复检，reload 带 varsLoadSeq，卸载递增（审计 A7/F4/F6）')
yes(/shouldRefreshBankApiOptions\(detail, props\.projectId\)/.test(drawerHandler)
  && /scheduleBankApiOptionsReload\(detail\)/.test(drawerHandler)
  && /deletedResourceIds\(detail\)/.test(drawer)
  && /loadInterfaceVars\(\)/.test(bodyOf(drawer, 'async function reloadBankApiOptionsAfterAssistant(')),
  'DataBankDrawer：api/目录删除刷新接口下拉并清理已删接口变量筛选（审计 A9）')

// 9) LogListView / LogStatsView（滑动窗口 + 卸载递增 seq）
const logList = stripComments(read('../src/views/LogListView.vue'))
const logListMount = bodyOf(logList, 'onMounted(() =>')
const logListUnmount = bodyOf(logList, 'onBeforeUnmount(() =>')
yes(/shouldReloadRequestLogs\(detail, projectId\.value\)/.test(logListMount)
  && /queueMicrotask\([\s\S]{0,140}void load\(\)/.test(logListMount)
  && /logsEpoch \+= 1/.test(logListUnmount)
  && /stopAssistantApplied\?\.\(\)/.test(logListUnmount),
  'LogListView：订阅 request_log 事件并微任务合并刷新（审计 F6）')
const logStats = stripComments(read('../src/views/LogStatsView.vue'))
const logStatsMount = bodyOf(logStats, 'onMounted(() =>')
const logStatsUnmount = bodyOf(logStats, 'onBeforeUnmount(() =>')
yes(/trailingWindowMs/.test(logStats)
  && /@change="onRangeChange"/.test(read('../src/views/LogStatsView.vue'))
  && /shouldReloadRequestLogs\(detail, projectId\)/.test(logStatsMount)
  && /trailingWindowMs\.value != null/.test(logStatsMount)
  && /statsLoadSeq \+= 1/.test(logStatsUnmount)
  && /stopAssistantApplied\?\.\(\)/.test(logStatsUnmount),
  'LogStatsView：滑动窗口前推、历史区间固定、卸载递增 statsLoadSeq 并取消订阅（审计 F6/F9）')

// 10) C8 applySqlCard create 携带 bank_op 资源字段
yes(/resource_kind:\s*'bank_op'/.test(sqlBody)
  && /resource_id:\s*res\.operation_id \?\? null/.test(sqlBody)
  && /action:\s*'create'/.test(sqlBody),
  'applySqlCard create 事件附带 bank_op/resource_id（保留 example_id 与既有 gate）')

// 11) bankVarNames 运行时行为测试（F3：onBankVarsInvalidated 与在途 cacheEpoch 阻断回写）
console.log('\n== 运行时单测：bankVarNames 失效广播与在途竞态阻断（审计 F3） ==')
{
  invalidateBankVars()
  const events: Array<number | undefined> = []
  const stopListen = onBankVarsInvalidated((pid) => events.push(pid))
  let releaseInflight!: (v: { global: { name: string }[]; interface: { name: string }[] }) => void
  setBankVarFetcher(() => new Promise((resolve) => {
    releaseInflight = resolve
  }))
  const pendingLoad = loadBankVarNames(12, 34)
  invalidateBankVars(12)
  releaseInflight({ global: [{ name: 'stale_g' }], interface: [{ name: 'stale_i' }] })
  await pendingLoad
  eq(events, [12], 'invalidateBankVars(12) 通知订阅方')
  eq(getCachedBankVars(12), null, '失效前发起的在途响应落地后不得回写污染缓存（cacheEpoch）')
  stopListen()
  invalidateBankVars(12)
  eq(events.length, 1, '取消订阅后不再收到失效广播')
  setBankVarFetcher(null)
  invalidateBankVars()
}

console.log(`\n${fails === 0 ? '全部通过' : `${fails} 条失败`}（${pass} 条通过）`)
process.exit(fails === 0 ? 0 : 1)
