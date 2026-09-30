// 路径转义与偏移映射：五个核心算法。审计确认初版规格里这些是错的。
// 依据实测：$.rows.0.user_id 解析成功但零命中；$.0 与数组下标歧义。
//
// ============================ 断言清单（改源码后必须逐条重数）============================
//   toJsonPath             24 条（根 / 数组下标 / 标识符 / bracket 边界 / 混合 / 控制字符回归）
//   charClassFor           11 条
//   renderedToSourceOffsets 8 组（含 14 用例 × 4 不变式、8 用例 × 对齐选区往返）
//   escapeLiteral / deriveSubstringRegex  24 条
//   truncationBlocksDrag   14 条
//   escapeRegex / synthRegexFromSelection 70 条（2026-09-30 新增规格 §5.3；
//     其中「DOM 往返」整组 26 条是修缺陷 1 时加的 —— 见那组的头注）
//   末行打印 `pick-rule：N 条断言`；README 抄同一份数字
//   ⚠ 真实 `<input>` 往返的那一份在 scripts/pick-rule-dom-roundtrip.test.mts
//     （要起浏览器，不在 npm test 里，见该文件头注与 README）
// =========================================================================================
import {
  toJsonPath, renderedToSourceOffsets, charClassFor, escapeLiteral, deriveSubstringRegex,
  truncationBlocksDrag, escapeRegex, synthRegexFromSelection, MAX_CAPTURE_PATTERN_LEN,
  sameClassRun, verifyDerived, type DerivedRegex,
} from '../src/utils/pickRule.ts'
import { PREVIEW_HIGHLIGHT_MAX } from '../src/utils/highlight.ts'

let fails = 0
let checks = 0
function ok(label: string) { checks++; console.log(`✓ ${label}`) }
function bad(label: string, detail = '') { checks++; fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) bad(label, `实际 ${a}\n    期望 ${e}`)
  else ok(label)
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
  bad('数字对象键与数组下标产生了相同的路径')
} else ok('数字对象键与数组下标可区分')

// ---- 混合结构：同一段位置上，父是数组还是对象必须影响输出 ----
eq(toJsonPath([o('rows'), a('0'), o('meta'), a('2')]), '$.rows[0].meta[2]',
   '数组+对象混合嵌套')

// ---- 边界：审计实测零命中的形态（下标绝不能被写成 `.0`）绝不重新生产出来 ----
{
  const p = toJsonPath([o('rows'), a('0'), o('user_id')])
  if (p.includes('.0')) bad(`产出了点接下标的零命中形态：${p}`)
  else ok('数组下标不落成 `.0`')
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
    if (opens !== closes) { bad(`括号不配平：${p}`); break }
  }
  ok('括号配平（3 例）')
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
  if (got.includes('+~')) bad(`字符类多带了 +~：${got}`)
  else ok('字符类不多带 +~')
}
// 产出的片段必须能匹配回原选段
{
  const sels = ['abc123', 'a-b.c=d_e', 'a b', 'user.id', 'a+b', '说"好"', "it's"]
  for (const sel of sels) {
    const frag = charClassFor(sel)
    if (!new RegExp(frag).test(sel)) {
      bad(`片段 ${frag} 匹配不回原选段 ${JSON.stringify(sel)}`); break
    }
  }
  ok('片段自洽（7 例，非 u 标志）')
}
// 提示：转义空格在 u 标志下非法 —— 记下来给任务 11，别加 u
{
  let threw = false
  try { new RegExp(charClassFor('a b'), 'u') } catch { threw = true }
  if (!threw) bad('转义空格在 u 标志下竟然合法，防御性检查失效')
  else ok('转义空格在 u 标志下确实抛错（消费方须用非 u 正则）')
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
      bad(`长度不对齐 ${JSON.stringify(orig)}：${map.length} vs ${rendered.length}`)
    }
    if (!mono) bad(`非单调不减 ${JSON.stringify(orig)}：${JSON.stringify(map)}`)
    if (map[map.length - 1] !== orig.length) {
      bad(`末值不等于原值长度 ${JSON.stringify(orig)}：${map[map.length - 1]} vs ${orig.length}`)
    }
    if (!map.every((v) => v >= 0 && v <= orig.length)) {
      bad(`越界 ${JSON.stringify(orig)}：${JSON.stringify(map)}`)
    }
  }
  ok('四条不变式全过（14 例）')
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
// escapeLiteral / deriveSubstringRegex：任务 11 的推导
//
// ⚠️ 推导规则已由 `2026-09-30-capture-regex-anchor-design.md` §3.2 取代：
//   regex = '^' + fold(escape(前锚)) + '(组内)' + fold(escape(后锚)) + '$'
// 原规则是 `escape(prefix) + '(' + charClass(S) + ')'` —— prefix 在捕获组**外**，
// 永远不会进值（规格 §2 的 D1：`viewer1` 里框 `iewer1` → 捕获 `iewer1`，丢 v）。
//
// 最强的一条判据不是「产出什么字符串」，而是**产出物能抠回用户要的那段**：
// 后端 apply_capture_regex 走 `m.group(1) if m.re.groups >= 1 else m.group(0)`，
// 所以下面每个用例都必须 group(1) === expected（缺组会静默退化成整段值）。
// ============================================================================

