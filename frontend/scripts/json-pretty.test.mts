/**
 * prettyJsonLossless（保精度 JSON 美化）的单元测试。
 *
 * 为什么值得认真测：它是**手写的纯文本扫描器**，替代了原先
 * `JSON.stringify(JSON.parse(x), null, 2)` 那条路。手写扫描器的风险全在边界上 ——
 * 字符串里含结构 token、转义引号、空容器、嵌套深度。任何一条漏了都会把用户的 JSON
 * 改成另一个意思，而那比"不美化"坏得多。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/json-pretty.test.mts
 */
import { prettyJsonLossless } from '../src/utils/jsonPretty.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log('  ✓ ' + label) }
  else { fails++; console.log('  ✗ ' + label) }
}
function eq(a: unknown, b: unknown, label: string) {
  yes(JSON.stringify(a) === JSON.stringify(b),
    `${label}（期望 ${JSON.stringify(b)}，实得 ${JSON.stringify(a)}）`)
}
/** 去空白后必须与输入逐字相同 —— 这是保精度美化的不变量 */
function sameIgnoringWs(a: string, b: string, label: string) {
  eq(a.replace(/\s/g, ''), b.replace(/\s/g, ''), label + '（去空白后逐字相同）')
}

console.log('\n== 1) 基本美化 ==')
{
  eq(prettyJsonLossless('{"a":1,"b":[2,3]}'),
    '{\n  "a": 1,\n  "b": [\n    2,\n    3\n  ]\n}', '对象+数组')
  eq(prettyJsonLossless('[]'), '[]', '空数组不换行')
  eq(prettyJsonLossless('{}'), '{}', '空对象不换行')
  eq(prettyJsonLossless('{"a":{},"b":[]}'),
    '{\n  "a": {},\n  "b": []\n}', '嵌套空容器不破排班')
  // ★ 空容器里带空白（2026-10-12 审计发现的回归）：`i += 2` 假设 `{`/`}` 紧邻，
  //   有空白时闭合符会被处理两次 → 产出 `{}\n}` → parse 失败 → 整段原样返回，
  //   用户看到"点了格式化什么都没发生"。这些用例钉住它。
  for (const [src, want] of [
    ['{ }', '{}'],
    ['[ ]', '[]'],
    ['{\n}', '{}'],
    ['{  }', '{}'],
    ['[\n\t]', '[]'],
    ['{"a":{ }}', '{\n  "a": {}\n}'],
    ['{"a":[ ]}', '{\n  "a": []\n}'],
    ['[{ }]', '[\n  {}\n]'],
    ['[[ ]]', '[\n  []\n]'],
    ['[[ ],1]', '[\n  [],\n  1\n]'],
    ['{ "a" : { } , "b" : 2 }', '{\n  "a": {},\n  "b": 2\n}'],
  ] as [string, string][]) {
    eq(prettyJsonLossless(src), want, `带内空白的空容器 ${JSON.stringify(src)}`)
  }
  eq(prettyJsonLossless('[1]'), '[\n  1\n]', '单元素数组')
}

console.log('\n== 2) ★ 保精度（这个函数存在的理由）==')
{
  // 原路：JSON.stringify(JSON.parse(x)) 会把它们换成科学计数法
  const cases = [
    '{"RESULTMSG":1231123123123123123123}',
    '{"a":12345678901234567890,"b":1}',
    '[1231123123123123123123,2]',
    '{"n":-99999999999999999999}',
    '{"f":3.141592653589793238462643383279}',
  ]
  for (const c of cases) {
    const out = prettyJsonLossless(c)
    // 判据是"逐字保留"，不是"输出里没有 e+"—— 输入自己就可能写着 1.2e+300
    sameIgnoringWs(out, c, `逐字保留：${c.slice(0, 34)}`)
  }
  // 单独钉"不会被**转换**成科学计数法"：输入是纯数字、输出也必须是同一个纯数字
  const noSci = prettyJsonLossless('{"a":1231123123123123123123}')
  yes(/1231123123123123123123/.test(noSci), '23 位整数原样出现')
  yes(!/1\.23\d*e/.test(noSci), '没有被转换成 1.23…e+ 形态', noSci)
  // 用户实测那条
  eq(prettyJsonLossless('{"RESULTCODE":"Y","RESULTMSG":123112312123123123123}'),
    '{\n  "RESULTCODE": "Y",\n  "RESULTMSG": 123112312123123123123\n}',
    '★用户报的 RESULTMSG 场景')
}

