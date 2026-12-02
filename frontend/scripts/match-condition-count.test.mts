/**
 * 匹配条件页签计数守卫（2026-11-18）。
 *
 * 用户实测：取消勾选（停用）一行后，Header 页签计数仍显示 1。试一试/数据银行的
 * Params 都按「启用中的行」计数，ExampleEditor 的 condCount 只数了 key。
 * 口径：有 key 且 enabled !== false 才计入（空行占位、停用行都不算）。
 * 跑法：cd frontend && node --experimental-strip-types scripts/match-condition-count.test.mts
 */
import { readFileSync } from 'node:fs'
import { countEnabledConds, type MatchCond } from '../src/utils/matchOps.ts'

let pass = 0, fails = 0
function eq(actual: unknown, expected: unknown, label: string) {
  if (Object.is(actual, expected)) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}（期望 ${expected}，实际 ${actual}）`); fails++ }
}
const row = (key: string, enabled?: boolean): MatchCond => ({
  _key: Math.random().toString(36).slice(2, 9), key, operator: 'equalTo', value: 'x', enabled,
})

// 1) 计数口径
eq(countEnabledConds([]), 0, '空组 = 0')
eq(countEnabledConds([row('a')]), 1, 'enabled 缺省视为生效')
eq(countEnabledConds([row('a', true)]), 1, '显式生效计入')
eq(countEnabledConds([row('a', false)]), 0, '取消勾选后不计数（用户实测缺陷）')
eq(countEnabledConds([row('a', true), row('b', false)]), 1, '生效 1 + 停用 1 = 1')
eq(countEnabledConds([row('')]), 0, '空 key 占位行不计')
eq(countEnabledConds([row('', false)]), 0, '空 key + 停用不计')

// 2) ExampleEditor 必须复用这一份判据（防止又写第二套 filter 漂移）
const editor = readFileSync(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
const condCountBody = /function condCount\(rows: MatchCondition\[\]\): number \{([\s\S]*?)\n\}/.exec(editor)?.[1] ?? ''
eq(/countEnabledConds\(rows\)/.test(condCountBody), true, 'ExampleEditor condCount 委托 countEnabledConds')
eq(/\.filter\(/.test(condCountBody), false, 'ExampleEditor 不再自己写 filter 判据')

if (fails > 0) {
  console.error(`\n${fails} 条断言失败`)
  process.exitCode = 1
} else {
  console.log(`\n${pass} 条断言全部通过`)
}
