/**
 * 任务焦点纯函数测试（2026-11-13）。
 *
 * 钉住 TaskStepCard / 摘要条共用的状态判据：一个任务只暴露一个焦点步骤，
 * 活跃状态与可驳回状态必须与后端 state.py / replan.py 同口径。
 * 这些常量只在 src/components/assistant/taskFocus.ts 定义一次。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ai-assistant-task-focus.test.mts
 */
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  ACTIVE_TASK_STATUSES,
  REJECTABLE_STEP_STATUSES,
  clampPageIndex,
  focusStepOf,
  mergeTaskSnapshot,
  missingAssetName,
  nextClarifyRejectTarget,
  rejectableSteps,
  resolveCurrentTaskId,
  sortTasksForSummary,
  taskFocusKind,
  taskListTruncated,
  taskProgress,
} from '../src/components/assistant/taskFocus.ts'
import type { V2Step, V2Task } from '../src/api/aiAssistantV2.ts'
import { bodyOf, countOf, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function eq(actual: unknown, expected: unknown, label: string) {
  const ok = JSON.stringify(actual) === JSON.stringify(expected)
  if (ok) { pass++; console.log(`✓ ${label}`) }
  else {
    fails++
    console.error(`✗ ${label}`)
    console.error(`  实际=${JSON.stringify(actual)} 期望=${JSON.stringify(expected)}`)
  }
}

function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`) }
}

/** 从 `<div ...>` 起点截取配对的整个 div 块：把模板门与块内按钮绑在一起断言，
 * 避免「注释里出现 body_truncated」或「函数存在」把门控行为骗成假绿。 */
function divBlockAt(src: string, start: number): string {
  let depth = 0
  let cursor = start
  while (cursor < src.length) {
    const open = src.indexOf('<div', cursor)
    const close = src.indexOf('</div>', cursor)
    if (close < 0) return ''
    if (open >= 0 && open < close) {
      depth += 1
      cursor = open + 4
    } else {
      depth -= 1
      cursor = close + 6
      if (depth === 0) return src.slice(start, cursor)
    }
  }
  return ''
}

function step(step_key: string, status: string, tool_name = 'project.update'): V2Step {
  return {
    step_key,
    tool_name,
    status,
    input: {},
    depends_on: [],
    output: null,
    error_code: null,
    approval_digest: null,
    attempts: 0,
  }
}

function task(
  id: number,
  status: string,
  updated_at = '2026-01-01T00:00:00Z',
): Pick<V2Task, 'id' | 'status' | 'updated_at'> {
  return { id, status, updated_at }
}

function fullStep(overrides: Partial<V2Step> & { step_key: string }): V2Step {
  return {
    step_key: overrides.step_key,
    tool_name: 'bank.op',
    status: 'running',
    input: { sql: 'local input' },
    depends_on: [],
    output: { prefill: { kind: 'bank_op' } },
    error_code: null,
    error_message: null,
    error_message_en: null,
    approval_digest: 'local-digest',
    attempts: 1,
    impact: { target_type: 'bank_op', names: ['local impact'] },
    form: { tool: 'bank.op', fields: [], key_values: [] },
    ...overrides,
  }
}

function fullTask(overrides: Partial<V2Task> = {}): V2Task {
  return {
    id: 1,
    request_text: 'request',
    plan: { marker: 'local-plan' },
    goal: 'local goal',
    summary: 'local summary',
    status: 'running',
    project_id: 7,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    steps: [fullStep({ step_key: 's1' }), fullStep({ step_key: 's2', status: 'pending' })],
    clarifications: [],
    allowed_actions: ['cancel', 'pause'],
    revision: 1,
    plan_version: 2,
    proposed_plan: { marker: 'local proposal' },
    replan_feedback: 'local feedback',
    replan_error: null,
    ...overrides,
  }
}

// ---------------------------------------------------------------------------
// 状态常量：与后端 state.py / replan.py 逐字对齐。
// ---------------------------------------------------------------------------
eq(ACTIVE_TASK_STATUSES, ['queued', 'running', 'awaiting_approval', 'needs_clarification', 'cancelling', 'replanning', 'awaiting_plan_confirmation', 'awaiting_outline', 'awaiting_checkpoint'], '活跃状态恰好九态')
eq(REJECTABLE_STEP_STATUSES, ['awaiting_approval', 'pending', 'failed', 'blocked'], '可驳回步骤与后端同口径')

// ---------------------------------------------------------------------------
// 状态 → 焦点类型：后端 13 个状态逐一映射，未知状态不猜。
// ---------------------------------------------------------------------------
eq(taskFocusKind('needs_clarification'), 'clarification', '澄清状态映射')
eq(taskFocusKind('awaiting_approval'), 'approval', '审批状态映射')
eq(taskFocusKind('queued'), 'execution', '排队状态映射')
eq(taskFocusKind('running'), 'execution', '执行状态映射')
eq(taskFocusKind('replanning'), 'replanning', '重排状态映射')
eq(taskFocusKind('awaiting_plan_confirmation'), 'plan_confirmation', '方案确认状态映射')
eq(taskFocusKind('paused'), 'paused', '暂停状态映射')
eq(taskFocusKind('blocked'), 'blocked', '阻塞状态映射')
eq(taskFocusKind('failed'), 'failed', '失败状态映射')
eq(taskFocusKind('cancelling'), 'cancelling', '取消中状态映射')
eq(taskFocusKind('draft'), 'draft', '草稿状态映射')
eq(taskFocusKind('completed'), 'done', '完成映射到 done')
eq(taskFocusKind('cancelled'), 'done', '取消映射到 done')
eq(taskFocusKind('unknown_status'), 'unknown', '未知状态不猜')

// ---------------------------------------------------------------------------
// focusStepOf：一个状态只挑一个焦点步骤。
// ---------------------------------------------------------------------------
eq(focusStepOf({ status: 'awaiting_approval', clarifications: [], steps: [
  step('s1', 'completed'), step('s2', 'awaiting_approval'), step('s3', 'pending'),
] })?.step_key, 's2', '审批焦点取第一个待审批步骤')
eq(focusStepOf({ status: 'awaiting_approval', clarifications: [], steps: [
  step('s1', 'completed'), step('s2', 'pending'), step('s3', 'cancelled'),
] })?.step_key, 's2', '审批焦点无待审批时取第一个非终态')
eq(focusStepOf({ status: 'blocked', clarifications: [], steps: [
  step('s1', 'completed'), step('s2', 'blocked'),
] })?.step_key, 's2', '阻塞焦点取阻塞步骤')
eq(focusStepOf({ status: 'blocked', clarifications: [], steps: [
  step('s1', 'pending'),
] }), null, '阻塞焦点只认 blocked 步骤')
eq(focusStepOf({ status: 'failed', clarifications: [], steps: [
  step('s1', 'completed'), step('s2', 'failed'),
] })?.step_key, 's2', '失败焦点取失败步骤')
eq(focusStepOf({ status: 'failed', clarifications: [], steps: [
  step('s1', 'pending'),
] }), null, '失败焦点只认 failed 步骤')
eq(focusStepOf({ status: 'needs_clarification', clarifications: [
  { key: 'q1', prompt: '?', required: true, step_id: 's3' },
], steps: [step('s1', 'pending'), step('s3', 'pending')] })?.step_key, 's3', '澄清焦点优先取绑定步骤')
eq(focusStepOf({ status: 'needs_clarification', clarifications: [
  { key: 'q1', prompt: '?', required: true, step_id: 'missing' },
], steps: [step('s1', 'pending')] }), null, '澄清指向不存在的步骤时不猜')
eq(focusStepOf({ status: 'needs_clarification', clarifications: [
  { key: 'q1', prompt: '?', required: true },
], steps: [step('s1', 'pending')] }), null, '澄清无绑定步骤时不猜')
eq(focusStepOf({ status: 'running', clarifications: [], steps: [
  step('s1', 'pending'), step('s2', 'running'), step('s3', 'awaiting_approval'),
] })?.step_key, 's2', '执行焦点 running 优先')
eq(focusStepOf({ status: 'queued', clarifications: [], steps: [
  step('s1', 'pending'), step('s2', 'awaiting_approval'),
] })?.step_key, 's2', '执行焦点其次 awaiting_approval')
eq(focusStepOf({ status: 'queued', clarifications: [], steps: [
  step('s1', 'pending'),
] })?.step_key, 's1', '执行焦点最后 pending')
eq(focusStepOf({ status: 'paused', clarifications: [], steps: [
  step('s1', 'pending'), step('s2', 'blocked'),
] })?.step_key, 's2', '暂停焦点优先失败/阻塞')
eq(focusStepOf({ status: 'paused', clarifications: [], steps: [
  step('s1', 'completed'), step('s2', 'pending'),
] })?.step_key, 's2', '暂停焦点回退第一个非终态')
eq(focusStepOf({ status: 'replanning', clarifications: [], steps: [
  step('s1', 'running'),
] }), null, '重排中无焦点步骤')

// ---------------------------------------------------------------------------
// rejectableSteps：状态 + allowed_actions 双判据（任务状态不参与）。
// ---------------------------------------------------------------------------
eq(rejectableSteps({ steps: [step('s1', 'awaiting_approval'), step('s2', 'running')], allowed_actions: ['reject'] }).map((s) => s.step_key), ['s1'], '可驳回步骤同时看状态与 allowed_actions')
eq(rejectableSteps({ steps: [step('s1', 'awaiting_approval')], allowed_actions: [] }), [], '无 reject 动作时不可驳回')
eq(rejectableSteps({ steps: [step('s1', 'pending'), step('s2', 'failed'), step('s3', 'blocked')], allowed_actions: ['reject'] }).map((s) => s.step_key), ['s1', 's2', 's3'], '三种可驳回状态都命中且保序')
eq(rejectableSteps({ steps: [step('s1', 'awaiting_approval')] }), [], 'allowed_actions 缺省时不可驳回')

// ---------------------------------------------------------------------------
// 进度（对象域分组与「完整计划浮层」判据已随分页计划卡下线，2026-11-16）。
// ---------------------------------------------------------------------------
eq(taskProgress({ steps: [step('s1', 'completed'), step('s2', 'pending'), step('s3', 'completed')] }), { done: 2, total: 3, percent: 67 }, '进度按 completed 计数')
eq(taskProgress({ steps: [] }), { done: 0, total: 0, percent: 0 }, '空步骤进度为 0 不除零')

// ---------------------------------------------------------------------------
// 素材申报：只有 kind="asset" 才触发素材卡；空名字也算命中。
// ---------------------------------------------------------------------------
eq(missingAssetName([{ kind: 'api', name: 'x' }]), null, 'api 缺失不触发素材卡')
eq(missingAssetName([{ kind: 'asset', name: 'cat.png' }]), 'cat.png', 'asset 缺失触发素材卡')
eq(missingAssetName([{ kind: 'asset' }]), '', '无文件名的 asset 也触发')
eq(missingAssetName([]), null, '空申报不触发')
eq(missingAssetName(null), null, 'null 申报不触发')
eq(missingAssetName(undefined), null, 'undefined 申报不触发')
eq(missingAssetName([{ kind: 'asset', name: 'a.png' }, { kind: 'asset', name: 'b.png' }]), 'a.png', '多个 asset 取第一个')

// ---------------------------------------------------------------------------
// 当前任务与摘要排序。
// ---------------------------------------------------------------------------
eq(resolveCurrentTaskId(null, [task(3, 'completed'), task(2, 'running')]), 2, '默认取最新活跃任务')
eq(resolveCurrentTaskId(3, [task(3, 'completed'), task(2, 'running')]), 3, '用户选过的终态任务保留')
eq(resolveCurrentTaskId(null, []), null, '空列表无当前任务')
eq(resolveCurrentTaskId(3, [task(2, 'running')]), 2, '选过的任务不在列表时回落活跃任务')
eq(resolveCurrentTaskId(3, [task(2, 'running')], false), 2, '完整列表确认已选任务消失时回落')
eq(resolveCurrentTaskId(3, [task(2, 'running')], true), 3, '截断列表里不在响应时保留已选任务')
eq(resolveCurrentTaskId(3, [task(3, 'completed'), task(2, 'running')], true), 3, '截断列表里仍存在时当然保留')
eq(resolveCurrentTaskId(null, [task(1, 'completed'), task(2, 'cancelled')]), 1, '无活跃任务时取第一条')

// 49/50/51 边界：50 是服务端上限，达到即可能被截断；此时不在列表里的已选任务
// 不能被当成「已消失」，否则 51+ 任务会话每 3s 轮询都会把焦点重置到别的任务。
const tasks49 = Array.from({ length: 49 }, (_, i) => task(i + 1, 'completed'))
const tasks50 = Array.from({ length: 50 }, (_, i) => task(i + 1, 'completed'))
const tasks51 = Array.from({ length: 51 }, (_, i) => task(i + 1, 'completed'))
eq(taskListTruncated(tasks49), false, '49 条不标记截断')
eq(taskListTruncated(tasks50), true, '50 条标记可能截断')
eq(taskListTruncated(tasks51), true, '51 条标记可能截断')
eq(resolveCurrentTaskId(999, tasks49, taskListTruncated(tasks49)), 1, '49 条完整列表：确认消失后回落第一条')
eq(resolveCurrentTaskId(999, tasks50, taskListTruncated(tasks50)), 999, '50 条截断列表：保留不在响应里的已选任务')
eq(resolveCurrentTaskId(999, tasks51, taskListTruncated(tasks51)), 999, '51 条截断列表：保留不在响应里的已选任务')

// 列表快照合并：列表接口不带 output/plan，但带最新任务/步骤状态。表驱动核对
// 「列表级字段覆盖、本地完整载荷保真」两侧边界。
const mergeLocal = fullTask()
const mergeSnapshot = fullTask({
  status: 'paused',
  goal: 'snapshot goal',
  summary: 'snapshot summary',
  updated_at: '2026-01-02T00:00:00Z',
  allowed_actions: ['resume'],
  revision: 9,
  plan_version: 4,
  plan: {},
  clarifications: [{ key: 'q-new', prompt: 'snapshot question', required: true }],
  proposed_plan: null,
  replan_feedback: 'snapshot feedback',
  replan_error: {
    code: 'replan_failed',
    message_key: 'errors.ai.workflowReplanFailed',
  },
  steps: [fullStep({
    step_key: 's1',
    status: 'completed',
    input: { sql: 'snapshot input' },
    output: { snapshot: true },
    form: { tool: 'snapshot.tool', fields: [], key_values: [] },
    impact: { target_type: 'snapshot.impact' },
    approval_digest: 'snapshot-digest',
    error_code: 'step_failed',
    error_message: 'snapshot error',
    error_message_en: 'snapshot error en',
    attempts: 4,
  }), fullStep({ step_key: 's3' })],
})
const mergeCases: Array<[string, unknown, unknown]> = [
  ['任务状态', 'paused', mergeTaskSnapshot(mergeLocal, mergeSnapshot).status],
  ['目标', 'snapshot goal', mergeTaskSnapshot(mergeLocal, mergeSnapshot).goal],
  ['摘要', 'snapshot summary', mergeTaskSnapshot(mergeLocal, mergeSnapshot).summary],
  ['更新时间', '2026-01-02T00:00:00Z', mergeTaskSnapshot(mergeLocal, mergeSnapshot).updated_at],
  ['allowed_actions', ['resume'], mergeTaskSnapshot(mergeLocal, mergeSnapshot).allowed_actions],
  ['revision', 9, mergeTaskSnapshot(mergeLocal, mergeSnapshot).revision],
  ['plan_version', 4, mergeTaskSnapshot(mergeLocal, mergeSnapshot).plan_version],
  ['澄清问题', 1, mergeTaskSnapshot(mergeLocal, mergeSnapshot).clarifications.length],
  ['重排提案', null, mergeTaskSnapshot(mergeLocal, mergeSnapshot).proposed_plan],
  ['重排说明', 'snapshot feedback', mergeTaskSnapshot(mergeLocal, mergeSnapshot).replan_feedback],
  ['重排失败信号', { code: 'replan_failed', message_key: 'errors.ai.workflowReplanFailed' },
    mergeTaskSnapshot(mergeLocal, mergeSnapshot).replan_error],
  ['步骤状态', 'completed', mergeTaskSnapshot(mergeLocal, mergeSnapshot).steps[0].status],
  ['步骤 digest', 'snapshot-digest', mergeTaskSnapshot(mergeLocal, mergeSnapshot).steps[0].approval_digest],
  ['步骤错误码', 'step_failed', mergeTaskSnapshot(mergeLocal, mergeSnapshot).steps[0].error_code],
  ['步骤错误文案', 'snapshot error', mergeTaskSnapshot(mergeLocal, mergeSnapshot).steps[0].error_message],
  ['步骤英文错误文案', 'snapshot error en', mergeTaskSnapshot(mergeLocal, mergeSnapshot).steps[0].error_message_en],
  ['步骤尝试次数', 4, mergeTaskSnapshot(mergeLocal, mergeSnapshot).steps[0].attempts],
]
for (const [label, expected, actual] of mergeCases) {
  eq(actual, expected, `快照合并覆盖${label}`)
}
const mergedOnce = mergeTaskSnapshot(mergeLocal, mergeSnapshot)
eq(mergedOnce.plan, { marker: 'local-plan' }, '快照 plan={} 不覆盖本地 plan')
eq(mergedOnce.steps[0].input, { sql: 'local input' }, '快照不覆盖本地步骤 input')
eq(mergedOnce.steps[0].output, { prefill: { kind: 'bank_op' } }, '快照不覆盖本地步骤 output')
eq(mergedOnce.steps[0].form?.tool, 'bank.op', '快照不覆盖本地步骤 form')
eq(mergedOnce.steps[0].impact?.target_type, 'bank_op', '快照不覆盖本地步骤 impact')
eq(mergedOnce.steps.map((item) => item.step_key), ['s1', 's2'], '本地独有步骤保留，快照不新增未知步骤')
const mergedSecond = mergeTaskSnapshot(mergedOnce, fullTask({
  status: 'completed', updated_at: '2026-01-03T00:00:00Z', allowed_actions: [],
  steps: [fullStep({ step_key: 's1', status: 'completed', attempts: 5 }), fullStep({ step_key: 's2', status: 'completed' })],
}))
eq(mergedSecond.status, 'completed', '第二次快照改状态后折叠卡拿到 completed')
eq(mergedSecond.steps[1].status, 'completed', '第二次快照推进同名步骤 s2')
eq(mergeTaskSnapshot(mergedOnce, mergeLocal) === mergedOnce, true,
  '旧 updated_at 的晚到快照复用原对象引用，不倒退状态')
eq(mergeTaskSnapshot(mergedOnce, mergedOnce) === mergedOnce, true,
  '无变化快照复用原对象引用，避免 watcher 循环')

// 补充信息区驳回的展开决策：选 B、写理由、折叠再展开，提交目标必须仍是 B。
eq(nextClarifyRejectTarget(true, null, '', ['a', 'b']), { stepKey: 'a', draft: '' }, '首次展开默认选第一个可驳回步骤')
eq(nextClarifyRejectTarget(false, 'b', 'reject B', ['a', 'b']), { stepKey: 'b', draft: 'reject B' }, '折叠不清空目标与理由')
eq(nextClarifyRejectTarget(true, 'b', 'reject B', ['a', 'b']), { stepKey: 'b', draft: 'reject B' }, '再次展开保留用户选的 B 与理由')
eq(nextClarifyRejectTarget(true, 'b', 'reject B', ['a']), { stepKey: 'a', draft: '' }, '原目标已不可驳回时重选并清空理由')
eq(nextClarifyRejectTarget(true, 'b', '   ', ['a', 'b']), { stepKey: 'a', draft: '' }, '空白理由不保留旧目标')
eq(nextClarifyRejectTarget(true, null, '', []), { stepKey: null, draft: '' }, '无步骤时目标为空')

eq(sortTasksForSummary([task(1, 'running', '2026-01-01'), task(2, 'pending', '2026-01-02')]).map((t) => t.id), [2, 1], '摘要按 updated_at 倒序')
eq(sortTasksForSummary([task(1, 'running', '2026-01-01'), task(2, 'pending', '2026-01-01')]).map((t) => t.id), [2, 1], '同一时刻按 id 倒序')
const unsorted = [task(1, 'running', '2026-01-01'), task(2, 'pending', '2026-01-02')]
sortTasksForSummary(unsorted)
eq(unsorted.map((t) => t.id), [1, 2], '排序不改变原数组')

eq(taskListTruncated([]), false, '空列表不标记截断')

// ---------------------------------------------------------------------------
// 源码守卫：TaskStepCard 的单焦点契约（Task 3）。
// 这些是模板/状态接线，纯函数测不到；用源码形状钉住，避免「多个动作块同时
// 渲染」「非当前卡继续轮询」这类回归静默通过。
// ---------------------------------------------------------------------------
const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const card = read('src/components/assistant/TaskStepCard.vue')

yes(/focusStepOf\(/.test(card), '卡片用 focusStepOf 选唯一焦点步骤')
yes(/taskFocusKind\(/.test(card), '卡片用 taskFocusKind 做状态焦点映射')
// 输入必须是当前任务状态：`task.value?.status ?? ''` 会在无任务时把''送进映射，
// 与「无任务不猜状态」的口径不同（控制器裁决 1）。
yes(/taskFocusKind\(task\.value\.status\)/.test(card), '焦点映射输入是当前任务状态')
yes(/class="tsc-statusbar"/.test(card), '执行步骤渲染为分段状态条')
yes(/aria-label="t\('aiAssistant\.v2StatusBarAria'\)"/.test(card)
  && /v2StatusSegmentAria/.test(card), '状态条有整体与逐段可访问名称（不靠颜色）')
// 修改/驳回合并到同一动作行后，判据从「独立驳回 div」收敛到驳回按钮本身：
// 只要按钮的 v-if 仍带 needs_clarification 门、点击仍走 toggleReject 即可。
const rejectActionMatch = card.match(
  /<el-button\s+v-if="([^"]*canRejectStep\(step\)[^"]*)"[\s\S]*?toggleReject\(step\)[\s\S]*?<\/el-button>/,
)
yes(!!rejectActionMatch && /task\.status !== 'needs_clarification'/.test(rejectActionMatch[1]),
  '澄清状态下逐步驳回按钮被禁用，驳回走补充信息区')
yes(/submitClarificationReject/.test(card), '补充信息区有独立驳回提交 handler')
yes(/answerV2Clarifications\(/.test(card), '提交补充信息仍走 answerV2Clarifications')
yes(/props\.pollEnabled/.test(card) && /props\.isCurrent/.test(card), '轮询同时受 isCurrent 与 pollEnabled 约束')
yes(/v-if="!isCurrent"/.test(card), '非当前任务卡渲染折叠态')
// 详情/动作块必须只包在焦点步骤模板内；没有这道 v-if，所有步骤会同时展开
// 编辑/审批/驳回（变异 2 专门验证这一点）。
yes(/<template v-if="step\.step_key === focusedStepKey">/.test(card), '详情/动作块只包在焦点步骤模板内')
// 锚定 syncPolling 体：全文件 presence 检查会命中 watch 里的 props 读取，
// 把 active 判据弱化成只看任务状态仍然全绿（变异 3）。
const syncPollingBody = bodyOf(card, 'function syncPolling()')
yes(/props\.isCurrent !== false/.test(syncPollingBody), 'syncPolling 体内约束 isCurrent')
yes(/props\.pollEnabled !== false/.test(syncPollingBody), 'syncPolling 体内约束 pollEnabled')
yes(/shouldSyncPolling\(/.test(syncPollingBody)
  && /activeStatuses: ACTIVE_TASK_STATUSES/.test(syncPollingBody),
  'syncPolling 用共享活跃状态常量 + 纯函数判据')
yes(!syncPollingBody.includes('replanFailed'),
  'syncPolling 不接受失败位（失败后仍需只读轮询）')

// 折叠卡只保留 goal + status + 步数 + 展开：summary / 进度 meter / 状态提示 /
// 参考图提示都只在当前任务卡渲染（spec §5）。
yes(/v-if="isCurrent !== false && task\?\.summary"/.test(card), 'summary 只在当前任务卡渲染')
yes(/v-if="isCurrent !== false" class="tsc-progress-row"/.test(card), '状态条只在当前任务卡渲染')
yes(/v-if="isCurrent !== false && focusHintKey"/.test(card), '状态提示只在当前任务卡渲染')
yes(/v-if="isCurrent !== false && referenceImages\?\.length"/.test(card), '参考图提示只在当前任务卡渲染')

// 逐步驳回：表单与按钮同门。只藏按钮不够——上一状态展开的 textarea 会残留，
// 让 needs_clarification 出现第二个驳回面。
yes(/<div\s+v-if="rejectOpen\[step\.step_key\] && task\.status !== 'needs_clarification'"/.test(card),
  '逐步驳回表单带澄清状态门')
// 两个驳回 textarea（补充信息区 / 逐步）都必须与后端 2000 上限同口径。
yes(countOf(card, ':maxlength="2000"') >= 2, '两个驳回 textarea 都限制 2000 字')

// 首挂载与展开 watch 的 isCurrent 约束必须落在各自函数体内：
// 全文件 presence 检查会被另一处同名读取骗过。
const mountedBody = bodyOf(card, 'onMounted(')
yes(/props\.isCurrent !== false/.test(mountedBody), 'onMounted 内非当前卡不发详情请求')
yes(/absorbSnapshot\(props\.initialTask\)/.test(mountedBody), 'onMounted 也走同一快照合并入口')
const pollWatchBody = bodyOf(card, 'watch([() => props.isCurrent, () => props.pollEnabled]')
yes(/props\.isCurrent !== false/.test(pollWatchBody), '轮询 watch 内以 isCurrent 约束展开刷新')
// 可驳回状态清单已收敛到 taskFocus.ts；必须锚定 canRejectStep 函数体，
// 证明卡片真的在判据里使用共享常量——全文件 presence 会被 import 与注释骗过，
// 手写第二份数组仍能假绿。
const canRejectStepBody = bodyOf(card, 'function canRejectStep(')
yes(/REJECTABLE_STEP_STATUSES\.includes\(step\.status\)/.test(canRejectStepBody)
  && /canTask\('reject'\)/.test(canRejectStepBody),
  'canRejectStep 体内使用共享 REJECTABLE_STEP_STATUSES + canTask(reject)')

// 高亮只能由 focusedStepKey 驱动：is-current 不能再给背景/边框，否则
// 「处理这一步」切到别的焦点时，默认当前步会同时亮起第二行。
// 2026-11-16：分页卡下 is-current 只剩序号色，不再有独立样式块也合法。
const currentStepCss = card.match(/\.tsc-step\.is-current\s*\{[^}]*\}/)?.[0] ?? ''
yes(currentStepCss === '' || (!/background/.test(currentStepCss) && !/border-color/.test(currentStepCss)),
  'is-current 不承载背景/边框高亮（最多保留序号色）')
yes(/\.tsc-step\.is-focused\s*\{[^}]*background:/.test(card), '焦点高亮只落在 is-focused')
const darkCssForCard = read('src/styles/dark.css')
const darkCurrentCss = darkCssForCard.match(/:root\[data-theme="dark"\] \.tsc-step\.is-current\s*\{[^}]*\}/)?.[0] ?? ''
yes(darkCurrentCss === '' || (!/background/.test(darkCurrentCss) && !/border-color/.test(darkCurrentCss)),
  '深色 is-current 也不承载背景/边框')

// 补充信息区驳回：展开决策必须走共享纯函数；提交必须有在途门。
const toggleClarifyRejectBody = bodyOf(card, 'function toggleClarifyReject()')
yes(/nextClarifyRejectTarget\(/.test(toggleClarifyRejectBody),
  'toggleClarifyReject 使用共享展开决策（保留用户选中的目标与理由）')
const submitClarifyRejectBody = bodyOf(card, 'async function submitClarificationReject()')
yes(/if \(clarifyRejectSubmitting\.value\) return/.test(submitClarifyRejectBody),
  '驳回提交体内先挡重复提交')
yes(/clarifyRejectSubmitting\.value = true/.test(submitClarifyRejectBody)
  && /finally[\s\S]*clarifyRejectSubmitting\.value = false/.test(submitClarifyRejectBody),
  '驳回提交期间置在途并在 finally 复位')
yes(/:loading="clarifyRejectSubmitting"/.test(card)
  && /:disabled="clarifyRejectSubmitting \|\|/.test(card),
  '驳回按钮绑定 loading 与 disabled')

// ---------------------------------------------------------------------------
// 任务卡重设计（2026-11-16）：文档化摘要 / 单一状态图标 / 分页计划卡。
// ---------------------------------------------------------------------------
yes(/v-html="renderPlanSummaryDoc\(task\.summary, summaryLabels\)"/.test(card),
  '摘要走文档化渲染器（小标题 + 缩进正文）')
yes(/plan: t\('aiAssistant\.v2DocPlan'\)/.test(card)
  && /steps: t\('aiAssistant\.v2DocSteps'\)/.test(card)
  && /note: t\('aiAssistant\.v2DocNote'\)/.test(card),
  '三个小标题走 i18n（英文界面不显示中文块名）')
const summaryModule = read('src/components/assistant/planSummary.ts')
yes(/class="tsc-doc-title"/.test(summaryModule) && /class="tsc-doc-body"/.test(summaryModule),
  'planSummary 产出小标题与缩进正文节点')

// 状态只保留一处：卡头单一图标（可访问名称），步骤行不再有文字状态 tag。
const headMetaStart = card.indexOf('class="tsc-head-meta"')
const headMeta = headMetaStart >= 0 ? card.slice(headMetaStart, card.indexOf('</div>', headMetaStart)) : ''
yes(/class="tsc-status-icon"/.test(headMeta) && /role="img"/.test(headMeta)
  && /:aria-label="statusLabel\(task\.status\)"/.test(headMeta),
  '卡头状态是带可访问名称的单一图标')
yes(countOf(card, 'class="tsc-status-icon"') === 1, '整卡只有一处任务状态图标（同一状态不出现两遍）')
yes(!/statusType\(/.test(card) && !/\{\{ statusLabel\(step\.status\) \}\}/.test(card),
  '步骤行不再渲染文字状态 tag（状态语义交给状态条图标/颜色）')
yes(/function segmentAria\(step: V2Step\)[\s\S]{0,240}v2StatusSegmentAria/.test(card),
  '状态条每段有「步骤名 + 状态」读屏文案')

// 状态条：分段按钮 + aria-current；颜色语义由 taskStatus.ts 单一真源提供。
yes(/class="tsc-statusbar"/.test(card) && /class="tsc-statusbar-seg"/.test(card)
  && /:aria-current="index === pageIndex \? 'step' : undefined"/.test(card),
  '执行步骤是分段状态条且当前页段有 aria-current')
yes(/@click="goToStep\(index\)"/.test(card), '状态条分段可点跳到该步')
// 当前页标记是圆点（2026-11-16 用户裁决）：原描边环被状态条容器的
// overflow-x:auto 裁掉左侧，视觉也不如圆点。圆点必须绑定 pageIndex
// （翻页时跟随），不得再绑定 focusedStepKey（焦点维度只由步骤行高亮
// 与读屏后缀表达）。
const statusbarAt = card.indexOf('class="tsc-statusbar"')
const statusbarBlock = statusbarAt >= 0 ? card.slice(statusbarAt, card.indexOf('</nav>', statusbarAt)) : ''
yes(/<span v-if="index === pageIndex" class="tsc-statusbar-current"/.test(statusbarBlock),
  '当前页段用圆点标记，且绑定 pageIndex（翻页时跟随）')
yes(!/focusedStepKey/.test(statusbarBlock), '状态条不得再出现焦点维度（圆点只标当前页）')
yes(/\.tsc-statusbar-current \{[^}]*width:4px/.test(card),
  '当前页圆点有可见尺寸（4px）')
yes(!/\.tsc-statusbar-seg\.is-active \.tsc-statusbar-bar/.test(card),
  '描边环已移除（曾被容器 overflow 裁掉左侧）')
yes(!/class="tsc-focus-tag"/.test(card), '标题右侧的「当前焦点」文字标签已移除')
yes(/v2FocusSegmentSuffix/.test(card), '焦点段的读屏文案追加「当前焦点」')
// 变异实证（2026-11-16）：只钉 class + i18n 键存在时，把 v-if 改成 false
// 仍全绿——审批门永久消失。条件与文案都必须绑 gateText(step)。
const gateAt = card.indexOf('class="tsc-gate"')
const gateBlock = gateAt >= 0 ? card.slice(gateAt, card.indexOf('</p>', gateAt)) : ''
yes(/<p v-if="gateText\(step\)" class="tsc-gate" :class="gateTone\(step\)"/.test(card)
  && /class="tsc-gate-icon"/.test(gateBlock)
  && /\{\{ gateText\(step\) \}\}/.test(gateBlock)
  && /v2ApprovalRequired/.test(card) && /v2ApproveAfterDeps/.test(card),
  '审批门单独成块着色（v-if 与文案都读 gateText），缺依赖/缺数据源有独立文案')
yes(/statusVisual\(step\.status\)\.tone/.test(card), '分段颜色来自 statusVisual 共享映射')
// 变异实证（2026-11-16 审计 P1）：本轮新样式被同文件后面的遗留规则覆盖，
// 深色下 11px #64748b 落到卡片底色不足 4.5:1。同特异度后置声明必胜。
yes(countOf(card, '.tsc-step-preview {') === 1,
  '预览排版只有一处定义（后置同特异度规则会覆盖字色/字号）')

// 查看面板 = 文档块：标题 + 缩进正文；说明问题面板同一语言。
const rejectPanel = card.match(/class="tsc-reject"[\s\S]*?<\/div>\s*<\/div>/)?.[0] ?? ''
yes(/class="tsc-block-title"[\s\S]{0,80}v2Reject/.test(card),
  '说明问题面板以小标题开头（与查看面板同一文档语言）')
yes(/class="tsc-block-body tsc-reject-body"/.test(rejectPanel)
  && /tsc-reject-hint/.test(rejectPanel) && /autosize/.test(rejectPanel),
  '说明问题面板：缩进正文 + 解释提交后重排 + 自适应高度')
const rejectActs = rejectPanel.match(/<div class="tsc-reject-acts">[\s\S]*?<\/div>/)?.[0] ?? ''
// 2026-11-16 用户实拍：上方「说明问题」按钮展开后已显示向上箭头并带 aria-expanded，
// 面板内再放「取消」是同一动作的第二份入口。
yes(rejectActs.length > 0 && /submitReject\(step\)/.test(rejectActs)
  && !/toggleReject\(step\)|actionCancel/.test(rejectActs),
  '说明问题面板只保留提交动作（收起复用上方按钮，不重复放取消）')
yes(/aria-controls="rejectOpen\[step\.step_key\] \? rejectId\(step\) : undefined"/.test(card),
  '说明问题按钮 aria-controls 只在展开时指向本步面板')
const detailIdBody = bodyOf(card, 'function detailId(step: V2Step): string')
yes(/task\.value\?\.id[\s\S]{0,40}props\.taskId/.test(detailIdBody),
  '面板 id 带任务 id（step_key 跨任务卡会撞 IDREF）')

// 长正文（2k 前缀）必须在展开查看时拉全文：面板标题承诺「将执行的字段」，
// 展示截断值却在批准时执行全文 = 误导（审计 P1）。
const toggleBody = bodyOf(card, 'async function toggleDetail(step: V2Step)')
const loadAt = toggleBody.indexOf('await loadStepBody(step)')
const openAt = toggleBody.indexOf('contentOpen.value = {')
yes(loadAt >= 0 && openAt > loadAt,
  '展开查看先拉全文再展开（截断正文不会冒充完整字段）')
const formValuesBody = bodyOf(card, 'function formValues(step: V2Step): Record<string, unknown>')
yes(/stepBodyOverride\(step\)/.test(formValuesBody) && /response_body/.test(formValuesBody),
  'formValues 用全文覆盖 response_body（查看/编辑/批准同源）')

// 二轮审计 P1：revision 前进后，已展开的长正文不能静默退回 2k 前缀——
// 面板仍开着、批准仍可用，而批准执行的是服务端全文。
const loadBody = bodyOf(card, 'async function loadStepBody(step: V2Step): Promise<boolean>')
const bodyAwaitAt = loadBody.indexOf('await getV2StepBody')
const bodyRevAt = loadBody.indexOf('const revision =')
yes(bodyRevAt >= 0 && bodyAwaitAt > bodyRevAt
  && /task\.value\?\.id !== taskId \|\| \(task\.value\.revision \?\? 1\) !== revision/.test(loadBody),
  '全文请求先钉发起时 revision，晚到的旧正文不贴新 revision 标签')
const refetchBody = bodyOf(card, 'async function refetchOpenBody(step: V2Step): Promise<void>')
yes(/delete open\[step\.step_key\]/.test(refetchBody)
  && /task\.value\?\.id !== taskId \|\| \(task\.value\.revision \?\? 1\) !== revision/.test(refetchBody),
  'revision 变化后已展开正文按新 revision 重拉，失败则收起面板')
const applyTaskBody = bodyOf(card, 'async function applyTask(next: V2Task): Promise<void>')
const resetRevisionBody = bodyOf(card, 'function resetAfterRevision(next: V2Task): void')
yes(/const revisionChanged = sameTask/.test(applyTaskBody)
  && /if \(revisionChanged\) resetAfterRevision\(next\)/.test(applyTaskBody)
  && /formBodies\.value = \{\}/.test(resetRevisionBody)
  && /ElMessage\.info\(t\('aiAssistant\.v2TaskUpdatedReset'\)\)/.test(resetRevisionBody)
  && /refetchOpenBody\(step\)/.test(resetRevisionBody),
  'revision 前进时旧全文/旧草稿失效并提示重开（不拿旧基线覆盖新计划）')
yes(/aria-controls="contentOpen\[step\.step_key\] \? detailId\(step\) : undefined"/.test(card),
  '查看按钮 aria-controls 只在展开时指向本步面板')
const rejectIdBody = bodyOf(card, 'function rejectId(step: V2Step): string')
yes(/task\.value\?\.id[\s\S]{0,40}props\.taskId/.test(rejectIdBody),
  '驳回面板 id 也带任务 id（跨卡不撞 IDREF）')
yes(!/\.tsc-step-preview\s*,/.test(darkCssForCard),
  '深色样式不再单独接管预览块（与组件内唯一规则同源）')

// 分页计划卡：上下步按钮 + 页码 + 单页渲染；焦点推进时页码跟随。
yes(/class="tsc-plan-card"/.test(card) && /class="tsc-plan-card-nav"/.test(card),
  '计划区是一张带翻页头的卡片')
yes(/:disabled="pageIndex <= 0"/.test(card) && /:disabled="pageIndex >= task\.steps\.length - 1"/.test(card),
  '上一步/下一步在首末页禁用')
// 只断言「全文件里出现隐藏类」不 sound：类挪到页码 span 上也全绿。锚定 nav 块，
// 并要求类与 disabled 出现在同一个按钮标签上；注释掉的 CSS 也不算实现。
const planNav = divBlockAt(
  card,
  card.indexOf('<div v-if="task.steps.length > 1" class="tsc-plan-card-nav">'),
)
const navButtonTags = [...planNav.matchAll(/<el-button[\s\S]*?\/>/g)].map((m) => m[0])
const prevButtonTag = navButtonTags.find((tag) => tag.includes('@click="prevStep"')) ?? ''
const nextButtonTag = navButtonTags.find((tag) => tag.includes('@click="nextStep"')) ?? ''
yes(/:disabled="pageIndex <= 0"/.test(prevButtonTag)
  && /'is-edge-hidden': pageIndex <= 0/.test(prevButtonTag),
  '上一步在首页禁用且不展示（禁用态作为兜底）')
yes(/:disabled="pageIndex >= task\.steps\.length - 1"/.test(nextButtonTag)
  && /'is-edge-hidden': pageIndex >= task\.steps\.length - 1/.test(nextButtonTag),
  '下一步在末页禁用且不展示（禁用态作为兜底）')
yes(countOf(planNav, 'is-edge-hidden') === 2,
  '隐藏类只出现在左右两个翻页按钮上')
const cardNoComments = stripComments(card)
yes(/\.tsc-plan-card-nav :deep\(\.is-edge-hidden\)\s*\{\s*visibility\s*:\s*hidden\s*;?\s*\}/.test(cardNoComments),
  '隐藏箭头用 visibility 保留槽位（页码与另一侧箭头不跳动）')
yes(/<style scoped>/.test(card), '样式块仍是 scoped（:deep 依赖它编译）')
yes(/v-for="step in pagedSteps"/.test(card), '计划卡每页只渲染 pagedSteps（当前页一步）')
const pagedBody = bodyOf(card, 'const pagedSteps = computed<V2Step[]>(()')
yes(/task\.value\?\.steps\[pageIndex\.value\]/.test(pagedBody) && /\[step\]/.test(pagedBody),
  'pagedSteps 只取当前页一步（按后端原始顺序，不因焦点重排）')
const focusPageWatch = bodyOf(card, 'watch(focusedStepKey')
yes(/pageIndex\.value = index/.test(focusPageWatch), '焦点推进时页码跟随')
const pageClampWatch = bodyOf(card, 'watch(() => task.value?.steps.length ?? 0')
yes(/pageIndex\.value = clampPageIndex\(pageIndex\.value, length\)/.test(pageClampWatch),
  '计划增删后页码夹逼，不停在已不存在的页（走共享纯函数）')
// 行为级边界：4→1 / 4→0 / 负页码 / 首末页都夹到合法区间。
eq(clampPageIndex(3, 4), 3, '夹逼：末页保持')
eq(clampPageIndex(3, 1), 0, '夹逼：4 步缩到 1 步 → 0')
eq(clampPageIndex(3, 0), 0, '夹逼：0 步 → 0')
eq(clampPageIndex(-1, 4), 0, '夹逼：负页码 → 0')
eq(clampPageIndex(9, 4), 3, '夹逼：超末页 → length-1')
const taskIdWatchBody = bodyOf(card, 'watch(() => props.taskId')
yes(/pageIndex\.value = 0/.test(taskIdWatchBody) && /focusedStepKeyOverride\.value = null/.test(taskIdWatchBody),
  '任务切换同时重置页码与焦点')
const statusWatchBody = bodyOf(card, 'watch(() => task.value?.status')
yes(/focusedStepKeyOverride\.value = null/.test(statusWatchBody),
  '任务状态推进重置焦点（页码由焦点 watch 跟随）')
const compactAt = card.indexOf('class="tsc-compact"')
const currentBranchAt = card.indexOf('<template v-else>', compactAt)
const planCardAt = card.indexOf('class="tsc-plan-card"')
yes(compactAt >= 0 && currentBranchAt > compactAt && planCardAt > currentBranchAt,
  '计划卡只出现在当前展开卡（折叠卡保持单行步数 + 展开）')

// 旧「完整计划」浮层已由分页卡取代：组件、入口与状态都下线。
yes(!/shouldOfferPlanDetail|TaskPlanDetail|v2DetailOpen|detailOpen/.test(card),
  '完整计划浮层已下线（不再 import 详情组件/保留开关状态）')
yes(!existsSync(`${root}src/components/assistant/TaskPlanDetail.vue`),
  'TaskPlanDetail.vue 已删除（不留死组件）')

// ---------------------------------------------------------------------------
// 多任务摘要条与共享轮询（Task 5）。
// 服务端任务列表是事实源；dock 持有一个列表轮询，只有当前任务卡轮询详情。
// ---------------------------------------------------------------------------
const v2Api = read('src/api/aiAssistantV2.ts')
const listBody = v2Api.match(/export async function listV2Tasks\([\s\S]*?\n\}/)?.[0] ?? ''
const getTaskBody = v2Api.match(/export async function getV2Task\([\s\S]*?\n\}/)?.[0] ?? ''
yes(/conversation_id/.test(listBody) && /api\.get<V2Task\[\]>/.test(listBody), 'listV2Tasks 走现有任务列表接口并透传 conversation_id')
yes(/options\?:\s*\{\s*silent\?:\s*boolean\s*\}/.test(listBody)
  && /silent:\s*options\?\.silent/.test(listBody), 'listV2Tasks 支持 silent 选项')
yes(/options\?:\s*\{\s*silent\?:\s*boolean\s*\}/.test(getTaskBody)
  && /silent:\s*options\?\.silent/.test(getTaskBody), 'getV2Task 支持 silent 选项')

const bar = read('src/components/assistant/TaskSummaryBar.vue')
yes(/aria-current/.test(bar), '摘要条标记当前任务')
yes(/emit\('select'/.test(bar), '摘要条可切换当前任务')
yes(/v2TaskSummaryError/.test(bar) && /v2TaskSummaryTruncated/.test(bar), '摘要条有失败与截断降级')

const dock = read('src/components/assistant/AiAssistantDock.vue')
yes(/const currentTaskId = ref/.test(dock), 'dock 持有 currentTaskId')
yes(/listV2Tasks\(/.test(dock) && /resolveCurrentTaskId\(/.test(dock), 'dock 以服务端列表为事实源')
yes(/setInterval\([\s\S]{0,80}refreshTaskList/.test(dock), 'dock 只有一个任务列表定时器')
const intervals = dock.match(/setInterval\(/g) ?? []
yes(intervals.length === 1, `dock 只有一个 setInterval（实际 ${intervals.length}）`)
yes(/:poll-enabled="currentTaskId === m\.taskId"/.test(dock), '只有当前任务卡启用详情轮询')
yes(/taskImages\.value\.set\(result\.task\.id, pendingImageMeta\(\)\)/.test(dock), '本地规划成功时缓存 taskId → images')
yes(!/viewMode|tasksTab|session-modes/.test(dock), '不恢复顶层任务页签')
yes(/listV2Tasks\(conversationId, \{ silent: true \}\)/.test(dock), '列表轮询调用 silent')
yes(/getV2Task\(props\.taskId, \{ silent: true \}\)/.test(card)
  && /getV2Task\(task\.value\.id, \{ silent: true \}\)/.test(card),
  '卡片轮询/自动刷新调用 silent')

// 会话代际守卫（控制器补充决策 1）：A 会话的晚到响应不得回填 B 会话。
const refreshTaskListBody = bodyOf(dock, 'async function refreshTaskList()')
yes(/const conversationId = store\.conversationId/.test(refreshTaskListBody), '列表请求前捕获会话 id')
yes(/const sequence = \+\+taskListSeq/.test(refreshTaskListBody), '列表请求前推进代际序号')
yes(/sequence !== taskListSeq/.test(refreshTaskListBody), '晚到的列表响应按代际丢弃')
yes(/if \(store\.conversationId !== conversationId\) return/.test(refreshTaskListBody), '成功响应只回填发起它的会话')
yes(/resolveCurrentTaskId\(\s*currentTaskId\.value,\s*list,\s*taskListTruncatedValue\(list\),?\s*\)/.test(refreshTaskListBody),
  '列表回填把截断状态传给 resolveCurrentTaskId')
const resetTaskStateBody = bodyOf(dock, 'function resetTaskState()')
yes(/taskListSeq \+= 1/.test(resetTaskStateBody), '会话切换清空列表时推进代际序号')
yes(/taskListInFlight = false/.test(resetTaskStateBody) && /taskListLoading\.value = false/.test(resetTaskStateBody),
  '会话切换清空列表时重置在途与 loading')

// 摘要条失败也要可见（spec §6：列表失败显示「状态暂不可用」；补充决策 2）。
yes(/v-if="taskList\.length > 1 \|\| taskListError"/.test(dock), '只有一个任务但列表失败时摘要条仍渲染')

// 每任务请求去重（控制器补充决策 3）：轮询与展开同时触发 refresh 时只允许一个在途请求。
const refreshBody = bodyOf(card, 'async function refresh()')
yes(/if \(refreshInFlightFor === props\.taskId\) return/.test(refreshBody), 'refresh 按 taskId 跳过在途重复请求')
yes(/refreshInFlightFor = props\.taskId/.test(refreshBody), 'refresh 请求开始记录在途 taskId')
yes(/finally[\s\S]*refreshInFlightFor === props\.taskId[\s\S]*refreshInFlightFor = null/.test(refreshBody),
  'refresh 结束后只清理自己任务的在途标记')
yes(/loadFailed\.value = false/.test(refreshBody)
  && /sequence === refreshSequence\) loadFailed\.value = true/.test(refreshBody),
  '首次 GET 失败只在序号仍当前时置 loadFailed')
const retryLoadBody = bodyOf(card, 'function retryLoad()')
yes(/loadFailed\.value = false/.test(retryLoadBody) && /void refresh\(\)/.test(retryLoadBody),
  'loadFailed 后提供可重试入口')
// 列表快照不得成为当前卡的状态源：列表载荷 include_output=False，提前合并会把
// 步骤标 completed 却丢 output.prefill，完整 GET 之后不再自动代填（复核 I-1）。
const absorbSyncGuardBody = bodyOf(card, 'function absorbSnapshot(')
yes(/props\.isCurrent !== false && task\.value != null\) return/.test(absorbSyncGuardBody),
  '当前卡已有全量轮询时忽略列表快照')
const mergeTaskCardsGuardBody = bodyOf(dock, 'function mergeTaskCardsWithList(')
yes(/if \(card\.id === currentTaskId\.value\) return card/.test(mergeTaskCardsGuardBody),
  'dock 不把列表快照合进当前卡的完整任务')
yes(/v-else-if="!task"[\s\S]{0,400}v2TaskLoadFailed/.test(card)
  && /v-if="!task && !loadFailed && !listFailed"/.test(card)
  && /v2TaskLoadRetry/.test(card)
  && /:icon="RefreshLeft"/.test(card) && /v2TaskSummaryError/.test(card),
  '无快照卡有行内加载失败文案 + 图标重试，并消费 listFailed')

// 自动 replan 每 3s 触发：必须静默，失败后停止自动重试；显式重试保留非静默反馈。
const driveReplanBody = bodyOf(card, 'async function driveReplan(')
yes(/runV2Replan\(current\.id, \{ silent: !explicit \}\)/.test(driveReplanBody)
  && /replanFailed\.value = true/.test(driveReplanBody),
  '自动 replan 传 silent，失败落卡内状态')
const pollTickBody = bodyOf(card, 'async function pollTick()')
// 合同变更（2026-11-21）：失败后不再停轮询，而是降级只读 GET；显式重试才 POST。
yes(/replanPollAction\(current\.status, replanFailed\.value\)/.test(pollTickBody)
  && /action === 'refresh'[\s\S]{0,160}await refresh\(\)/.test(pollTickBody),
  '自动 replan 失败后降级只读轮询（GET），不再次 POST')
const retryReplanBody = bodyOf(card, 'async function retryReplan()')
yes(/driveReplan\(true\)/.test(retryReplanBody), '用户显式重试走非静默 driveReplan(true)')
yes(/v2ReplanFailed/.test(card) && /v2ReplanRetry/.test(card), 'replan 失败在卡内有文案与重试按钮')

// 触控目标与 impact 计数 class（复核点名，2026-11-14 fix round 2）。
yes(/class="tsc-switch-step"/.test(card)
  && /\.tsc-switch-step\s*\{[^}]*min-height:\s*24px[^}]*padding:\s*4px 6px/.test(card),
  '「切换步骤」链接按钮至少 24px 高')
yes(/\.ai-task-summary-list\s*\{[^}]*gap:\s*8px/.test(bar), '摘要条 chip 间距 8px')

// 折叠卡「展开以刷新」（spec §5；控制器补充决策 4）：状态来自列表快照，展开才拉详情。
const compactStart = card.indexOf('class="tsc-compact"')
const compactBlock = compactStart >= 0
  ? card.slice(compactStart, card.indexOf('<template v-else>', compactStart))
  : ''
yes(/v-if="task && ACTIVE_TASK_STATUSES\.includes\(task\.status\)"/.test(compactBlock)
  && /v2TaskSummaryExpandToRefresh/.test(compactBlock),
  '折叠的活跃任务提示「展开以刷新」')

// 历史恢复/列表失败：卡片的快照与列表就绪信号必须能从 dock 传入，
// 否则非当前历史卡永远停在骨架屏（评审 Important，修复轮 1）。
const cardTagStart = dock.indexOf('<TaskStepCard')
const cardTag = cardTagStart >= 0 ? dock.slice(cardTagStart, dock.indexOf('/>', cardTagStart) + 2) : ''
yes(/:list-ready="taskListReady"/.test(cardTag), 'dock 向任务卡传入列表就绪信号')
yes(/:list-failed="taskListError"/.test(cardTag), 'dock 向任务卡传入列表失败信号')
yes(/const taskListReady = ref\(false\)/.test(dock), 'taskListReady 初值为 false')
yes(/finally[\s\S]*taskListReady\.value = true/.test(refreshTaskListBody),
  '列表请求结束（成功或失败）后标记就绪')
yes(/taskListReady\.value = false/.test(resetTaskStateBody), '会话切换重置列表就绪信号')

// 快照晚到：同 id 的列表快照必须合并，不能只在空卡时消费；列表摘要不得覆盖
// 本地 plan/input/output/form/impact（纯函数表驱动用例已在上方覆盖）。
const absorbSnapshotBody = bodyOf(card, 'function absorbSnapshot(')
yes(/task\.value\.id !== snapshot\.id/.test(absorbSnapshotBody)
  && /mergeTaskSnapshot\(task\.value, snapshot\)/.test(absorbSnapshotBody)
  && /merged !== task\.value/.test(absorbSnapshotBody),
  'absorbSnapshot 合并同 id 快照且无变化不 applyTask')
const initialTaskWatchBody = bodyOf(card, 'watch(() => props.initialTask')
yes(/absorbSnapshot\(snapshot\)/.test(initialTaskWatchBody),
  'initialTask 晚到时走快照合并（不再只补空卡）')
// 列表就绪且无快照、非当前（或列表失败）的卡补拉一次详情；refresh 自带在途去重。
const listReadyWatchAt = card.indexOf('watch(() => props.listReady')
const listReadyWatch = listReadyWatchAt >= 0 ? card.slice(listReadyWatchAt, listReadyWatchAt + 500) : ''
const listReadyWatchBody = bodyOf(card, 'watch(() => props.listReady')
yes(/immediate:\s*true/.test(listReadyWatch),
  'listReady watcher 挂载即执行（关面板重开/超 50 条历史不会停在 skeleton）')
yes(/!ready/.test(listReadyWatchBody) && /task\.value != null/.test(listReadyWatchBody)
  && /props\.initialTask/.test(listReadyWatchBody)
  && /void refresh\(\)/.test(listReadyWatchBody),
  '列表就绪后无快照的卡补拉一次详情')
yes(/mergeTaskCardsWithList\(list\)/.test(refreshTaskListBody),
  'dock 每轮列表把快照合入 taskCards（否则缓存会遮住列表快照）')
const mergeCardsBody = bodyOf(dock, 'function mergeTaskCardsWithList(')
yes(/mergeTaskSnapshot\(card, snapshot\)/.test(mergeCardsBody)
  && /merged !== card/.test(mergeCardsBody) && /changed/.test(mergeCardsBody),
  'dock 侧合并复用 taskFocus 纯函数且无变化不换引用')

// ---------------------------------------------------------------------------
// 本地素材边界卡（Task 6）：只在 0 步兜底分支追加行动卡。
// 回答仍由 /stream 流式返回，卡片不替换回答、不重复调用 /v2/plan。
// ---------------------------------------------------------------------------
const materialCard = read('src/components/assistant/MaterialBoundaryCard.vue')
yes(/defineProps<\{[\s\S]*fileName\?:/.test(materialCard), '素材卡接收文件名称')
yes(/emit\('open-assets'/.test(materialCard) && /emit\('replan'/.test(materialCard), '素材卡提供去上传与回填重规划两个动作')
yes(/emit\('dismiss'/.test(materialCard), '素材卡可关闭')
yes(!/planV2Task/.test(materialCard), '素材卡自己不调用 /v2/plan')
yes(!/<img|v-html|https?:\/\//.test(materialCard), '素材卡不渲染图片或 URL')
yes(/role="note"/.test(materialCard), '素材卡有 note 语义')
yes(/aria-label="t\('aiAssistant\.close'\)"/.test(materialCard), '关闭按钮有可访问名称')
// 390px 窄屏：不写死宽度，长文件名可折行，按钮可换行。
yes(/max-width:\s*100%/.test(materialCard) && /min-width:\s*0/.test(materialCard), '素材卡按容器收窄')
yes(/overflow-wrap:\s*anywhere/.test(materialCard), '长文件名可折行')
yes(/flex-wrap:\s*wrap/.test(materialCard), '窄屏按钮可换行')
yes(!/(?:^|[\s;{])width:\s*\d+px/.test(materialCard), '素材卡不写死宽度')

yes(/missingAssetName\(result\.context_missing\)/.test(dock), 'dock 只用 kind=asset 判据触发素材卡')
yes(/kind !== 'asset'/.test(dock), '通用缺失实体 notice 排除 asset，避免与素材卡重复')
yes(/materialBoundary\.value = \{/.test(dock), '命中后写入临时素材边界状态')
yes(/dropLocal\(\)[\s\S]{0,400}materialBoundary/.test(dock) || /materialBoundary[\s\S]{0,400}dropLocal\(\)/.test(dock), '素材卡状态与 0 步兜底在同一分支内')
yes(/name: 'workbench-assets'/.test(dock), '去上传跳当前项目资源库')
// 清空必须落在各自函数体内：全文件 presence 会被声明/另一处清理骗过（变异 3）。
const submitBody = bodyOf(dock, 'async function submit()')
const invalidateTaskListBody = bodyOf(dock, 'function invalidateTaskListResponses()')
yes(/taskListSeq \+= 1/.test(invalidateTaskListBody)
  && /taskListInFlight = false/.test(invalidateTaskListBody)
  && /taskListLoading\.value = false/.test(invalidateTaskListBody),
  '作废列表响应同时清在途/loading，避免旧 finally 卡死后续刷新')
const newTaskFocusAt = submitBody.indexOf('currentTaskId.value = result.task.id')
const invalidateListAt = submitBody.indexOf('invalidateTaskListResponses()')
const refreshAfterNewTaskAt = submitBody.indexOf('void refreshTaskList()')
yes(newTaskFocusAt >= 0 && invalidateListAt > newTaskFocusAt
  && refreshAfterNewTaskAt > invalidateListAt,
  '新任务设置 currentTaskId 后作废在途列表响应，再发起列表刷新')
const newChatBody = bodyOf(dock, 'function startNewChat()')
const selectConvBody = bodyOf(dock, 'function onSelectConversation(')
yes(/materialBoundary\.value = null/.test(submitBody), 'submit 开头清空素材卡')
yes(/materialBoundary\.value = null/.test(newChatBody), '新开话清空素材卡')
yes(/materialBoundary\.value = null/.test(selectConvBody), '切换会话清空素材卡')
// 只写一次：boundary / permission_denied / generation 分支不得也挂素材卡。
yes(countOf(dock, 'materialBoundary.value = {') === 1, '素材卡状态只在 0 步分支写入一次')
// notice 取名必须来自排除 asset 的集合（变异 4：改回 missing 后本断言红）。
yes(/const otherMissing = missing\.filter\(\(m\) => m\.kind !== 'asset'\)/.test(dock), 'notice 使用排除 asset 的集合')
yes(/const names = otherMissing/.test(dock), 'notice 名字只从非 asset 项生成')

const openAssetsBody = bodyOf(dock, 'function openMaterialAssets()')
yes(/store\.context\?\.project_id \?\? Number\(route\.params\.id\)/.test(openAssetsBody), '项目 id 取 store.context 或路由参数')
yes(/Number\.isFinite\(projectId\) && projectId > 0/.test(openAssetsBody), '只有有效项目 id 才跳转')
yes(/router\.push\(\{ name: 'workbench-assets', params: \{ id: projectId \} \}\)/.test(openAssetsBody), '跳当前项目资源库')
yes(/v2MaterialNeedProject/.test(openAssetsBody), '无项目时提示并保留卡片')

const replanMaterialBody = bodyOf(dock, 'function replanMaterialBoundary()')
yes(/draft\.value = materialBoundary\.value\.text/.test(replanMaterialBody), '素材卡回填输入框')
yes(/materialBoundary\.value = null/.test(replanMaterialBody), '回填后清空素材卡')
yes(/focusComposer\(\)/.test(replanMaterialBody), '回填后聚焦输入框')

// 位置：卡片在 .ai-body 的消息 v-for 结束之后、.ai-body 结束之前。
const dockBodyStart = dock.indexOf('<div ref="bodyEl" class="ai-body">')
const dockBodyBlock = dockBodyStart >= 0 ? divBlockAt(dock, dockBodyStart) : ''
const materialTagAt = dockBodyBlock.indexOf('<MaterialBoundaryCard')
yes(materialTagAt > dockBodyBlock.lastIndexOf('</template>')
  && /v-if="materialBoundary"[\s\S]{0,320}:file-name="materialBoundary\.fileName"[\s\S]{0,320}@open-assets="openMaterialAssets"[\s\S]{0,320}@replan="replanMaterialBoundary"[\s\S]{0,320}@dismiss="materialBoundary = null"/.test(materialTagAt >= 0 ? dockBodyBlock.slice(materialTagAt) : ''),
  '素材卡在消息循环之后、.ai-body 内，props/emits 完整')

// 六个中英文键：同键、非空（parity 另跑，这里钉素材卡自己的文案面）。
const zhAssistant = read('src/locales/zh-CN/aiAssistant.ts')
const enAssistant = read('src/locales/en/aiAssistant.ts')
for (const key of [
  'v2MaterialTitle', 'v2MaterialBody', 'v2MaterialGenericName',
  'v2MaterialOpenAssets', 'v2MaterialReplan', 'v2MaterialNeedProject',
]) {
  yes(new RegExp(`${key}:\\s*'[^']+'`).test(zhAssistant)
    && new RegExp(`${key}:\\s*'[^']+'`).test(enAssistant), `中英文都有 ${key}`)
}

