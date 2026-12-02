/**
 * 提交类 action 的在途门（2026-11-21）。
 *
 * P2 出处：docs/audit/2026-11-21-ai-replan-clarification-loop.md
 * 的 defer 项「双击提交无 loading 门」。
 *
 * 钉住三件事：
 * - 纯函数：连续两次 run 只执行一次；失败/成功都复位；clear 立即复位；
 * - TaskStepCard 三个提交 action 接线（澄清答案、提案确认、提案保留），
 *   按 action 粒度各一个门，不锁整卡；
 * - 切换 taskId 时清掉三个 pending。
 *
 * approve / submitReject / saveStep / retry 不在本单元范围（见 audit 文档）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { createActionPendingGate } from '../src/utils/actionPendingGate.ts'
import { bodyOf, countOf } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`) }
}

async function main() {
  // ---- 纯函数 ----
  const gate = createActionPendingGate()
  let calls = 0
  const first = gate.run(async () => {
    calls += 1
    await Promise.resolve()
  })
  const second = gate.run(async () => { calls += 1 })
  await Promise.all([first, second])
  yes(calls === 1, '连续两次 run 只执行一次')
  yes(gate.pending.value === false, '成功后复位')

  const failGate = createActionPendingGate()
  let rejected = false
  await failGate.run(async () => { throw new Error('boom') }).catch(() => {
    rejected = true
  })
  yes(rejected && failGate.pending.value === false, '失败后复位')
  let retried = 0
  await failGate.run(async () => { retried += 1 })
  yes(retried === 1, '失败后可再次提交')

  const clearGate = createActionPendingGate()
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  const running = clearGate.run(async () => { await held })
  yes(clearGate.pending.value === true, '在途中 pending=true')
  clearGate.clear()
  yes(clearGate.pending.value === false, 'clear 立即复位（切换任务）')
  release()
  await running
  yes(clearGate.pending.value === false, '旧请求结束后仍保持复位')

  const skipped = createActionPendingGate()
  const blocked = skipped.run(async () => 'ok')
  const skippedResult = await skipped.run(async () => 'should-not-run')
  await blocked
  yes(skippedResult === undefined, '被挡的第二次 run 返回 undefined')

  // clear -> 新 run -> 旧 finally：旧请求结束不得清掉新任务的门。
  {
    const raceGate = createActionPendingGate()
    let releaseOld!: () => void
    const oldHeld = new Promise<void>((resolve) => { releaseOld = resolve })
    const oldRun = raceGate.run(async () => { await oldHeld })
    raceGate.clear()
    let releaseNew!: () => void
    const newHeld = new Promise<void>((resolve) => { releaseNew = resolve })
    let newCalls = 0
    const newRun = raceGate.run(async () => {
      newCalls += 1
      await newHeld
    })
    yes(raceGate.pending.value === true, 'clear 后新任务 run 置 pending')
    releaseOld()
    await oldRun
    yes(raceGate.pending.value === true, '旧请求 finally 不清新任务 pending')
    const duplicate = await raceGate.run(async () => { newCalls += 1 })
    yes(duplicate === undefined && newCalls === 1, '旧请求结束后新任务仍被门挡住')
    releaseNew()
    await newRun
    yes(raceGate.pending.value === false, '新任务结束后复位')
  }

  // 两个 action 各自独立：一个在途不清另一个，也不互相挡。
  {
    const gateA = createActionPendingGate()
    const gateB = createActionPendingGate()
    let releaseA!: () => void
    const heldA = new Promise<void>((resolve) => { releaseA = resolve })
    const runA = gateA.run(async () => { await heldA })
    let callsB = 0
    const resultB = await gateB.run(async () => { callsB += 1; return 'b' })
    yes(resultB === 'b' && callsB === 1, '一个 action 在途不挡另一个 action')
    yes(gateA.pending.value === true && gateB.pending.value === false,
      '两个 action 的 pending 各自独立')
    gateB.clear()
    yes(gateA.pending.value === true, 'clear 一个 action 不清另一个')
    releaseA()
    await runA
    yes(gateA.pending.value === false, '各自结束后复位')
  }

  // ---- 组件接线 ----
  const card = readFileSync(
    fileURLToPath(new URL('../src/components/assistant/TaskStepCard.vue', import.meta.url)),
    'utf8',
  )
  yes(/import \{[^}]*createActionPendingGate[^}]*\} from '@\/utils\/actionPendingGate'/
    .test(card), 'TaskStepCard 引入 action gate')
  yes(countOf(card, 'createActionPendingGate()') === 3,
    '三个提交 action 各一个独立门')

  const wiring = [
    ['submitClarifications', 'clarificationSubmitGate', 'clarificationSubmitting'],
    ['confirmReplan', 'replanConfirmGate', 'replanConfirmSubmitting'],
    ['rejectReplan', 'replanRejectGate', 'replanRejectSubmitting'],
  ] as const
  for (const [handler, gateName, state] of wiring) {
    const body = bodyOf(card, `async function ${handler}(`)
    yes(body.length > 0, `${handler} 可定位`)
    yes(body.includes(`${gateName}.run(`), `${handler} 体内走 pending 门`)
    yes(new RegExp(`const ${state} = ${gateName}\\.pending`).test(card),
      `${handler} 暴露顶层 pending ref 供模板绑定`)
  }

  yes(/:loading="clarificationSubmitting"/.test(card)
    && /:disabled="clarificationSubmitting \|\| !canSubmitClarifications"/.test(card),
  '澄清提交按钮绑定 loading 与 disabled')
  yes(/:loading="replanConfirmSubmitting"/.test(card)
    && /:disabled="replanConfirmSubmitting"/.test(card),
  '提案确认按钮绑定 loading 与 disabled')
  yes(/:loading="replanRejectSubmitting"/.test(card)
    && /:disabled="replanRejectSubmitting"/.test(card),
  '提案保留按钮绑定 loading 与 disabled')

  const taskWatch = bodyOf(card, 'watch(() => props.taskId')
  yes(taskWatch.includes('clarificationSubmitGate.clear()')
    && taskWatch.includes('replanConfirmGate.clear()')
    && taskWatch.includes('replanRejectGate.clear()'),
  '切换 taskId 时清三个 pending')

  if (fails > 0) {
    console.error(`\n${fails} 条失败`)
    process.exit(1)
  }
  console.log(`\n${pass} 条断言：${pass} 通过 / 0 失败`)
}

void main()
