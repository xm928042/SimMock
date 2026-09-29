// 路径转义与偏移映射：三个核心算法。审计确认初版规格里这些是错的。
// 依据实测：$.rows.0.user_id 解析成功但零命中；$.0 与数组下标歧义。
import { toJsonPath, renderedToSourceOffsets, charClassFor, escapeLiteral, deriveSubstringRegex, truncationBlocksDrag } from '../src/utils/pickRule.ts'
import { PREVIEW_HIGHLIGHT_MAX } from '../src/utils/highlight.ts'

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

// ============================================================================
// 回归：控制字符**绝不能**被转义成 \uXXXX
// ----------------------------------------------------------------------------
// 任务 7 的审查者在后端真实求值器 jsonpath_ng 上实测了三种写法，结论与直觉相反：
//   键含真换行   → $['a<LF>b']   ✅ HIT
//   键含真 Tab   → $['a<TAB>b']  ✅ HIT
//   换行转义成   → $['a\u000Ab'] ⚠️ 解析成功、零命中、无报错
// 即：\uXXXX 形态会**静默**重新制造出这套设计要消灭的零命中 bug。
// 所以只转义 \ 和 '，控制字符走字面量，是**正确**的 —— 钉住它。
{
  const p = toJsonPath([o('a\nb')])
  eq(p, "$['a\nb']", '键含真换行 → 字面量，不转 \\u000A')
  eq(p.includes('\\u'), false, '路径里不出现任何 \\uXXXX 转义')
}
{
  const p = toJsonPath([o('a\tb')])
  eq(p, "$['a\tb']", '键含真 Tab → 字面量，不转 \\u0009')
  eq(p.includes('\\u'), false, 'Tab 键不产生 \\uXXXX')
}
{
  const p = toJsonPath([o('\x00\x1f')])
  eq(p.includes('\\u'), false, '控制字符 \\x00 \\x1f 不产生 \\uXXXX')
  eq(p, "$['\x00\x1f']", '控制字符原样走字面量')
}
// 混合：控制字符 + 反斜杠 + 单引号三者共存时，只有后两者被转义
{
  const p = toJsonPath([o('a\nb\\c\'d')])
  eq(p, "$['a\nb\\\\c\\'d']", '控制字符字面量 + 反斜杠/单引号转义共存')
  eq(p.includes('\\u'), false, '混合键不产生 \\uXXXX')
}

// ============================================================================
// charClassFor：选中的片段 → 最小字符类
// ============================================================================
eq(charClassFor('abc123'), '[A-Za-z0-9]+', '纯字母数字')
eq(charClassFor('a-b.c=d_e'), '[\\w\\-\\.=]+', '含 - . = _')
// 认不出来就 escape 原样：空格也要转，否则规则里会出现裸空白
eq(charClassFor('a b'), 'a\\ b', '含空格 → escape 空格')
eq(charClassFor(''), '', '空选段 → 空串')
// 关键：不得多带 `+~`（初版返回 [\w\-\.=+~]+，会与实测表冲突）
{
  const got = charClassFor('a-b.c=d_e')
  if (got.includes('+~')) { console.error(`✗ 字符类多带了 +~：${got}`); fails++ }
  else console.log('✓ 字符类不多带 +~')
}
// 产出的片段必须能匹配回原选段
{
  const sels = ['abc123', 'a-b.c=d_e', 'a b', 'user.id', 'a+b', '说"好"', "it's"]
  for (const sel of sels) {
    const frag = charClassFor(sel)
    if (!new RegExp(frag).test(sel)) {
      console.error(`✗ 片段 ${frag} 匹配不回原选段 ${JSON.stringify(sel)}`); fails++
    }
  }
  console.log('✓ 片段自洽（7 例，非 u 标志）')
}
// 提示：转义空格在 u 标志下非法 —— 记下来给任务 11，别加 u
{
  let threw = false
  try { new RegExp(charClassFor('a b'), 'u') } catch { threw = true }
  if (!threw) { console.error('✗ 转义空格在 u 标志下竟然合法，防御性检查失效'); fails++ }
  else console.log('✓ 转义空格在 u 标志下确实抛错（消费方须用非 u 正则）')
}

// ============================================================================
// renderedToSourceOffsets：渲染坐标 → 原值坐标
// ============================================================================

