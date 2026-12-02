/**
 * 接口请求正文格式与 Params 双向同步的纯函数断言（utils/httpBodyFormat.ts）。
 *
 * 为什么值得单测：这些逻辑是「字符串 ↔ 结构」的换算，三条边界都容易错且错了不响
 *   ① Params ↔ URL 双向同步：改表要改 URL、改 URL 要改表，还不能互相覆盖
 *      （停用的行不在 URL 里，直接替换就会把它连同 Key/Value 一起丢掉）
 *   ② Content-Type 自动同步：用户那段是**文本**，解析失败时绝不能覆盖他的半截 JSON
 *   ③ 存量行推导：http_body_format 为 NULL 必须推导成 raw（0047 的安全红线）
 * 仓库没有 jsdom / SFC 编译链，所以这些逻辑必须放在 utils 里才能被测到。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/http-body-format.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================= 断言清单（7 组 + 附 / 88 条）==========================
 *   前 6 组 + 附组合计 79 条，组 7（queryRowsFromCtx / queryDictFromRows）9 条，共 88。
 *   ⚠️ 头部这个总数 2026-10-12 才校准过：此前写「6 组 / 68 条」，而实际跑出来是 79
 *   条（附组没被数进去）。计数与事实不符会让人以为核对过，比不写更坏。
 *   1) splitUrl / queryPairsFromUrl 拆解（12）
 *   2) applyQueryRows 行 → URL（10）
 *   3) mergeQueryRows 双向合并不丢行（12）
 *   4) serializeUrlencoded 与 contentTypeOfFormat（8）
 *   5) setContentTypeHeader / readContentType（12）
 *   6) deriveBodyFormat 存量推导 + formatHasBody（7）
 *   7) queryRowsFromCtx / queryDictFromRows —— 试一试 Params 页签（9）
 *
 * 各组条数与下面的 `// ---- N) …（条数）----` 一律对得上，改断言时同步改这两处。
 * ===========================================================================
 */
import {
  BODY_FORMATS, CONTENT_TYPE_BY_RAW, applyQueryRows, contentTypeOfFormat, countHeaderKeys,
  deriveBodyFormat, formatHasBody, mergeQueryRows, queryDictFromRows, queryPairsFromUrl,
  queryRowsFromCtx, readContentType, serializeUrlencoded, setContentTypeHeader, splitUrl,
  type BodyFormRow,
} from '../src/utils/httpBodyFormat.ts'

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

const row = (key: string, value: string, enabled = true): BodyFormRow =>
  ({ key, value, enabled })

// ---- 1) splitUrl / queryPairsFromUrl 拆解（12 条）----
console.log('\n== 1) 拆解 URL（12 条）==')
{
  eq(splitUrl('https://x/a'), { base: 'https://x/a', query: '', fragment: '' }, '1.1 无查询串')
  eq(splitUrl('https://x/a?b=1'), { base: 'https://x/a', query: 'b=1', fragment: '' }, '1.2 有查询串')
  eq(splitUrl('https://x/a?b=1#f'), { base: 'https://x/a', query: 'b=1', fragment: 'f' }, '1.3 带片段')
  eq(splitUrl('https://x/a#f'), { base: 'https://x/a', query: '', fragment: 'f' }, '1.4 只有片段')
  eq(splitUrl(''), { base: '', query: '', fragment: '' }, '1.5 空串')
  eq(splitUrl('?a=1'), { base: '', query: 'a=1', fragment: '' }, '1.6 只有查询串')
  eq(queryPairsFromUrl('https://x/a'), [], '1.7 无查询串 → 空数组')
  eq(queryPairsFromUrl('https://x/a?a=1&b=2'), [{ key: 'a', value: '1' }, { key: 'b', value: '2' }],
    '1.8 两个参数')
  eq(queryPairsFromUrl('https://x/a?a=1&a=2'), [{ key: 'a', value: '1' }, { key: 'a', value: '2' }],
    '1.9 ★同键多值必须保留两行（dict 会静默吞掉后者）')
  eq(queryPairsFromUrl('https://x/a?a'), [{ key: 'a', value: '' }], '1.10 无 = 的键')
  eq(queryPairsFromUrl('https://x/a?a='), [{ key: 'a', value: '' }], '1.11 空值')
  eq(queryPairsFromUrl('https://x/a?a=b%20c&d=e+f'),
    [{ key: 'a', value: 'b c' }, { key: 'd', value: 'e f' }], '1.12 %20 与 + 都当空格')
}

