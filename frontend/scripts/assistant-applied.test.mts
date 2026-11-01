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
  emitAssistantApplied,
  onAssistantApplied,
  type AssistantAppliedDetail,
} from '../src/utils/assistantApplied.ts'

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
// 接线守卫：工具本身对了，但没人调用 / 调用点被删也会让修复失效。
// 先剥注释再匹配：把调用挪进注释里也必须红（否则注释里的字样能骗过守卫）。
// ---------------------------------------------------------------------------
console.log('\n== 源码解析工具（花括号配对） ==')
const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8')
/** 去掉 // 与 /* *\/ 注释；守卫只读我们自己的源码，不处理字符串里的伪注释。 */
function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1')
}
/** 从 open 处的 `{` 找到配对 `}`（跳过引号内的括号，含模板串）。 */
function matchBrace(src: string, open: number): number {
  let depth = 0
  let quote: string | null = null
  for (let i = open; i < src.length; i++) {
    const ch = src[i]
    if (quote) {
      if (ch === '\\') { i++; continue }
      if (ch === quote) quote = null
      continue
    }
    if (ch === "'" || ch === '"' || ch === '`') { quote = ch; continue }
    if (ch === '{') depth++
    else if (ch === '}') {
      depth--
      if (depth === 0) return i
    }
  }
  return -1
}
/** marker 之后第一个 `{...}` 的内容（找不到返回空串）。 */
function bodyOf(src: string, marker: string): string {
  const start = src.indexOf(marker)
  if (start < 0) return ''
  const open = src.indexOf('{', start + marker.length)
  if (open < 0) return ''
  const close = matchBrace(src, open)
  return close < 0 ? '' : src.slice(open + 1, close)
}
/** 枚举源码里所有 `if (cond) { ... }`，条件压成单行。 */
function ifBlocks(src: string): { cond: string; body: string }[] {
  const out: { cond: string; body: string }[] = []
  let idx = 0
  while ((idx = src.indexOf('if (', idx)) >= 0) {
    const condStart = idx + 4
    let depth = 0
    let end = -1
    for (let i = condStart - 1; i < src.length; i++) {
      if (src[i] === '(') depth++
      else if (src[i] === ')') {
        depth--
        if (depth === 0) { end = i; break }
      }
    }
    if (end < 0) break
    const cond = src.slice(condStart, end).replace(/\s+/g, ' ').trim()
    // 只认「if (...) { ... }」：无花括号的单语句 if 不能把后面的 try/函数体
    // 误当成自己的块（否则外层块会被算成包含 emit，条件断言全部指错对象）。
    let p = end + 1
    while (p < src.length && /\s/.test(src[p])) p++
    if (src[p] !== '{') { idx = end + 1; continue }
    const close = matchBrace(src, p)
    if (close > 0) out.push({ cond, body: src.slice(p + 1, close) })
    idx = end + 1
  }
  return out
}
const countOf = (src: string, needle: string) => src.split(needle).length - 1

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
const seqAt = refreshBody.indexOf('++assistantRefreshSeq')
const firstDirtyAt = refreshBody.indexOf('hasUnsavedChanges?.()')
yes(seqAt >= 0 && firstDirtyAt > seqAt,
  '序号在任何提前返回之前自增（前一次在途刷新必须被作废）')
const versionAt = refreshBody.indexOf('fetchLatestVersion')
const getAt = refreshBody.indexOf('await getExample(detail.example_id)')
yes(versionAt >= 0 && getAt >= 0 && versionAt < getAt,
  '先取版本、后取内容（顺序反过来会静默覆盖并发写）')
const dirtyAfterAwait = refreshBody.indexOf('hasUnsavedChanges?.()', getAt)
yes(getAt >= 0 && dirtyAfterAwait > getAt,
  'await getExample 之后再次检查未保存修改（防刷新期间输入被覆盖）')
const seqGuards = [...refreshBody.matchAll(/if \(seq !== assistantRefreshSeq\) return/g)]
yes(seqGuards.length >= 2 && (seqGuards[1].index ?? -1) > getAt,
  '两次 await 后都有序号复检（旧响应按序号丢弃）')
const spliceAt = refreshBody.indexOf('examples.value.splice(at, 1, data)')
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

console.log(`\n${fails === 0 ? '全部通过' : `${fails} 条失败`}（${pass} 条通过）`)
process.exit(fails === 0 ? 0 : 1)
