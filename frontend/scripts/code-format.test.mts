/**
 * utils/codeFormat 的单元测试（2026-10-12）。
 *
 * 为什么值得单测：这份逻辑原先内联在 ExampleEditor.vue::onFormatBody 里，而仓库的
 * 测试运行器**无法 import .vue**（没有 SFC 编译链）—— 于是「把短路条件
 * `|| RESP_FORMAT_TO_CT[fmt]` 去掉」那条变异全绿逃逸过，后果是存量 json 模板遇到
 * 用户手填 `Content-Type: application/xml` 时 tab 被拨到 xml、格式被悄悄改掉。
 * 抽成纯函数后，这些分支才第一次被值断言盯住。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/code-format.test.mts
 */
import { formatCodeText, isBareNumber, type CodeFormatKind } from '../src/utils/codeFormat.ts'
// 三条腿用**真实现**（不是 stub）：本模块刻意零运行时依赖、由调用方注入，
// 所以注入假桩就只测到接线，测不到行为。
import { prettyJsonLossless } from '../src/utils/jsonPretty.ts'
import { formatXml as realFormatXml } from '../src/utils/highlight.ts'
import { formatSql as realFormatSql } from '../src/utils/sqlFormat.ts'

/** 生产环境的注入组合（CodeExpandDialog 传的就是这三样） */
const H = { prettyJson: prettyJsonLossless, formatXml: realFormatXml, formatSql: realFormatSql }

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log('  ✓ ' + label) }
  else { fails++; console.log('  ✗ ' + label) }
}
function ok(cond: boolean, label: string, extra = '') {
  yes(cond, label + (extra && !cond ? '  → ' + extra : ''))
}
function eq(a: unknown, b: unknown, label: string) {
  yes(JSON.stringify(a) === JSON.stringify(b), `${label}（期望 ${JSON.stringify(b)}，实得 ${JSON.stringify(a)}）`)
}

const fmtXmlStub = (s: string) => `XML(${s})`

console.log('\n== 1) JSON 美化 ==')
{
  const r = formatCodeText('{"a":1,"b":[2,3]}', 'json', H)
  yes(r.text.includes('\n'), '合法 JSON 被美化（多行）')
  eq(r.text, '{\n  "a": 1,\n  "b": [\n    2,\n    3\n  ]\n}', '两空格缩进')
  eq(r.message, '已格式化', '文案统一「已格式化」（不点名格式，2026-10-12 二轮）')
  eq(r.level, 'success', '级别 success')

  // 首尾空白不影响解析
  const r2 = formatCodeText('\n\t  {"a":1}  \n', 'json', H)
  yes(r2.text.includes('\n'), '带首尾空白仍是合法 JSON，照样美化')

  // 字符串里的 ${} **是合法 JSON**（引号内就是普通字符），该被正常美化 —— 这条先钉住，
  // 否则有人会为了「保护模板」把整条路径都改成不解析，那合法 JSON 就再也美不了了。
  const okTpl = formatCodeText('{"t":"${vars.global.x}"}', 'json', H)
  yes(okTpl.text.includes('\n'), '引号内的 ${} 仍是合法 JSON，照常美化')

  // ⚠️ 承重（2026-10-12 二轮改口径）：**裸的** ${} 在引号外，JSON.parse 会失败。
  //   按用户要求这时**不当成失败**：退化成 text 档（去首尾空白）+ 报成功。
  //   理由：用户点的是「格式化」这个动作，不是「必须是 JSON」；弹「不是合法 JSON」
  //   是在教他什么叫合法 JSON，对只想收整一下的人是噪音。
  //   ⚠️ 但"原文一个字不动"这条仍是承重的 —— 不许为了"美化"把 ${} 改坏。
  const r3 = formatCodeText('{"t": ${vars.global.x}}', 'json', H)
  eq(r3.text, '{"t": ${vars.global.x}}', '裸 ${}（引号外）不做 JSON 美化，只去首尾空白')
  eq(r3.text, '{"t": ${vars.global.x}}', '原文逐字保留')
  eq(r3.level, 'success', '★级别 success（不再弹"不是合法 JSON"的警告）')
  eq(r3.message, '已格式化', '★文案统一「已格式化」')

  // 尾逗号 / 单引号也是常见的手写形态，同样不该被"修好"或改坏
  const r5 = formatCodeText("{'a':1,}", 'json', H)
  eq(r5.text, "{'a':1,}", '单引号+尾逗号 → 不做 JSON 美化（原文逐字）')
  eq(r5.text, "{'a':1,}", '原文保留')
  eq(r5.level, 'success', '同样报成功（没有失败态）')

  // 纯文本按 json 档点格式化：同样只去首尾空白 + 成功
  const r6 = formatCodeText('  just some text  ', 'json', H)
  eq(r6.level, 'success', '纯文本走 json 档也报成功')
  eq(r6.text, 'just some text', '只去首尾空白')

  // 完全不是 JSON
  // ⚠️ 2026-10-12 变异测试揪出这里原是**恒真断言**：`yes(!r4.formatted, ...)` 而
  //    `FormatResult` 已刻意删掉 `formatted` 字段（它不可信又无人消费），于是
  //    `r4.formatted` 恒为 `undefined`、`!undefined === true` —— 这条从写下起就没能
  //    失败过。且 `scripts/` 不在 tsconfig 的 include 里，vue-tsc 抓不到这个类型错误。
  //    改成断**文本**：那才是用户看得见的东西。
  const r4 = formatCodeText('hello world', 'json', H)
  eq(r4.text, 'hello world', '★纯文本按 json 档 → 原文逐字保留（不美化、不改坏）')
  eq(r4.message, '已格式化', '且报成功（按用户要求：没有失败态）')
  // 防回归：不许悄悄加回 formatted 之类的第二信号
  yes(!('formatted' in r4), '★FormatResult 没有 formatted 字段（那个布尔既不可信又无人消费）')
}