console.log('\n== 3) 字符串里的结构 token 不算结构 ==')
{
  const tricky = '{"a":"has {brace} and [bracket] and ,comma and :colon","b":"quote \\" inside"}'
  const out = prettyJsonLossless(tricky)
  sameIgnoringWs(out, tricky, '含结构 token 的字符串值')
  eq(out.split('\n').length, 4, '只按真实结构断行（{ / a / b / } = 4 行）')
  yes(out.includes('"has {brace} and [bracket] and ,comma and :colon"'),
    '字符串内容完整保留')
  // ★ escaped 状态机（2026-10-12 变异测试发现零覆盖）：删掉它会**静默吃掉转义引号
  //   之后的那一个空格** —— `"quote \" inside"` 变成 `"quote \"inside"`。
  //   为什么 77 条断言都看不见：① sameIgnoringWs 把全部空白抹掉，正好把这种损坏抹平；
  //   ② 另一类转义样本变异后产出非法 JSON，被 JSON.parse 兜底**静默退回原文**，
  //   于是"与输入 parse 后相等"恒真。所以这里必须**逐字 eq**，不能去空白比。
  eq(out, '{\n  "a": "has {brace} and [bracket] and ,comma and :colon",\n  "b": "quote \\" inside"\n}',
    '★转义引号后的空格逐字保留（escaped 状态机生效）')
  // 逐个转义形态钉死（每种都让状态机走一条不同分支）
  // ⚠️ 样本必须**先是合法 JSON**：`{"a":"x\"}` 里那个 \" 把引号转义掉了、字符串根本没
  //    闭合，整段非法 → 走 JSON.parse 兜底原样返回。那是另一条已覆盖的行为，不是这里要测的。
  for (const [src, want] of [
    ['{"a":"x\\\\"}', '{\n  "a": "x\\\\"\n}'],          // 反斜杠收尾（合法）
    ['{"a":"q\\"uote"}', '{\n  "a": "q\\"uote"\n}'],      // 转义引号在中间
    ['{"a":"tab\\there"}', '{\n  "a": "tab\\there"\n}'],  // \t 转义
    ['{"a":"nl\\nhere"}', '{\n  "a": "nl\\nhere"\n}'],    // \n 转义
    ['{"a":"u\\u0041z"}', '{\n  "a": "u\\u0041z"\n}'],    // \uXXXX 转义
  ] as [string, string][]) {
    eq(prettyJsonLossless(src), want, `转义形态逐字：${JSON.stringify(src)}`)
  }

  // 转义反斜杠紧接引号：\\" 不是闭合引号
  const esc = '{"a":"path\\\\","b":1}'
  const escOut = prettyJsonLossless(esc)
  sameIgnoringWs(escOut, esc, '转义反斜杠后接引号')
}

console.log('\n== 4) 定界符外的空白一律丢掉 ==')
{
  eq(prettyJsonLossless('  {  "a"  :  1  ,  "b"  :  2  }  '),
    '{\n  "a": 1,\n  "b": 2\n}', '乱七八糟的空白被规范化')
  eq(prettyJsonLossless('{\n\t"a"\r\n:\t1\n}'),
    '{\n  "a": 1\n}', '制表/CRLF 也规范化')
  // 字符串**内部**的空白必须原样保留
  eq(prettyJsonLossless('{"a":"  spaced  "}'),
    '{\n  "a": "  spaced  "\n}', '字符串内的空白不动')
}

console.log('\n== 5) 各类型字面量 ==')
{
  eq(prettyJsonLossless('{"a":true,"b":false,"c":null}'),
    '{\n  "a": true,\n  "b": false,\n  "c": null\n}', 'true/false/null')
  eq(prettyJsonLossless('{"a":-1.5e10,"b":0,"c":-0}'),
    '{\n  "a": -1.5e10,\n  "b": 0,\n  "c": -0\n}', '各种数字写法')
}

console.log('\n== 6) 非法输入原样返回（不抛、不改坏）==')
{
  for (const bad of ['{', '{"a":}', '[1,2', 'not json', '', '   ', '{"a":1,}']) {
    const out = prettyJsonLossless(bad)
    yes(out === bad, `非法输入原样返回：${JSON.stringify(bad.slice(0, 16))}`, JSON.stringify(out))
  }
  // 空串与纯空白
  eq(prettyJsonLossless(''), '', '空串')
  eq(prettyJsonLossless('   '), '   ', '纯空白原样')
}

console.log('\n== 7) 深层嵌套 ==')
{
  const deep = '{"a":{"b":{"c":{"d":[1,{"e":2}]}}}}'
  const out = prettyJsonLossless(deep)
  sameIgnoringWs(out, deep, '四层嵌套逐字保留')
  eq(out.split('\n').length, 14, '行数符合预期（数过：{ / a / b / c / d[ / 1 / { / e / } / ] / } ×4）')
  // 缩进逐层递增（行索引按实际输出数，别拍脑袋）
  const lines = out.split('\n')
  yes(/^ {2}"a": \{$/.test(lines[1]), '第 1 层缩进 2 空格')
  yes(/^ {4}"b": \{$/.test(lines[2]), '第 2 层缩进 4 空格')
  yes(/^ {6}"c": \{$/.test(lines[3]), '第 3 层缩进 6 空格')
  yes(/^ {8}"d": \[$/.test(lines[4]), '第 4 层缩进 8 空格')
  yes(/^ {10}1,$/.test(lines[5]), '数组元素缩进 10 空格')
  // lines[8] 是 `          }`（10 空格）—— 闭合的是 depth=5 的那个对象，
  // 回退到父层（depth=4 → 8 空格）才对；lines[9] 的 `]` 同理回到 8。
  yes(/^ {10}\}$/.test(lines[8]), '对象闭合括号回到父层缩进（10 空格）')
  yes(/^ {8}\]$/.test(lines[9]), '数组闭合括号回到父层缩进（8 空格）')
  yes(/^ {6}\}$/.test(lines[10]), '再外层闭合继续回退（6 空格）')
  yes(/^\}$/.test(lines[13]), '最外层闭合回到第 0 列')
}

