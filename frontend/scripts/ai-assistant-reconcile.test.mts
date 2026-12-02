/**
 * B5-02 对账卡纯判据 + 跨端接线守卫。
 *
 * 钉住三件事：
 *  1. 前端状态表与后端 EFFECT_STATES 逐值一致（两份手写状态表必然漂移）；
 *  2. 卡片只在可裁决状态给结论按钮，dispatched 必须等 deadline；
 *  3. 端点/审计/确认令牌的接线确实是这两个 URL 与这个动作名。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ai-assistant-reconcile.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import {
  CONCLUDED_EFFECT_STATES,
  OPEN_EFFECT_STATES,
  RECONCILE_EFFECT_STATES,
  SUCCEEDED_EFFECT_STATES,
  awaitsDeadline,
  canConfirmRetry,
  canConfirmSucceeded,
  evidenceIsValid,
  hasPartialSuccess,
  isConcludable,
  isConcluded,
  isOpenEffect,
  newConfirmationToken,
  reconcileGate,
  shortenDigest,
  type ReconcileEffect,
} from '../src/components/assistant/reconcile.ts'
import { parse } from '@vue/compiler-sfc'
import zhCN from '../src/locales/zh-CN.ts'
import en from '../src/locales/en.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`) }
}

const ROOT = fileURLToPath(new URL('..', import.meta.url))
const REPO = join(ROOT, '..')

function read(path: string): string {
  return readFileSync(path, 'utf8')
}

function effect(overrides: Partial<ReconcileEffect>): ReconcileEffect {
  return {
    id: 1,
    step_key: 's1',
    effect_ordinal: 0,
    generation: 0,
    tool_name: 'test.ext',
    state: 'ambiguous',
    reconcile_kind: 'unknown_result',
    attempt_no: 1,
    input_digest: 'a'.repeat(64),
    dispatched_at: '2026-11-19T00:00:00Z',
    external_deadline_at: '2026-11-19T00:01:00Z',
    finished_at: null,
    ...overrides,
  }
}

/* ---------- 1. 状态表 ↔ 后端 enums.py ---------- */

const enums = read(join(REPO, 'backend/app/services/ai_assistant/v2/enums.py'))
const match = enums.match(/EFFECT_STATES[^=]*=\s*\(([\s\S]*?)\)/)
const backendStates = match
  ? [...match[1].matchAll(/"([a-z_]+)"/g)].map((item) => item[1])
  : []
yes(backendStates.length > 0, '后端 EFFECT_STATES 可解析')
yes(
  JSON.stringify(backendStates) === JSON.stringify([...RECONCILE_EFFECT_STATES]),
  `前端状态表与后端逐值一致（${backendStates.join(',') || '空'}）`,
)
const declared = new Set([...OPEN_EFFECT_STATES, ...CONCLUDED_EFFECT_STATES])
for (const state of [...SUCCEEDED_EFFECT_STATES, 'failed_known', 'abandoned']) {
  declared.add(state)
}
yes(
  [...RECONCILE_EFFECT_STATES].every((state) => declared.has(state)),
  '每个 effect 状态都归入未决/结论/已终结之一',
)

/* ---------- 2. 纯判据 ---------- */

yes(isOpenEffect(effect({ state: 'ambiguous' })), 'ambiguous 算未决')
yes(isOpenEffect(effect({ state: 'prepared' })), 'prepared 算未决')
yes(!isOpenEffect(effect({ state: 'succeeded' })), 'succeeded 不算未决')
yes(isConcludable(effect({ state: 'ambiguous' })), 'ambiguous 可人工裁决')
yes(isConcludable(effect({ state: 'prepared' })), 'prepared 可确认未执行')
yes(canConfirmSucceeded(effect({ state: 'ambiguous' })), 'ambiguous 可确认已执行')
yes(!canConfirmSucceeded(effect({ state: 'prepared' })), 'prepared 不提供「确认已执行」')
yes(!isConcludable(effect({ state: 'dispatched' })), 'dispatched 不得抢跑裁决')
yes(awaitsDeadline(effect({ state: 'dispatched' })), 'dispatched 提示等 deadline')
yes(isConcluded(effect({ state: 'reconciled_succeeded' })), 'reconciled_succeeded 已是结论')
yes(!canConfirmRetry([effect({ state: 'ambiguous' })]), '未确认未执行时不能重发')
yes(
  canConfirmRetry([
    effect({ id: 1, state: 'reconciled_not_executed' }),
    effect({ id: 2, state: 'reconciled_succeeded' }),
  ]),
  '确认未执行后出现重发入口',
)
yes(
  hasPartialSuccess([
    effect({ id: 1, state: 'reconciled_succeeded' }),
    effect({ id: 2, state: 'failed_known' }),
  ]),
  '部分成功必须提示剩余风险',
)
yes(!hasPartialSuccess([effect({ state: 'reconciled_succeeded' })]), '全部成功不提示风险')
yes(!evidenceIsValid('   '), '空白证据无效')
yes(!evidenceIsValid('x'.repeat(2001)), '超长证据无效')
yes(evidenceIsValid('人工确认工单 #42 已创建'), '合法证据可提交')
yes(shortenDigest('abcdef0123456789') === 'abcdef012345', '摘要只展示前 12 位')
yes(newConfirmationToken() !== newConfirmationToken(), '确认令牌每次唯一')

