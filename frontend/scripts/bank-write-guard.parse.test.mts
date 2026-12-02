/**
 * parseRequestContextInput 的断言（用户贴的 JSON 能不能变成 request_ctx）
 *
 * 跑法：
 *   cd frontend && node --experimental-strip-types \
 *     --import ./scripts/register-guard-hook.mjs \
 *     scripts/bank-write-guard.parse.test.mts
 *   # 或整组一起跑（CI 的 `npm test` 跑的就是这条）：cd frontend && npm test
 *   预期末行「N passed, 0 failed」，退出码 0。
 *
 * 这是"解析失败不静默吞"的承重处：这里放过什么，后面就会变成用户看不懂的
 * 400/422。规则只有四条，全都要能失败：
 *   1) 空 → 放行，ctx={}（显式"不绑"，不是错误）
 *   2) 合法对象 → 原样返回
 *   3) 非法 JSON → 报错，且提示里必须带得动的信息
 *   4) 能 parse 但不是对象（null/[]/0/false/"x"）→ 报错，不得放进请求体
 *      —— `0` 尤其危险：element-plus 的 inputValidator 约定"返回假值即放行"，
 *      若在这里 return true 就会把 0 当 ctx 发出去，被后端 pydantic 拒成 422
 *
 * 第 6 组（4 条）是 `formatDuplicateKeyList`：重复键检测在后端（`JSON.parse`
 * 之后信息已丢，原文只有后端有权威解析器），这是前端唯一可测的承重处——
 * 提示必须点名键、尽量给行号、超过 3 条报余数、无行号时不得漏 undefined。
 */
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const FE_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..')
// 被测文件路径：默认仓库内那份；变异验证时可指向仓库外的副本（见 placeholder 脚本同款说明）
const GUARD = pathToFileURL(process.env.BANK_WRITE_GUARD_SRC
  || join(process.env.FE_SRC || join(FE_ROOT, 'src'), 'utils', 'bankWriteGuard.ts')).href
const { parseRequestContextInput, formatDuplicateKeyList } = await import(GUARD) as {
  parseRequestContextInput: (raw: string) =>
    | { ok: true; ctx: Record<string, unknown> }
    | { ok: false; error: string }
  formatDuplicateKeyList: (
    dups: readonly { key: string; line?: number | null }[],
  ) => string
}

let pass = 0
let fail = 0
function ok(raw: string, why: string) {
  const r = parseRequestContextInput(raw)
  if (r.ok) { pass++; console.log(`PASS  ok    ${JSON.stringify(raw)}  — ${why}`) }
  else { fail++; console.log(`FAIL  want ok  ${JSON.stringify(raw)} -> ${r.error}`) }
}
function bad(raw: string, why: string, mustMention?: RegExp) {
  const r = parseRequestContextInput(raw)
  if (!r.ok && (!mustMention || mustMention.test(r.error))) {
    pass++
    console.log(`PASS  block ${JSON.stringify(raw)}  — ${why}  提示=${JSON.stringify(r.error.slice(0, 60))}`)
  } else if (!r.ok) {
    fail++
    console.log(`FAIL  提示不含 ${mustMention}：${r.error}`)
  } else {
    fail++
    console.log(`FAIL  want block got ok  ${JSON.stringify(raw)} ctx=${JSON.stringify(r.ctx)}  — ${why}`)
  }
}

// ---- 1) 空：三种空白形态都算"不绑" ----
for (const e of ['', '   ', '\n\t ']) ok(e, '留空 = 显式不绑，后端会点名缺哪个占位')
ok('{}', '空对象同样放行（等价于不绑）')
// 空 → ctx 必须是空对象，不能是 null/undefined（否则 JSON.stringify 丢掉字段）
{
  const r = parseRequestContextInput('  ')
  const good = r.ok && r.ctx && typeof r.ctx === 'object' && Object.keys(r.ctx).length === 0
  if (good) { pass++; console.log('PASS  ok    空输入的 ctx 是真·空对象（不会被 JSON.stringify 丢字段）') }
  else { fail++; console.log(`FAIL  空输入的 ctx 不是空对象：${JSON.stringify(r)}`) }
}

// ---- 2) 合法对象：原样透传，含嵌套 / 数字 / 布尔 / 数组 ----
{
  const src = { query: { id: 1, name: 'a b' }, headers: { 'x-token': 't' }, method: 'GET', path: '/p' }
  const r = parseRequestContextInput(JSON.stringify(src))
  if (r.ok && JSON.stringify(r.ctx) === JSON.stringify(src)) {
    pass++; console.log('PASS  ok    合法 ctx 原样透传（键序不重排，驱动绑定不受影响）')
  } else { fail++; console.log(`FAIL  合法 ctx 被改动：${JSON.stringify(r)}`) }
}
{
  const r = parseRequestContextInput('{"query":{"id":0},"body":{"list":[1,2],"flag":false}}')
  if (r.ok && r.ctx.body.flag === false && Array.isArray(r.ctx.body.list)) {
    pass++; console.log('PASS  ok    0 / false / 数组 作为**值**必须放行（它们是合法参数，不是非对象）')
  } else { fail++; console.log(`FAIL  值层面的 0/false/数组被误拦：${JSON.stringify(r)}`) }
}
{
  const r = parseRequestContextInput('{"response":{"status":200,"body":{"id":2}}}')
  if (r.ok && r.ctx.response.status === 200) {
    pass++; console.log('PASS  ok    response 段放行（:response.* 占位靠它在试运行期手填）')
  } else { fail++; console.log(`FAIL  response 段被拦：${JSON.stringify(r)}`) }
}
ok('  {"query":{"id":7}}  ', '前后空白容忍')