// ---- 容错（默认，与存量同语义）----
{
  // 用户 2026-09-30 报的场景：viewer1 里框 iewer1，开头的 v 被吞掉
  const v = 'viewer1'
  const got = deriveSubstringRegex(v, v.indexOf('iewer1'), 'iewer1')
  eq(got?.regex, '^([A-Za-z0-9]+)$', 'D1：同类段把开头的 v 一起包进组')
  eq(got?.expected, 'viewer1', '期望捕获值 = 同类段')
  eq(got?.mode, 'shape', '默认是容错')
  eq(got?.prefix, '', '锚的原文（空前缀）')
  eq(got?.suffix, '', '锚的原文（空后缀）')
  eq(new RegExp(got!.regex).exec(v)?.[1], 'viewer1', 'D1：group(1) 抠回完整的 viewer1')
}
// 用户指定的目标形状（规格 §3.3 的 JWT 行）。注意实际产出是 `[\w\-\.=]+`
// 而不是 `[A-Za-z0-9._-]+` —— 两者对 ASCII 完全等价，差别在 charClassFor 的
// 第二个分支产出 `\w`（存量契约，逐字不动）。
{
  const v = 'Bearer eyJhbGciOi.J9.abc'
  const got = deriveSubstringRegex(v, v.indexOf('eyJ'), 'eyJhbGciOi.J9.abc')
  eq(got?.regex, '^Bearer\\s+([\\w\\-\\.=]+)$', 'JWT：前锚 + 字符类 + 首尾锚')
  eq(got?.prefix, 'Bearer ', 'JWT 的前锚原文')
  eq(got?.expected, 'eyJhbGciOi.J9.abc', 'JWT 本体')
}
// D3 原例 2：修复前 charClass 无上界 → 捕获 user（过度捕获），且闸门放行
{
  const v = 'user-abc123'
  const got = deriveSubstringRegex(v, v.indexOf('abc123'), 'abc123')
  eq(got?.regex, '^user-([A-Za-z0-9]+)$', 'D3：分隔符让后锚生效，不再过度捕获')
  eq(got?.expected, 'abc123', 'D3 修好：期望值是 abc123')
  eq(new RegExp(got!.regex).exec(v)?.[1], 'abc123', 'D3：group(1) 不再是 user')
}
// 前后都是元字符：必须全部转义成字面量锚，否则静默误命中
{
  const v = 'a.b(c)*'
  const got = deriveSubstringRegex(v, 2, 'b')
  eq(got?.regex, '^a\\.([A-Za-z0-9]+)\\(c\\)\\*$', '括号点星全部转义成字面量锚')
  eq(got?.prefix, 'a.', '前锚的原文不转义（供用户核对）')
  eq(got?.suffix, '(c)*', '后锚的原文')
  eq(new RegExp(got!.regex).exec(v)?.[1], 'b', '元字符锚也能匹配回原值')
}
// 两侧锚都在
{
  const v = 'xx abc yy'
  const d = deriveSubstringRegex(v, v.indexOf('abc'), 'abc')
  eq(d?.regex, '^xx\\s+([A-Za-z0-9]+)\\s+yy$', '两侧锚都在')
  eq(d?.expected, 'abc', '分隔符两侧的同类段')
}
// 空白折叠成 \s+（token 每次都变，逐字锁死空白必然对不上）
{
  const v = 'line1\nline2'
  const d = deriveSubstringRegex(v, 6, 'line2')
  eq(d?.prefix, 'line1\n', '含真换行的前锚原样带出')
  eq(d?.regex, '^line1\\s+([A-Za-z0-9]+)$', '真换行折叠成 \\s+')
  eq(new RegExp(d!.regex).exec(v)?.[1], 'line2', '真换行值也能抠回选段')
}
{
  const v = 'ab  \t cd'
  const d = deriveSubstringRegex(v, v.indexOf('cd'), 'cd')
  eq(d?.prefix, 'ab  \t ', '前锚保留原始空白（供用户核对）')
  eq(d?.regex, '^ab\\s+([A-Za-z0-9]+)$', '连续空白折叠成一个 \\s+（含已转义空格与未转义 Tab）')
  eq(new RegExp('^ab\\s+(cd)$').exec('ab cd')?.[1], 'cd', '折叠后仍匹配单空格变体')
  eq(new RegExp('^ab\\s+(cd)$').exec('ab \t cd')?.[1], 'cd', '折叠后仍匹配原样变体')
}
{
  // 转义插进来的反斜杠不能把空白段劈开：`ab  cd` 必须是 ab\s+，不是 ab\s+\s+\s+
  eq(deriveSubstringRegex('ab  cd', 4, 'cd')?.regex, '^ab\\s+([A-Za-z0-9]+)$', '两个转义空格折叠成一个')
  eq(deriveSubstringRegex('a\\  b', 4, 'b')?.regex, '^a\\\\\\s+([A-Za-z0-9]+)$', '字面反斜杠后的空白照样折叠')
  eq(new RegExp('^a\\\\\\s+([A-Za-z0-9]+)$').exec('a\\  b')?.[1], 'b', '字面反斜杠场景抠回选段')
}
// 下划线是同类段边界 ⇒ 存量行为不许回归（修复前是 `v([A-Za-z0-9]+)`）
eq(deriveSubstringRegex('v_iewer1', 2, 'iewer1')?.regex, '^v_([A-Za-z0-9]+)$',
   '下划线是同类段边界，存量行为不变')
