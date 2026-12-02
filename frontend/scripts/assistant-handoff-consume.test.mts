/**
 * Task 9 接线守卫：DataBankDrawer / WorkbenchView 消费一次性 bank_op handoff。
 *
 * 三类判据（Task 8 F2 的假绿教训，缺一不可）：
 *   1. **真实行为**：import 生产用的纯判定 `utils/bankOpHandoffConsume.ts`，
 *      验证项目匹配 / 可见性 / 只读 / **busy 串行化** / await 后失效；
 *   2. **真实模板**：用 @vue/compiler-sfc 解析 SFC，在唯一的
 *      `<bank-op-dialog>` 元素源码上断言 `:draft` / `@draft-consumed` 接线
 *      （不截首个 `</template>`，也不在空串上做 includes）；
 *   3. **真实脚本**：用括号配对抽 `consumePendingHandoff` 与 catch 块，
 *      断言失败路径 toast + clearBankOpDraft + 不打开弹窗。
 *
 * R17-b/F5：Task 8 的 draft prop 必须有真实父级消费方，不能只在
 * BankOpDialog 内自证。Task 8 review G2：覆盖确认框未决期间不允许换入另一份
 * draft（两份并发消费会让旧确认结果写回旧值）—— 本守卫用纯函数行为钉住
 * 「busy 时新 draft 留在 store」。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-handoff-consume.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parse } from '@vue/compiler-sfc'
import {
  isBankOpHandoffStillCurrent,
  planBankOpHandoffConsume,
  shouldOpenBankDrawerFor,
} from '../src/utils/bankOpHandoffConsume.ts'
import type { BankOpHandoffPayload } from '../src/stores/assistantHandoff.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

let pass = 0
let fails = 0
function check(label: string, fn: () => void) {
  try {
    fn()
    pass += 1
    console.log(`✓ ${label}`)
  } catch (e) {
    fails += 1
    console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`)
  }
}

const drawerSrc = read('src/components/workbench/DataBankDrawer.vue')
const viewSrc = read('src/views/WorkbenchView.vue')
const zhDataBank = read('src/locales/zh-CN/dataBank.ts')
const enDataBank = read('src/locales/en/dataBank.ts')

// ============================================================================
// 0. SFC 解析与脚本块
// ============================================================================
const drawerSfc = parse(drawerSrc, { filename: 'DataBankDrawer.vue' })
const viewSfc = parse(viewSrc, { filename: 'WorkbenchView.vue' })
check('0.1 DataBankDrawer SFC 解析无错误', () => assert.equal(drawerSfc.errors.length, 0))
check('0.2 WorkbenchView SFC 解析无错误', () => assert.equal(viewSfc.errors.length, 0))

const drawerScript = drawerSfc.descriptor.scriptSetup?.content ?? ''
const viewScript = viewSfc.descriptor.scriptSetup?.content ?? ''
check('0.3 取到 DataBankDrawer script setup', () => assert.ok(drawerScript.length > 1000))
check('0.4 取到 WorkbenchView script setup', () => assert.ok(viewScript.length > 1000))

/** 剥注释供否定断言用（注释里为解释而写的词不算违规）。 */
function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^[ \t]*\/\/.*$/gm, '')
}
const drawerCode = stripComments(drawerScript)
const viewCode = stripComments(viewScript)

/** 从 startMarker 起找第一个 `{`，按配对返回整段块（不按首个 `}` 截断）。 */
function extractBlock(src: string, startMarker: string): string {
  const start = src.indexOf(startMarker)
  if (start < 0) return ''
  const brace = src.indexOf('{', start + startMarker.length)
  if (brace < 0) return ''
  let depth = 0
  for (let i = brace; i < src.length; i += 1) {
    const ch = src[i]
    if (ch === '{') depth += 1
    else if (ch === '}') {
      depth -= 1
      if (depth === 0) return src.slice(start, i + 1)
    }
  }
  return ''
}

