/**
 * V2 任务状态转换测试（2026-11-06）。
 *
 * 钉 TaskStepCard 的成功反馈判据：只有「本次新完成」的步骤才提示，
 * 历史任务恢复（prev=null）不提示，状态未推进不重复提示。
 * Ruling 19（Task 8）：prefill-only 的新完成不计为可见进度——不弹成功、
 * 不广播；visibleCompletedStepKeys 是唯一计数真源。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-task-progress.test.mts
 */
import { diffTaskProgress, shouldNotifyTaskProgress, visibleCompletedStepKeys } from '../src/utils/assistantTaskProgress.ts'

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

eq(
  diffTaskProgress(null, { status: 'completed', steps: [{ step_key: 'a', status: 'completed' }] }),
  { newlyCompletedStepKeys: [], enteredCompleted: false, enteredFailed: false },
  '历史任务恢复（prev=null）不产生成功转换',
)

eq(
  diffTaskProgress(
    { status: 'queued', steps: [
      { step_key: 'create_project', status: 'completed' },
      { step_key: 'create_test01', status: 'running' },
    ] },
    { status: 'awaiting_approval', steps: [
      { step_key: 'create_project', status: 'completed' },
      { step_key: 'create_test01', status: 'completed' },
    ] },
  ),
  { newlyCompletedStepKeys: ['create_test01'], enteredCompleted: false, enteredFailed: false },
  '一步新完成 → 恰好一个 key',
)

eq(
  diffTaskProgress(
    { status: 'running', steps: [{ step_key: 'last', status: 'running' }] },
    { status: 'completed', steps: [{ step_key: 'last', status: 'completed' }] },
  ),
  { newlyCompletedStepKeys: ['last'], enteredCompleted: true, enteredFailed: false },
  '任务进入 completed → enteredCompleted',
)

eq(
  diffTaskProgress(
    { status: 'running', steps: [{ step_key: 'bad', status: 'running' }] },
    { status: 'blocked', steps: [{ step_key: 'bad', status: 'blocked' }] },
  ),
  { newlyCompletedStepKeys: [], enteredCompleted: false, enteredFailed: true },
  '任务进入 blocked → enteredFailed',
)

eq(
  diffTaskProgress(
    { status: 'running', steps: [{ step_key: 'x', status: 'completed' }] },
    { status: 'running', steps: [{ step_key: 'x', status: 'completed' }] },
  ),
  { newlyCompletedStepKeys: [], enteredCompleted: false, enteredFailed: false },
  '重复轮询同一状态 → 空转换（不重复提示）',
)

eq(
  diffTaskProgress(
    { status: 'failed', steps: [{ step_key: 'bad', status: 'failed' }] },
    { status: 'running', steps: [{ step_key: 'bad', status: 'running' }] },
  ),
  { newlyCompletedStepKeys: [], enteredCompleted: false, enteredFailed: false },
  '重试后回到 running → 不重复报失败',
)

eq(
  diffTaskProgress(
    { status: 'queued', steps: [{ step_key: 'a', status: 'running' }] },
    { status: 'queued', steps: [
      { step_key: 'a', status: 'completed' },
      { step_key: 'b', status: 'completed' },
    ] },
  ),
  { newlyCompletedStepKeys: ['a', 'b'], enteredCompleted: false, enteredFailed: false },
  '同一批完成多个步骤 → 顺序保留全部 key',
)

// 广播判据：只有状态推进才通知页面刷新。活跃任务每 3s 轮询一次，
// 一旦这里退化成恒真，工作台会被持续重拉目录树。
eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: [], enteredCompleted: false, enteredFailed: false,
}), false, '无状态推进 → 不广播')
eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: ['a'], enteredCompleted: false, enteredFailed: false,
}), true, '有新完成步骤 → 广播')
eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: [], enteredCompleted: true, enteredFailed: false,
}), true, '进入 completed → 广播')
eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: [], enteredCompleted: false, enteredFailed: true,
}), true, '进入 failed/blocked → 广播')

// ---------------------------------------------------------------------------
// Ruling 19（Task 8）：prefill-only 完成是「载荷已生成」，不是「执行成功」。
// ---------------------------------------------------------------------------
const PREFILL_OUTPUT = { prefill: { kind: 'bank_op', identity: { project_id: 1, operation_id: null }, fields: { sql_text: 'SELECT 1' } } }
const prefillSteps = [
  { step_key: 'p1', status: 'completed', output: PREFILL_OUTPUT },
  { step_key: 'd1', status: 'completed', output: { created_id: 9 } },
] as const