console.log('\n== 2) XML / HTML 走 formatXml（调用方传入）==')
{
  const r = formatCodeText('<a><b>1</b></a>', 'xml', H)
  yes(r.text.includes('\n'), 'xml 真的美化了')
  // ⚠️ 断的是**真美化发生了**，不是"调了某个函数"：2026-10-12 审计发现 xml/html/sql
  //    三档曾直接 `text: body` 返回原文却标 formatted:true（两条入口不一致），
  //    那种"报了成功、一字未动"只有断文本才能抓住。
  ok(r.text.includes('\n'), 'xml 真的美化了（多行）', r.text)
  ok(r.text.replace(/\s/g, '') === '<a><b>1</b></a>', 'xml 美化不丢内容（去空白后逐字相同）')
  eq(r.message, '已格式化', '文案 XML → 统一「已格式化」')

  // ⚠️ 用嵌套结构：`<p>x</p>` 走 formatXml 后**本来就不变**（叶子节点合并成一行是
  //    它的既定行为），拿它断言"换行了"是错期望。
  const h = formatCodeText('<div><p>x</p></div>', 'html', H)
  eq(h.message, '已格式化', '文案 HTML → 统一「已格式化」')
  yes(h.text.includes('\n'), 'html 也走 formatXml（同一份实现）')

  // formatXml 抛异常时不该把调用方炸掉
  const boom = () => { throw new Error('boom') }
  const bad = formatCodeText('<a>', 'xml', { ...H, formatXml: boom as never })
  eq(bad.text, '<a>', 'formatXml 抛错 → 原文保留')
  yes(/格式化失败/.test(bad.message), '文案带上失败原因')
  eq(bad.text, '<a>', '原文保留（不改坏用户内容）')
}

console.log('\n== 3) 纯文本 / 空输入 ==')
{
  const t = formatCodeText('  hello  ', 'text', H)
  eq(t.text, 'hello', 'text → 只去首尾空白')
  eq(t.text, 'hello', '但去首尾空白')

  const e = formatCodeText('', 'json', H)
  eq(e.text, '', '空输入 → 原文')
  eq(e.text, '', '原文返回')
  eq(e.level, 'warning', '空输入是 warning')

  const blank = formatCodeText('   \n\t ', 'text', H)
  eq(blank.text, '   \n\t ', '全空白等同空')

  // null/undefined 不该炸（调用方可能是 string | null 的字段值）
  const nul = formatCodeText(null as unknown as string, 'json', H)
  eq(nul.text, '', 'null 输入不抛异常（内部兜成空串）')
}

console.log('\n== 4) 各 kind 都是合法入参 ==')
{
  const kinds: CodeFormatKind[] = ['json', 'xml', 'html', 'text']
  for (const k of kinds) {
    const r = formatCodeText('{}', k)
    yes(typeof r.text === 'string', `kind=${k} 返回结构完整`)
  }
}