// 兜底分支（选段认不出形状）不吞并，前后锚各按原文转义
{
  const v = 'say 说"好" now'
  const sel = '说"好"'
  const d = deriveSubstringRegex(v, v.indexOf(sel), sel)
  eq(d?.regex, '^say\\s+(说"好")\\s+now$', '中文与引号走 escape 分支（" 非元字符，不转义）')
  eq(d?.expected, sel, '兜底分支的期望值就是选段本身')
  eq(new RegExp(d!.regex).exec(v)?.[1], sel, 'escape 分支抠回中文选段')
}

// ---- 精确（新增）：组内逐字锁死选段，边界取选段而非同类段 ----
{
  const v = 'AV123IBV123I'
  const d = deriveSubstringRegex(v, 0, 'AV123', 'literal')
  eq(d?.regex, '^(AV123)IBV123I$', '精确：组内是选段字面量，后锚是选段之后的原文')
  eq(d?.expected, 'AV123', '精确的期望值就是框选的那段')
  eq(d?.mode, 'literal', 'mode 透传')
  eq(new RegExp(d!.regex).exec(v)?.[1], 'AV123', '连写数据在精确模式下只命中一处')
}
// 精确模式不吞并：viewer1 里框 iviewer 的中间那段也不会多吃 v
eq(deriveSubstringRegex('viewer1', 1, 'iewer1', 'literal')?.regex, '^v(iewer1)$',
   '精确：边界取选段，左边的 v 留在锚外')

// ---- 五个 return null 的守卫（坐标系被调用方弄错时宁可不推导）----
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
  if (!threw) bad(`推导结果在 u 标志下竟然能编译：${d!.regex}`)
  else ok('推导结果在 u 标志下抛错（消费方须用无 flags 正则）')
  eq(new RegExp(d!.regex).exec(v)?.[1], 'b c', '含空格的选段无标志也能抠回')
}

// ============================================================================
// sameClassRun：捕获组的**连续同类段**（规格 §3.2 第一步）
// ============================================================================
{
  const sr = (v: string, s: string): [number, number] | null => {
    const r = sameClassRun(v, v.indexOf(s), s)
    return r ? [r.start, r.end] : null
  }
  eq(sr('viewer1', 'iewer1'), [0, 7], '向左吞掉 v')
  eq(sr('xx abc yy', 'abc'), [3, 6], '两侧被非同类挡住')
  eq(sr('xabc', 'b'), [0, 4], '向左吞到底：xabc 整段同类（D1 的贪心吞并）')
  // 类由**选段**的形状决定，不是由上下文决定：选段 `b` 是纯字母数字 →
  // 类是 [A-Za-z0-9] → `=` 与 `_` 都不是同类，吞不过去
  eq(sr('k=ab_c', 'b'), [2, 4], '类由选段形状定：= 与 _ 吞不过去')
  // 选段本身含 - . = 时走第二个分支，类里含 _ - . =
  eq(sr('x a.b_c y', 'a.b'), [2, 7], '第二个分支：同类含 _，吞到 y 前的空格停')
  eq(sr('xxa+b', 'a+b'), [2, 5], '兜底分支不吞并，边界=选段本身')
  eq(sameClassRun('abc', 99), null, '起点越界 → null')
  eq(sameClassRun('abc', -1), null, '负起点 → null')
  eq(sameClassRun('abc', 1.5), null, '非整数起点 → null')
  eq(sameClassRun('abc', 1, ''), null, '空选段 → null')
  eq(sameClassRun('abcdef', 1, 'x'), null, '选段与 V 对不上 → null')
}