// 文案：实际流程没有监听上传完成，用户必须显式再发送一次；不能承诺自动继续。
const zhMaterialBody = zhAssistant.match(/v2MaterialBody:\s*'([^']*)'/)?.[1] ?? ''
const enMaterialBody = enAssistant.match(/v2MaterialBody:\s*'([^']*)'/)?.[1] ?? ''
yes(/再发送一次/.test(zhMaterialBody) && !/上传后我会/.test(zhMaterialBody),
  '中文素材卡要求用户再发送一次，不承诺自动继续')
yes(/send this request again/.test(enMaterialBody) && !/I will continue/.test(enMaterialBody),
  '英文素材卡要求用户再发送一次，不承诺自动继续')
const zhMaterialReplan = zhAssistant.match(/v2MaterialReplan:\s*'([^']*)'/)?.[1] ?? ''
const enMaterialReplan = enAssistant.match(/v2MaterialReplan:\s*'([^']*)'/)?.[1] ?? ''
yes(/再发送一次/.test(zhMaterialReplan) && /send again/i.test(enMaterialReplan),
  '回填按钮文案明确再发送一次')

// spec §6：触控目标 >= 24×24 CSS px，相邻按钮间距 >= 8px。
const materialCloseCss = materialCard.match(/\.ai-material-close\s*\{[^}]*\}/)?.[0] ?? ''
yes(/min-width:\s*24px/.test(materialCloseCss) && /min-height:\s*24px/.test(materialCloseCss),
  '关闭按钮触控目标至少 24×24')