/* ---------- 3. 文案：每个状态都有中英文 ---------- */

for (const state of RECONCILE_EFFECT_STATES) {
  yes(Boolean(zhCN.aiAssistant.v2ReconcileState[state]), `zh-CN 有 ${state} 文案`)
  yes(Boolean(en.aiAssistant.v2ReconcileState[state]), `en 有 ${state} 文案`)
}
yes(Boolean(zhCN.aiAssistant.v2ReconcileConfirmSucceeded), 'zh-CN 有「确认已执行」')
yes(Boolean(en.aiAssistant.v2ReconcileConfirmSucceeded), 'en 有确认已执行')

/* ---------- 4. 接线：端点 / 审计 / 令牌 ---------- */

const router = read(join(REPO, 'backend/app/routers/ai_assistant.py'))
yes(
  router.includes('/v2/tasks/{task_id}/effects/{effect_id}/reconcile'),
  '路由注册 reconcile 端点',
)
yes(
  router.includes('/v2/tasks/{task_id}/effects/{effect_id}/confirm-retry'),
  '路由注册 confirm-retry 端点',
)
const service = read(join(REPO, 'backend/app/services/ai_assistant/v2/reconcile.py'))
yes(service.includes('ACTION_DENIED'), '对账服务写拒绝审计')
yes(service.includes('"reconcile_evidence_required"'), '证据必填有稳定错误码')
yes(service.includes('workflow.confirm_retry'), 'confirm_retry 复用唯一代次入口')
yes(service.includes('CONCLUDED_EFFECT_STATES'), '二次 reconcile 有终态门')
const card = read(join(ROOT, 'src/components/assistant/ReconcileCard.vue'))
yes(card.includes('/reconcile`'), '卡片调用 reconcile 端点')
yes(card.includes('/confirm-retry`'), '卡片调用 confirm-retry 端点')
yes(card.includes('newConfirmationToken()'), '卡片携带一次性确认令牌')
const stepCard = read(join(ROOT, 'src/components/assistant/TaskStepCard.vue'))
yes(stepCard.includes('ReconcileCard'), '步骤卡挂载对账卡')
yes(stepCard.includes('stepEffects(step)'), '步骤卡只转发后端下发的 effects')

/* ---------- 5. P1-1：取消带 effect 的债务可对账、不可重试 ---------- */
// 审计 P1-1：task 取消后 ALLOWED_ACTIONS[cancelled_with_effect] 曾为空集，
// reconcile/confirm_retry 都在锁外按「状态白名单」拦掉，遗留 effect 债务
// 永远无法登记结论。修复口径：取消后只放开两个「登记外部事实」的动作，
// 绝不 confirm_retry 复活计划。三道门必须同时成立：
//   a) 纯判据 reconcileGate 的状态语义；
//   b) 步骤卡把 gate 绑定传给卡片（不是模板里另写一份状态判断）；
//   c) 卡片的 retry 入口被 canRetry 与 canAct 联合门控。

// a) 纯判据：awaiting 可裁决可重试；cancelled_with_effect 只可裁决。
{
  const awaiting = reconcileGate('awaiting_reconciliation')
  yes(awaiting.canAct && awaiting.canRetry, 'awaiting_reconciliation：可对账且可重试')
  const cancelled = reconcileGate('cancelled_with_effect')
  yes(cancelled.canAct, 'cancelled_with_effect：仍可登记债务结论（P1-1 核心）')
  yes(!cancelled.canRetry, 'cancelled_with_effect：禁止 confirm_retry 复活计划')
  for (const status of ['completed', 'failed', 'cancelled', 'running', 'queued']) {
    const gate = reconcileGate(status)
    yes(!gate.canAct && !gate.canRetry, `${status}：对账卡只读`)
  }
  // 不变量：可重试必然可对账（反向不成立，正是取消态）。
  for (const status of ['awaiting_reconciliation', 'cancelled_with_effect', 'completed']) {
    const gate = reconcileGate(status)
    yes(!gate.canRetry || gate.canAct, `${status}：canRetry ⇒ canAct`)
  }
}

