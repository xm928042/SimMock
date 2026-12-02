/**
 * 预览 marker 显示判定的单测（纯函数）。
 *
 * 覆盖的是 2026-10-21 审计出的三类边界：
 *   ① 引号外 `${...}`：parse 报错但渲染结果合法 JSON → **抑制**（真跑 200）
 *   ② 真坏 JSON（缺逗号/尾逗号/截断）：渲染结果非法 → **保留**（真跑 500）
 *   ③ validate 独有的语义 error（孤儿 $then 等）：**永远保留**（preview 看不到）
 */
import {
  filterMarkersForDisplay,
  isRenderOutputValidJson,
  type MarkerLike,
} from '../src/utils/previewMarkers.ts'

let pass = 0
let fail = 0
function ok(cond: boolean, name: string, detail = '') {
  if (cond) { pass++; console.log(`  ✓ ${name}`) }
  else { fail++; console.error(`  ✗ ${name}${detail ? ' — ' + detail : ''}`) }
}

const err = (code: string): MarkerLike => ({ severity: 'error', message: code, code })
const warn = (code: string): MarkerLike => ({ severity: 'warning', message: code, code })

console.log('isRenderOutputValidJson')
ok(isRenderOutputValidJson('{"a":1}') === true, '合法 JSON → true')
ok(isRenderOutputValidJson('{"a": 1 "b": 2}') === false, '缺逗号 → false')
ok(isRenderOutputValidJson('{"a":1,}') === false, '尾逗号 → false')
ok(isRenderOutputValidJson('{"a":1') === false, '截断 → false')
ok(isRenderOutputValidJson('') === false, '空串 → false')
ok(isRenderOutputValidJson(null) === false, 'null → false')
ok(isRenderOutputValidJson('  {"a":1}  ') === true, '带空白 → true')

console.log('① 引号外占位符：parse 错但输出合法 → 抑制')
{
  const out = filterMarkersForDisplay(
    [err('json_parse_error')],
    { ok: true, mode: 'text', output: '{"ZSW_ID": "云南省", "n": 1}' },
    'json',
  )
  ok(out.length === 0, '红线被抑制', JSON.stringify(out))
}

console.log('② 真坏 JSON：输出非法 → 保留')
for (const [name, output] of [
  ['缺逗号', '{"a": 1 "b": 2}'],
  ['尾逗号', '{"a":1,}'],
  ['截断', '{"a":1'],
] as const) {
  const out = filterMarkersForDisplay(
    [err('json_parse_error')],
    { ok: true, mode: 'text', output },
    'json',
  )
  ok(out.length === 1, `${name} 红线保留`, JSON.stringify(out))
}

console.log('③ validate 独有的语义 error → 永远保留')
for (const code of ['orphan_branch_key', 'set_not_first', 'set_in_switch_branch', 'sibling_key_dropped', 'unknown_directive', 'faker_member_not_called']) {
  const out = filterMarkersForDisplay(
    [err(code)],
    { ok: true, mode: 'json', output: '{"a":1}' },
    'json',
  )
  ok(out.length === 1, `${code} 保留`, JSON.stringify(out))
}

console.log('其它边界')
ok(
  filterMarkersForDisplay([warn('if_literal_value')], { ok: true, mode: 'json', output: '{"a":1}' }, 'json').length === 1,
  'warning 永远保留',
)
ok(
  filterMarkersForDisplay([err('json_parse_error')], { ok: false, mode: 'json', output: null }, 'json').length === 1,
  '预览失败时红线保留',
)
ok(
  filterMarkersForDisplay([err('json_parse_error')], { ok: true, mode: 'text', output: '{"a":1}' }, 'xml').length === 1,
  '非 json 格式不抑制',
)
ok(
  filterMarkersForDisplay([], { ok: true, mode: 'json', output: '{"a":1}' }, 'json').length === 0,
  '空列表 → 空',
)
ok(
  filterMarkersForDisplay([err('json_parse_error'), err('orphan_branch_key')], { ok: true, mode: 'text', output: '{"a":1}' }, 'json').length === 1,
  '混合场景：只抑制 parse 错，语义错保留',
)

console.log(`\n${pass + fail} 条断言：${pass} 通过 / ${fail} 失败`)
process.exit(fail ? 1 : 0)