// ---- 简报步骤 1 的定点断言（这两个是「参考实现写错了」的原始证据）----
{
  const orig = 'Bearer eyJabc'
  const rendered = JSON.stringify(orig)          // '"Bearer eyJabc"'
  const map = renderedToSourceOffsets(rendered, orig)
  eq(map[1], 0, '开引号后第一个字符 → 原值 0')
  eq(map[rendered.length - 2], orig.length - 1, '收引号前一个字符 → 原值末位')
}
{
  const orig = 'line1\nline2'                    // 真换行，11 字符
  const rendered = JSON.stringify(orig)          // \n 展开成 2 单元，14 字符
  const map = renderedToSourceOffsets(rendered, orig)
  eq(rendered.length > orig.length, true, '渲染文本比原值长（转义展开）')
  eq(map[rendered.length - 2], orig.length - 1, '含转义时末尾映射仍正确')
}
{
  const orig = '说"好"'
  const rendered = JSON.stringify(orig)
  const map = renderedToSourceOffsets(rendered, orig)
  eq(map[rendered.length - 2], orig.length - 1, '含引号时末尾映射仍正确')
}
// 同一原值字符展开出的多个渲染单元，必须**都**映射到该字符的起始下标
{
  const orig = 'a\nb'
  const rendered = JSON.stringify(orig)          // '"a\nb"'
  const map = renderedToSourceOffsets(rendered, orig)
  eq(map[2], 1, '\\ 的位置 → 原值 1（换行符起点）')
  eq(map[3], 1, 'n 的位置 → 同为原值 1（半个转义不可拆）')
  eq(map[4], 2, 'b 的位置 → 原值 2')
}

// ---- 步骤 3a 的 14 个用例 × 4 条不变式 ----
// （照搬简报检查脚本，UTF-16 语义；emoji 代理对是必测项）
{
  const cases = ['Bearer eyJabc', 'line1\nline2', '说"好"', 'tab\there',
    'back\\slash', 'emoji😀x', '', 'a', 'a"b\\c\nd', '😀', '\\', '"',
    '\x00\x1f', '\u{1F600}\u{1F600}']
  for (const orig of cases) {
    const rendered = JSON.stringify(orig)
    const map = renderedToSourceOffsets(rendered, orig)
    const mono = map.every((v, i) => i === 0 || map[i - 1] <= v)
    if (map.length !== rendered.length) {
      console.error(`✗ 长度不对齐 ${JSON.stringify(orig)}：${map.length} vs ${rendered.length}`); fails++
    }
    if (!mono) { console.error(`✗ 非单调不减 ${JSON.stringify(orig)}：${JSON.stringify(map)}`); fails++ }
    if (map[map.length - 1] !== orig.length) {
      console.error(`✗ 末值不等于原值长度 ${JSON.stringify(orig)}：${map[map.length - 1]} vs ${orig.length}`); fails++
    }
    if (!map.every((v) => v >= 0 && v <= orig.length)) {
      console.error(`✗ 越界 ${JSON.stringify(orig)}：${JSON.stringify(map)}`); fails++
    }
  }
  console.log(`✓ 四条不变式全过（14 例）`)
}

// ---- emoji 按 UTF-16 code unit 计数（别按码点算）----
// rendered = "😀" = 开引号(1) + 代理对(2) + 收引号(1) = 4；原值长度是 2
{
  const orig = '😀'
  const rendered = JSON.stringify(orig)
  eq(rendered.length, 4, 'emoji 渲染长度按 code unit 是 4（开引号+代理对+收引号，不是码点的 3）')
  eq(orig.length, 2, 'emoji 原值长度按 code unit 是 2（不是码点的 1）')
  const map = renderedToSourceOffsets(rendered, orig)
  eq(map[1], 0, 'emoji 高位代理对 → 原值 0')
  eq(map[2], 1, 'emoji 低位代理对 → 原值 1')
}
{
  const orig = '\u{1F600}\u{1F600}'
  const rendered = JSON.stringify(orig)
  eq(rendered.length, 6, '两个 emoji 渲染长度 6（开引号+4 代理对+收引号）')
  const map = renderedToSourceOffsets(rendered, orig)
  eq(map[rendered.length - 1], 4, '两个 emoji 末值 = 原值长度 4')
}