eq(
  visibleCompletedStepKeys(
    diffTaskProgress(
      { status: 'running', steps: [{ step_key: 'p1', status: 'running' }, { step_key: 'd1', status: 'running' }] },
      { status: 'running', steps: prefillSteps },
    ),
    prefillSteps,
  ),
  ['d1'],
  'visibleCompletedStepKeys 剔除 prefill 步骤、保持顺序（R19）',
)

eq(
  visibleCompletedStepKeys(
    diffTaskProgress(
      { status: 'running', steps: [{ step_key: 'p2', status: 'running' }] },
      { status: 'running', steps: [{ step_key: 'p2', status: 'completed', output: null }] },
    ),
    [{ step_key: 'p2', status: 'completed', output: null }],
  ),
  ['p2'],
  'output 为 null 不算 prefill（普通完成可见）',
)

eq(
  visibleCompletedStepKeys(
    diffTaskProgress(
      { status: 'running', steps: [{ step_key: 'p3', status: 'running' }] },
      { status: 'running', steps: [{ step_key: 'p3', status: 'completed', output: { prefill: null } }] },
    ),
    [{ step_key: 'p3', status: 'completed', output: { prefill: null } }],
  ),
  ['p3'],
  'output.prefill 为 null 不算 prefill（普通完成可见）',
)

eq(
  visibleCompletedStepKeys(
    diffTaskProgress(
      { status: 'running', steps: [{ step_key: 'p4', status: 'running' }] },
      { status: 'running', steps: [{ step_key: 'p4', status: 'completed', output: { prefill: false } }] },
    ),
    [{ step_key: 'p4', status: 'completed', output: { prefill: false } }],
  ),
  [],
  'output.prefill 为 false 仍算 prefill（口径只认 null/undefined，不认 falsy）',
)

eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: ['p1'], enteredCompleted: false, enteredFailed: false,
}, prefillSteps), false, 'prefill-only 新完成 → 不广播（R19）')

eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: ['p1'], enteredCompleted: true, enteredFailed: false,
}, prefillSteps), true, '新完成全是 prefill 但整体完成、steps 含非 prefill 完成步骤 → 广播（Task 8 fix round 1：旧口径连整体完成一起压掉，属 P1 回归）')

eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: ['p1', 'd1'], enteredCompleted: false, enteredFailed: false,
}, prefillSteps), true, '混合批次有非 prefill 完成 → 照常广播')

eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: ['p1'], enteredCompleted: false, enteredFailed: true,
}, prefillSteps), true, 'prefill-only 但进入 failed → 失败必须提示')

eq(shouldNotifyTaskProgress({
  newlyCompletedStepKeys: ['d1'], enteredCompleted: false, enteredFailed: false,
}), true, 'steps 缺省 → 旧布尔语义不变（早于 prefill 的调用方兼容）')

// ---------------------------------------------------------------------------
// Task 8 fix round 1（bd 独立审计 P1）：enteredCompleted 且无新完成时不能只看
// newlyCompletedStepKeys——末步可能上一轮就已完成。steps 中存在任一非 prefill
// 的 completed 步骤就是真实完成；全 prefill 才抑制。
// ---------------------------------------------------------------------------
const enteredCompletedOnly = { newlyCompletedStepKeys: [], enteredCompleted: true, enteredFailed: false }

eq(
  shouldNotifyTaskProgress(enteredCompletedOnly, []),
  true,
  'A：整体完成 + steps=[] → 广播（保持旧语义，宁可多广播一次）',
)

eq(
  shouldNotifyTaskProgress(enteredCompletedOnly, [
    { step_key: 's1', status: 'completed', output: null },
  ]),
  true,
  'B：整体完成 + 末步上轮已完成（非 prefill）→ 广播（P1 回归）',
)

eq(
  shouldNotifyTaskProgress(enteredCompletedOnly, [
    { step_key: 's1', status: 'completed', output: { prefill: null } },
  ]),
  true,
  'B2：output.prefill 为 null 不算 prefill → 广播',
)

eq(
  shouldNotifyTaskProgress(enteredCompletedOnly, [
    { step_key: 'p1', status: 'completed', output: PREFILL_OUTPUT },
    { step_key: 'p2', status: 'completed', output: PREFILL_OUTPUT },
  ]),
  false,
  'G：整体完成但全部步骤都是 prefill → 不广播（假成功抑制保持）',
)

eq(
  visibleCompletedStepKeys(
    diffTaskProgress(
      { status: 'running', steps: [{ step_key: 'x', status: 'running' }] },
      { status: 'running', steps: [{ step_key: 'x', status: 'completed' }] },
    ),
    null,
  ),
  ['x'],
  'visibleCompletedStepKeys steps=null → 全部可见（无步骤元数据时不猜）',
)

if (fails > 0) {
  console.error(`\n${fails} 条失败`)
  process.exit(1)
}
console.log(`\n${pass} passed`)