// ---- 2) applyQueryRows 行 → URL（10 条）----
console.log('\n== 2) 行 → URL（10 条）==')
{
  eq(applyQueryRows('https://x/a', []), 'https://x/a', '2.1 空表 → 不带 ?')
  eq(applyQueryRows('https://x/a?old=1', []), 'https://x/a', '2.2 旧查询串被清掉')
  eq(applyQueryRows('https://x/a', [row('a', '1')]), 'https://x/a?a=1', '2.3 一个参数')
  eq(applyQueryRows('https://x/a', [row('a', '1'), row('b', '2')]), 'https://x/a?a=1&b=2', '2.4 两个参数')
  eq(applyQueryRows('https://x/a', [row('a', '1', false)]), 'https://x/a',
    '2.5 ★停用的行不出现在 URL 里')
  eq(applyQueryRows('https://x/a', [row('', 'v')]), 'https://x/a', '2.6 空 key 跳过（?=v 没意义）')
  eq(applyQueryRows('https://x/a#f', [row('a', '1')]), 'https://x/a?a=1#f', '2.7 片段保留')
  eq(applyQueryRows('https://x/a', [row('a b', 'c d')]), 'https://x/a?a%20b=c%20d', '2.8 空格被编码')
  eq(applyQueryRows('https://x/a', [row('tag', 'a'), row('tag', 'b')]), 'https://x/a?tag=a&tag=b',
    '2.9 ★同键多值写回仍是两段')
  eq(applyQueryRows('https://x/a?b=1#f', [row('a', '1')]), 'https://x/a?a=1#f',
    '2.10 查询串整体替换、片段不动')
}

// ---- 3) mergeQueryRows 双向合并不丢行（12 条）----
console.log('\n== 3) 双向合并不丢行（12 条）==')
{
  eq(mergeQueryRows([], [{ key: 'a', value: '1' }]), [row('a', '1')], '3.1 空旧表')
  eq(mergeQueryRows([row('a', '1')], [{ key: 'a', value: '2' }]), [row('a', '2')],
    '3.2 同键取值新的')
  eq(mergeQueryRows([row('a', '1', false)], [{ key: 'a', value: '2' }]), [row('a', '2', false)],
    '3.3 ★同键保留旧行的停用态')
  eq(mergeQueryRows([row('a', '1')], [{ key: 'b', value: '2' }]), [row('b', '2')],
    '3.4 旧行 key 不在 URL 里 → 丢弃')
  const merged = mergeQueryRows([row('a', '1', false)], [])
  eq(merged.length, 1, '3.5 ★停用的行不被丢弃（表里还看得见）')
  eq(merged[0], row('a', '1', false), '3.6 停用的行原样留在表尾')
  eq(mergeQueryRows([row('a', '1'), row('b', '2', false)], [{ key: 'a', value: '9' }]),
    [row('a', '9'), row('b', '2', false)], '3.7 启用行更新 + 停用行保留')
  eq(mergeQueryRows([row('a', '1', false)], [{ key: 'a', value: '2' }, { key: 'a', value: '3' }]),
    [row('a', '2', false), row('a', '3')], '3.8 同键多值：第一行继承停用态，第二行启用')
  // 完整往返：表 → URL → 表，启用的行不丢、停用的行还在
  const rows = [row('a', '1'), row('b', '2', false)]
  const url = applyQueryRows('https://x/p', rows)
  eq(url, 'https://x/p?a=1', '3.9 往返第一步：停用行不进 URL')
  eq(mergeQueryRows(rows, queryPairsFromUrl(url)), rows, '3.10 ★往返之后与出发前一致')
  eq(mergeQueryRows([row('a', '1', false)], [{ key: 'a', value: '1' }]), [row('a', '1', false)],
    '3.11 URL 里出现了停用行的 key：仍按停用呈现（enabled=false 就是不发）')
  eq(mergeQueryRows([], []), [], '3.12 两边都空')
}