// ---- 无引号的 rendered（防御：不该崩，且仍守住 map.length === rendered.length）----
{
  const orig = 'abc'
  const map = renderedToSourceOffsets('abc', orig)
  // body 就是整个 'abc'；[0,0,1,2] 会被末尾的 slice(0, rendered.length=3) 截成 [0,0,1]。
  // 这是「map.length === rendered.length」不变式的直接结果，不是缺陷。
  eq(map, [0, 0, 1], '无引号输入 → 截到 rendered.length，仍守长度不变式')
}
{
  // 空串：JSON.stringify('') === '""'
  const orig = ''
  const rendered = JSON.stringify(orig)
  eq(rendered, '""', '空串渲染为两个引号')
  eq(renderedToSourceOffsets(rendered, orig), [0, 0], '空串 → [0,0]')
}

// ---- 任务 11 的消费约定：选区 [s,e) → 原值 [map[s], map[e-1]+1) ----
// 这是本函数**真正的用处**：渲染选区必须能还原出原值子串。
{
  const cases = ['Bearer eyJabc', 'line1\nline2', '说"好"', 'tab\there',
    'back\\slash', 'emoji😀x', 'a"b\\c\nd', '\x00\x1f']
  // 选区两端都必须落在完整单元的边界上（落在转义中间不可逆，是调用方的责任）
  const unitBounds = (body: string) => {
    const starts = new Set([1]), ends = new Set<number>()
    let r = 0
    while (r < body.length) {
      const w = body[r] === '\\' && r + 1 < body.length
        ? (body[r + 1] === 'u' ? 6 : 2) : 1
      starts.add(r + 1)
      ends.add(r + 1 + w)
      r += w
    }
    ends.add(body.length + 1)
    return { starts, ends }
  }
  let checked = 0
  for (const orig of cases) {
    const rendered = JSON.stringify(orig)
    const body = rendered.slice(1, -1)
    const map = renderedToSourceOffsets(rendered, orig)
    const { starts, ends } = unitBounds(body)
    for (let s = 1; s <= body.length; s++) {
      for (let e = s + 1; e <= body.length + 1; e++) {
        if (!starts.has(s) || !ends.has(e)) continue
        const decoded = JSON.parse('"' + body.slice(s - 1, e - 1) + '"')
        const restored = orig.slice(map[s], map[e - 1] + 1)
        checked++
        if (decoded !== restored) {
          console.error(`✗ 选区[${s},${e})无法还原 ${JSON.stringify(orig)}：` +
            `渲染 ${JSON.stringify(decoded)} ≠ 原值 ${JSON.stringify(restored)}`); fails++
        }
      }
    }
  }
  console.log(`✓ 选区往返一致（${checked} 个对齐选区）`)
}

// ============================================================================
// escapeLiteral / deriveSubstringRegex：任务 11 的推导（规格 §4.2.2）
// ----------------------------------------------------------------------------
// 最强的一条判据不是「产出什么字符串」，而是**产出物能抠回用户选的那段**：
// 后端 apply_capture_regex 走 `m.group(1) if m.re.groups >= 1 else m.group(0)`，
// 所以下面每个用例都必须 group(1) === selected（缺组会静默退化成整段值）。
// ============================================================================

// ---- 规格 §4.2.2 的原例：Bearer eyJabc 选 eyJabc ----
// 注：规格示例写的是 `Bearer\s+([\w\-\.=]+)`，而 `eyJabc` 全是字母数字，
// `charClassFor` 的第一条判据命中 → `[A-Za-z0-9]+`。规格那一行是示意，
// `charClassFor` 的表是逐条测死的不动契约，这里以实测形态为准。
{
  const v = 'Bearer eyJabc'
  const got = deriveSubstringRegex(v, v.indexOf('eyJabc'), 'eyJabc')
  eq(got?.prefix, 'Bearer ', 'prefix = V[0:start]（原样，不含引号）')
  eq(got?.regex, 'Bearer\\s+([A-Za-z0-9]+)', 'Bearer\\s+(…) + 包裹组')
  eq(new RegExp(got!.regex).exec(v)?.[1], 'eyJabc', 'group(1) 抠回选段')
  // 规格示例里 `[\w\-\.=]+` 那一档：选段含 - . = 时走第二条判据
  eq(deriveSubstringRegex('tok-abc.def', 0, 'tok-abc.def')?.regex,
     '([\\w\\-\\.=]+)', '选段含 - . = → 走 [\\w\\-\\.=]+ 那一档')
}
// 空前缀：没有可锚定的前缀，仍必须补包裹组
eq(deriveSubstringRegex('eyJabc', 0, 'eyJabc')?.regex, '([A-Za-z0-9]+)', '空前缀 → 裸包裹组')