const materialActionsCss = materialCard.match(/\.ai-material-actions\s*\{[^}]*\}/)?.[0] ?? ''
yes(/gap:\s*8px/.test(materialActionsCss), '素材卡按钮间距至少 8px')

// ---------------------------------------------------------------------------
// i18n 收口（Task 7）：Task 3-6 新增的文案键在 zh-CN / en 两侧都存在且非空。
// 读取方式与 ai-assistant-card.test.mts 的 v2Status 守卫一致：按 locale 源文本
// 取值，不复制词法器；键值里有转义引号时按 `\\.` 吞掉。
// ---------------------------------------------------------------------------
function localeValue(src: string, key: string): string | null {
  const match = src.match(new RegExp(`${key}:\\s*'((?:\\\\.|[^'\\\\])*)'`))
  const value = match?.[1].replace(/\\(['\\])/g, '$1').trim() ?? ''
  return value.length > 0 ? value : null
}

const focusI18nKeys = [
  // Task 3：单焦点卡片与补充信息区驳回
  'v2CurrentFocus', 'v2ExpandTask',
  'v2ClarifyRejectTitle', 'v2ClarifyRejectStep', 'v2ClarifyRejectHint',
  'v2ClarifyRejectSubmit', 'v2ClarifyRejectSubmitted',
  'v2ReplanFailed', 'v2ReplanRetry',
  'v2ReferenceImages', 'v2ReferenceImagesHint',
  'v2ReferenceImagesUnavailable', 'v2ReferenceImagesNone',
  // Task 5：同会话多任务摘要条
  'v2TaskSummaryTitle', 'v2TaskSummaryError', 'v2TaskSummaryLoading',
  'v2TaskSummaryTruncated', 'v2TaskSummarySteps', 'v2TaskSummaryExpandToRefresh',
  'v2TaskLoadFailed', 'v2TaskLoadRetry',
  // Task 6：本地素材边界卡
  'v2MaterialTitle', 'v2MaterialBody', 'v2MaterialGenericName',
  'v2MaterialOpenAssets', 'v2MaterialReplan', 'v2MaterialNeedProject',
  // 任务卡重设计（2026-11-16）：文档化摘要 / 状态条 / 分页计划卡
  'v2DocPlan', 'v2DocSteps', 'v2DocNote',
  'v2PlanCardTitle', 'v2PlanPrev', 'v2PlanNext', 'v2PlanPageAria',
  'v2StatusBarAria', 'v2StatusSegmentAria', 'v2FocusSegmentSuffix',
  'v2KeyValues', 'v2ViewContent', 'v2ViewEditContent', 'v2CollapseContent',
  'v2DetailTitle', 'v2EditWithApprove',
]
for (const key of focusI18nKeys) {
  const zhValue = localeValue(zhAssistant, key)
  const enValue = localeValue(enAssistant, key)
  yes(zhValue !== null, `中文有非空 ${key}`)
  yes(enValue !== null, `英文有非空 ${key}`)
  yes(enValue === null || !/[\u4e00-\u9fff]/.test(enValue), `英文 ${key} 不含中文`)
}

// 任务卡重设计（2026-11-16）：旧「完整计划」浮层的域标签已随组件下线。
// v2Status 必须覆盖后端全部 13 个状态；缺键会让状态名原样显示后端英文枚举。
// 与 ai-assistant-card.test.mts 同口径提取对象体，不手写第二份词法器。
const backendStatuses = [
  'queued', 'running', 'awaiting_approval', 'needs_clarification',
  'cancelling', 'replanning', 'awaiting_plan_confirmation', 'paused',
  'blocked', 'failed', 'draft', 'completed', 'cancelled',
]
for (const [locale, src, label] of [
  ['zh-CN', zhAssistant, '中文'],
  ['en', enAssistant, '英文'],
] as const) {
  const block = src.match(/v2Status:\s*\{([^}]*)\}/)?.[1] ?? ''
  yes(block.length > 0, `${label} v2Status 对象存在`)
  for (const state of backendStatuses) {
    const value = localeValue(block, state)
    yes(value !== null, `${label} v2Status.${state} 有非空文案`)
    if (locale === 'zh-CN') yes(value === null || /[\u4e00-\u9fff]/.test(value), `中文 v2Status.${state} 不是英文状态名`)
  }
}

// ---------------------------------------------------------------------------
// 用户手册（Task 7）：23.2 授权边界必须讲清任务卡焦点契约。
// 按章节标题切片（不钉行号），避免全文件 presence 被别处同名文字骗过；
// 英文章节同步，slug 保持 ai-assistant-scope。
// ---------------------------------------------------------------------------
function manualSection(src: string, heading: string): string {
  const start = src.indexOf(heading)
  if (start < 0) return ''
  const rest = src.slice(start + heading.length)
  const next = rest.search(/\n### /)
  return next < 0 ? rest : rest.slice(0, next)
}

const zhManual = readFileSync(fileURLToPath(new URL('../../docs/user-manual.md', import.meta.url)), 'utf8')
const enManual = readFileSync(fileURLToPath(new URL('../../docs/user-manual.en.md', import.meta.url)), 'utf8')
const zhScope = manualSection(zhManual, '### 23.2 授权边界（ai-assistant-scope）')
const enScope = manualSection(enManual, '### 23.2 Authorization boundary (ai-assistant-scope)')
yes(zhScope.length > 0, '中文 23.2 可按标题切出章节')
yes(enScope.length > 0, '英文 23.2 可按标题切出章节')
for (const keyword of ['一个状态一个焦点', '补充信息', '说明问题与重排', '查看与修改', '关键值', '分页计划卡', '任务摘要', '本地文件']) {
  yes(zhScope.includes(keyword), `中文 23.2 覆盖「${keyword}」`)
}
const enScopeLower = enScope.toLowerCase()
for (const keyword of ['one focus', 'clarification', 'report a problem and re-plan', 'view or edit', 'key values', 'paged plan card', 'task summary', 'local file']) {
  yes(enScopeLower.includes(keyword), `英文 23.2 覆盖「${keyword}」`)
}

if (fails > 0) {
  console.error(`\n${fails} 条失败`)
  process.exit(1)
}
console.log(`\n${pass} passed`)
