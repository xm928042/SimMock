/**
 * 一次性 handoff 守卫（统一入口 Task 6，设计 §5）。
 *
 * 两层断言：源码层钉住「导出 / 不持久化」，运行时层真的建一个 pinia
 * 跑 set → consume → clear，避免只靠字符串匹配造成假绿。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-handoff.test.mts
 */
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createPinia, setActivePinia } from 'pinia'
import { useAssistantHandoffStore } from '../src/stores/assistantHandoff.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const src = readFileSync(`${root}src/stores/assistantHandoff.ts`, 'utf8')

let pass = 0
let fails = 0
function check(label: string, fn: () => void) {
  try { fn(); pass++; console.log(`✓ ${label}`) }
  catch (e) { fails++; console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`) }
}

check('0.1 handoff 文件存在', () => assert.ok(existsSync(`${root}src/stores/assistantHandoff.ts`)))
check('0.2 导出 setBankOpDraft', () => assert.match(src, /\bsetBankOpDraft\b/))
check('0.3 导出 consumeBankOpDraft', () => assert.match(src, /\bconsumeBankOpDraft\b/))
check('0.4 导出 clearBankOpDraft', () => assert.match(src, /\bclearBankOpDraft\b/))
check('0.5 导出 useAssistantHandoffStore', () => assert.match(src, /export const useAssistantHandoffStore/))
check('0.6 不出现 localStorage', () => assert.ok(!src.includes('localStorage'), 'handoff 不得持久化'))
check('0.7 不出现 sessionStorage', () => assert.ok(!src.includes('sessionStorage'), 'handoff 不得持久化'))
check('0.8 不出现 window/document 存储 API', () => assert.ok(!/indexedDB|document\.cookie/.test(src)))
check('0.9 是 Pinia setup store', () => assert.match(src, /defineStore\('assistantHandoff',\s*\(\)\s*=>/))

// ---- 运行时：一次性消费语义 ----
setActivePinia(createPinia())
const handoff = useAssistantHandoffStore()

check('1.1 初始 pending 为 null', () => assert.equal(handoff.pending, null))
check('1.2 consume 空草稿 → null', () => assert.equal(handoff.consumeBankOpDraft(), null))

const payload = {
  project_id: 7, datasource_id: 3, operation_id: 8,
  sql: 'SELECT 1', suggestions: [{ var: 'uid', path: '$.rows[0].id' }],
}
handoff.setBankOpDraft(payload)
check('1.3 set 后 pending 带目标 id / SQL / 建议', () => {
  assert.equal(handoff.pending?.project_id, 7)
  assert.equal(handoff.pending?.operation_id, 8)
  assert.equal(handoff.pending?.sql, 'SELECT 1')
  assert.equal(handoff.pending?.suggestions.length, 1)
})
check('1.4 consume 返回同一 payload', () =>
  assert.deepEqual(handoff.consumeBankOpDraft(), payload))
check('1.5 consume 后 pending 清空（避免重复打开）', () =>
  assert.equal(handoff.pending, null))
check('1.6 二次 consume → null', () => assert.equal(handoff.consumeBankOpDraft(), null))

handoff.setBankOpDraft({ ...payload, sql: '' })
check('1.7 clear 不返回 payload 且清空', () => {
  handoff.clearBankOpDraft()
  assert.equal(handoff.pending, null)
  assert.equal(handoff.consumeBankOpDraft(), null)
})

// 边界：只带目标 id / 空 SQL / 空建议（openBankOpSettings 的 handoff 形状）
handoff.setBankOpDraft({ ...payload, operation_id: null, sql: '', suggestions: [] })
const consumed = handoff.consumeBankOpDraft()
check('1.8 「打开 SQL 设置」形状：空 SQL / 空建议 / 可空 operation_id', () => {
  assert.equal(consumed?.sql, '')
  assert.deepEqual(consumed?.suggestions, [])
  assert.equal(consumed?.operation_id, null)
})
check('1.9 set 覆盖上一个未消费草稿（最新为准）', () => {
  handoff.setBankOpDraft({ ...payload, project_id: 1 })
  handoff.setBankOpDraft({ ...payload, project_id: 2 })
  assert.equal(handoff.pending?.project_id, 2)
  handoff.clearBankOpDraft()
})

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
