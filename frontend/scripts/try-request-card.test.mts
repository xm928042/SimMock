/**
 * 「试一试」请求卡纯函数的断言（utils/tryRequestCard.ts）。
 *
 * 为什么值得单测：这些判据错了都不响，且错了会把人引到错的方向——
 *   ① path_params 推导与后端口径不一致 → 用户按错的值配 match_path_params
 *      （贪婪还是惰性，直接决定 `/ps/{fm}_{wms}` 配 `/ps/a_b_c` 提出什么）
 *   ② Headers 半截 JSON 被静默吞掉 → 用户以为配上了，实际什么都没发
 * 仓库没有 jsdom / SFC 编译链，所以这些逻辑必须放在 utils 里才能被测到。
 *
 * 住在 httpBodyFormat.ts 的 queryRowsFromCtx / queryDictFromRows 不在这里测 ——
 * 它们的断言在 http-body-format.test.mts 组 7，跟函数住同一个文件，改那个文件的
 * 人才看得见守卫（2026-10-12 从本文件搬过去的）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/try-request-card.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================= 断言清单（5 组 / 48 条）============================
 *   1) pathParamsFromTemplate 与后端 _template_to_regex 同口径（19）
 *   2) pathParamsEcho 的 match_type 门禁（8）
 *   3) pathForParamExtraction 剥离 ? 与 #（6）
 *   4) parseHeadersText / serializeHeaders（11）
 *   5) 预判逐条判定改由后端 conditions 驱动（3，Task 10）
 *
 * 各组条数与实际条数对得上（2026-10-12 校准；此前写「4 组 / 34 条」而实际 38 条，
 * 且文件里根本没有它要求对照的 `// ---- N) …（条数）----` 锚点）。改断言先改这里。
 * ===========================================================================
 */
import {
  parseHeadersText, pathForParamExtraction, pathParamsEcho, pathParamsFromTemplate,
  serializeHeaders,
} from '../src/utils/tryRequestCard.ts'
import { mapConditionsToDryRows } from '../src/utils/tryDryRows.ts'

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

console.log('\n== 1) pathParamsFromTemplate 与后端同口径（16 条）==')
{
  eq(pathParamsFromTemplate('/orders/{id}', '/orders/123'), { id: '123' }, '单参数')
  eq(pathParamsFromTemplate('/orders/{id}/items/{itemId}', '/orders/7/items/9'),
     { id: '7', itemId: '9' }, '两段各一参数')
  // ★贪婪：与 Python re 的回溯结果逐字相同（后端 _template_to_regex 用 [^/]+）
  eq(pathParamsFromTemplate('/ERP_WMS/ps/{fm}_{wms}', '/ERP_WMS/ps/zmmznk_fm_wms_tbpd_re'),
     { fm: 'zmmznk_fm_wms_tbpd', wms: 're' }, '★同一段里两个参数按贪婪切分（与后端一致）')
  eq(pathParamsFromTemplate('/a/{x}/b', '/a/1/b'), { x: '1' }, '中间段')
  eq(pathParamsFromTemplate('/a/{x}', '/a/1/2'), null, '参数不吃 /，多一段即不匹配')
  eq(pathParamsFromTemplate('/a/{x}', '/a/'), null, '参数至少 1 个字符')
  eq(pathParamsFromTemplate('/a/{x}', '/b/1'), null, '字面量不符即不匹配')
  eq(pathParamsFromTemplate('/no/params', '/no/params'), {}, '无占位符 → 空 dict（不是 null）')
  eq(pathParamsFromTemplate('/no/params', '/other'), null, '无占位符但路径不符 → null')
  eq(pathParamsFromTemplate('/x/{id}', ''), null, '空路径 → null')
  // 正则元字符必须被转义，否则 . 会匹配任意字符
  eq(pathParamsFromTemplate('/v1.0/{id}', '/v1x0/5'), null, '字面量里的 . 已转义')
  eq(pathParamsFromTemplate('/v1.0/{id}', '/v1.0/5'), { id: '5' }, '字面量里的 . 正常匹配')
  // {3} 这类不是合法占位符（后端 _TEMPLATE_PARAM_RE 要求字母/下宽开头）
  eq(pathParamsFromTemplate('/x/\\d{3}', '/x/\\d{3}'), {}, '\\d{3} 不当占位符，按字面量匹配')
  // ★重名占位符：JS 的 new RegExp 会抛 SyntaxError（重复命名组），而后端同样不拦
  //   （apis.py 只校验 regex 型）。这里必须吞成 null —— 它跑在 computed 里，抛出去
  //   整张请求卡连路径框带发送按钮一起消失。
  eq(pathParamsFromTemplate('/a/{x}/b/{x}', '/a/1/b/2'), null, '★重名占位符 → null（不抛异常）')
  eq(pathParamsEcho('/a/{x}/b/{x}', 'template', '/a/1/b/2'), { kind: 'miss' },
     '★重名占位符时回显降级为 miss（不抛异常，页面不崩）')
  eq(pathParamsFromTemplate('/a/{x}{y}', '/a/12'), { x: '1', y: '2' }, '连续占位符按贪婪切开')
  eq(pathParamsFromTemplate('/v1.0+({id})[x]|y', '/v1.0+(7)[x]|y'), { id: '7' },
     '正则元字符 + ( ) [ ] | 与占位符混排')
  // ★查询串/fragment 不参与推导：浏览器发送时丢掉 fragment，后端按丢掉后的值提取，
  //   回显若把 #frag 算进去，「仅匹配」和「测试发送」会对同一条路径给出相反结论
  eq(pathParamsFromTemplate('/ps/{fm}_{wms}', pathForParamExtraction('/ps/a_b#frag')),
     { fm: 'a', wms: 'b' }, '★fragment 剥离后再推导')
  eq(pathParamsFromTemplate('/ps/{fm}_{wms}', pathForParamExtraction('/ps/a_b?x=1')),
     { fm: 'a', wms: 'b' }, '★查询串剥离后再推导')
}

