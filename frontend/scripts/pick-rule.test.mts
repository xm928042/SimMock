// 路径转义：JsonTreeView 产出的结构化路径 → 可执行的 JSONPath。
// 依据实测（jsonpath_ng）：$.rows.0.user_id 解析成功但零命中；$[0] 与 $['0']
// 语义不同。所以必须逐段携带 isArr，不能用字符串 path 反推。
import { toJsonPath } from '../src/utils/pickRule.ts'

let fails = 0
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) { console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`); fails++ }
  else console.log(`✓ ${label}`)
}

type Seg = { seg: string; isArr: boolean }
const o = (seg: string): Seg => ({ seg, isArr: false })   // 对象键
const a = (i: string): Seg => ({ seg: i, isArr: true })   // 数组下标

// ---- toJsonPath：根 ----
eq(toJsonPath([]), '$', '空路径 → $')

// ---- toJsonPath：数组下标必须用 [i] ----
eq(toJsonPath([o('rows'), a('0'), o('user_id')]), '$.rows[0].user_id', '标准三段')
eq(toJsonPath([a('0')]), '$[0]', '根数组下标 → $[0]')

// ---- toJsonPath：合法标识符用点 ----
eq(toJsonPath([o('user_id')]), '$.user_id', '合法标识符 → 点')
eq(toJsonPath([o('a'), o('b_c1')]), '$.a.b_c1', '多段合法标识符')

// ---- toJsonPath：必须 bracket-quoted 的情形 ----
eq(toJsonPath([o('user.id')]), "$['user.id']", '含点的键 → bracket')
eq(toJsonPath([o('0abc')]), "$['0abc']", '数字开头的键 → bracket')
eq(toJsonPath([o('a b')]), "$['a b']", '含空格 → bracket')
eq(toJsonPath([o('用户')]), "$['用户']", 'CJK → bracket')
eq(toJsonPath([o("it's")]), "$['it\\'s']", '含单引号 → 转义')

// ---- 数字对象键 vs 数组下标必须产生不同结果（这是 bracket 规则存在的理由）----
eq(toJsonPath([o('0')]), "$['0']", '数字对象键 → bracket')
if (toJsonPath([o('0')]) === toJsonPath([a('0')])) {
  console.error('✗ 数字对象键与数组下标产生了相同的路径'); fails++
} else console.log('✓ 数字对象键与数组下标可区分')

// ---- 混合结构：同一段位置上，父是数组还是对象必须影响输出 ----
eq(toJsonPath([o('rows'), a('0'), o('meta'), a('2')]), '$.rows[0].meta[2]',
   '数组+对象混合嵌套')

// ---- 边界：审计实测零命中的形态（下标绝不能被写成 `.0`）绝不重新生产出来 ----
{
  const p = toJsonPath([o('rows'), a('0'), o('user_id')])
  if (p.includes('.0')) { console.error(`✗ 产出了点接下标的零命中形态：${p}`); fails++ }
  else console.log('✓ 数组下标不落成 `.0`')
}

// ---- 边界补充 ----
eq(toJsonPath([a('12')]), '$[12]', '多位数下标原样')
eq(toJsonPath([o('')]), "$['']", '空键 → bracket 空串')
eq(toJsonPath([o('a\\b')]), "$['a\\\\b']", '含反斜杠 → 双写转义')
eq(toJsonPath([a('0'), a('0'), a('0')]), '$[0][0][0]', '连续下标')
// IDENT 只收字母/下划线开头：`_priv` 合法点接；`$ref` 与 `9lives` 都不合法，
// 走 bracket-quoted（bracket 永远安全，多包一层不亏）
eq(toJsonPath([o('_priv'), o('$ref'), o('9lives')]), "$._priv['$ref']['9lives']",
   '标识符边界：_ 开头合法，$ / 9 开头走 bracket')

// ---- 结构完整性：产出必须是括号配平的（防止手写规则引入残缺路径）----
{
  const cases = [
    [o('a'), a('0')],
    [o('x)y'), a('1')],
    [o('用户.名'), a('2'), o('it\'s')],
  ]
  for (const segs of cases) {
    const p = toJsonPath(segs)
    const opens = (p.match(/\[/g) ?? []).length
    const closes = (p.match(/\]/g) ?? []).length
    if (opens !== closes) { console.error(`✗ 括号不配平：${p}`); fails++ }
  }
  console.log('✓ 括号配平（3 例）')
}

if (fails) { console.error(`\n${fails} 条断言失败`); process.exit(1) }
console.log('\n全部通过')
