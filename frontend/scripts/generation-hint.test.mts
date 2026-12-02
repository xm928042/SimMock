/**
 * Task 10 守卫：补充示例 hint 纯函数（R19/F7 生命周期）与 pageStateRecord。
 *
 * 这里真跑 `src/utils/generationHint.ts` 的实现（不是复制一份逻辑）：
 *   - buildGenerationHint：模板请求 / 期望 / SQL、空文本、trim、4000 整体截断；
 *   - nextPendingHint：刷新/取消/成功清空、失败沿用、提交保留；
 *   - pageStateRecord：null 与浅拷贝形状（隔离 TS2322 的直传形态）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/generation-hint.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  GENERATION_HINT_MAX_CHARS,
  buildGenerationHint,
  nextPendingHint,
  pageStateRecord,
} from '../src/utils/generationHint.ts'

let pass = 0
let fails = 0
function check(label: string, fn: () => void): void {
  try {
    fn()
    pass += 1
    console.log(`✓ ${label}`)
  } catch (err) {
    fails += 1
    console.error(`✗ ${label}: ${(err as Error).message.split('\n')[0]}`)
  }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const utilSource = readFileSync(`${root}src/utils/generationHint.ts`, 'utf8')

console.log('\n== 1) buildGenerationHint：三种能力 + 空文本 + trim ==')
check('1.1 上限常量是 4000（与后端 truncate_generation_hint 对齐）', () => {
  assert.equal(GENERATION_HINT_MAX_CHARS, 4000)
  assert.match(utilSource, /GENERATION_HINT_MAX_CHARS\s*=\s*4000/)
})
check('1.2 空文本 / 纯空白返回空串（直接生成不传 hint）', () => {
  assert.equal(buildGenerationHint('generate_template', '', 'request'), '')
  assert.equal(buildGenerationHint('generate_template', '  ', 'request'), '')
  assert.equal(buildGenerationHint('generate_sql', '\n\t ', 'request'), '')
})
check('1.3 模板 · 示例请求：固定标签 + 原文', () => {
  assert.equal(
    buildGenerationHint('generate_template', 'GET /x', 'request'),
    '示例请求：\nGET /x',
  )
})
check('1.4 模板 · 期望示例：固定标签且声明「不要原样返回」', () => {
  const hint = buildGenerationHint('generate_template', '{"a":1}', 'expected')
  assert.match(hint, /^期望示例/)
  assert.match(hint, /不要原样返回/)
  assert.ok(hint.endsWith('\n{"a":1}'))
})
check('1.5 SQL：补充示例 / 上下文标签', () => {
  assert.equal(
    buildGenerationHint('generate_sql', 'SELECT 1', 'request'),
    '补充示例 / 上下文：\nSELECT 1',
  )
})
check('1.6 文本先 trim 再拼标签', () => {
  assert.equal(
    buildGenerationHint('generate_sql', '  SELECT 1  ', 'request'),
    '补充示例 / 上下文：\nSELECT 1',
  )
})
check('1.7 非生成能力不产出 hint（generate_pre_steps 等一律空串）', () => {
  assert.equal(buildGenerationHint('generate_pre_steps', 'GET /x', 'request'), '')
  assert.equal(buildGenerationHint('', 'GET /x', 'request'), '')
  assert.equal(buildGenerationHint('unknown_capability', 'GET /x', 'expected'), '')
})

console.log('\n== 2) 4000 整体截断（标签也算在上限内）==')
check('2.1 SQL 超长：总长 4000 且标签完整保留', () => {
  const hint = buildGenerationHint('generate_sql', 'a'.repeat(4001), 'request')
  assert.equal(hint.length, 4000)
  assert.ok(hint.startsWith('补充示例 / 上下文：\n'))
})
check('2.2 模板超长：总长 4000 且标签完整保留', () => {
  const hint = buildGenerationHint('generate_template', 'b'.repeat(5000), 'expected')
  assert.equal(hint.length, 4000)
  assert.ok(hint.startsWith('期望示例'))
})
check('2.3 恰好 4000 的输入按「标签 + 文本」整体截断，不超上限', () => {
  const hint = buildGenerationHint('generate_template', 'c'.repeat(4000), 'request')
  assert.equal(hint.length, 4000)
  assert.ok(hint.startsWith('示例请求：\n'))
})

console.log('\n== 3) nextPendingHint：R19/F7 生命周期 ==')
check('3.1 submit 保留非空 hint（去掉首尾空白）', () => {
  assert.equal(nextPendingHint('  示例  ', 'submit'), '示例')
  assert.equal(nextPendingHint('示例', 'submit'), '示例')
})
check('3.2 submit 空文本按直接生成处理（空串）', () => {
  assert.equal(nextPendingHint('', 'submit'), '')
  assert.equal(nextPendingHint('   ', 'submit'), '')
})
check('3.3 send-failed 沿用同一 hint（重试可复用）', () => {
  assert.equal(nextPendingHint('示例', 'send-failed'), '示例')
})
check('3.4 send-success / reload / cancel 一律清空（内存态，刷新即丢）', () => {
  assert.equal(nextPendingHint('示例', 'send-success'), '')
  assert.equal(nextPendingHint('示例', 'reload'), '')
  assert.equal(nextPendingHint('示例', 'cancel'), '')
})
check('3.5 hint 生命周期不落浏览器存储、不写日志', () => {
  const stripped = utilSource
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^\s*\/\/.*$/gm, '')
  assert.ok(!/localStorage|sessionStorage|indexedDB/.test(stripped), '不得写浏览器存储')
  assert.ok(!/console\.(log|info|debug|warn|error)/.test(stripped), '不得写日志')
})

console.log('\n== 4) pageStateRecord：null 与浅拷贝形状 ==')
check('4.1 null 返回 null（无页面时不发送空对象）', () => {
  assert.equal(pageStateRecord(null), null)
})
check('4.2 非空状态返回同键浅拷贝', () => {
  const state = { kind: 'bank_op', project_id: 7, operation_id: 3 }
  assert.deepEqual(pageStateRecord(state as never), { kind: 'bank_op', project_id: 7, operation_id: 3 })
})
check('4.3 返回的是拷贝，不是 PageState 引用直传（改副本不影响原状态）', () => {
  const state = { kind: 'bank_op', project_id: 7, operation_id: 3 }
  const record = pageStateRecord(state as never)
  assert.ok(record !== null)
  assert.notEqual(record, state)
  record.project_id = 99
  assert.equal(state.project_id, 7)
})
check('4.4 源文件把返回值收窄为 Record（不是把 PageState 直接赋给调用方）', () => {
  assert.match(utilSource, /pageStateRecord\(state: PageState \| null\): Record<string, unknown> \| null/)
  assert.match(utilSource, /as Record<string, unknown>/)
})

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
