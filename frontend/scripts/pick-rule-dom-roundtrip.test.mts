// 缺陷 1 的**真实 DOM 往返**门禁：合成正则必须能活着穿过 `<input>`（规格 §5.3）
//
// ============================ 为什么这条不能只写进 pick-rule.test.mts ============================
//
// 缺陷本体（2026-09-30）：跨行拖选合成出的正则在**内存里**匹配 1 个 → 「应用」闸**绿灯**
// → 存下 → 重新打开 → 真捕获 **0 命中** → 变量 `null`，无任何报错。
//
// 每一环都验过，不是猜的：
//   1. `escapeRegex` 的字符类不含 `\n \r \t` ⇒ 产出里有**字面换行**
//   2. 变量行的正则是 `<el-input>`（底层 `<input>`）。Chromium 实测：
//      `inp.value = "a\nb"` 读回 `"ab"` —— 换行被剥掉；
//      同一串进 `<textarea>` 读回仍是 `"a\nb"`（**只有 `<input>` 会清洗**）
//   3. 闸跑的是内存里那条（没过 DOM）→ 绿灯；过 DOM 之后那条已经死了
//
// `pick-rule.test.mts` 里原本那条跨行单例**是绿的**，因为它只做
// `new RegExp(r.regex).test(T)` —— **没走 DOM 往返**。
// 纯函数测试钉不住「序列化往返」：内存里的一切都对，只有过一趟 `<input>` 才坏。
// 那一侧用 `inputSanitize` 复刻了清洗算法，但复刻品终究是复刻品；
// 本脚本起**真的 Chromium**、用**真的 `<input>`**，把这一环钉死。
//
// ## 跑法
//
//   cd frontend && npm run test:dom-roundtrip
//   （或 node --experimental-strip-types scripts/pick-rule-dom-roundtrip.test.mts）
//
// ## 为什么不挂在 `npm test` 上
//
// 与 `canonical-fixed-point.test.mts` 同理：`npm test` 必须是纯 node、不联网、
// 不依赖外部二进制的（规格 §9 第 ④ 条：CI 的 frontend job 只 `npm ci`，
// **不跑 `playwright install`**）。把一条要起浏览器的脚本塞进去会让所有其他人的
// `npm test` 在 CI 上全红。playwright 本身是既有 devDependency，本仓的
// `json-tree-pickable.test.mts` 已经用它做过浏览器级实测，所以不新增依赖。
//
// **起不来就退出码 2，不静默跳过** —— 静默跳过的门禁等于没有门禁
// （与 `canonical-fixed-point` 同一处置）。
//
// ## 变异验证
// 把 `escapeRegex` 里的 `\n\r\t` 从字符类去掉 → 下面第 2、3 组必须变红。
// =========================================================================================

import { chromium } from 'playwright'

import { synthRegexFromSelection } from '../src/utils/pickRule.ts'
import { canonicalTextFromSource, matchDocument } from '../src/utils/captureTargets.ts'

let fails = 0
let checks = 0
function ok(label: string) { checks++; console.log(`✓ ${label}`) }
function bad(label: string, detail = '') { checks++; fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) bad(label, `实际 ${a}\n    期望 ${e}`)
  else ok(label)
}

const browser = await chromium.launch().catch((e: Error) => {
  console.error(`\npick-rule-dom-roundtrip：起不来 Chromium（${e.message}）。`)
  console.error('装一下：cd frontend && npx playwright install chromium')
  process.exit(2)          // 不静默跳过
})
const page = await browser.newPage()
// 真 DOM：变量行那个正则是 <el-input>（底层 <input>）。textarea 作为**对照组**留在这里，
// 因为缺陷的另一半正在于「只有 <input> 会清洗」—— 没有对照就看不出这个区别。
await page.setContent('<input id="regex"> <textarea id="ta"></textarea>')

/** 把串塞进真的 `<input>`，读回 `.value`（= 界面上用户真正看到、存库的那一串）。 */
const throughInput = (s: string): Promise<string> => page.evaluate((v) => {
  const el = document.getElementById('regex') as HTMLInputElement
  el.value = v
  return el.value
}, s)

/** 对照组：同一个串进 `<textarea>` 读回。 */
const throughTextarea = (s: string): Promise<string> => page.evaluate((v) => {
  const el = document.getElementById('ta') as HTMLTextAreaElement
  el.value = v
  return el.value
}, s)

// ============================================================================
// 第 1 组：先证明**这个环境里的 `<input>` 真的会清洗**（否则后面全是恒真断言）
// 这一组是整条门禁的地基：把清洗去掉的话，本脚本会假绿。
// ============================================================================
{
  eq(await throughInput('a\nb'), 'ab', '环境自证·<input> 剥掉换行（这正是缺陷的机制）')
  eq(await throughInput('a\rb'), 'ab', '环境自证·<input> 剥掉回车')
  eq(await throughTextarea('a\nb'), 'a\nb', '对照组·<textarea> 不剥换行（只有 <input> 会清洗）')
}