// ---- 坐标往返：选段必须真的是 V 在 start 处的那一段（错一格就拒绝）----
{
  const v = 'line1\nline2'                     // 真换行，11 字符
  const d = deriveSubstringRegex(v, 6, 'line2')
  eq(d?.prefix, 'line1\n', '含真换行的前缀原样带出')
  eq(d?.regex, 'line1\\s+([A-Za-z0-9]+)', '真换行折叠成 \\s+')
  eq(new RegExp(d!.regex).exec(v)?.[1], 'line2', '真换行值也能抠回选段')
}
{
  const v = 'ab  \t cd'                        // 连续空白必须折叠成单个 \s+
  const d = deriveSubstringRegex(v, v.indexOf('cd'), 'cd')
  eq(d?.prefix, 'ab  \t ', 'prefix 保留原始空白（供用户核对）')
  eq(d?.regex, 'ab\\s+([A-Za-z0-9]+)', '连续空白折叠成一个 \\s+（含已转义空格与未转义 Tab）')
  eq(new RegExp('ab\\s+(cd)').exec('ab cd')?.[1], 'cd', '折叠后仍匹配单空格变体')
  eq(new RegExp('ab\\s+(cd)').exec('ab \t cd')?.[1], 'cd', '折叠后仍匹配原样变体')
}
{
  // 转义插进来的反斜杠不能把空白段劈开：`ab  cd` 必须是 ab\s+，不是 ab\s+\s+\s+
  eq(deriveSubstringRegex('ab  cd', 4, 'cd')?.regex, 'ab\\s+([A-Za-z0-9]+)', '两个转义空格折叠成一个')
  // 原值里「反斜杠 + 空格」：反斜杠被转义成 \\，它后面那个空格仍算空白
  eq(deriveSubstringRegex('a\\  b', 4, 'b')?.regex, 'a\\\\\\s+([A-Za-z0-9]+)', '字面反斜杠后的空白照样折叠')
  eq(new RegExp('a\\\\\\s+([A-Za-z0-9]+)').exec('a\\  b')?.[1], 'b', '字面反斜杠场景抠回选段')
}
{
  const v = 'a.b(c)*d'                          // 前缀全是正则元字符
  const d = deriveSubstringRegex(v, v.indexOf('d'), 'd')
  eq(d?.prefix, 'a.b(c)*', '元字符前缀原样')
  eq(d?.regex, 'a\\.b\\(c\\)\\*([A-Za-z0-9]+)', '括号点星全部转义成字面量')
  eq(new RegExp(d!.regex).exec(v)?.[1], 'd', '元字符前缀也能匹配回原值')
}
// 选段自身含空格/引号等「认不出来」的字符 → 走 escape 分支，仍要能抠回来
{
  const v = 'say 说"好" now'
  const sel = '说"好"'
  const d = deriveSubstringRegex(v, v.indexOf(sel), sel)
  eq(d?.regex, 'say\\s+(说"好")', '中文与引号走 escape 分支（" 非元字符，不转义）')
  eq(new RegExp(d!.regex).exec(v)?.[1], sel, 'escape 分支抠回中文选段')
}

// ---- 三个 return null 的守卫（坐标系被调用方弄错时宁可不推导）----
eq(deriveSubstringRegex('abc', 0, ''), null, '空选段 → null')
eq(deriveSubstringRegex('abc', 5, 'x'), null, '起点越界 → null')
eq(deriveSubstringRegex('abc', -1, 'a'), null, '负起点 → null')
eq(deriveSubstringRegex('abcdef', 1, 'x'), null, '选段与 V 对不上（错一格）→ null')
eq(deriveSubstringRegex('abc', 0.5, 'ab'), null, '非整数起点 → null')

// ---- 不得加 u 标志：选段含转义空格时，无标志才能编译 ----
{
  const v = 'a b c'
  const d = deriveSubstringRegex(v, 2, 'b c')   // 选段含空格，起点 2（'a ' 之后）
  let threw = false
  try { new RegExp(d!.regex, 'u') } catch { threw = true }
  if (!threw) { console.error(`✗ 推导结果在 u 标志下竟然能编译：${d!.regex}`); fails++ }
  else console.log('✓ 推导结果在 u 标志下抛错（消费方须用无 flags 正则）')
  eq(new RegExp(d!.regex).exec(v)?.[1], 'b c', '含空格的选段无标志也能抠回')
}