console.log('\n== 5) SQL（2026-10-12 二轮：兼容前置 SQL 格式化）==')
{
  // 真调 utils/sqlFormat 那一份（不是 stub）—— 这条路径的价值就在于「与卡内 ✎ 同一份实现」
  const r = formatCodeText('select id,name from users where id=1', 'sql', H)
  yes(r.text.includes('\n'), 'SQL 美化生效（断行）')
  yes(/SELECT/.test(r.text), '关键字大写')
  yes(r.text.includes('\n'), '按子句断行')
  eq(r.message, '已格式化', '文案统一「已格式化」（不点名格式）')

  // 空输入
  const e = formatCodeText('   ', 'sql', H)
  eq(e.level, 'warning', '空 SQL → 提示内容为空')

  // ⚠️ 承重：结构坏时**一个字都不动**。重排一条括号未闭合的 SQL 可能把它改成
  //   另一条能跑的语句，那比不格式化坏得多。
  const bad = formatCodeText('select * from t where (id=1', 'sql', H)
  eq(bad.text, 'select * from t where (id=1', '括号未闭合 → 原文一字不动')
  eq(bad.text, 'select * from t where (id=1', '原文逐字保留')
  eq(bad.level, 'warning', '级别 warning（要说清为什么没动）')
  yes(/[^\s]/.test(bad.message), `有原因文案：${bad.message}`)

  // 没传 SQL 格式化器时不能假装美化过
  const noFn = formatCodeText('select 1', 'sql', { ...H, formatSql: undefined as never })
  eq(noFn.text, 'select 1', '没传 formatSql → 只去首尾空白')
  eq(noFn.text, 'select 1', '原文保留（去首尾空白）')

  // formatSql 抛异常不该炸掉调用方
  const boom = () => { throw new Error('boom') }
  const thrown = formatCodeText('select 1', 'sql', { ...H, formatSql: boom as never })
  eq(thrown.text, 'select 1', 'formatSql 抛错 → 原文保留')
  yes(/格式化失败/.test(thrown.message), '文案带上失败原因')
}

console.log('\n== 7) 裸数字不变科学计数法（2026-10-12 用户报的 bug）==')
{
  // 原值：1231123123123123123123（23 位）
  // 修复前：JSON.parse→JSON.stringify → 1.231123123123123e+21（数字被悄悄改坏）
  const long = '1231123123123123123123'
  const r = formatCodeText(long, 'json', H)
  eq(r.text, long, '★23 位整数逐字保留（不变科学计数法）')
  eq(r.level, 'success', '报成功（不弹警告）')

  // 各种裸数字形态都该被这条拦下
  for (const n of ['0', '123', '-42', '3.14159', '1e9', '-2.5E-3', '0.5', '9'.repeat(30)]) {
    const rr = formatCodeText(n, 'json', H)
    eq(rr.text, n, `裸数字 ${n.slice(0, 12)} 逐字保留`)
  }

  // ★★ 对象**内部**的长数字也必须逐字保留（2026-10-12 变异测试 MUT5 发现的缺口）：
  //    把本文件 json 档的实现从 helpers.prettyJson 换成
  //    `JSON.stringify(JSON.parse(x), null, 2)` 时，这个文件 **114 条全绿** ——
  //    因为本节只测"整个值就是个裸数字"（那条已被 isBareNumber 短路拦下），对象内的
  //    长数字完全没盯，而它才是用户实际遇到的形态（RESULTMSG，见用户 2026-10-12 截图）。
  //    所以这里**逐字 eq 整个字符串**，不是断"包含"——"包含"在 1.23e+21 与
  //    1231123123123123123123 同时出现时会误判为通过。
  eq(formatCodeText('{"a":1231123123123123123123}', 'json', H).text,
    '{\n  "a": 1231123123123123123123\n}',
    '★对象内 23 位整数逐字保留（codeFormat 层，不只靠 json-pretty 层）')
  eq(formatCodeText('{"RESULTCODE":"Y","RESULTMSG":1231123121231231231231}', 'json', H).text,
    '{\n  "RESULTCODE": "Y",\n  "RESULTMSG": 1231123121231231231231\n}',
    '★用户报的 RESULTMSG 原样（多字段混合）')
  eq(formatCodeText('[1231123123123123123123,2]', 'json', H).text,
    '[\n  1231123123123123123123,\n  2\n]',
    '★数组元素里的长数字也逐字保留')
  // 降级路径也不能偷偷走回 stringify：非 JSON 输入应当只去首尾空白
  eq(formatCodeText('{"t": ${vars.global.x}}', 'json', H).text, '{"t": ${vars.global.x}}',
    '含裸 ${} 时逐字保留（不走 stringify）')

  // ⚠️ 反向对照：**不能误伤**。对象/数组里带数字的是正常 JSON，仍要美化 ——
  //    判据锚定了首尾，所以这些不会被 isBareNumber 拦下。
  const obj = formatCodeText('{"a":12345678901234567890}', 'json', H)
  yes(obj.text.includes('\n'), '对象里的长数字仍走 JSON 美化（不被裸数字规则误伤）')
  yes(obj.text.includes('\n'), '确实美化了（多行）')

  const arr = formatCodeText('[1,2,3]', 'json', H)
  yes(arr.text.includes('\n'), '数组仍走 JSON 美化')
  eq(arr.text, '[\n  1,\n  2,\n  3\n]', '数组美化结果正确')

  // 带空白包裹的数字也算裸数字（用户复制时容易带上换行）
  const padded = formatCodeText('\n  1231123123123123123123  \n', 'json', H)
  eq(padded.text, '1231123123123123123123', '带首尾空白的裸数字也逐字保留（只去空白）')
}