// ============================================================================
// 第 2 组：拖选 → 经真实 `<input>` 往返 → 仍能匹配原文所在的文本
// 招牌场景（跨行）。修前：往返后失配（闸却是绿的）→ 这组必须红。
//
// 语料按控制字符分三类，「匹配哪个目标 / 断言什么」本来就不同 —— 不是为它们
// 编一个 T 出来，也不是给不可能的场景编一个承诺：
// - **LF / CRLF**：规范正文 T 里**真的有**那种换行（`_render` 恒用 `\n`，
//   所以 LF 这一档是界面上真会发生的那条路）→ 目标是 T/含该字符的一段文字，
//   且 `synthRegexFromSelection` 走**字面量**分支（`PAIR_SEL` 的 `.` 不跨行）。
// - **Tab**：Tab **不是**行分隔符 —— `PAIR_SEL` 的 `.`（无 `s` 标志）照样匹配它，
//   所以 `"a": 1,\t"b": 2` 被**正确地**判成键值对并捕获 `1`（实测 `shape:'pair'`）。
//   这是既有形态、不是本次缺陷，所以这一档只断言「往返后不变形 + 仍匹配」，
//   **不**断言「捕获整段选区」—— 那会把一个正确的行为写成缺陷。
// ============================================================================
{
  const doc = { a: 1, b: 2, c: 3 }
  const T = canonicalTextFromSource(JSON.stringify(doc, null, 2))!
  eq(T, '{\n"a": 1,\n"b": 2,\n"c": 3\n}', '语料：零缩进规范正文 T')

  // 跨行（LF / CRLF）：走字面量分支，捕获必须逐字等于选区
  for (const [name, sel, target] of [
    ['换行', '"a": 1,\n"b": 2', T],
    ['CRLF', '"a": 1,\r\n"b": 2', 'X"a": 1,\r\n"b": 2Y'],
  ] as const) {
    const r = synthRegexFromSelection(sel)
    eq(r.shape, 'literal', `含${name}的选区 → 走字面量分支（PAIR_SEL 的 . 不跨行）`)
    const readBack = await throughInput(r.regex)          // ← 界面上真正存下去的那一串
    eq(readBack, r.regex, `含${name}的选区 → 过真实 <input> 后逐字未变（无字面控制字符）`)
    // 往返之后**用读回的值**去匹配 —— 不是用内存里那条
    eq(matchDocument(target, readBack).ok, true, `含${name}的选区 → 往返后求值成功`)
    eq(matchDocument(target, readBack).ok && matchDocument(target, readBack).values, [sel],
       `含${name}的选区 → 往返后捕获到的值逐字等于用户框的选区`)
  }

  // Tab：既有的键值对形态，只断言往返不改变结果
  {
    const sel = '"a": 1,\t"b": 2'
    const target = 'X"a": 1,\t"b": 2Y'
    const r = synthRegexFromSelection(sel)
    eq(r.shape, 'pair', '含Tab的选区 → 走键值对分支（Tab 不是行分隔符，既有形态）')
    const readBack = await throughInput(r.regex)
    eq(readBack, r.regex, '含Tab的选区 → 过真实 <input> 后逐字未变（转义序列不被清洗）')
    eq(matchDocument(target, readBack).ok, true, '含Tab的选区 → 往返后求值成功')
    eq(matchDocument(target, readBack).ok && matchDocument(target, readBack).values, ['1'],
       '含Tab的选区 → 往返后结果不变（仍抠出键的值 1）')
  }
}

// ============================================================================
// 第 3 组：缺陷本体的对照 —— 不转义的产出（修前）在同一环境里**真的**会死
// 这一组保证第 2 组不是恒真：它把「静默死」的机制原样复现一遍。
// ============================================================================
{
  const T = '{\n"a": 1,\n"b": 2\n}'
  const sel = '"a": 1,\n"b": 2'
  const unfixed = `(${sel})`                        // 缺陷本体：字面换行，不转义
  eq(matchDocument(T, unfixed).ok && matchDocument(T, unfixed).values, [sel],
     '对照组·修前：内存里那条匹配得上（所以闸是绿的）')
  const readBack = await throughInput(unfixed)
  eq(readBack, '("a": 1,"b": 2)', '对照组·修前：过 <input> 后换行被剥掉')
  eq(matchDocument(T, readBack).ok && matchDocument(T, readBack).values, [],
     '对照组·修前：往返后 0 命中 —— 这就是「绿灯 + 规则静默死」的确切机制')
}

// ============================================================================
// 第 4 组：往返之后**存库 → 重新读出**（模拟存库那一步的序列化往返）
// 落库的是读回的那一串，重新读出后必须与它逐字相同 —— 后端 `re` 消费的就是它。
// ============================================================================
{
  const sel = '"a": 1,\n"b": 2'
  const r = synthRegexFromSelection(sel)
  const stored = await throughInput(r.regex)              // 界面上存下去的那一串
  const reloaded = await throughInput(stored)             // 重新打开弹窗时读出来的那一串
  eq(reloaded, stored, '存库 → 重新读出：两趟 <input> 之后仍逐字相同（幂等）')
  const T = '{\n"a": 1,\n"b": 2\n}'
  eq([...T.matchAll(new RegExp(reloaded, 'g'))].map((m) => m[1]), [sel],
     '重新读出的那条仍能抠出用户框的选区（真捕获的值）')
}

await browser.close()

if (fails) { console.error(`\npick-rule-dom-roundtrip：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（pick-rule-dom-roundtrip：${checks} 条断言）`)
