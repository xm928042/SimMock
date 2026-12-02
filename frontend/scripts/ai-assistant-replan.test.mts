/**
 * 驳回 / 重排 / 删除影响守卫（Task 12，spec §3.4）。
 *
 * 钉住五件事：
 * 1. API 客户端的四个新端点（reject / replan run / confirm / reject）与载荷；
 * 2. 驳回说明输入框、空说明不可提交、按钮受 allowed_actions 约束；
 * 3. replanning 轮询驱动 POST /replan/run（隔 3s，在途防重入）；
 * 4. awaiting_plan_confirmation 的提案块：原因、变更点、影响范围、确认/保留；
 * 5. 删除影响展示复用 impactParts（与 C7 人工删除卡同一份计数文案），
 *    且前端「可驳回步骤」清单与后端 REJECTABLE_STEP_STATUSES 逐字对齐。
 */
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  ACTIVE_TASK_STATUSES,
  REJECTABLE_STEP_STATUSES,
  nextReplanFailed,
  shouldAutoDriveReplan,
} from '../src/components/assistant/taskFocus.ts'
import { bodyOf } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

const apiPath = 'src/api/aiAssistantV2.ts'
const cardPath = 'src/components/assistant/TaskStepCard.vue'
for (const path of [apiPath, cardPath]) {
  yes(existsSync(`${root}${path}`), `${path} 存在`)
}

const api = read(apiPath)
const fnBody = (name: string) =>
  api.match(new RegExp(`export async function ${name}\\([\\s\\S]*?\\n\\}`))?.[0] ?? ''

console.log('\n== API 客户端 ==')
const rejectBody = fnBody('rejectV2Step')
yes(
  /steps\/\$\{encodeURIComponent\(stepKey\)\}\/reject/.test(rejectBody)
    && /\{\s*feedback\s*\}/.test(rejectBody),
  'rejectV2Step → POST .../steps/{key}/reject，载荷 { feedback }',
)
const runBody = fnBody('runV2Replan')
yes(/`\$\{BASE\}\/\$\{taskId\}\/replan\/run`/.test(runBody), 'runV2Replan → POST .../replan/run')
yes(/options\?:\s*\{\s*silent\?:\s*boolean\s*\}/.test(runBody)
  && /silent:\s*options\?\.silent/.test(runBody),
  'runV2Replan 支持 silent 选项')
const confirmBody = fnBody('confirmV2Replan')
yes(
  /`\$\{BASE\}\/\$\{taskId\}\/replan\/confirm`/.test(confirmBody)
    && /\{\s*revision\s*\}/.test(confirmBody),
  'confirmV2Replan → POST .../replan/confirm，载荷 { revision }',
)
const rejectPlanBody = fnBody('rejectV2Replan')
yes(/`\$\{BASE\}\/\$\{taskId\}\/replan\/reject`/.test(rejectPlanBody), 'rejectV2Replan → POST .../replan/reject')
const answerBody = fnBody('answerV2Clarifications')
yes(
  /revision\?:\s*number/.test(answerBody)
    && /body\.revision\s*=\s*revision/.test(answerBody),
  'answerV2Clarifications 支持 revision If-Match（提案回答不能覆盖新提案）',
)

yes(/export interface V2StepImpact[\s\S]*?impact_digest/.test(api), 'V2StepImpact 带 impact_digest')
yes(/impact\?:\s*V2StepImpact\s*\|\s*null/.test(api), 'V2Step.impact 可空（非删除步骤为 null）')
yes(/proposed_plan\?:\s*Record<string, unknown>\s*\|\s*null/.test(api), 'V2Task.proposed_plan 可空')
yes(/replan_feedback\?:\s*string\s*\|\s*null/.test(api), 'V2Task.replan_feedback 可空')

console.log('\n== TaskStepCard 结构 ==')
const card = read(cardPath)
for (const name of ['rejectV2Step', 'runV2Replan', 'confirmV2Replan', 'rejectV2Replan']) {
  yes(new RegExp(`\\b${name}\\(`).test(card), `TaskStepCard 调用 ${name}(`)
}