// ============================================================================
// verifyDerived：推导后自检（规格 §3.2 第四步）—— 拦下过度捕获的唯一防线
// ============================================================================
{
  const v = 'user-abc123'
  const d = deriveSubstringRegex(v, v.indexOf('abc123'), 'abc123')!
  eq(verifyDerived(v, d).ok, true, '正常推导自检通过')
}
{
  // 篡改模式让它过度捕获 → 必须拦下（D3 的核心防线）
  const bad: DerivedRegex = {
    prefix: '', suffix: '', regex: '^user-([A-Za-z0-9]+)$',
    expected: 'abc123', mode: 'shape',
  }
  const r = verifyDerived('user-abc123EXTRA', bad)
  eq(r.ok, false, '捕获值 ≠ 期望值 → 拦下')
  eq(r.ok === false ? r.actual : '', 'abc123EXTRA', '把实际捕获值摆出来')
  eq(r.ok === false && r.reason.includes('abc123EXTRA'), true, '原因里点出实际值')
  eq(r.ok === false && r.reason.includes('精确'), true, '原因里给出「改用精确模式」这条出路')
}
eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '^zzz([A-Za-z0-9]+)$', expected: 'abc', mode: 'shape' }).ok,
   false, '零命中 → 拦下')
eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '^(', expected: 'abc', mode: 'shape' }).ok,
   false, '编译失败 → 拦下')
eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '^([A-Za-z0-9]+)$', expected: 'abc', mode: 'shape' }).ok,
   true, '最小可用模式通过')
// D1/D3 的两条回归：自检必须能抓住原始三个缺陷例
eq(verifyDerived('viewer1token', {
  prefix: '', suffix: '', regex: '([A-Za-z0-9]+)', expected: 'viewer1', mode: 'shape',
}).ok, false, 'D3 原例 1：无上界字符类 → 拦下')
eq(verifyDerived('user-abc123', {
  prefix: '', suffix: '', regex: '([A-Za-z0-9]+)', expected: 'abc123', mode: 'shape',
}).ok, false, 'D3 原例 2：匹配到 user → 拦下')
// 空模式：它匹配空串，于是 `got === expected === ''` 而「通过」——
// 一条什么都没抓的规则被判成合格。推导链产不出空模式，所以这只能是脏数据。
eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '', expected: '', mode: 'shape' }).ok,
   false, '空模式 → 拦下')
eq(verifyDerived('abc', { prefix: '', suffix: '', regex: '   ', expected: '', mode: 'shape' }).ok,
   false, '纯空白模式 → 拦下')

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

// ===========================================================================
// escapeRegex / synthRegexFromSelection：拖选推导正则（2026-09-30，规格 §5.3）
//
// 这条链与上面的 deriveSubstringRegex 是**两条不同的路**：
//   deriveSubstringRegex  = 「有 path」：正则跑在**解码后的值**上，靠前缀锚定
//   synthRegexFromSelection = 「只填正则」：正则跑在**整段规范文本 T** 上，
//                            选区本身就是 T 的子串（实测 isSubstring），
//                            所以不需要任何坐标映射 —— 但**必须**转义元字符，
//                            否则 `"a.c"` 会误命中 `"abc"`（下面钉死这条）。
// ===========================================================================

// ---- escapeRegex：转义集 = [.*+?^${}()|[\]\\/] **加** \n \r \t ----
eq(escapeRegex('a.c'), 'a\\.c', 'escapeRegex 转义点号（不转就会让 "a.c" 误命中 "abc"）')
eq(escapeRegex('a*b+c?d^e$f{g}h(i)j|k[l]m\\n/o'), 'a\\*b\\+c\\?d\\^e\\$f\\{g\\}h\\(i\\)j\\|k\\[l\\]m\\\\n\\/o',
   'escapeRegex 转义全集')
