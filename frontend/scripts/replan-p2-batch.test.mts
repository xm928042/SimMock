/**
 * 重排剩余 P2 三项（2026-11-21）：
 * #1 澄清期只读提案摘要；#3 失败后只读轮询；#4 切任务清 per-task 草稿/状态。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { parse } from '@vue/compiler-sfc'

import { replanPollAction, shouldSyncPolling } from '../src/components/assistant/replanPolling.ts'
import { bodyOf } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail?: unknown) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`, detail ?? '') }
}

interface VDirective {
  type: number
  name: string
  arg?: { content?: string }
  exp?: { content?: string }
}
interface VNode {
  type: number
  tag?: string
  props?: VDirective[]
  children?: VNode[]
}

const src = readFileSync(
  fileURLToPath(new URL('../src/components/assistant/TaskStepCard.vue', import.meta.url)),
  'utf8',
)
const { descriptor } = parse(src)
const root = descriptor.template?.ast as VNode | null | undefined
if (!root) {
  console.error('✗ TaskStepCard 模板 AST 不可解析')
  process.exit(1)
}
function* walk(node: VNode): Generator<VNode> {
  yield node
  for (const child of node.children ?? []) yield* walk(child)
}
const nodes = [...walk(root)]
const conditionOf = (node: VNode) =>
  (node.props ?? []).find(
    (p) => p.type === 7 && (p.name === 'if' || p.name === 'else-if'),
  )?.exp?.content ?? ''
const subtreeText = (node: VNode) =>
  [...walk(node)].map((n) => [
    n.tag ?? '',
    JSON.stringify(n.children ?? []),
    ...(n.props ?? []).map((p) => p.exp?.content ?? ''),
  ].join(' ')).join(' ')

// ---- #1 澄清期只读提案 ----
const clarifyBlock = nodes.find(
  (n) => n.type === 1 && n.tag === 'div'
    && conditionOf(n).includes("task.status === 'needs_clarification'")
    && conditionOf(n).includes('clarifications'),
)
yes(!!clarifyBlock, '澄清区节点可定位')
const clarifyText = subtreeText(clarifyBlock ?? { type: 0 })
yes(clarifyText.includes('proposedSummary') && clarifyText.includes('proposedSteps'),
  '澄清区展示只读提案摘要/步骤')
yes(!clarifyText.includes('confirmReplan') && !clarifyText.includes('rejectReplan'),
  '澄清区不含确认/保留按钮')

const awaitingBlock = nodes.find(
  (n) => n.type === 1 && conditionOf(n) === "task.status === 'awaiting_plan_confirmation'",
)
yes(!!awaitingBlock, 'awaiting_plan_confirmation 提案块仍存在')
const awaitingText = subtreeText(awaitingBlock ?? { type: 0 })
yes(awaitingText.includes('confirmReplan') && awaitingText.includes('rejectReplan'),
  '确认/保留按钮仍只在 awaiting_plan_confirmation')
yes(awaitingText.includes('proposedSummary') && awaitingText.includes('proposedSteps')
  && awaitingText.includes('replan_feedback'),
  'awaiting 块仍展示摘要/步骤/原因')

// 澄清区提案块必须带完整显示条件（删除内层 v-if 不能被存在性断言放过）。
const clarifyProposal = nodes.find(
  (n) => n.type === 1 && n.tag === 'div'
    && conditionOf(n).includes('task.proposed_plan')
    && conditionOf(n).includes('proposedSummary')
    && conditionOf(n).includes('proposedSteps.length'),
)
yes(!!clarifyProposal, '澄清区提案块有完整显示条件')
yes(clarifyBlock != null && clarifyProposal != null
  && [...walk(clarifyBlock)].includes(clarifyProposal),
  '只读提案块位于澄清区内部')

// ---- #3 失败后只读轮询 ----
yes(replanPollAction('replanning', true) === 'refresh',
  '失败后 replanning 轮询只 GET')
yes(replanPollAction('replanning', false) === 'drive',
  '未失败时仍自动推进 POST')
yes(replanPollAction('awaiting_approval', true) === 'refresh',
  '非 replanning 状态走普通刷新')
const pollTickBody = bodyOf(src, 'async function pollTick()')
yes(pollTickBody.includes('replanPollAction('), 'pollTick 使用共享轮询判据')
const syncBody = bodyOf(src, 'function syncPolling()')
yes(!syncBody.includes('replanFailed'), 'syncPolling 不接受失败位')
yes(syncBody.includes('shouldSyncPolling('), 'syncPolling 使用共享纯函数')
yes(shouldSyncPolling({
  hasTask: true, isCurrent: true, pollEnabled: true,
  status: 'replanning', activeStatuses: ['replanning'],
}), '失败位不在 timer 判据中：replanning 仍保留 GET 轮询')
yes(!shouldSyncPolling({
  hasTask: true, isCurrent: true, pollEnabled: true,
  status: 'completed', activeStatuses: ['replanning'],
}), '非活跃状态不保留 timer')

// ---- #4 切任务清理 ----
const taskWatch = bodyOf(src, 'watch(() => props.taskId')
for (const name of ['rejectDrafts', 'prefillPending', 'prefillCopyState']) {
  yes(new RegExp(`${name}\\.value = \\{\\}`).test(taskWatch),
    `切换 taskId 清空 ${name}`)
}
yes(/:key="`\$\{task\.id\}:\$\{step\.step_key\}`"/.test(src),
  'ReconcileCard 以 taskId+stepKey 为 key 重建')

if (fails > 0) {
  console.error(`\n${fails} 条失败`)
  process.exit(1)
}
console.log(`\n${pass} 条断言：${pass} 通过 / 0 失败`)