// 可驳回步骤清单：前端共享常量必须与后端 frozenset 逐字相同，否则按钮出现
// 在后端必拒的步骤上（或反过来藏起可驳回的步骤）。清单只在 taskFocus.ts 定义一次。
const feStates = [...REJECTABLE_STEP_STATUSES].sort()
const backend = read('../backend/app/services/ai_assistant/v2/replan.py')
const beRaw = backend.match(/REJECTABLE_STEP_STATUSES\s*=\s*frozenset\(\{([\s\S]*?)\}\)/)?.[1] ?? ''
const beStates = [...beRaw.matchAll(/['"]([a-z_]+)['"]/g)].map((m) => m[1]).sort()
yes(
  feStates.length > 0 && JSON.stringify(feStates) === JSON.stringify(beStates),
  `可驳回步骤清单与后端一致（前端：${feStates.join('/') || '空'}；后端：${beStates.join('/') || '空'}）`,
)

yes(/canTask\('reject'\)/.test(card), '「驳回」受服务端 allowed_actions.reject 约束')
yes(/rejectDrafts/.test(card) && /type="textarea"/.test(card), '驳回说明用 textarea 收集')
yes(/:disabled="!rejectFeedback\(step\)"/.test(card), '空说明不能提交驳回')
yes(/function rejectFeedback\(step: V2Step\): string/.test(card), 'rejectFeedback 返回 trim 后的说明')

// 合同变更（2026-11-21）：失败后只读轮询；正常 replanning 仍 POST 推进。
const pollTickBody = card.match(/async function pollTick\(\): Promise<void> \{[\s\S]*?\n\}/)?.[0] ?? ''
yes(/replanPollAction\(current\.status, replanFailed\.value\)/.test(pollTickBody)
  && /driveReplan\(\)/.test(pollTickBody),
  'replanning 正常时轮询分派到 driveReplan')
yes(/async function driveReplan\(explicit = false\): Promise<void>[\s\S]{0,600}runV2Replan\(/.test(card),
  'driveReplan 调 POST /replan/run 而不是只读任务')
const driveReplanBody = card.match(/async function driveReplan\([\s\S]*?\n\}/)?.[0] ?? ''
yes(/runV2Replan\(current\.id, \{ silent: !explicit \}\)/.test(driveReplanBody)
  && /replanFailed\.value = true/.test(driveReplanBody)
  && /if \(sequence === refreshSequence\)\s*\{\s*replanFailed\.value = true/.test(driveReplanBody),
  '自动 replan 静默；失败落卡内状态')
yes(/action === 'refresh'[\s\S]{0,180}await refresh\(\)/.test(pollTickBody),
  '自动 replan 失败后只读刷新，不再次 POST')
yes(/driveReplan[\s\S]{0,900}catch[\s\S]{0,250}await refresh\(\)/.test(card),
  '重排失败后回读任务，避免响应丢失后永久停在 replanning')
yes(/driveReplan\(true\)/.test(card), '用户显式重试保留非静默反馈')
yes(/let replanInFlight = false/.test(card) && /if \(replanInFlight\) return/.test(card),
  '重排请求在途防重入（租约之外的前端护栏）')
yes(/setInterval\([\s\S]{0,80}3000/.test(card), '轮询间隔 3s')

console.log('\n== 重排失败信号 ==')
const failedTask = {
  status: 'replanning',
  replan_error: {
    code: 'replan_failed',
    message_key: 'errors.ai.workflowReplanFailed',
  },
} as const
let autoPosts = 0
for (let tick = 0; tick < 5; tick++) {
  if (shouldAutoDriveReplan(failedTask, false)) autoPosts++
}
yes(autoPosts === 0, '同一失败状态 5 个 tick 只允许 0 次自动 POST')
yes(!shouldAutoDriveReplan({ status: 'replanning', replan_error: null }, true),
  '本地失败位阻止自动 POST（replan_busy 回读不会清掉）')
yes(shouldAutoDriveReplan({ status: 'replanning', replan_error: null }, false),
  '无失败信号时恢复自动推进')
yes(!shouldAutoDriveReplan({ status: 'awaiting_plan_confirmation', replan_error: null }, false),
  '离开 replanning 后不再 POST /replan/run')
yes(nextReplanFailed(failedTask, false) === true, 'DTO 失败信号合成失败位')
yes(nextReplanFailed({ status: 'replanning', replan_error: null }, true) === true,
  '普通刷新不清掉本地 replan_busy 失败位')
yes(nextReplanFailed({ status: 'awaiting_plan_confirmation', replan_error: null }, true) === false,
  '离开 replanning 时清掉失败位')
yes(/replanPollAction\(current\.status, replanFailed\.value\)/.test(pollTickBody)
  && /shouldAutoDriveReplan\(current, replanFailed\.value\)/.test(pollTickBody),
  'pollTick 用共享纯函数分派，POST 前仍有自动推进门')
yes(/next\.replan_error/.test(driveReplanBody), 'driveReplan 识别 DTO 失败信号')
yes(/replanFailed\.value = nextReplanFailed\(next, replanFailed\.value\)/.test(card),
  'applyTask 合并失败位（含 busy 本地位）')
yes(/replan_error\?:\s*V2ReplanError\s*\|\s*null/.test(api),
  'V2Task 带 replan_error 稳定信号')
const syncPollingBody = bodyOf(card, 'function syncPolling()')
yes(!syncPollingBody.includes('replanFailed')
  && /shouldSyncPolling\(/.test(syncPollingBody),
  '失败位不参与 timer 判据（shouldSyncPolling 无 failed 参数）')

// awaiting_plan_confirmation：原因 + 变更点 + 影响 + 两个裁决按钮。
yes(/task\.status === 'awaiting_plan_confirmation'/.test(card), '提案块只在 awaiting_plan_confirmation 展示')
yes(/proposedSteps/.test(card) && /proposed_plan/.test(card), '提案步骤来自 proposed_plan')
yes(/replan_feedback/.test(card), '展示用户驳回说明（原因）')
for (const change of ['new', 'changed', 'kept']) {
  yes(new RegExp(`'${change}'`).test(card), `提案变更点覆盖 ${change}`)
}
yes(/canTask\('replan_confirm'\)/.test(card) && /confirmV2Replan\(/.test(card),
  '「确认重排」受 allowed_actions.replan_confirm 约束')
yes(/canTask\('replan_reject'\)/.test(card) && /rejectV2Replan\(/.test(card),
  '「保留原计划」受 allowed_actions.replan_reject 约束')
yes(/confirmV2Replan\(current\.id, current\.revision/.test(card),
  '确认重排回传提案对应的 revision（If-Match；合同不变，只跟随局部变量重命名）')
yes(/proposalCompensationCount/.test(card), '展示已执行内容受影响的补偿步骤数')
yes(/proposalDeleteCount/.test(card), '提案含删除步骤时提示执行前再次确认影响')

// 删除影响展示：复用 C7 人工删除卡的计数文案，不另写第二份。
yes(/v-if="step\.impact"/.test(card) && /impactPartsFromCounts\(impact\.summary/.test(card),
  '删除影响复用 impactParts 的计数文案')
yes(/v2ImpactUnavailable/.test(card), '影响算不出来时显示稳定提示而非空白')

// 审计 P1 回归：三处接线缺一不可。
yes(/step\.grant_mode !== 'per_action'/.test(card),
  'per_action 步骤跳过 grant（否则 grant 路由 400，删除步骤无法批准）')
yes(/body_truncated/.test(card) && /getV2StepBody\(/.test(card),
  '长正文编辑前拉全文作基线（否则截断值覆盖 step.body_text）')
yes(/patchV2StepInput\(/.test(card) && /canSaveStep\(step\)/.test(card),
  'blocked/failed 步骤有独立保存入口（保存后重跑 review）')

// 活跃轮询清单仍包含两个新状态（Task 7 的清单，Task 12 不得回退）。
// 清单已收敛到 taskFocus.ts 单一真源，这里直接读共享常量。
yes(
  ACTIVE_TASK_STATUSES.includes('replanning') && ACTIVE_TASK_STATUSES.includes('awaiting_plan_confirmation'),
  `ACTIVE_TASK_STATUSES 含 replanning + awaiting_plan_confirmation（实际：${ACTIVE_TASK_STATUSES.join('/') || '空'}）`,
)

console.log('\n== i18n ==')
const NEEDED_KEYS = [
  'v2Reject', 'v2RejectPlaceholder', 'v2RejectSubmit',
  'v2ReplanningHint', 'v2ReplanProposal', 'v2ReplanReason',
  'v2ReplanChangeNew', 'v2ReplanChangeChanged', 'v2ReplanChangeKept',
  'v2ReplanImpact', 'v2ReplanDeleteHint', 'v2ReplanConfirm', 'v2ReplanKeepOriginal',
  'v2ImpactScope', 'v2ImpactUnavailable', 'v2SaveStep', 'v2StepSaved',
]
for (const locale of ['zh-CN', 'en']) {
  const messages = read(`src/locales/${locale}/aiAssistant.ts`)
  const missing = NEEDED_KEYS.filter((key) => !new RegExp(`\\b${key}:`).test(messages))
  yes(missing.length === 0, `${locale} 文案齐全（缺：${missing.join('/') || '无'}）`)
}

console.log(`\n${pass} passed, ${fails} failed`)
if (fails > 0) process.exit(1)
