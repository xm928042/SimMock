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
// 只钉“必须有”，并用变异验证过（删任一调用点 → 本段红）。
// ---------------------------------------------------------------------------
console.log('\n== 接线：store 三处应用/撤销都广播 ==')
const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8')
const store = read('../src/stores/assistant.ts')
const emitCalls = store.match(/emitAssistantApplied\(\{/g)?.length ?? 0
eq(emitCalls, 3, 'applyTemplateCard / applySqlCard / undoAction 各广播一次')
yes(/card\.kind = 'applied'[\s\S]{0,400}?emitAssistantApplied\(/.test(store),
  '模板应用成功后广播（在 applied 之后）')

console.log('\n== 接线：详情页订阅、await 后复检、刷新 latestVersion ==')
const view = read('../src/views/ApiDetailView.vue')
yes(/onAssistantApplied\(/.test(view), '详情页订阅 mp-assistant-applied')
yes(/onBeforeUnmount\(stopAssistantApplied\)/.test(view), '卸载时取消订阅')
const awaitAt = view.indexOf('await getExample(detail.example_id)')
const dirtyAfterAwait = view.indexOf('hasUnsavedChanges?.()', awaitAt)
yes(awaitAt >= 0 && dirtyAfterAwait > awaitAt,
  'await getExample 之后再次检查未保存修改（防刷新期间输入被覆盖）')
yes(/seq !== assistantRefreshSeq/.test(view), '旧响应按序号丢弃（防乱序覆盖）')
const spliceAt = view.indexOf('examples.value.splice(at, 1, data)')
const refreshVersionAt = view.indexOf('refreshVersion', spliceAt)
yes(spliceAt >= 0 && refreshVersionAt > spliceAt,
  '替换列表项后刷新编辑器 latestVersion（否则下一次保存必 409）')

console.log(`\n${fails === 0 ? '全部通过' : `${fails} 条失败`}（${pass} 条通过）`)
process.exit(fails === 0 ? 0 : 1)