// b) 步骤卡：ReconcileCard 的两个开关必须来自同一个 gate。
type AstNode = {
  type: number
  tag?: string
  props?: any[]
  children?: AstNode[]
  branches?: AstNode[]
}
function walkAst(node: AstNode, visit: (n: AstNode) => void): void {
  visit(node)
  for (const child of node.children ?? []) walkAst(child, visit)
  for (const branch of node.branches ?? []) walkAst(branch, visit)
}
function directive(node: AstNode, name: string, arg?: string): string | null {
  for (const p of node.props ?? []) {
    if (p.type !== 7) continue // DIRECTIVE
    if (p.name !== name) continue
    if (arg !== undefined && p.arg?.content !== arg) continue
    return String(p.exp?.content ?? '')
  }
  return null
}

const stepAst = parse(stepCard, { filename: 'TaskStepCard.vue' }).descriptor.template?.ast
const mounts: AstNode[] = []
walkAst(stepAst as AstNode, (n) => { if (n.tag === 'ReconcileCard') mounts.push(n) })
yes(mounts.length === 1, `步骤卡恰好挂载一个对账卡（实际 ${mounts.length}）`)
const canActExp = mounts.length ? directive(mounts[0], 'bind', 'can-act') : null
const canRetryExp = mounts.length ? directive(mounts[0], 'bind', 'can-retry') : null
yes(Boolean(canActExp?.includes('reconcileGate(')), ':can-act 走 reconcileGate')
yes(Boolean(canActExp?.endsWith('.canAct')), ':can-act 取 gate.canAct')
yes(Boolean(canRetryExp?.includes('reconcileGate(')), ':can-retry 走 reconcileGate')
yes(Boolean(canRetryExp?.endsWith('.canRetry')), ':can-retry 取 gate.canRetry')

// c) 对账卡：retry 入口同时受 canAct 与 canRetry 门控。
const cardAst = parse(card, { filename: 'ReconcileCard.vue' }).descriptor.template?.ast
const retryVifs: string[] = []
walkAst(cardAst as AstNode, (n) => {
  const exp = directive(n, 'if')
  if (exp?.includes('canConfirmRetry(effects)')) retryVifs.push(exp)
})
yes(retryVifs.length > 0, '卡片存在 canConfirmRetry 驱动的 retry 入口')
yes(retryVifs.every((exp) => exp.includes('canRetry')),
  'retry 入口的 v-if 同时要求 canRetry')
yes(retryVifs.every((exp) => exp.includes('canAct')),
  'retry 入口的 v-if 同时要求 canAct')
yes(Boolean(card.includes("t('aiAssistant.v2ReconcileCancelledNote')")),
  '取消态显示「只登记不复活」提示')
yes(typeof (zhCN as any).aiAssistant.v2ReconcileCancelledNote === 'string',
  'zh-CN 有 v2ReconcileCancelledNote')
yes(typeof (en as any).aiAssistant.v2ReconcileCancelledNote === 'string',
  'en 有 v2ReconcileCancelledNote')

// c2) 默认 fail-closed：新增挂载点漏传 canRetry 时宁可不给重试。
yes(card.includes('  canRetry: false,'), 'canRetry 默认 false（fail-closed）')
// 取消说明按「是否还有可裁决 effect」收敛：没有可登记项时不能承诺可登记。
const cancelVifs: string[] = []
walkAst(cardAst as AstNode, (n) => {
  const exp = directive(n, 'if')
  if (exp?.includes('!canRetry')) cancelVifs.push(exp)
})
yes(cancelVifs.some((exp) => exp.includes('hasConcludable')
  && !exp.includes('!hasConcludable')),
  '取消提示只在存在可裁决 effect 时出现')
yes(cancelVifs.some((exp) => exp.includes('!hasConcludable')),
  '全部已有结论时回退只读提示')

console.log(`\n${pass} passed, ${fails} failed`)
if (fails) process.exit(1)
