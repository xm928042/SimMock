/**
 * 后端 `match-test.conditions` → `DryRow` 的映射断言（utils/tryDryRows.ts）。
 *
 * 为什么需要：2026-11-12 Task 10 删除了前端 `checkDryCond` / `buildDryRows` /
 * `resolveDryBodyActual` 那套**手写算子复刻**（它只做 JSON dot-path，与后端
 * JSON/表单/XML 三套解析必然漂移）。逐条命中的唯一真源改为后端 `conditions`，
 * 前端只做字段改名。这个映射错了不会报错：`ok` 反了会把红绿对调，
 * `raw`/`rendered` 取错会让「期望值」显示成解析后的变量值。
 *
 * 覆盖：ok / error（variable_undefined、bad_expr、无文案回调）/ missing（actual
 * 为 null）/ disabled（后端已省略，这里防调用方把原始条件直接传进来）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/try-dry-rows.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 */
import { mapConditionsToDryRows } from '../src/utils/tryDryRows.ts'
import type { DryConditionRow, DryRow, MapConditionsOptions } from '../src/utils/tryDryRows.ts'

let fails = 0
let pass = 0

function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) { console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`); fails++ }
  else { pass++; console.log(`✓ ${label}`) }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

/** 后端字段全量形状（与 MatchConditionResult 逐字段对齐）。 */
function cond(over: Partial<DryConditionRow> = {}): DryConditionRow {
  return {
    group: 'headers',
    key: 'x-token',
    operator: 'equalTo',
    raw: 'abc',
    rendered: null,
    actual: 'abc',
    ok: true,
    error: null,
    missing: [],
    ...over,
  }
}

const undefinedText = (row: DryConditionRow) => `变量 ${row.missing.join('、')} 未定义`
const opts: MapConditionsOptions = { errorText: undefinedText }

console.log('\n== 1) ok 行：ok→hit、raw→expected ==')
{
  eq(mapConditionsToDryRows([cond()], opts), [{
    group: 'headers', key: 'x-token', operator: 'equalTo',
    expected: 'abc', actual: 'abc', hit: true, error: null,
  }], '基本条件逐字段映射')

  const rendered = mapConditionsToDryRows([cond({
    raw: '${vars.global.token}', rendered: 'abc', actual: 'abc',
  })], opts)
  eq(rendered[0].expected, '${vars.global.token}', 'expected 取 raw（模板原文），不是 rendered')
  eq(rendered[0].actual, 'abc', 'actual 仍取后端实际值')

  const absent = mapConditionsToDryRows([cond({
    group: 'query', key: 'page', operator: 'absent', raw: '', actual: null, ok: true,
  })], opts)
  eq(absent[0].actual, null, 'absent 命中时 actual 允许为 null')
  eq(absent[0].hit, true, 'absent 命中 → hit true')

  const two = mapConditionsToDryRows([
    cond({ group: 'headers', key: 'a' }),
    cond({ group: 'body', key: '$.id', operator: 'contains', raw: '7', actual: '42', ok: false }),
  ], opts)
  eq(two.map((r) => [r.group, r.key, r.hit]), [['headers', 'a', true], ['body', '$.id', false]],
     '多行保持后端顺序，红绿各自映射')
}

console.log('\n== 2) error 行：文案由调用方传入，绝不回退字面模板 ==')
{
  const r = mapConditionsToDryRows([cond({
    group: 'query', key: 'token', raw: '${vars.global.nope}', rendered: null,
    actual: null, ok: false, error: 'variable_undefined', missing: ['vars.global.nope'],
  })], opts)[0]
  eq(r.actual, '变量 vars.global.nope 未定义', 'variable_undefined → 调用方给的「变量 X 未定义」')
  eq(r.hit, false, 'error 行恒为未命中')
  eq(r.expected, '${vars.global.nope}', 'error 行仍展示条件原文')
  eq(r.error, 'variable_undefined', 'error 代码保留在行上（模板用它挑中性/失败标签）')

  const bad = mapConditionsToDryRows([cond({
    group: 'body', key: '$.x', raw: '${request.query.a}', rendered: null,
    actual: null, ok: false, error: 'bad_expr', missing: [],
  })], { errorText: (row) => `不受支持：${row.raw}` })[0]
  eq(bad.actual, '不受支持：${request.query.a}', 'bad_expr 也走调用方文案（回调拿到原始行）')

  const noCb = mapConditionsToDryRows([cond({
    actual: null, ok: false, error: 'variable_undefined', missing: ['vars.global.nope'],
  })])[0]
  eq(noCb.actual, 'variable_undefined', '没有 errorText 回调时原样返回 error 代码（不猜中文）')
}

console.log('\n== 3) missing 行：actual 原样为 null ==')
{
  const r = mapConditionsToDryRows([cond({ actual: null, ok: false, error: null })], opts)[0]
  eq(r.actual, null, '字段缺失 → actual null')
  eq(r.hit, false, '字段缺失 → hit false')

  const empty = mapConditionsToDryRows([cond({ actual: '', ok: false, error: null })], opts)[0]
  eq(empty.actual, '', '空串与 null 是两种状态：空串保留为空串')
}

console.log('\n== 4) disabled / 空输入 ==')
{
  eq(mapConditionsToDryRows(undefined, opts), [], 'undefined → 空数组（老后端无 conditions）')
  eq(mapConditionsToDryRows(null, opts), [], 'null → 空数组')
  eq(mapConditionsToDryRows([], opts), [], '空数组 → 空数组')

  const skipped = mapConditionsToDryRows([
    cond({ group: 'headers', key: 'off', enabled: false }),
    cond({ group: 'headers', key: 'on', enabled: true }),
    cond({ group: 'query', key: 'implicit', enabled: undefined }),
  ], opts)
  eq(skipped.map((r) => r.key), ['on', 'implicit'], 'enabled:false 跳过；缺省/true 保留')

  const noGroup = mapConditionsToDryRows([
    cond({ group: 'query', key: 'q' }),
    cond({ group: 'headers', key: 'h' }),
  ], opts)
  yes(noGroup.every((r: DryRow) => ['headers', 'query', 'body', 'path'].includes(r.group)),
     '已知 group 原样透传')
}

console.log(`\n${fails === 0 ? '✅' : '❌'} ${pass} 条断言全部通过${fails ? `，${fails} 条失败` : ''}`)
if (fails) process.exit(1)