// 2026-09-30 缺陷：控制字符必须转成**两个字符**的转义序列（判据在下面「DOM 往返」整组）
eq(escapeRegex('a\nb'), 'a\\nb', '换行 → 反斜杠 + n（两个字符）')
eq(escapeRegex('a\rb'), 'a\\rb', '回车 → 反斜杠 + r')
eq(escapeRegex('a\tb'), 'a\\tb', 'Tab → 反斜杠 + t')
eq(escapeRegex('\n\r\t').length, 6, '三个控制字符 → 6 个字符（一一对应，无合并无丢失）')
// 单趟替换的回归：写成「先转元字符、再转控制字符」两趟的话，第二趟会把第一趟
// 插进去的反斜杠再转一遍（`a<LF>b` 变成 `a\\nb` = 字面反斜杠 + n，语义整个反过来）
eq(escapeRegex('a\\nb'), 'a\\\\nb', '源码里的反斜杠 + n 仍转义成字面反斜杠 + n（不被当成换行）')
eq(new RegExp(`(${escapeRegex('a\\nb')})`).test('a\\nb'), true,
   '反斜杠 + n 的原串不被误当成换行转义（单趟替换的判据）')
// 转义序列两侧等价（后端 Python re 同义：2026-09-30 实测 `re.search` 命中真 Tab / 真换行）
{
  const s = 'a\nb\tc\rd'
  eq(new RegExp(`(${escapeRegex(s)})`).exec(s)?.[1], s, '控制字符转义后仍能逐字匹配回原串')
}
// 刻意**不**转义：引号、空格、连字符、冒号、逗号 —— 它们在正则里本就是字面量，
// 转义了只是让规则变丑（`"\"" ` 之类），而 `escapeLiteral` 连空格都转是因为
// 它的消费方是「前缀 + 字符类」的拼接，两处口径不同是有意的。
eq(escapeRegex('"k": v-1,'), '"k": v-1,', '引号/空格/连字符/冒号/逗号都不转')
// 自洽性：转义结果必须能逐字匹配回原串（含所有元字符）
{
  const meta = '.*+?^${}()|[]\\/abc 123'
  eq(new RegExp(`(${escapeRegex(meta)})`).exec(meta)?.[1], meta, 'escapeRegex 自洽（元字符全集能匹配回原串）')
}
// 空串
eq(escapeRegex(''), '', 'escapeRegex(空串) → 空串')

// ---- 长度上限常量：必须与后端 regex_guard.MAX_PATTERN_LEN 同值 ----
eq(MAX_CAPTURE_PATTERN_LEN, 8_000, '合成正则长度上限 8000（与后端 MAX_PATTERN_LEN 同值）')