// ---- 4) serializeUrlencoded 与 contentTypeOfFormat（8 条）----
console.log('\n== 4) urlencoded 序列化 / Content-Type（8 条）==')
{
  eq(serializeUrlencoded([]), '', '4.1 空')
  eq(serializeUrlencoded([row('a', '1'), row('b', '2')]), 'a=1&b=2', '4.2 两个字段')
  eq(serializeUrlencoded([row('a', '1', false), row('b', '2')]), 'b=2', '4.3 停用不计')
  eq(serializeUrlencoded([row('', 'v')]), '', '4.4 空 key 跳过')
  eq(serializeUrlencoded([row('a', 'b c')]), 'a=b%20c', '4.5 值被编码')
  eq(contentTypeOfFormat('raw', 'json'), 'application/json', '4.6 raw·json')
  eq(contentTypeOfFormat('raw', null), 'application/json', '4.7 ★rawType 为 NULL（存量）按 json')
  eq(contentTypeOfFormat('urlencoded', null), 'application/x-www-form-urlencoded', '4.8 urlencoded')
  eq(contentTypeOfFormat('form_data', null), null, '4.9 multipart 的 boundary 执行端生成')
  eq(contentTypeOfFormat('none', null), null, '4.10 none 没有正文')
}

// ---- 5) setContentTypeHeader / readContentType（12 条）----
console.log('\n== 5) Content-Type 读写（12 条）==')
{
  const r1 = setContentTypeHeader('{\n  "Authorization": "Bearer x"\n}', 'application/json')
  yes(r1.ok, '5.1 合法 JSON → ok')
  eq(readContentType(r1.text), 'application/json', '5.2 写进去读得回来')
  yes(r1.text.includes('"Authorization": "Bearer x"'), '5.3 别的头原样保留')
  const r2 = setContentTypeHeader('{"Content-Type":"text/plain","X-A":"1"}', 'application/json')
  eq(readContentType(r2.text), 'application/json', '5.4 ★覆盖已存在的 Content-Type')
  eq(readContentType('{"content-type":"text/plain"}'), 'text/plain', '5.5 小写键也读得到')
  eq(readContentType(setContentTypeHeader('{"content-type":"text/plain","X":"1"}',
    'application/json').text), 'application/json', '5.6 ★小写键也被正确替换')
  const r3 = setContentTypeHeader('{"X":"1"}', null)
  eq(readContentType(r3.text), null, '5.7 ct=null 表示删除该键')
  const r4 = setContentTypeHeader('', 'application/json')
  yes(r4.ok && readContentType(r4.text) === 'application/json', '5.8 空文本 → 造一个只含 CT 的对象')
  eq(setContentTypeHeader('', null), { text: '', ok: true }, '5.9 空文本 + null → 仍为空')
  // ★承重：不是合法 JSON 时原样返回，绝不覆盖用户半截的文本
  const bad = '{"Authorization": "Bearer x"'   // 少右括号
  const r5 = setContentTypeHeader(bad, 'application/json')
  eq(r5, { text: bad, ok: false }, '5.10 ★非法 JSON 原样返回且 ok=false')
  const notObj = '["a"]'
  eq(setContentTypeHeader(notObj, 'application/json'), { text: notObj, ok: false },
    '5.11 数组不是对象 → 不动')
  eq(readContentType('not json'), null, '5.12 非 JSON 读出 null（不抛）')
}

// ---- 6) deriveBodyFormat 存量推导 + formatHasBody（8 条）----
console.log('\n== 6) 存量推导 / 有没有正文（8 条）==')
{
  eq(deriveBodyFormat({}), { format: 'raw', rawType: 'json' },
    '6.1 ★全 NULL → raw/json（0047 的安全红线）')
  eq(deriveBodyFormat({ http_body: '{"a":1}' }), { format: 'raw', rawType: 'json' },
    '6.2 有正文无格式 → raw')
  eq(deriveBodyFormat({ http_headers: { 'Content-Type': 'application/json' } }),
    { format: 'raw', rawType: 'json' }, '6.3 CT 是 json → json')
  eq(deriveBodyFormat({ http_headers: { 'Content-Type': 'text/plain' } }),
    { format: 'raw', rawType: 'text' }, '6.4 CT 是 text/plain → text')
  eq(deriveBodyFormat({ http_headers: { 'Content-Type': 'application/xml' } }),
    { format: 'raw', rawType: 'xml' }, '6.5 CT 是 xml → xml')
  eq(deriveBodyFormat({ http_headers: { 'content-type': 'TEXT/CSV' } }),
    { format: 'raw', rawType: 'text' }, '6.6 小写键 + 大写值也认')
  eq(deriveBodyFormat({ http_body_format: 'form_data', http_raw_type: 'text' }),
    { format: 'form_data', rawType: 'text' }, '6.7 已存格式原样返回')
  eq(deriveBodyFormat({ http_body_format: 'binary' }), { format: 'binary', rawType: 'json' },
    '6.8 binary 不带 rawType → json（不影响发送，只影响界面）')
}