console.log('\n== 8) 幂等：美化两次结果相同 ==')
{
  const src = '{"a":1,"b":[2,3],"c":{"d":"x"}}'
  const once = prettyJsonLossless(src)
  const twice = prettyJsonLossless(once)
  eq(twice, once, '美化自己的输出 → 不变')
}

console.log('\n== 9) 与标准 JSON.stringify 语义等价（交叉验证）==')
{
  // 判据不是"输出字符串相同"（那不可能 —— 我故意保留数字原文），而是 **parse 之后
  // 深度相等**。样本是手工构造的刁钻输入，与随机生成器互补。
  const SAMPLES = [
    '{"a":1}', '[]', '{}', '[[[[]]]]', '{"a":{"b":{"c":{"d":{"e":5}}}}}',
    '{"a":"quote \\" brace { bracket [ comma , colon :"}',
    '{"a":"backslash \\\\ done"}',
    '{"a":"slash \\/ unicode \\u0041 \\u4e2d surrogate \\ud83d\\ude00"}',
    '{"a":"tab\\tnewline\\nreturn\\rnull\\u0000"}',
    '{"a":"//not a comment","b":"/*also not*/"}',
    '{"a":"</script><div>html</div>"}',
    '{"a":"${vars.global.x}"}',
    '{"a":0,"b":-0,"c":1e10,"d":-1.5e-3,"e":0.00000000000000000001}',
    '{"big":123456789012345678901234567890,"neg":-99999999999999999999}',
    '{"f":3.14159265358979323846264338327950288}',
    '[1,2,3,4,5,6,7,8,9,10]',
    '{"arr":[1,"two",{"three":3},null,true,false],"nested":{"x":[{"y":1}]}}',
    '{"empty_str":"","empty_arr":[],"empty_obj":{},"null":null}',
    '{"中文键":"值","🔑":1}',
  ]
  const deepEq = (a: unknown, b: unknown): boolean => {
    if (a === b) return true
    if (typeof a !== typeof b || a === null || b === null) return false
    if (typeof a !== 'object') return Number.isNaN(a) && Number.isNaN(b)
    if (Array.isArray(a) !== Array.isArray(b)) return false
    const ka = Object.keys(a as object), kb = Object.keys(b as object)
    return ka.length === kb.length && ka.every((k) =>
      deepEq((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]))
  }
  for (const src of SAMPLES) {
    const out = prettyJsonLossless(src)
    let mine: unknown
    try { mine = JSON.parse(out) } catch (e) { yes(false, `输出可 parse：${src.slice(0, 30)}`, String(e)); continue }
    yes(deepEq(mine, JSON.parse(src)), `语义等价：${src.slice(0, 40)}`)
    // ⚠️ 只判"语义等价"不够：prettyJsonLossless 内部有 JSON.parse 兜底，扫坏了会
    //    **静默返回原文**，那时"与输入 parse 后相等"仍然成立（恒真）。所以对多行
    //    样本额外要求"确实重排过"—— 有换行且缩进是 2 的倍数。
    if (/^\s*[\{\[]/.test(src) && src.replace(/\s/g, '').length > 8) {
      yes(out.includes('\n'), `真的重排过（不是兜底退回原文）：${src.slice(0, 32)}`)
    }
  }

  // ★ 保真性对照：标准路确实会丢精度，我的路不该丢。
  //    ⚠️ 判据必须是**字符串**对比：丢精度后两边 parse 出同一个双精度数，
  //    深度相等会认为"没丢"（1.23e+29 === 1.23e+29）。
  for (const src of ['{"a":123456789012345678901234567890}', '[1231123123123123123123]']) {
    const std = JSON.stringify(JSON.parse(src), null, 2)
    const noWs = (x: string) => x.replace(/\s/g, '')
    yes(noWs(std) !== noWs(src), `（对照成立）标准 stringify 丢了精度：${src.slice(0, 26)}`)
    yes(noWs(prettyJsonLossless(src)) === noWs(src), `我的输出逐字保留：${src.slice(0, 26)}`)
  }
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