// ---- 键值对 → 锚在键上的正则（这就是「取某个 key 的值」）----
{
  const r = synthRegexFromSelection('"username": "viewer1"')
  eq(r.regex, '"username"\\s*:\\s*"([^"]*)"', '框住 "username": "viewer1" → 锚键正则')
  eq(r.shape, 'pair', '形态标记 = pair')
  eq(r.key, 'username', '识别出键名')
  eq(new RegExp(r.regex).test('{\n"username": "viewer1",\n}'), true, '锚键正则能命中规范文本')
  eq(new RegExp(r.regex).exec('{\n"username": "viewer1",\n}')?.[1], 'viewer1', '捕获组抠出值')
  // 同一段文字里出现 3 次 → finditer 命中 3 次（后端「只填正则」的列表语义）
  const T3 = '{\n"a": "x",\n"username": "viewer1",\n"b": "y",\n"username": "viewer2",\n"username": "viewer3"\n}'
  eq([...T3.matchAll(new RegExp(r.regex, 'g'))].map((m) => m[1]), ['viewer1', 'viewer2', 'viewer3'],
     '键出现多次 → 多命中（对应后端 finditer 的列表）')
}
// ---- 键名里的元字符必须被转义：不转就会误命中 ----
{
  const r = synthRegexFromSelection('"a.c": "v"')
  eq(new RegExp(r.regex).test('{"a.c": "v"}'), true, '键名含点 → 命中真键')
  eq(new RegExp(r.regex).test('{"abc": "v"}'), false, '键名含点 → 不误命中 abc（转义生效）')
  eq(r.key, 'a.c', '含点的键名原样带出')
}
// ---- 裸值（数字/布尔/null）与字符串值走两套值模式 ----
{
  eq(synthRegexFromSelection('"row_count": 2').regex, '"row_count"\\s*:\\s*([^\\s,}\\]]+)', '裸值 → [^\\s,}\\]]+')
  eq(synthRegexFromSelection('"row_count": 2').shape, 'pair', '裸值形态仍是 pair')
  eq(new RegExp(synthRegexFromSelection('"n": true').regex).test('"n": true'), true, '布尔值')
  eq(new RegExp(synthRegexFromSelection('"n": null').regex).test('"n": null'), true, 'null 值')
  // 行尾带逗号 / 收尾括号都要吃掉，且不吃进捕获组
  eq(new RegExp(synthRegexFromSelection('"a": 1,').regex).exec('"a": 1,')?.[1], '1', '行尾逗号不进捕获组')
  eq(new RegExp(synthRegexFromSelection('"a": 1}').regex).exec('"a": 1}')?.[1], '1', '收尾 } 不进捕获组')
  // 浮点/负数/指数：一个 [^...] 类吃掉整个 token
  eq(new RegExp(synthRegexFromSelection('"v": -1.5e-7').regex).exec('"v": -1.5e-7,')?.[1], '-1.5e-7', '浮点与指数整体抠出')
}
// ---- 非键值对 → 字面量（框一个符号也支持）----
eq(synthRegexFromSelection('viewer1').regex, '(viewer1)', '非键值对 → 字面量')
eq(synthRegexFromSelection('viewer1').shape, 'literal', '形态标记 = literal')
{
  const r = synthRegexFromSelection('-')
  eq(r.regex, '(-)', '框一个 - → (-)')
  eq(new RegExp(r.regex).test('2026-09-14'), true, '单符号字面量能命中')
  eq(synthRegexFromSelection(',').regex, '(,)', '框一个逗号')
  eq(synthRegexFromSelection('"').regex, '(")', '框一个引号（不转义也是字面量）')
}
// ---- 跨行选区：键值对分支的 `.` 不跨行 ⇒ 自动落到字面量分支（零缩进 T 的直接收益）----
{
  const T = '{\n"a": 1,\n"b": 2\n}'
  const sel = '"a": 1,\n"b": 2'
  const r = synthRegexFromSelection(sel)
  eq(r.shape, 'literal', '跨行选区不当键值对（否则只抠到第一个值，与选区不符）')
  eq(new RegExp(r.regex).test(T), true, '跨行字面量能匹配零缩进 T（规格 §3.2 的直接收益）')
  eq(new RegExp(r.regex).test('{\n  "a": 1,\n  "b": 2\n}'), false,
     '同一选区在**带缩进**的文本上匹配不上 —— 这就是 T 必须零缩进的原因')
  // 「字面量本体是 T 的子串」这条改用**恒等映射**直接断言。
  // 原写法是 `r.regex.replace(/[()\\]/g, '')`（剥掉包裹括号与反斜杠再判子串）——
  // 它假设字面量本体里没有反斜杠，而控制字符转义恰恰**引入**了反斜杠
  // （2026-09-30 修缺陷 1 之后这条就红了）。剥反斜杠的代理写法已失效：
  // 真不变式是「选区本身就是 T 的子串」，而那正是 `PickableBodyBox.deriveDocumentSelection`
  // 放行推导时判的那一条（`T.includes(sel)`）。直接断言它，并加一条更强的捕获断言。
  eq(T.includes(sel), true, '字面量本体是 T 的子串（恒等映射，与组件里放行推导的判据同一条）')
  eq(new RegExp(r.regex, 'g').exec(T)?.[1], sel, '捕获组逐字等于选区本体')
}