console.log('\n== 附) countHeaderKeys（Headers 页签徽标）（7 条）==')
{
  // 徽标必须是条目数，不是行数：美化后的 JSON 里**一个**头也占 4 行。
  // 实测徽标显示 3 而用户只配了 1 个头，用户原话「这个计数也存在问题」。
  eq(countHeaderKeys('{\n  "Content-Type": "application/json"\n}'), 1,
    '附.1 ★美化过的单头 JSON 数是 1，不是 4 行')
  eq(countHeaderKeys('{"A":"1","B":"2"}'), 2, '附.2 两个头')
  eq(countHeaderKeys('{}'), 0, '附.3 空对象 → 0（不显示徽标）')
  eq(countHeaderKeys(''), 0, '附.4 空文本 → 0')
  eq(countHeaderKeys('   '), 0, '附.5 只有空白 → 0')
  eq(countHeaderKeys('{"A":"1"'), null, '附.6 ★半截 JSON → null（不显示错的数）')
  eq(countHeaderKeys('["a"]'), null, '附.7 数组不是头对象 → null')
}

console.log('\n== 附) formatHasBody（Body 页签的蓝点）（6 条）==')
{
  yes(!formatHasBody('none', [], '{"a":1}'), '附.1 none 永远算没有正文')
  yes(formatHasBody('raw', [], '{"a":1}'), '附.2 raw 有文本')
  yes(!formatHasBody('raw', [], '   '), '附.3 raw 只有空白不算')
  yes(formatHasBody('urlencoded', [row('a', '1')], ''), '附.4 urlencoded 有启用行')
  yes(!formatHasBody('urlencoded', [row('a', '1', false)], ''), '附.5 全停用不算')
  yes(formatHasBody('form_data', [{ key: 'f', value: '', enabled: true, type: 'file' }], ''),
    '附.6 form-data 的文件行算正文（哪怕 value 空）')
}

eq(BODY_FORMATS.map((f) => f.value).join(','),
  'none,form_data,urlencoded,raw', '附.7 四个格式的顺序与后端取值域一致')
eq(Object.keys(CONTENT_TYPE_BY_RAW).join(','), 'json,text,xml', '附.9 raw 三个子类型')

console.log('\n== 7) queryRowsFromCtx / queryDictFromRows（试一试 Params 页签）（8 条）==')
{
  eq(queryRowsFromCtx({ query: { a: '1', b: '2' } }), [row('a', '1'), row('b', '2')], '7.1 字典 → 行')
  eq(queryRowsFromCtx({}), [], '7.2 空上下文 → 空表')
  eq(queryRowsFromCtx({ query: { a: 1, b: null } }), [row('a', '1'), row('b', '')],
     '7.3 非字符串值转字符串，null 变空串')
  eq(queryRowsFromCtx({ query: { a: '1' }, path: '/p?a=9&b=2' }),
     [row('a', '1'), row('b', '2')], '7.4 同键以字典为准，路径里只补新键')
  eq(queryRowsFromCtx({ path: '/p?a=1&a=2' }), [row('a', '1'), row('a', '2')],
     '7.5 ★同键多值是两行（URL 里就是两个，只在字典键上去重）')
  // RFC3986：fragment 在 query 之后，所以 /p?a=1#f 的查询串是 a=1；
  // 反过来 /p#f?a=1 的那个 ? 属于 fragment，取不到才对（splitUrl 的既有口径）
  eq(queryRowsFromCtx({ query: {}, path: '/p?a=1#f' }), [row('a', '1')],
     '7.6 query 在 fragment 之前时取得到')
  eq(queryRowsFromCtx({ query: {}, path: '/p#f?a=1' }), [], '7.7 fragment 里的 ? 不算查询串')
  eq(queryDictFromRows([row('a', '1'), row('b', '2', false)]), { a: '1' },
     '7.8 ★停用的行不进字典（关掉的参数不发）')
  eq(queryDictFromRows(queryRowsFromCtx({ query: { a: '1', b: '2' } })), { a: '1', b: '2' },
     '7.9 往返无损')
}

console.log(fails ? `\n${pass} 条断言：${pass} 通过, ${fails} 失败` : `\n${pass} 条断言全部通过`)
process.exit(fails ? 1 : 0)