console.log('\n== 6) 文案不点名格式（2026-10-12 二轮用户要求）==')
{
  // 同一个「✎格式化」按钮要服务 SQL/Body/Headers/URL 与 JSON/XML/纯文本，
  // 点名某一种在别的调用方就是一句错话。
  for (const k of ['json', 'xml', 'html', 'sql'] as CodeFormatKind[]) {
    const r = formatCodeText(sampleOf(k), k, H)
    eq(r.message, '已格式化', `kind=${k} 的成功文案是「已格式化」`)
    yes(!/JSON|XML|HTML|SQL/.test(r.message), `kind=${k} 的 toast 不提格式名`)
  }
}

function sampleOf(k: CodeFormatKind): string {
  return k === 'sql' ? 'select 1'
    : k === 'xml' ? '<a><b>1</b></a>'
    : k === 'html' ? '<p>x</p>'
    : '{"a":1}'
}

console.log('\n== 8) isBareNumber：三处编辑器共用的判定 ==')
{
  // 该判为裸数字的（走了这条就不会被 JSON 美化，因而不可能变科学计数法）
  for (const n of ['0', '123', '-42', '3.14159', '1e9', '-2.5E-3', '0.5',
                   '1231123123123123123123', '9'.repeat(40), '  42  ', '\n7\n']) {
    yes(isBareNumber(n), `裸数字：${JSON.stringify(n.slice(0, 20))}`)
  }
  // ⚠️ 这些**不能**判成裸数字 —— 误判会让正常的 JSON/文本失去美化
  for (const x of ['{"a":1}', '[1,2,3]', '"123"', '123abc', 'abc123', '12.3.4',
                   '1e', '--5', '0x10', '', '   ', 'null', 'true', '{}', '[]',
                   '{"a":12345678901234567890}']) {
    yes(!isBareNumber(x), `非裸数字：${JSON.stringify(x.slice(0, 24))}`)
  }
}

console.log('\n== 9) 五档都不能"报了成功却一字未动"（2026-10-12 审计 BUG-2）==')
{
  // 这条专防早先的假分支：xml/html/sql 三档曾 `text: body` 原样返回 + formatted:true。
  const samples: [CodeFormatKind, string, boolean][] = [
    // [kind, 输入, 是否应该发生真实变化]
    ['json', '{"a":1,"b":2}', true],
    ['xml', '<a><b>1</b></a>', true],
    // ⚠️ html 用嵌套结构：`<p>x</p>` 走 formatXml 后**本来就不变**（叶子节点合并成
    //    一行是它的既定行为），拿它断言"动过了"是错期望。
    ['html', '<div><p>x</p><p>y</p></div>', true],
    ['sql', 'select id from t where id=1', true],
    ['text', '  hello  ', false],  // text 档设计上只去首尾空白
  ]
  for (const [kind, src, shouldChange] of samples) {
    const r = formatCodeText(src, kind, H)
    eq(r.level, 'success', `${kind}：报成功`)
    const changed = r.text !== src
    if (shouldChange) {
      yes(changed, `${kind}：真的动过了`, `输出 ${JSON.stringify(r.text.slice(0, 40))}`)
    } else {
      yes(r.text === src.trim(), `${kind}：text 档只去首尾空白`)
    }
    // 内容不能丢（去空白后与输入相同）—— sql 会大写关键字，故 sql 不参与这条
    if (kind !== 'sql') {
      eq(r.text.replace(/\s/g, ''), src.replace(/\s/g, ''), `${kind}：内容不丢`)
    }
  }
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
