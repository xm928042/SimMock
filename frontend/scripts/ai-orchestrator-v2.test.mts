/**
 * 多阶段 V2 编排器前端契约守卫（2026-11-23）：
 * 1. planV2Task 支持 onProgress 走 /v2/plan/stream SSE 阶段进度；
 * 2. awaiting_outline 大纲确认卡受 allowed_actions（outline_confirm / outline_revise）约束；
 * 3. awaiting_checkpoint 人工接力卡受 allowed_actions（checkpoint_continue / checkpoint_skip）约束，
 *    并提供数据银行/资源库直达路由；
 * 4. taskFocus / taskStatus 正确覆盖 awaiting_outline、awaiting_checkpoint、waiting_manual、skipped；
 * 5. 双语 locale 键与视觉语义完整对齐。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { ACTIVE_TASK_STATUSES, focusStepOf, mergeTaskSnapshot, taskFocusKind } from '../src/components/assistant/taskFocus.ts'
import { statusVisual } from '../src/components/assistant/taskStatus.ts'
import { bodyOf, ifBlocks, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

const apiV2 = read('src/api/aiAssistantV2.ts')
const dock = read('src/components/assistant/AiAssistantDock.vue')
const card = read('src/components/assistant/TaskStepCard.vue')
const personalSettings = read('src/components/assistant/PersonalAiSettingsContent.vue')
const systemSettings = read('src/views/SystemSettingsView.vue')
const viteCfg = read('vite.config.ts')

console.log('\n== SSE 规划进度与大纲/检查点 API ==')
yes(/\/api\/v1\/ai\/assistant\/v2\/plan\/stream/.test(apiV2), 'aiAssistantV2 接入 /v2/plan/stream')
yes(/outline\/confirm\/stream/.test(apiV2), 'aiAssistantV2 接入 /outline/confirm/stream')
yes(/outline\/revise\/stream/.test(apiV2), 'aiAssistantV2 接入 /outline/revise/stream')
yes(/export const AI_TASK_TIMEOUT_MS = 660_000/.test(apiV2), 'AI_TASK_TIMEOUT_MS 设为 660s（严格大于后端 600s 上限）')
yes(/export async function confirmV2Outline\(/.test(apiV2), '导出 confirmV2Outline')
yes(/export async function reviseV2Outline\(/.test(apiV2), '导出 reviseV2Outline')
yes(/export async function continueV2Checkpoint\(/.test(apiV2), '导出 continueV2Checkpoint')
yes(/export async function skipV2Checkpoint\(/.test(apiV2), '导出 skipV2Checkpoint')
yes(/onProgress:\s*\(ev\)\s*=>/.test(dock) && /pending\.loadingText = ev\.message/.test(dock),
  'AiAssistantDock 消费规划期 SSE onProgress 实时更新 loadingText')
yes(/:max="600"/.test(personalSettings) && /:max="600"/.test(systemSettings),
  '个人与系统 AI 配置超时上限均为 600s')
yes(/proxyTimeout:\s*660_000/.test(viteCfg) && /timeout:\s*660_000/.test(viteCfg),
  'vite dev /api 代理超时放宽至 660s')

console.log('\n== TaskStepCard 大纲二次确认与人工接力 UI ==')
yes(/task\.status === 'awaiting_outline' && task\.outline/.test(card), 'TaskStepCard 渲染 awaiting_outline 方案大纲卡')
yes(/canTask\('outline_confirm'\)/.test(card) && /emit\('outline-confirm'/.test(card),
  '确认大纲受 outline_confirm 约束并向 dock 派发 outline-confirm')
yes(/canTask\('outline_revise'\)/.test(card) && /emit\('outline-revise'/.test(card),
  '调整大纲受 outline_revise 约束并向 dock 派发 outline-revise')
yes(!/outlineConfirmSubmitting|outlineReviseSubmitting/.test(card),
  '大纲确认/调整按钮不再在原按钮内转圈（改由 dock 统一渲染蓝色重新生成气泡）')
yes(/v-show="outlineBusyTaskId !== m\.taskId"/.test(dock)
  && /<AssistantMessage[\s\S]{0,160}outlineBusyTaskId === m\.taskId && outlinePendingMessage/.test(dock)
  && /@outline-confirm="onOutlineConfirm"/.test(dock)
  && /@outline-revise="onOutlineRevise"/.test(dock)
  && /confirmV2Outline\(/.test(dock)
  && /reviseV2Outline\(/.test(dock),
  'AiAssistantDock 在确认/调整方案期间隐藏原卡并渲染与发送消息一致的蓝色进度气泡')
yes(/watch\(\(\) => props\.authoritativeTask/.test(card),
  'TaskStepCard 监听 authoritativeTask 直投快照（绕过 current 卡 initialTask 屏蔽）')
yes(/task\.status === 'awaiting_checkpoint' && activeCheckpointInfo/.test(card), 'TaskStepCard 渲染 awaiting_checkpoint 人工接力卡')
yes(/canTask\('checkpoint_continue'\)/.test(card) && /continueV2Checkpoint\(/.test(card), '继续检查点受 checkpoint_continue 约束')
yes(/canTask\('checkpoint_skip'\)/.test(card) && /skipV2Checkpoint\(/.test(card), '跳过检查点受 checkpoint_skip 约束')
const cleanDock = stripComments(dock)
const cleanCard = stripComments(card)
const cleanSettings = stripComments(read('src/views/ProjectSettingsView.vue'))
const openCpFn = bodyOf(cleanDock, 'function openCheckpointTarget(')
const dsBlock = ifBlocks(openCpFn).find((b) => b.cond.includes("actionKind === 'configure_datasource'"))
const applyTabFn = bodyOf(cleanSettings, 'function applyTabFromQuery(')
const activeTabWatch = bodyOf(cleanSettings, 'watch(activeTab,')
yes(/<TaskStepCard[\s\S]*?@checkpoint-nav="openCheckpointTarget"/.test(cleanDock)
  && /checkpoint-nav/.test(cleanCard)
  && /checkpointNavLabel\(activeCheckpointInfo\.actionKind\)/.test(cleanCard)
  && /openCheckpointTarget\(activeCheckpointInfo\.projectId, activeCheckpointInfo\.actionKind\)/.test(cleanCard),
'TaskStepCard 与 AiAssistantDock 接通 checkpoint-nav 检查点导航')
yes(Boolean(dsBlock
  && /name:\s*'project-settings'/.test(dsBlock.body)
  && /tab:\s*'datasources'/.test(dsBlock.body)
  && /\breturn\b/.test(dsBlock.body))
  && !/workbench-vars/.test(openCpFn)
  && /workbench-assets/.test(openCpFn),
'检查点 configure_datasource 分支直达 project-settings?tab=datasources 并提前 return（不误跳 workbench-vars）')
yes(/applyTabFromQuery\(/.test(cleanSettings)
  && /isProjectMember\.value\s*\?\s*'datasources'\s*:\s*'basic'/.test(applyTabFn)
  && /watch\(\(\) => route\.query\.tab/.test(cleanSettings)
  && /watch\(isProjectMember/.test(cleanSettings)
  && /router\.replace\(\{ query: rest \}\)/.test(activeTabWatch),
'ProjectSettingsView 监听 ?tab=datasources、离开数据源页签清 query，并在非成员加载后回落 basic 防空白（审计 P1/P2）')
yes(/!task\.steps\.length && task\.status !== 'awaiting_outline'/.test(card), 'awaiting_outline 下不渲染空步骤兜底卡')
yes(/status === 'completed' \|\| status === 'skipped'/.test(card), 'depsReady 放行 skipped 前置步骤')

console.log('\n== 状态机与焦点纯函数 ==')
yes(taskFocusKind('awaiting_outline') === 'outline', 'awaiting_outline → outline 焦点')
yes(taskFocusKind('awaiting_checkpoint') === 'checkpoint', 'awaiting_checkpoint → checkpoint 焦点')
const cpStep = focusStepOf({
  status: 'awaiting_checkpoint',
  clarifications: [],
  steps: [
    { step_key: 's1', tool_name: 'project.create', status: 'completed', input: {}, depends_on: [], output: null, error_code: null, approval_digest: null, attempts: 1 },
    { step_key: 'cp1', tool_name: 'workflow.manual_checkpoint', status: 'waiting_manual', input: {}, depends_on: ['s1'], output: null, error_code: null, approval_digest: null, attempts: 0 },
  ],
})
yes(cpStep?.step_key === 'cp1', 'awaiting_checkpoint 焦点精确命中 waiting_manual 步骤')
for (const status of ['awaiting_outline', 'awaiting_checkpoint', 'waiting_manual', 'skipped']) {
  yes(statusVisual(status).tone !== 'muted', `statusVisual(${status}) 有明确语义色调`)
}

console.log('\n== 双语 i18n ==')
const KEYS = [
  'v2FocusOutline', 'v2FocusCheckpoint',
  'v2OutlineTitle', 'v2OutlineAutoSteps', 'v2OutlineManualSection',
  'v2OutlineConfirm', 'v2OutlineRevise',
  'v2OutlineCompiling', 'v2OutlineRevising',
  'v2CheckpointTitle', 'v2CheckpointOpenBank', 'v2CheckpointOpenAssets',
  'v2CheckpointContinue', 'v2CheckpointSkip',
]
for (const locale of ['zh-CN', 'en']) {
  const txt = read(`src/locales/${locale}/aiAssistant.ts`)
  const missing = KEYS.filter((k) => !new RegExp(`\\b${k}:`).test(txt))
  yes(missing.length === 0, `${locale} 完整包含大纲与检查点文案键（缺失：${missing.join(', ') || '无'}）`)
}
const zhOpenBank = /v2CheckpointOpenBank:\s*'([^']+)'/.exec(read('src/locales/zh-CN/aiAssistant.ts'))?.[1] ?? ''
const enOpenBank = /v2CheckpointOpenBank:\s*'([^']+)'/.exec(read('src/locales/en/aiAssistant.ts'))?.[1] ?? ''
yes(zhOpenBank.includes('数据源') && !zhOpenBank.includes('数据银行')
  && enOpenBank.includes('Data Sources') && !enOpenBank.includes('Data Bank'),
`双语 v2CheckpointOpenBank 文案指向数据源而非数据银行（实得: ${zhOpenBank} / ${enOpenBank}）`)

console.log('\n== T2 审计回归守卫（F8 / F10 / F11 / F12） ==')
yes(/ElMessage\.error\(userFacingErrorText\(/.test(apiV2) && /AbortError/.test(apiV2),
  'F8: planV2TaskStream 走 userFacingErrorText + ElMessage.error 且忽略 AbortError')
yes(/message_key:\s*errInfo\.message_key\s*\?\?\s*errInfo\.key/.test(apiV2) && /params:\s*errInfo\.params/.test(apiV2),
  'F11: planV2TaskStream 透传 message_key / params / detail')
yes(/planAbortController/.test(dock) && /signal:\s*controller\.signal/.test(dock) && /abortInFlightPlan\(\)/.test(dock),
  'F10: AiAssistantDock 为 SSE 规划接入 AbortController 并在切会话/卸载时中止')
yes(/let orchestratorActionSeq = 0/.test(card) && /orchestratorActionSeq\+\+/.test(card),
  'F10: TaskStepCard 大纲与检查点异步动作带单调序号防陈旧回写')
yes(ACTIVE_TASK_STATUSES.includes('awaiting_outline') && ACTIVE_TASK_STATUSES.includes('awaiting_checkpoint'),
  'F10: ACTIVE_TASK_STATUSES 纳入 awaiting_outline 与 awaiting_checkpoint')
const outlineLocal = {
  id: 1, request_text: 'r', plan: {}, goal: 'g', summary: 's', status: 'awaiting_outline',
  project_id: 1, created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
  revision: 1, plan_version: 1, allowed_actions: ['outline_confirm'], clarifications: [],
  outline: { goal: 'old', summary: 'old', can_auto_steps: [], manual_checkpoints: [], assumptions: [], domains: [] },
  steps: [],
}
const outlineSnap = {
  ...outlineLocal,
  status: 'awaiting_approval',
  updated_at: '2026-01-02T00:00:00Z',
  revision: 2,
  outline: null,
  steps: [{ step_key: 's1', tool_name: 'project.create', status: 'awaiting_approval', input: {}, depends_on: [], output: null, error_code: null, approval_digest: 'd', attempts: 0 }],
}
const mergedOutline = mergeTaskSnapshot(outlineLocal, outlineSnap)
yes(mergedOutline.outline === null && mergedOutline.steps.length === 1,
  'F10: mergeTaskSnapshot 合入 outline 变更并在 0 步本地卡上吸收新编译步骤')
for (const locale of ['zh-CN', 'en']) {
  const errTxt = read(`src/locales/${locale}/errors.ts`)
  yes(/workflowCheckpointNotSkippable:/.test(errTxt) && /workflowCheckpointContinueFailed:/.test(errTxt),
    `F6/F12: ${locale} errors.ts 包含 workflowCheckpointNotSkippable 与 workflowCheckpointContinueFailed`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