// ---- 3) 非法 JSON：可操作提示 ----
for (const e of ['{not json', '{"a":}', '{a:1}', "{'a':1}", '{"a":1,}', 'undefined']) {
  bad(e, 'JSON 坏掉必须就地报错并挡住提交', /JSON/)
}
bad('{"a":1', '截断的 JSON 也要拦（粘贴被截断很常见）', /JSON/)

// ---- 4) 能 parse 但不是对象：最危险的一类 ----
for (const e of ['null', '[]', '[{"query":{}}]', '0', 'false', '"x"', '42']) {
  bad(e, '非对象不得进请求体（否则后端 pydantic 422）', /JSON 对象/)
}
// 单独强调 0：inputValidator 约定假值=放行，这条断言专门盯它
bad('0', '0 绝不能因"假值"被当成放行', /JSON 对象/)
bad('false', 'false 同理', /JSON 对象/)

// ---- 5) 非法输入类型：真不变量是「不抛 + 绝不产出坏 ctx」 ----
// 入参声明是 string（textarea 只会给字符串），这些从 UI 走不到，
// 断言它们只为钉住"任何输入都不炸"。null/undefined 视为不绑（放行），
// 0/123 能 parse 但不是对象 → 挡下（更严的一侧）。
for (const v of [null, undefined] as any[]) {
  let threw = false
  let r: any
  try { r = parseRequestContextInput(v) } catch { threw = true }
  if (!threw && r.ok && Object.keys(r.ctx).length === 0) {
    pass++; console.log(`PASS  ok    ${JSON.stringify(v)}  — 等价空输入（不绑）`)
  } else { fail++; console.log(`FAIL  ${JSON.stringify(v)} threw=${threw} got=${JSON.stringify(r)}`) }
}
for (const v of [0, 123, true] as any[]) {
  let threw = false
  let r: any
  try { r = parseRequestContextInput(v) } catch { threw = true }
  if (!threw && !r.ok) {
    pass++; console.log(`PASS  block ${JSON.stringify(v)}  — 非字符串真值不炸，按非对象挡下`)
  } else { fail++; console.log(`FAIL  ${JSON.stringify(v)} threw=${threw} got=${JSON.stringify(r)}`) }
}

// ---- 6) formatDuplicateKeyList：请求上下文重复键的提示文案 ----
// 解析前原文的重复键只有后端看得见（前端 JSON.parse 后信息已丢），
// 这条文案是用户唯一能据以修改的信息：必须点名键、尽量给行号。
{
  const msg = formatDuplicateKeyList([{ key: 'token', line: 3 }])
  if (msg.includes('token') && msg.includes('3')) {
    pass++; console.log(`PASS  ok    重复键文案带键名与行号：${JSON.stringify(msg)}`)
  } else { fail++; console.log(`FAIL  重复键文案缺键名/行号：${JSON.stringify(msg)}`) }
}
{
  const msg = formatDuplicateKeyList([{ key: 'token' }])
  // 精确相等而不是「不含 undefined/null」：vue-i18n 对 null 插值会渲染成空串，
  // 「`token`（第  行）」既不含 undefined 也不含 null——那种断言对实现变异是假绿
  // （实测：把「无行号回退键名」删掉仍 34/34 全过）。
  if (msg === '`token`') {
    pass++; console.log('PASS  ok    无行号时只给键名（精确相等，防空行号假绿）')
  } else { fail++; console.log(`FAIL  无行号文案应为 \`token\`：${JSON.stringify(msg)}`) }
}
{
  // 超过 3 条只点名前 3 条，但必须说明还剩多少——用户才知道还有别的要改
  const msg = formatDuplicateKeyList([
    { key: 'a' }, { key: 'b' }, { key: 'c' }, { key: 'd' },
  ])
  if (msg.includes('a') && msg.includes('b') && msg.includes('c')
      && !/\bd\b/.test(msg) && msg.includes('1')) {
    pass++; console.log(`PASS  ok    超过 3 条截断并报剩余数量：${JSON.stringify(msg)}`)
  } else { fail++; console.log(`FAIL  截断/余数不对：${JSON.stringify(msg)}`) }
}
{
  const msg = formatDuplicateKeyList([])
  if (msg === '') { pass++; console.log('PASS  ok    空列表给空串（调用方无需判断）') }
  else { fail++; console.log(`FAIL  空列表应给空串：${JSON.stringify(msg)}`) }
}

console.log(`\n${pass} passed, ${fail} failed`)
if (fail > 0) process.exit(1)