console.log('\n== 1b) pathForParamExtraction 剥离（5 条）==')
{
  eq(pathForParamExtraction('/a/b'), '/a/b', '干净路径原样返回')
  eq(pathForParamExtraction('/a/b?x=1'), '/a/b', '? 之后全丢')
  eq(pathForParamExtraction('/a/b#f'), '/a/b', '# 之后全丢')
  eq(pathForParamExtraction('/a/b?x=1#f'), '/a/b', '? 和 # 都在时取最靠前的那个')
  eq(pathForParamExtraction(''), '', '空串 → 空串')
  eq(pathForParamExtraction('?x=1'), '', '纯查询串 → 空（调用方要兜底成 /）')
}

console.log('\n== 2) pathParamsEcho 的 match_type 门禁（8 条）==')
{
  eq(pathParamsEcho('/o/{id}', 'template', '/o/1'), { kind: 'ok', params: { id: '1' } }, 'template + 命中 → ok')
  eq(pathParamsEcho('/o/{id}', 'template', '/o/1/2'), { kind: 'miss' }, 'template + 对不上 → miss')
  eq(pathParamsEcho('/o/1', 'exact', '/o/1'), { kind: 'none' }, 'exact 不提参数（后端明确不抽）')
  eq(pathParamsEcho('/o', 'contains', '/o/1/2'), { kind: 'none' }, 'contains 不提参数')
  eq(pathParamsEcho('^/o/(?P<id>\\d+)$', 'regex', '/o/123'), { kind: 'none' },
     '★regex 不前端推：Python 正则搬到 JS 会给出错值，宁可显示不提')
  eq(pathParamsEcho(undefined, 'template', '/o/1'), { kind: 'none' }, '没给路由 → none')
  eq(pathParamsEcho('/o/{id}', undefined, '/o/1'), { kind: 'none' }, '没给 match_type → none')
  eq(pathParamsEcho('/o/{id}', 'template', ''), { kind: 'none' }, '空路径 → none（组件据此提示"路径为空"）')
  eq(pathParamsEcho('/o/{id}', 'template', '/o/1?x=2#f'), { kind: 'ok', params: { id: '1' } },
     '★带查询串/fragment 的输入也按路由路径推导')
}

console.log('\n== 4) parseHeadersText / serializeHeaders（11 条）==')
{
  eq(parseHeadersText(''), { ok: true, headers: {} }, '空文本 = 没有头，不报错')
  eq(parseHeadersText('   '), { ok: true, headers: {} }, '纯空白同理')
  eq(parseHeadersText('{"Content-Type":"application/json"}'),
     { ok: true, headers: { 'Content-Type': 'application/json' } }, '正常对象')
  eq(parseHeadersText('{"a":1}'), { ok: true, headers: { a: 1 } }, '值不强转字符串（后端是 dict[str, Any]）')
  eq(parseHeadersText('{"a":{"b":"c"}}'), { ok: true, headers: { a: { b: 'c' } } },
     '嵌套对象原样通过（模板里可能要取子字段）')
  const bad = parseHeadersText('{"a":')
  yes(!bad.ok && /不是合法 JSON/.test(bad.error), '半截 JSON → 不 ok + 中文错误原因')
  const arr = parseHeadersText('[1,2]')
  yes(!arr.ok && /必须是 JSON 对象/.test(arr.error), '数组 → 要求对象')
  const nul = parseHeadersText('null')
  yes(!nul.ok && /必须是 JSON 对象/.test(nul.error), 'null → 要求对象')
  eq(serializeHeaders({ a: '1' }), '{\n  "a": "1"\n}', '字典 → 两行缩进文本')
  eq(serializeHeaders({}), '', '空字典 → 空串（不给 "{}"）')
  eq(serializeHeaders(null), '', 'null → 空串')
}

console.log('\n== 5) 预判逐条判定改由后端 conditions 驱动（3 条）==')
{
  // Task 10 删掉了前端算子复刻；TryRunner 只把后端逐条件结果改名展示。
  const ok = mapConditionsToDryRows([{
    group: 'headers', key: 'x-token', operator: 'equalTo',
    raw: '${vars.global.token}', rendered: 'abc', actual: 'abc',
    ok: true, error: null, missing: [],
  }])[0]
  eq([ok.expected, ok.actual, ok.hit], ['${vars.global.token}', 'abc', true],
     'expected 取 raw、actual 取后端值、hit 取 ok')

  const bad = mapConditionsToDryRows([{
    group: 'query', key: 'token', operator: 'equalTo',
    raw: '${vars.global.nope}', rendered: null, actual: null,
    ok: false, error: 'variable_undefined', missing: ['vars.global.nope'],
  }], { errorText: (r) => `变量 ${r.missing.join('、')} 未定义` })[0]
  eq([bad.actual, bad.hit], ['变量 vars.global.nope 未定义', false],
     '变量错误不再显示成「字面值不匹配」')

  const missing = mapConditionsToDryRows([{
    group: 'body', key: '$.id', operator: 'exists',
    raw: '', rendered: null, actual: null, ok: false, error: null, missing: [],
  }])[0]
  eq([missing.actual, missing.hit], [null, false], '字段缺失保留 null（渲染层显示「缺失」）')
}

console.log(`\n${fails === 0 ? '✅' : '❌'} ${pass} 条断言全部通过${fails ? `，${fails} 条失败` : ''}`)
if (fails) process.exit(1)