/** 从 startMarker 起按括号配对返回整段调用。 */
function extractCall(src: string, startMarker: string): string {
  const start = src.indexOf(startMarker)
  if (start < 0) return ''
  let depth = 0
  for (let i = start; i < src.length; i += 1) {
    const ch = src[i]
    if (ch === '(') depth += 1
    else if (ch === ')') {
      depth -= 1
      if (depth === 0) return src.slice(start, i + 1)
    }
  }
  return ''
}

// ============================================================================
// 1. 模板接线（R17-b/F5）：在唯一 bank-op-dialog 元素源码上断言
// ============================================================================
interface TplNode {
  tag?: string
  children?: TplNode[]
  loc?: { source?: string }
}
function collectElements(node: TplNode | undefined, tag: string, out: TplNode[] = []): TplNode[] {
  if (!node) return out
  if (node.tag === tag) out.push(node)
  for (const child of node.children ?? []) collectElements(child, tag, out)
  return out
}

const drawerTemplateAst = drawerSfc.descriptor.template?.ast as unknown as TplNode | undefined
check('1.0 取到 DataBankDrawer 模板 AST', () => assert.ok(drawerTemplateAst))
const opDialogs = collectElements(drawerTemplateAst, 'bank-op-dialog')
check('1.1 模板恰好一个 bank-op-dialog 挂载点', () => assert.equal(opDialogs.length, 1))
const opDialogSrc = opDialogs[0]?.loc?.source ?? ''
check('1.2 取到完整元素源码（不是首个 </template> 截断片段）', () => {
  assert.ok(opDialogSrc.startsWith('<bank-op-dialog'), `实得：${opDialogSrc.slice(0, 60)}`)
  assert.match(opDialogSrc, /\/>\s*$/)
})
check('1.3 R17-b/F5：真实绑定 :draft="opDialogDraft"', () =>
  assert.ok(opDialogSrc.includes(':draft="opDialogDraft"'), '父级没有把 draft 传给 BankOpDialog'))
check('1.4 R17-b/F5：真实监听 @draft-consumed="onDraftConsumed"', () =>
  assert.match(opDialogSrc, /@draft-consumed="onDraftConsumed"/))

// ============================================================================
// 2. 脚本接线：getOperation / 一次性消费 / 失败面 / 串行化
// ============================================================================
check('2.1 引入 handoff store 与 payload 类型', () => {
  assert.match(drawerCode, /useAssistantHandoffStore/)
  assert.match(drawerCode, /BankOpHandoffPayload/)
})
check('2.2 引入并真实调用 getOperation（目标行，不是直接用列表掩码行）', () => {
  assert.match(drawerCode, /\bgetOperation\b/)
  assert.match(drawerCode, /await getOperation\(props\.projectId, draft\.operation_id\)/)
})
check('2.3 调用 store 的一次性消费 API', () =>
  assert.match(drawerCode, /handoff\.consumeBankOpDraft\(\)/))
