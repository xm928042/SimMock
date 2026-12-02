/**
 * P1-1 / P1-2 / P1-3 的纯逻辑守卫：上下文克隆、引用快速路径、分批边界、
 * 出站头控制字符。与 try-var-wiring 的 SFC 形状守卫互补：这里测真实函数行为。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/try-resolve-vars.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  cloneRequestCtx, hasVarReferences, splitResolveBatches,
  validateOutboundHeaderValues, HEADER_VALUE_POLICY,
  RESOLVE_MAX_ITEMS, RESOLVE_MAX_KEY, RESOLVE_MAX_TEXT, RESOLVE_MAX_TOTAL_CHARS,
} from '../src/utils/tryResolve.ts'
import { smartFillCtx } from '../src/utils/smartRequest.ts'
import ts from 'typescript'
import { i18n } from '../src/locales/index.ts'

const read = (rel: string) => readFileSync(fileURLToPath(new URL(`../${rel}`, import.meta.url)), 'utf8')
let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function eq<T>(actual: T, expected: T, label: string) {
  yes(Object.is(actual, expected), `${label}（实际 ${String(actual)}）`)
}
function jsonEq<T>(actual: T, expected: T, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  yes(a === e, `${label}（实际 ${a}，期望 ${e}）`)
}

console.log('\n== P1-1 cloneRequestCtx 保留发送字段 ==')
{
  const src = {
    method: 'POST', path: '/x', headers: { a: '1' }, query: { q: '2' },
    path_params: { id: '3' }, body: '', client_ip: '127.0.0.1',
    body_format: 'form_data' as const, body_raw_type: 'json' as const,
    body_rows: [{ key: 'status', value: '${vars.global.status}', enabled: true, type: 'text' }],
  }
  const out = cloneRequestCtx(src)
  eq(out.body_format, 'form_data', '保留 body_format')
  eq(out.body_raw_type, 'json', '保留 body_raw_type')
  eq(out.body_rows?.length, 1, '保留 body_rows')
  yes(out.body_rows !== src.body_rows && out.body_rows?.[0] !== src.body_rows[0],
    'body_rows 数组与行对象都是新引用（逐行浅拷贝）')
  yes(out.headers !== src.headers && out.query !== src.query,
    'headers / query 断开父级别名')
  out.body_rows![0].value = 'OK'
  eq(src.body_rows[0].value, '${vars.global.status}', '改克隆不污染父级输入')
  const minimal = cloneRequestCtx(undefined)
  eq(minimal.body_format, undefined, '无 src 时不凭空造出 body_format')
  eq(minimal.body_rows?.length, 0, '无 src 时 body_rows 仍是空数组')
  const runner = read('src/components/workbench/TryRunner.vue')
  yes(/function cloneCtx\([\s\S]{0,400}?return cloneRequestCtx\(/.test(runner),
    'TryRunner.cloneCtx 委托给唯一纯函数 cloneRequestCtx')
  yes(!/function cloneSendCtx\(/.test(runner),
    'cloneSendCtx 已退役，发送与 UI 上下文只有一份克隆口径')
}

console.log('\n== P1-2 引用扫描 / 分批边界 ==')
{
  eq(hasVarReferences('plain 70KB text'), false, '零引用：纯文本不调 resolveVars')
  // 2026-11-14 round2 Spec 评审 P1-2 裁决：`$${` 不产出 span，但后端 render_refs
  // 会把转义序列还原成字面量 `${`——escape-only 字段也必须送渲染，否则预判显示
  // `$${x}`、真跑拿到 `${x}`，同一份输入两条路正文不同。旧期望 false 固化了缺陷。
  eq(hasVarReferences('$${vars.global.x}'), true, 'escape-only 也算引用（必须送渲染）')
  eq(hasVarReferences('a $${x} b'), true, '内嵌 escape-only 同样要送')
  eq(hasVarReferences('plain text, no dollar brace'), false, '真零引用仍走快速路径')
  eq(hasVarReferences('Bearer ${vars.global.token}'), true, '内嵌引用会被扫描到')
  eq(hasVarReferences('${vars.global.a("}")}'), true, '引号内括号配对扫描仍认出引用')
  eq(hasVarReferences('${vars.global.a'), true, '未闭合引用保守判有（不静默发送字面量）')

  const item = (i: number, text = '${vars.global.x}') => ({ key: `k${i}`, text, kind: 'text' as const })
  const fit = Array.from({ length: RESOLVE_MAX_ITEMS }, (_, i) => item(i))
  const fitPlan = splitResolveBatches(fit)
  jsonEq(fitPlan.batches, [fit], `${RESOLVE_MAX_ITEMS} 项仍是单批（边界值不拆）`)
  eq(fitPlan.error, null, '边界内无错误')

  const overItems = Array.from({ length: RESOLVE_MAX_ITEMS + 1 }, (_, i) => item(i))
  const overPlan = splitResolveBatches(overItems)
  eq(overPlan.batches.length, 2, '超一项拆成两批')
  eq(overPlan.batches[0].length, RESOLVE_MAX_ITEMS, '第一批取满')
  eq(overPlan.batches[1].length, 1, '第二批 1 项')
  eq(overPlan.batches.flat().length, overItems.length, '分批不丢字段')

  const overChars = Array.from({ length: RESOLVE_MAX_ITEMS }, (_, i) => item(i, '${vars.global.x}' + 'x'.repeat(2050)))
  const charPlan = splitResolveBatches(overChars)
  yes(charPlan.batches.length > 1, '总字符超预算时按字段分批')
  yes(charPlan.batches.every((batch) => batch.reduce((n, x) => n + [...x.key].length + [...x.text].length, 0) <= RESOLVE_MAX_TOTAL_CHARS),
    '每批字符预算都不超上限（与实现同用码点口径）')

  const oversize = [{ key: 'body', text: '${vars.global.x}' + 'x'.repeat(RESOLVE_MAX_TEXT), kind: 'text' as const }]
  jsonEq(splitResolveBatches(oversize), { batches: [], error: { key: 'body', limit: RESOLVE_MAX_TEXT } },
    '单 text 超上限且带引用：整条失败，绝不切片/静默截断')

  const inertOversize = [{ key: 'body', text: 'x'.repeat(70000), kind: 'text' as const }]
  jsonEq(splitResolveBatches(inertOversize), { batches: [], error: null },
    '零引用的 70KB 单字段不送解析端点（快速路径覆盖它）')

  // 上限按 **Unicode 码点** 计（后端 Pydantic max_length 是 Python len）。
  // '🔑' 是单码点（U+1F511）但 UTF-16 占 2 个码元：65 个 emoji 旧口径判 130 > 128，
  // 会误报超界；新口径 65 码点合法。
  const emojiKeyFit = [{ key: '🔑'.repeat(65), text: '${vars.global.x}', kind: 'text' as const }]
  jsonEq(splitResolveBatches(emojiKeyFit), { batches: [emojiKeyFit], error: null },
    '65 码点的 key 不超界（旧 .length 会判 130）')
  const emojiKeyOver = [{ key: '🔑'.repeat(129), text: '${vars.global.x}', kind: 'text' as const }]
  jsonEq(splitResolveBatches(emojiKeyOver),
    { batches: [], error: { key: emojiKeyOver[0].key, limit: RESOLVE_MAX_KEY } },
    '129 码点的 key 仍超界（改口径不等于放宽上限）')
  const emojiTextFit = [{ key: 'body', text: '${vars.global.x}' + '🔑'.repeat(40000), kind: 'text' as const }]
  jsonEq(splitResolveBatches(emojiTextFit), { batches: [emojiTextFit], error: null },
    '40016 码点的 text 不超界（旧 .length 会判 80016）')
  const textOver = [{ key: 'body', text: '${vars.global.x}' + 'x'.repeat(RESOLVE_MAX_TEXT - 15), kind: 'text' as const }]
  jsonEq(splitResolveBatches(textOver),
    { batches: [], error: { key: 'body', limit: RESOLVE_MAX_TEXT } },
    '码点口径下的 text 上界仍然生效')

  const mixed = [item(1), { key: 'plain', text: 'no refs here', kind: 'text' as const }]
  jsonEq(splitResolveBatches(mixed).batches, [[item(1)]], '只把含引用字段送去解析')

  const varTokens = read('src/utils/varTokens.ts')
  yes(varTokens.includes('export function hasVarReferences') && varTokens.includes('scanVarSpans('),
    'hasVarReferences 在 varTokens.ts 复用 scanVarSpans 单一词法器')
  const resolveSrc = read('src/utils/tryResolve.ts')
  yes(/import \{ hasVarReferences \} from '\.\/varTokens\.ts'/.test(resolveSrc)
    && !/new RegExp|\.match\(|\/\[[^\]]*\$/.test(resolveSrc),
    '分批模块从词法真源导入，不另写占位符正则')
  function RUNNER_IMPORT_OK(s: string) {
    return /import \{[^}]*cloneRequestCtx[^}]*\} from '@\/utils\/tryResolve'/.test(s)
      && /import \{[^}]*splitResolveBatches[^}]*\} from '@\/utils\/tryResolve'/.test(s)
  }
  const runner = read('src/components/workbench/TryRunner.vue')
  yes(RUNNER_IMPORT_OK(runner), 'TryRunner 从 tryResolve 导入克隆与分批入口')
}

console.log('\n== P1-2 / P1-3 双语错误文案区分 ==')
{
  const zh = (key: string, named?: Record<string, unknown>) => {
    i18n.global.locale.value = 'zh-CN'
    return i18n.global.t(key, named ?? {}) as string
  }
  const en = (key: string, named?: Record<string, unknown>) => {
    i18n.global.locale.value = 'en'
    return i18n.global.t(key, named ?? {}) as string
  }
  yes(zh('try.varFieldLimit', { key: 'body', limit: 65536 }).includes('body')
    && zh('try.varFieldLimit', { key: 'body', limit: 65536 }).includes('65536'),
  '中文单字段超界文案点名字段与上限')
  yes(en('try.varFieldLimit', { key: 'body', limit: 65536 }).includes('body')
    && en('try.varFieldLimit', { key: 'body', limit: 65536 }).includes('65536'),
  '英文单字段超界文案点名字段与上限')
  yes(zh('try.varShapeBlocked') !== zh('try.varCannotSend')
    && !zh('try.varShapeBlocked').includes('变量未定义'),
  '中文形状闸失败不冒充「变量未定义」')
  yes(en('try.varShapeBlocked') !== en('try.varCannotSend')
    && !en('try.varShapeBlocked').includes('undefined'),
  '英文形状闸失败不冒充「变量未定义」')
  yes(zh('try.varHeaderInjection').length > 0 && en('try.varHeaderInjection').length > 0,
    'P1-3 头注入错误键两语齐')
  // 阻断标题不能写死原因：它还兜字段超限/形状闸 422/头注入，写「变量未定义」会说错话
  yes(zh('try.varCannotSend') !== zh('try.varUndefined', { names: 'x' })
    && !zh('try.varCannotSend').includes('未定义')
    && !zh('try.varCannotDryRun').includes('未定义')
    && zh('try.varCannotSend') !== zh('try.varCannotDryRun'),
    '中文阻断标题中性且 send/dry 可区分')
  yes(!en('try.varCannotSend').toLowerCase().includes('undefined')
    && !en('try.varCannotDryRun').toLowerCase().includes('undefined')
    && en('try.varCannotSend') !== en('try.varCannotDryRun'),
    '英文阻断标题中性且 send/dry 可区分')
  const zhTry = read('src/locales/zh-CN/try.ts')
  const enTry = read('src/locales/en/try.ts')
  for (const key of ['varFieldLimit', 'varShapeBlocked', 'varHeaderInjection']) {
    yes(zhTry.includes(`${key}:`) && enTry.includes(`${key}:`), `${key} 中英目录都存在`)
  }
}

console.log('\n== P1-3 出站头值控制字符（与后端同字符集） ==')
{
  eq(HEADER_VALUE_POLICY.tabAllowed, true, 'TAB 是唯一放行的 C0')
  eq(HEADER_VALUE_POLICY.maxC0, 0x1f, 'C0 上界是 0x1f')
  eq(HEADER_VALUE_POLICY.delCode, 0x7f, 'DEL 是 0x7f')
  const bad = validateOutboundHeaderValues({ 'X-Token': 'a\tb' })
  eq(bad.length, 0, 'TAB 放行')
  for (const [label, value] of [
    ['CR', 'a\rb'], ['LF', 'a\nb'], ['CRLF injection', 'x\r\nX-Admin: 1'],
    ['NUL', 'a\0b'], ['C0 0x01', 'a\u0001b'], ['ESC', 'a\u001bb'], ['DEL', 'a\u007fb'],
  ] as const) {
    eq(validateOutboundHeaderValues({ 'X-Token': value })[0], 'headers.X-Token', `${label} 被拒且错误键点名头`)
  }
  const backend = read('../backend/app/services/http_header_policy.py')
  yes(backend.includes('0x1F') && backend.includes('0x7F') && backend.includes('\\t'),
    '后端共享常量覆盖 C0 上界 / TAB / DEL')
  const runnerSrc = read('../backend/app/services/step_runner.py')
  yes(/^from app\.services\.http_header_policy import has_forbidden_header_value$/m.test(runnerSrc),
    '后端 step_runner 的闸门复用共享函数，不手写第二份字符集')
  const mockSrc = read('../backend/app/routers/mock.py')
  yes(/^ +if has_forbidden_header_value\(vs\):$/m.test(runnerSrc)
      && /^ +if has_forbidden_header_value\(vs\):$/m.test(mockSrc),
    '银行请求头与 mock 响应头两个判定点都走共享函数（行锚定调用）')
  const inlineLegacy = /ord\(c\) < 0x20 and c != "\\t"\) or ord\(c\) == 0x7F/
  yes(!inlineLegacy.test(runnerSrc) && !inlineLegacy.test(mockSrc),
    '旧的内联字符集判据已从两个判定点消失（防只加共享函数、旧判据留着）')
}

console.log('\n== round2 Spec P1-1 / BD P2：父级整对象替换保留全部 RequestCtx 字段 ==')
{
  // 字段集合守卫：从 RequestCtx 类型定义取字段清单，断言 smartFillCtx 输出一个不漏。
  // 单点断言只能证明「今天记得的三个字段」；RequestCtx 新增字段时这里会直接红，
  // 不必再靠人眼穷举（BD 复核建议）。
  const templateSrc = read('src/api/template.ts')
  const templateSf = ts.createSourceFile('template.ts', templateSrc, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS)
  const requestCtx = templateSf.statements.find(
    (n): n is ts.InterfaceDeclaration => ts.isInterfaceDeclaration(n) && n.name.text === 'RequestCtx',
  )
  const requestCtxFields: string[] = requestCtx
    ? requestCtx.members
        .map((m) => (m.name && ts.isIdentifier(m.name) ? m.name.text : ''))
        .filter((n) => !!n)
    : []
  yes(requestCtxFields.includes('client_ip') && requestCtxFields.includes('body_rows'),
    'RequestCtx 字段清单提取成功（含 client_ip / body_rows）')

  const current = {
    method: 'PATCH',
    path: '/kept',
    headers: { 'X-A': '1' },
    query: { q: '1' },
    body: '{"k":1}',
    path_params: { id: '7' },
    client_ip: '1.2.3.4',
    body_format: 'urlencoded' as const,
    body_raw_type: 'text' as const,
    body_rows: [{ key: 'a', value: '1', enabled: true, type: 'text' }],
  }
  const out = smartFillCtx(current, {}) as unknown as Record<string, unknown>
  for (const field of requestCtxFields) {
    yes(field in out, `smartFillCtx 输出包含 RequestCtx 字段 ${field}（父级整对象替换不漏字段）`)
  }
  eq(out.body_format, 'urlencoded', 'smartFillCtx 保留 body_format')
  eq(out.body_raw_type, 'text', 'smartFillCtx 保留 body_raw_type')
  eq(out.client_ip, '1.2.3.4', 'smartFillCtx 保留 client_ip（重开/重填不清空用户设置）')
  jsonEq(out.path_params, { id: '7' }, 'path_params 合并后保留用户值')
  jsonEq(out.headers, { 'X-A': '1' }, 'headers 合并后保留用户值')
  jsonEq(out.query, { q: '1' }, 'query 合并后保留用户值')
  eq(out.body, '{"k":1}', '用户非空 body 优先')
  const rows = out.body_rows as typeof current.body_rows | undefined
  yes(rows !== current.body_rows && rows?.[0] !== current.body_rows[0],
    'body_rows 是逐行副本（父级后续改原数组不污染本次发送）')
  jsonEq(rows?.[0], { key: 'a', value: '1', enabled: true, type: 'text' }, '行内容原样')
  const empty = smartFillCtx({}, {})
  eq(empty.body_rows?.length, 0, '无 rows 时给空数组，不是 undefined')
  eq(empty.client_ip, '', '无 client_ip 时给空串（与 cloneRequestCtx 同口径）')
}

console.log('\n== P1-4 form-data 预判契约 ==')
{
  const exampleApi = read('src/api/examples.ts')
  yes(exampleApi.includes('body_format') && exampleApi.includes('body_rows'),
    'MatchTestRequest 前端契约带 body_format / body_rows')
  const runner = read('src/components/workbench/TryRunner.vue')
  // 行锚定 onDryRun 函数体（onSend 也有同名 method/sendsBody 局部变量；
  // 全文匹配会被发送路径满足，源码形状断言不能跨函数）。
  const dryStart = runner.indexOf('async function onDryRun(')
  const dryEnd = dryStart >= 0 ? runner.indexOf('function dryConditionErrorText(', dryStart) : -1
  const dryBody = dryStart >= 0 ? runner.slice(dryStart, dryEnd > dryStart ? dryEnd : runner.length) : ''
  yes(/const sendsBody = !\['GET', 'HEAD'\]\.includes\(method\)/.test(dryBody)
      && /body: sendsBody \? ctx\.body \|\| null : null/.test(dryBody)
      && /body_format: sendsBody \? ctx\.body_format \?\? null : null/.test(dryBody)
      && /body_rows: sendsBody && ctx\.body_format === 'form_data' \? rows : null/.test(dryBody),
    'P1-4 预判按方法与格式决定正文载荷（GET/HEAD 不发正文）')
  yes(/async function onSend\(\)[\s\S]*?if \(!\[\s*'GET', 'HEAD'\s*\]\.includes\(method\)\)/.test(runner),
    'P1-4 真跑 fetch 对 GET/HEAD 不设 body（预判口径的真跑基准）')
  const examplesPy = read('../backend/app/routers/examples.py')
  yes(examplesPy.includes('body_rows') && examplesPy.includes('body_format'),
    '后端 MatchTestRequest 带 body_rows / body_format（不是只发 body）')
  yes(examplesPy.includes('form_body_preview'),
    '后端按 form-data 语义构造 body.body（复用 form_body_preview）')
}

console.log(`\n${fails === 0 ? '✅' : '❌'} 全部通过（try-resolve-vars：${pass} 条断言）${fails ? `，${fails} 条失败` : ''}`)
if (fails) process.exit(1)