// ============================================================================
// 缺陷（2026-09-30，严重）：跨行拖选的正则会**静默死**，而闸门是绿的
//
// 根因链（每一环当时都验过，不是猜的）：
//   1. `escapeRegex` 的字符类不含 `\n \r \t` ⇒ 合成正则里有**字面换行**
//   2. 变量行的正则是 `<el-input>`（底层 `<input>`）。2026-09-30 在 Chromium 实测：
//      `inp.value = "a\nb"` 读回是 `"ab"`（**换行被剥掉**），
//      同一串进 `<textarea>` 读回仍是 `"a\nb"`（**只有 `<input>` 会清洗**）
//   3. 于是「应用」闸跑的是**内存里**那条（没过 DOM）→ 绿灯；
//      存下 → 重新打开 → 真捕获 **0 命中** → 变量 `null`，无任何报错。
//
// 「绿灯 + 规则静默死」比报错更坏：它让人**相信**一条已经死掉的规则。
// 而跨行拖选正是本次功能的**招牌场景**（跨行选区必然含字面换行）。
//
// ### 为什么上面那条跨行单例**是绿的**（这正是本组存在的理由）
// 它只做 `new RegExp(r.regex).test(T)` —— **没走 DOM 往返**。
// 纯函数测试钉不住「序列化往返」：内存里的一切都对，只有过一趟 `<input>` 才坏。
// 所以本组的判据必须是**往返之后**的语义，而不是产出串长什么样。
//
// 真实 `<input>` 的往返在 `scripts/pick-rule-dom-roundtrip.test.mts`（那里起真的
// Chromium）。本组是**纯 node** 的那一份：用 HTML「strip newlines」算法原样
// 复刻清洗（2026-09-30 在真浏览器逐字符实测过：只有 LF/CR 被删，Tab/FF/VT/
// NUL/U+001F/U+2028/U+2029 都原样保留），保证 CI 里没有浏览器也能钉住这条。
// ============================================================================
/** `<input>` 的 value 清洗：HTML 标准「strip newlines」= 删掉 U+000A / U+000D。 */
const inputSanitize = (s: string): string => s.replace(/[\n\r]/g, '')
{
  // ---- 判据 1：产出串里一个控制字符都不许有（这是「能过 DOM」的必要条件）----
  for (const [name, sel] of [
    ['换行', '"a": 1,\n"b": 2'],
    ['回车', '"a": 1,\r"b": 2'],
    ['Tab', '"a": 1,\t"b": 2'],
    ['CRLF', '"a": 1,\r\n"b": 2'],
  ] as const) {
    const r = synthRegexFromSelection(sel)
    eq(/[\n\r\t]/.test(r.regex), false, `含${name}的选区 → 产出正则里没有字面控制字符`)
  }
  // 判据 1 的加强版：**任何**含控制字符的选区都过一遍（不只这几个样本）
  {
    const dirty = ['\n', '\r', '\t', '\r\n', '\n\n', 'a\tb\rc\nd']
    let leaked = ''
    for (const c of dirty) {
      const r = synthRegexFromSelection(`"k": 1,${c}"b": 2`)
      if (/[\n\r\t]/.test(r.regex)) leaked = JSON.stringify(c)
    }
    eq(leaked, '', '六类含控制字符的选区逐一检查：无一字面控制字符漏出')
  }

  // ---- 判据 2：过一趟 `<input>` 之后，**用读回的值**仍能匹配原文选区 ----
  // 这是本组的核心：不是「产出串好不好看」，而是**往返之后语义还在**。
  //
  // 语料按控制字符分两类，因为「匹配哪个目标」本来就不同：
  // - **LF**：规范正文 T 里**真的**有换行（每项一行）→ 目标就是真 T，
  //   这才是跨行拖选在真实界面上的那条路。
  // - **CR / CRLF / Tab**：规范正文 T 里**不可能**有（`_render` 恒用 `\n`，
  //   字符串里的 CR 会被 `json.dumps` 转义成 `\\r` 两个字符）→ 目标只能是
  //   「含该字符的一段文字」。这里断言的是**等价性**（转义前后都匹配同一段），
  //   而不是说它能在 T 上命中 —— 那种断言会把「不可能发生的场景」写成承诺。
  for (const [name, sel, target] of [
    ['换行', '"a": 1,\n"b": 2', '{\n"a": 1,\n"b": 2\n}'],
    ['回车', '"a": 1,\r"b": 2', 'X"a": 1,\r"b": 2Y'],
    ['Tab', '"a": 1,\t"b": 2', 'X"a": 1,\t"b": 2Y'],
    ['CRLF', '"a": 1,\r\n"b": 2', 'X"a": 1,\r\n"b": 2Y'],
  ] as const) {
    const r = synthRegexFromSelection(sel)
    const viaInput = inputSanitize(r.regex)     // ← 过 `<input>` 读回的 value
    eq(viaInput, r.regex, `含${name}的选区 → 过 <input> 后 value 原样未被清洗`)
    eq(new RegExp(r.regex).test(target), true, `含${name}的选区 → 往返前就匹配目标（前置条件）`)
    eq(new RegExp(viaInput).test(target), true, `含${name}的选区 → 经 <input> 往返后仍匹配同一目标`)
  }
  // 判据 2 的加强版：往返之后**抠出来的东西必须还是用户框的那段**
  {
    const sel = '"a": 1,\n"b": 2'
    const T = '{\n"a": 1,\n"b": 2,\n"c": 3\n}'
    const r = synthRegexFromSelection(sel)
    const viaInput = inputSanitize(r.regex)
    eq([...T.matchAll(new RegExp(viaInput, 'g'))].map((m) => m[1]), [sel],
       '往返后 group(1) 逐字等于用户框的选区（不只是「命中了」）')
  }

  // ---- 对照组：证明清洗本身是真的会伤人的（否则上面两条是恒真断言）----
  // 把转义**去掉**的产出（即缺陷本体）过一遍清洗，必须真的失配 ——
  // 否则上面两条断言在一个不修的世界上也会绿。
  {
    const sel = '"a": 1,\n"b": 2'
    const unfixed = `(${sel})`                       // 缺陷本体：字面换行，不转义
    const T = '{\n"a": 1,\n"b": 2\n}'
    eq(new RegExp(unfixed).test(T), true, '对照组·修前：内存里匹配得上（闸因此是绿的）')
    eq(new RegExp(inputSanitize(unfixed)).test(T), false,
       '对照组·修后：过 <input> 后失配（这就是「静默死」的确切机制）')
  }

  // ---- 长度上限仍按「产出的正则」算（转义会让产出变长，必须仍受同一道闸）----
  {
    // 全是换行的选段：每个字符转义后变 2 个，产出长度是选段的两倍
    const sel = '\n'.repeat(MAX_CAPTURE_PATTERN_LEN / 2 - 1)
    let threw = false
    let len = 0
    try { len = synthRegexFromSelection(sel).regex.length } catch { threw = true }
    eq(threw, false, '全换行选段：产出 8000 字符 → 不抛')
    eq(len, MAX_CAPTURE_PATTERN_LEN, '全换行选段：产出长度 = 选段 × 2（转义各多一个字符）')
    threw = false
    try { synthRegexFromSelection('\n'.repeat(MAX_CAPTURE_PATTERN_LEN / 2)) } catch { threw = true }
    eq(threw, true, '全换行选段：产出 8002 > 上限 → 抛（不静默截断）')
  }
  // ---- 键值对分支的键里含真换行：同样不许漏（PAIR_SEL 的 [^"\\] 能匹配换行）----
  {
    const r = synthRegexFromSelection('"a\nb": 1')
    eq(r.shape, 'pair', '键里含真换行仍走 pair 分支（不是字面量）')
    eq(/[\n\r\t]/.test(r.regex), false, 'pair 分支的产出里也没有字面控制字符')
    eq(new RegExp(inputSanitize(r.regex)).test('{"a\nb": 1}'), true,
       'pair 分支经 <input> 往返后仍命中')
  }
}
// ---- 超长选区：明确报上限，不静默截断 ----
{
  let msg = ''
  try { synthRegexFromSelection('x'.repeat(MAX_CAPTURE_PATTERN_LEN + 1)) } catch (e: any) { msg = String(e?.message || e) }
  eq(/8000/.test(msg), true, '超长选区抛错且带 8000 字样')
  eq(/太长/.test(msg), true, '超长选区的文案说人话（「太长」）')
  // 边界：真正被后端判的是**产出的正则长度**（`MAX_PATTERN_LEN`），所以边界
  // 钉在「产出恰好 8000 不抛、8001 抛」上。字面量分支的产出比选段多 2 个括号。
  let threw = false
  try {
    const r = synthRegexFromSelection('x'.repeat(MAX_CAPTURE_PATTERN_LEN - 2))
    if (r.regex.length !== MAX_CAPTURE_PATTERN_LEN) bad(`产出长度 ${r.regex.length} 与预期不符`)
  } catch { threw = true }
  eq(threw, false, '产出恰好 8000 → 不抛（与后端 <= 上限同口径）')
  threw = false
  try { synthRegexFromSelection('x'.repeat(MAX_CAPTURE_PATTERN_LEN - 1)) } catch { threw = true }
  eq(threw, true, '产出 8001 → 抛（超 1 字符就报，不静默截断）')
}
// ---- 空选区：抛错而不是给一条能匹配一切的 () ----
{
  let msg = ''
  try { synthRegexFromSelection('') } catch (e: any) { msg = String(e?.message || e) }
  eq(/空/.test(msg), true, '空选区抛错并说明是空选区')
}

if (fails) { console.error(`\npick-rule：${checks} 条断言，${fails} 条失败`); process.exit(1) }
console.log(`\n全部通过（pick-rule：${checks} 条断言）`)