check('2.4 复用生产纯判定，组件内没有第二份判据', () => {
  assert.match(drawerCode, /planBankOpHandoffConsume\(/)
  assert.match(drawerCode, /isBankOpHandoffStillCurrent\(/)
  assert.ok(!/function planBankOpHandoffConsume/.test(drawerCode))
})
check('2.5 成功路径切到「操作」Tab 并把 draft 交给 openOpDialog', () => {
  assert.match(drawerCode, /activeTab\.value = 'operations'/)
  assert.match(drawerCode, /openOpDialog\(\s*row\s*,\s*draft\s*\)/)
})
check('2.6 打开弹窗时把 draft 写进 opDialogDraft（prop 的真源）', () => {
  const openFn = extractBlock(drawerCode, 'function openOpDialog')
  assert.ok(openFn.length > 0)
  assert.match(openFn, /opDialogDraft\.value = draft \?\? null/)
})

const consumeFn = extractBlock(drawerCode, 'async function consumePendingHandoff')
check('3.1 取到 consumePendingHandoff 函数体', () => assert.ok(consumeFn.length > 200))
const catchBlock = extractBlock(consumeFn, 'catch')
check('3.2 取到 getOperation 失败处理块', () => assert.ok(catchBlock.length > 0))
check('3.3 失败面：ElMessage.error 提示', () => assert.match(catchBlock, /ElMessage\.error\(/))
check('3.4 失败面：清 handoff', () => assert.match(catchBlock, /handoff\.clearBankOpDraft\(\)/))
check('3.5 失败面：不打开弹窗；抽屉不删会话卡片', () => {
  assert.ok(!/openOpDialog\(/.test(catchBlock), '失败路径不得打开弹窗')
  assert.ok(!/removeChatItem\(|deleteChatItem\(/.test(drawerCode), '抽屉不得操作会话记录')
})
check('3.6 G2 串行化：判定输入带 busy，skip 时直接返回（不替换 opDialogDraft）', () => {
  assert.match(consumeFn, /busy: handoffBusy\.value/)
  assert.match(consumeFn, /if \(decision\.action !== 'consume'\) return/)
})
check('3.7 await 后复核 pending 未变、项目未切、抽屉仍可见', () =>
  assert.match(consumeFn, /stillCurrent\(draft\)/))
const consumedFn = extractBlock(drawerCode, 'function onDraftConsumed')
check('3.8 draft-consumed：清本地 prop、释放 busy、接排队中的下一份', () => {
  assert.ok(consumedFn.length > 0)
  assert.match(consumedFn, /opDialogDraft\.value = null/)
  assert.match(consumedFn, /handoffBusy\.value = false/)
  assert.match(consumedFn, /consumePendingHandoff/)
})
check('3.9 用户关闭弹窗/抽屉时清本地 draft 并作废迟到响应', () => {
  const closeWatch = extractCall(drawerCode, 'watch(opDialogVisible')
  assert.ok(closeWatch.length > 0)
  assert.match(closeWatch, /opDialogDraft\.value = null/)
  assert.match(closeWatch, /handoffEpoch \+= 1/)
})
check('3.10 只读转为可编辑后补消费（成员列表晚到不会让 handoff 永挂）', () => {
  const readonlyWatch = extractCall(drawerCode, 'watch(() => props.readonly')
  assert.ok(readonlyWatch.length > 0)
  assert.match(readonlyWatch, /if \(!readonly\) void consumePendingHandoff\(\)/)
})

// ============================================================================
// 4. WorkbenchView：pending + 当前项目才打开抽屉
// ============================================================================
check('4.1 引入 handoff store 与纯判定', () => {
  assert.match(viewCode, /useAssistantHandoffStore/)
  assert.match(viewCode, /shouldOpenBankDrawerFor/)
})
const viewWatch = extractCall(viewCode, 'watch([() => handoff.pending, projectId]')
check('4.2 取到 handoff watcher', () => assert.ok(viewWatch.length > 0))
check('4.3 挂载时立即读 pending（跨项目 router.push 后 pending 已存在）', () =>
  assert.match(viewWatch, /immediate:\s*true/))
check('4.4 项目匹配后才 bankVisible = true', () => {
  assert.match(viewWatch, /shouldOpenBankDrawerFor\(handoff\.pending, projectId\.value\)/)
  assert.match(viewWatch, /bankVisible\.value = true/)
})
check('4.5 同项目判据只有纯函数一份（没有内联第二份）', () =>
  assert.ok(!/pending\.project_id === projectId\.value/.test(viewWatch)))

// ============================================================================
// 5. 纯函数行为：可见性 / 项目 / busy 串行化 / 只读
// ============================================================================
const draftA: BankOpHandoffPayload = {
  project_id: 7,
  datasource_id: 3,
  operation_id: 8,
  sql: 'SELECT 1',
  suggestions: [],
}
const draftB: BankOpHandoffPayload = { ...draftA, operation_id: 9, sql: 'SELECT 2' }

check('5.1 抽屉不可见 → skip(hidden)', () =>
  assert.deepEqual(
    planBankOpHandoffConsume({ visible: false, drawerProjectId: 7, readonly: false, busy: false, pending: draftA }),
    { action: 'skip', reason: 'hidden' },
  ))
check('5.2 没有 pending → skip(no-pending)', () =>
  assert.deepEqual(
    planBankOpHandoffConsume({ visible: true, drawerProjectId: 7, readonly: false, busy: false, pending: null }),
    { action: 'skip', reason: 'no-pending' },
  ))
check('5.3 跨项目 → skip(project-mismatch)（A 项目草稿不会开进 B 抽屉）', () =>
  assert.deepEqual(
    planBankOpHandoffConsume({ visible: true, drawerProjectId: 8, readonly: false, busy: false, pending: draftA }),
    { action: 'skip', reason: 'project-mismatch' },
  ))
check('5.4 G2：busy（确认框未决）时新 draft 不消费、留在 store 排队', () => {
  const d = planBankOpHandoffConsume({ visible: true, drawerProjectId: 7, readonly: false, busy: true, pending: draftB })
  assert.equal(d.action, 'skip')
  assert.equal(d.action === 'skip' ? d.reason : '', 'busy')
  // 纯函数不改 store：新 draft 原样可再次消费
  assert.equal(draftB.operation_id, 9)
})
check('5.5 busy 释放后接续消费最新一份', () => {
  const d = planBankOpHandoffConsume({ visible: true, drawerProjectId: 7, readonly: false, busy: false, pending: draftB })
  assert.equal(d.action, 'consume')
  if (d.action === 'consume') assert.equal(d.draft, draftB)
})
check('5.6 只读访客 → skip(readonly)（保留 handoff，不静默清）', () =>
  assert.deepEqual(
    planBankOpHandoffConsume({ visible: true, drawerProjectId: 7, readonly: true, busy: false, pending: draftA }),
    { action: 'skip', reason: 'readonly' },
  ))
check('5.7 全部满足 → consume 同一份 payload', () => {
  const d = planBankOpHandoffConsume({ visible: true, drawerProjectId: 7, readonly: false, busy: false, pending: draftA })
  assert.equal(d.action, 'consume')
  if (d.action === 'consume') assert.equal(d.draft, draftA)
})

// ============================================================================
// 6. 纯函数行为：await getOperation 返回后的失效判定
// ============================================================================
check('6.1 pending 仍是同一份且项目/可见性未变 → 有效', () =>
  assert.equal(
    isBankOpHandoffStillCurrent({ pending: draftA, draft: draftA, visible: true, drawerProjectId: 7 }),
    true,
  ))
check('6.2 await 期间被更新的 handoff 覆盖 → 旧的一份失效', () =>
  assert.equal(
    isBankOpHandoffStillCurrent({ pending: draftB, draft: draftA, visible: true, drawerProjectId: 7 }),
    false,
  ))
check('6.3 await 期间 pending 被清空 → 失效', () =>
  assert.equal(
    isBankOpHandoffStillCurrent({ pending: null, draft: draftA, visible: true, drawerProjectId: 7 }),
    false,
  ))
check('6.4 await 期间关闭抽屉 → 失效（迟到响应不得再开弹窗）', () =>
  assert.equal(
    isBankOpHandoffStillCurrent({ pending: draftA, draft: draftA, visible: false, drawerProjectId: 7 }),
    false,
  ))
check('6.5 await 期间切换项目 → 失效（不能把 A 的行开进 B）', () =>
  assert.equal(
    isBankOpHandoffStillCurrent({ pending: draftA, draft: draftA, visible: true, drawerProjectId: 8 }),
    false,
  ))

// ============================================================================
// 7. WorkbenchView 纯函数行为 + 失败文案存在
// ============================================================================
check('7.1 同项目才打开数据银行抽屉', () => {
  assert.equal(shouldOpenBankDrawerFor(draftA, 7), true)
  assert.equal(shouldOpenBankDrawerFor(draftA, 8), false)
  assert.equal(shouldOpenBankDrawerFor(null, 7), false)
})
check('8.1 失败文案中英双侧都有（缺键会把原始 key 显示给用户）', () => {
  assert.match(zhDataBank, /handoffOpUnavailable:/)
  assert.match(enDataBank, /handoffOpUnavailable:/)
  assert.match(catchBlock, /t\('dataBank\.handoffOpUnavailable'\)/)
})

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