// ---- escapeLiteral 自身：空格必转、连字符不转（非字符类位置是字面量）----
eq(escapeLiteral('a b'), 'a\\ b', 'escapeLiteral 转义空格')
eq(escapeLiteral('x-y'), 'x-y', '字符类外的 - 不转义（JS/Python 都是字面量）')
eq(escapeLiteral('a.b*c'), 'a\\.b\\*c', 'escapeLiteral 转义点与星')
// charClassFor 换成调用 escapeLiteral 后行为必须逐字不变（回归：本次重构动了它）
eq(charClassFor('a+b'), 'a\\+b', 'charClassFor 兜底分支改用 escapeLiteral 后不变')
eq(charClassFor('a b'), 'a\\ b', 'charClassFor 空格分支不变')
eq(charClassFor('a-b.c=d_e'), '[\\w\\-\\.=]+', 'charClassFor 字符类分支不变')

// ===========================================================================
// truncationBlocksDrag：拖选截断护栏
//
// 护栏的前提是「叶子上的文字可能只是正文的前缀」。这个前提**只在** JsonTreeView
// 的 text / fallback 分支成立（那两条的入参过 sliceForPreview）；JSON / XML 树
// 分支一字不切。只按长度判，会在 300KB 的**完整** JSON 树上谎称「已截断」并
// 静默关掉拖选；而丢掉长度条件，210KB 纯文本上算出的 prefix 又会与后端 1MB
// 值不符。两个条件缺一不可。
// ===========================================================================
const TREE = false   // 树分支：完整 JSON / XML，不走 sliceForPreview
const SLICED = true  // text / fallback 分支：走 sliceForPreview，>200KB 会被切
// 上限取渲染层真常量（与 sliceForPreview 同一份），常量漂移会让这些断言跟着走
const K = PREVIEW_HIGHLIGHT_MAX
eq(K, 200_000, '预览切片上限仍是 200KB（护栏与 sliceForPreview 同口径）')
const gate = (explicit: boolean, textLength: number, renderSliced: boolean) =>
  truncationBlocksDrag({ explicit, textLength, maxLen: K, renderSliced })

// ---- 缺陷本体：超长**且**完整 → 不禁（旧实现只按长度判，在这里会误禁）----
eq(gate(false, 300_002, TREE), false, '300KB 完整 JSON（树分支）→ 拖选仍可推导')
eq(gate(false, 1_500_000, TREE), false, '1.5MB 完整 JSON（树分支）→ 拖选仍可推导')
// ---- 护栏本体：超长**且**被切过 → 禁（长度条件不能丢）----
eq(gate(false, 210_000, SLICED), true, '210KB 纯文本（text/fallback 分支）→ 拖选禁用')
eq(gate(false, 1_500_000, SLICED), true, '1.5MB 退化 pre → 拖选禁用')
// ---- 边界：恰好等于上限不算超长（与 sliceForPreview 的 <= 判定同口径）----
eq(gate(false, K, SLICED), false, '恰好 200000（未超上限）→ 不禁')
eq(gate(false, K + 1, SLICED), true, '200001（超上限 1 字符）→ 禁')
// ---- 未超长：任何渲染形态都不禁 ----
eq(gate(false, 199_000, SLICED), false, '199KB 对照组 → 照常推导')
eq(gate(false, 0, TREE), false, '空正文 → 不禁（正文为空另有文案）')
// ---- explicit 无条件尊重：宿主知道正文已不在手里，本组件无从证伪 ----
eq(gate(true, 10, TREE), true, '显式 truncated=true + 小正文 + 完整树 → 提前禁用')
eq(gate(true, 10, SLICED), true, '显式 truncated=true + 小正文 + 被切片 → 禁用')
eq(gate(true, 0, TREE), true, '显式 truncated=true + 空正文 → 禁用')
// ---- 显式 false 不能把自算的护栏关掉 ----
eq(gate(false, 300_002, TREE), false, '显式未传 + 完整树 → 护栏自算也不误禁')

if (fails) { console.error(`\n${fails} 条断言失败`); process.exit(1) }
console.log('\n全部通过')
