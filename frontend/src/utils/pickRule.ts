/** 拾取规则推导：结构化路径 → JSONPath、渲染坐标 → 原值坐标、选段 → 字符类。
 *
 * 这里的类型是**组件与推导逻辑之间的契约**：`JsonTreeView` 负责产出
 * `JsonPathSeg[]`，`PickableBodyBox`（任务 11）负责消费，中间不经过任何
 * 字符串反解析。
 *
 * 审计实测（jsonpath_ng）：
 *   `$.rows[0].user_id` -> 命中 [29]   ✅
 *   `$.rows.0.user_id`  -> 解析成功、零命中、无报错 ⚠️
 *   `$[0]` vs `$['0']` 必须可区分，否则数组下标与数字对象键互相串扰 ⚠️
 * 根因是「哪一段是数组下标」在字符串里**不可推断**，所以逐段携带 isArr。
 */

import { i18n } from '../locales/index.ts'

/** 目录取值：调用时取，切语言后立即生效。 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

/** 合法标识符：可安全写成 `.name` 的键名。其余一律 bracket-quoted。 */
const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/

/** 路径的一段。`isArr` 标记的是**本段所属容器**是否为数组。 */
export type JsonPathSeg = { seg: string; isArr: boolean }

/** 逐段路径 → JSONPath。 */
export function toJsonPath(segments: JsonPathSeg[]): string {
  if (!segments.length) return '$'
  let out = '$'
  for (const { seg, isArr } of segments) {
    if (isArr) {
      out += `[${seg}]`
    } else if (IDENT.test(seg)) {
      out += `.${seg}`
    } else {
      // 一律 bracket-quoted：含 . / 空格 / CJK / 数字开头的键
      out += `['${seg.replace(/\\/g, '\\\\').replace(/'/g, "\\'")}']`
    }
  }
  return out
}

/** 渲染文本（`JSON.stringify` 的结果）→ 每个渲染索引对应的原值索引。
 *
 *  字符串叶子渲染的是 `JSON.stringify(v)` —— **首尾带引号**，内部有转义
 *  （`\"` `\\` `\n` `\uXXXX`）。所以渲染坐标与原值坐标不是常量偏移：
 *  含有转义时是**非线性的一对多**，必须逐单元映射，不能用 `r - 1`。
 *
 *  ### 约定（任务 11 消费本表时按此约定）
 *
 *  `map[r]` = **原值里那个「渲染位置 r 所显示的字符」的下标**。
 *  同一个原值字符展开出的全部渲染单元（`\n` 占 2 个、`\uXXXX` 占 6 个）
 *  **一律映射到该字符的起始下标** —— 半个转义在语义上不可拆分。
 *
 *  边界：`map[0] === 0`（开引号），`map[rendered.length - 1] === original.length`
 *  （收引号之后 = 原值末尾）。
 *
 *  于是一次渲染选区 `[start, end)`（含完整单元时）对应原值区间
 *  `[map[start], map[end - 1] + 1)`。选区切在转义中间是**不可逆的**，
 *  调用方需自行规避 —— 本函数不做猜测。
 *
 *  四条不变式（`pick-rule.test.mts` 对 14 个用例逐条校验）：
 *  1. `map.length === rendered.length` —— 可直接用渲染索引取值
 *  2. 单调不减
 *  3. `map[rendered.length - 1] === original.length`
 *  4. 每个值落在 `[0, original.length]`
 *
 *  **长度一律按 UTF-16 code unit 计**（JS 语义）：`JSON.stringify("😀")`
 *  长度是 4（开引号 + 代理对 2 + 收引号），原值长度是 2；
 *  代理对的高低位各算一个单元。**不要按 Unicode 码点数算。**
 */
export function renderedToSourceOffsets(rendered: string, original: string): number[] {
  const hasQuotes = rendered.startsWith('"') && rendered.endsWith('"') && rendered.length >= 2
  const body = hasQuotes ? rendered.slice(1, -1) : rendered
  const map: number[] = [0]            // 渲染索引 0 是开引号 → 原值起点
  let o = 0                           // 已消费的**原值**字符数
  let r = 0
  const n = body.length
  while (r < n) {
    if (body[r] === '\\' && r + 1 < n) {
      // \uXXXX：渲染 6 个单元（\ u X X X X）对应原值 1 个字符
      if (body[r + 1] === 'u') {
        for (let k = 0; k < 6; k++) map.push(o)
        o += 1
        r += 6
        continue
      }
      // \" \\ \/ \n \t \r \b \f …：渲染 2 个单元对应原值 1 个字符
      map.push(o)
      map.push(o)
      o += 1
      r += 2
      continue
    }
    // 普通字符（含代理对的单个 code unit、以及落单的尾随反斜杠）
    map.push(o)
    o += 1
    r += 1
  }
  // 收引号及任何兜底位一律指向原值末尾
  while (map.length < rendered.length) map.push(o)
  return map.slice(0, rendered.length)
}

// ============================================================================
// 「只填正则」那条路：选区 → 正则（2026-09-30，规格 §5.3）
//
// 与上面 `deriveSubstringRegex` 是**两条不同的推导**，不要合并：
//   deriveSubstringRegex  「有 path」：正则跑在**解码后的值**上，靠前缀锚定，
//                            坐标要过 `renderedToSourceOffsets`（非线性映射）
//   synthRegexFromSelection「无 path」：正则跑在**整段规范文本 T** 上，
//                            选区本身就是 T 的子串（零缩进 → 恒等映射，实测 isSubstring）
//
// 承重：下面每个分支都必须**转义元字符**。合成正则的用途是「猜」，猜错了用户
// 看不出来 —— 不转义点号就会让 `"a.c"` 静默误命中 `"abc"`。
// ============================================================================

/**
 * 合成正则的长度上限。与后端 `regex_guard.MAX_PATTERN_LEN`（`backend/app/services/
 * regex_guard.py:54`）**同值** —— 两处各写一个魔数的话，迟早一个 8000 一个 4000，
 * 而症状是「界面上没报超长，保存时后端吃一个 400」。测试 import 这个常量而不是
 * 写字面量，正是为了让两处的漂移在测试里现形。
 */
export const MAX_CAPTURE_PATTERN_LEN = 8_000

/** 控制字符 → **正则转义序列**（反斜杠 + 字母，两个字符）。 */
const CTRL_ESC: Record<string, string> = { '\n': '\\n', '\r': '\\r', '\t': '\\t' }

/**
 * 转义成正则**字面量**。转义集 = `[.*+?^${}()|[\]\\/]` **加** `\n` `\r` `\t`。
 *
 * 与 `escapeLiteral` 的差别是**有意的**，别顺手统一：
 * - `escapeLiteral` 额外转义空格：它的消费方是「前缀 + 字符类」拼接，前缀里
 *   留裸空白会被后续一次 trim 类改动弄坏。
 * - 这里**不**转义空格 / 引号 / 冒号 / 逗号 / 连字符：它们在正则里本就是字面量，
 *   转义只会让落库的正则变得没法读（`"username"\s*:\s*"([^"]*)"` 是给人看的）。
 *
 * 点号必须转：不转的话键名 `"a.c"` 的正则会命中 `{"abc": ...}`，
 * 于是「取 a.c 这个 key 的值」静默取成了 abc 的值（`pick-rule.test.mts` 钉着）。
 *
 * ### 为什么 `\n` `\r` `\t` 也必须转（2026-09-30 实测的静默死）
 *
 * 产出物要经过**变量行的 `<el-input>`**（底层 `<input>`）落到用户手里、再存库。
 * 而 `<input>` 的 value 清洗算法（HTML 标准「strip newlines」）会**删掉**
 * U+000A / U+000D —— 2026-09-30 在 Chromium 实测：`inp.value = "a\nb"` 读回是
 * `"ab"`，同一串进 `<textarea>` 读回仍是 `"a\nb"`（**只有 `<input>` 会清洗**）。
 * 同一轮实测里 Tab / FF / VT / NUL / U+001F / U+2028 / U+2029 **都原样保留**，
 * 即被清洗的只有 LF 与 CR 两个。
 *
 * 于是合成正则里的**字面换行**在过了一趟 DOM 之后消失：
 *   - 内存里那条规则匹配 1 个 → 「应用」闸**绿灯**（闸跑的是内存里的串，从没过 DOM）
 *   - 存下 → 重新打开 → 真捕获 0 命中 → 变量 `null`，**无任何报错**
 * 症状是「绿灯 + 规则静默死」，比报错更坏：它让人**相信**一条已经死掉的规则。
 * 而这恰好是跨行拖选这个招牌场景（跨行选区必然含字面换行）。
 *
 * `\t` 一起转是**顺带的等价加固**，不是为了躲 `<input>`（实测它不清 Tab）：转义
 * 序列在 JS 与后端 Python `re` 两侧都等价于原字符（`re` 实测 `\(a\tb\)` 命中
 * 真 Tab），而消费方还有 `.trim()`（`onTestRule` 的 `regex.trim()`）这类会动空白
 * 的代码。三个一起转的代价是零，漏掉 LF/CR 的代价是一条静默死的招牌规则。
 *
 * 转成 `\` + 字母两个字符后：过 `<input>` 不被清洗，**语义完全等价**，
 * 落库的正则还顺带可读。断言与判别力自证在 `scripts/pick-rule.test.mts`，
 * 真实 `<input>` 往返在 `scripts/pick-rule-dom-roundtrip.test.mts`。
 *
 * **单趟替换**（回调而不是两次 replace）：先转元字符再转控制字符的话，
 * 第二趟会把第一趟插进去的反斜杠再转一遍（`\n` 变成 `\\n` = 字面反斜杠 + n）。
 */
export function escapeRegex(s: string): string {
  return s.replace(
    /[.*+?^${}()|[\]\\/\n\r\t]/g,
    (c) => CTRL_ESC[c] ?? `\\${c}`,
  )
}

/** 合成结果：一条正则 + 它是**怎么**合成的（界面上要如实告诉用户「猜的」）。 */
export interface SynthRegex {
  regex: string
  /** `pair` = 框住的是 `"键": 值`，锚在键上；`literal` = 字面量转义 */
  shape: 'pair' | 'literal'
  /** 仅 `pair`：识别出的键名（不含引号） */
  key?: string
}

/**
 * 键值对形态：`"键": 值`，值后面可以带行尾逗号或收尾括号。
 *
 * **没有 `s` 标志**是承重的：`.` 不跨行 ⇒ 任何跨行选区都**不会**被当成键值对，
 * 而是落到字面量分支。这是对的 —— 框了 `"a": 1,\n"b": 2` 三个键，产出
 * `"a"\s*:\s*(...)` 只会抠到第一个值，与用户框的东西不符。
 */
const PAIR_SEL = /^\s*("(?:[^"\\]|\\.)*")\s*:\s*(.+?)\s*[,}\]]?\s*$/

/**
 * 选中的子串 → 一条**猜的**正则（规格 §5.3）。
 *
 * 1. `S` 形如 `"键": 值` → 锚在键上：`"username"\s*:\s*"([^"]*)"`。
 *    这就是「取某个 key 的值」：键在 `T` 里出现 3 次 → 后端 `finditer` 命中 3 次
 *    → 变量是 3 元素的列表。
 * 2. 否则 → 字面量 `(escapeRegex(S))`。**框一个符号也支持**（框一个 `-` 得到 `(-)`），
 *    符合「哪怕取一个符号」的要求；跨行选区也走这条，匹配得上是因为 `T` 零缩进
 *    （选区本身就是 `T` 的子串）。
 *
 * 抛错（不返回 null）：调用方拿到的一定是一条可用正则或一句人话，
 * 两条失败路径都有明确文案 —— 空选区、以及超上限（`MAX_CAPTURE_PATTERN_LEN`，
 * 文案照规格 §11「选中的内容太长，正则放不下（上限 8000 字符）」，**不静默截断**）。
 *
 * > 已知限制（`pair` 分支的字符串值用 `[^"]*`）：值里含**转义引号** `\"` 时，
 * > 捕获组会在 `\"` 处提前收住。这是规格 §5.3 定的形态，不擅自改；用户界面上
 * > 那条「猜的」标记 + 测试闸就是它的兜底 —— 测试结果会把实际抠出来的东西摆出来。
 */
export function synthRegexFromSelection(sel: string): SynthRegex {
  if (!sel) throw new Error(tr('pickRule.selEmpty'))
  if (sel.length > MAX_CAPTURE_PATTERN_LEN) {
    throw new Error(tr('pickRule.selTooLong', { max: MAX_CAPTURE_PATTERN_LEN }))
  }
  const m = PAIR_SEL.exec(sel)
  if (m) {
    const key = m[1]
    const value = m[2]
    // 字符串值带首尾引号 → 值模式取引号内的内容；裸值（数字/布尔/null）取到
    // 空白/逗号/收尾括号为止。两种都**必须**有捕获组：后端
    // `m.group(1) if rx.groups >= 1 else m.group(0)`，没组会静默退化成整段匹配。
    const tail = value.length >= 2 && value.startsWith('"') && value.endsWith('"')
      ? '"([^"]*)"'
      : '([^\\s,}\\]]+)'
    const regex = `${escapeRegex(key)}\\s*:\\s*${tail}`
    if (regex.length > MAX_CAPTURE_PATTERN_LEN) {
      throw new Error(tr('pickRule.selTooLong', { max: MAX_CAPTURE_PATTERN_LEN }))
    }
    let bare = key
    if (bare.length >= 2 && bare.startsWith('"') && bare.endsWith('"')) bare = bare.slice(1, -1)
    return { regex, shape: 'pair', key: bare }
  }
  const regex = `(${escapeRegex(sel)})`
  if (regex.length > MAX_CAPTURE_PATTERN_LEN) {
    throw new Error(tr('pickRule.selTooLong', { max: MAX_CAPTURE_PATTERN_LEN }))
  }
  return { regex, shape: 'literal' }
}

/** 转义成正则**字面量**。消费方是后端 Python `re`（无 flags）。
 *
 *  escape 集 = `[.*+?^${}()|[\]\\ ]`，**含空格**（规格 §4.2.2 原文是
 *  「对 S 做 `re.escape`」，而 `re.escape` 3.7+ 确实转义空格）——
 *  不转义就会在规则里留裸空白，一条 trim 类的后续改动就能把它弄坏。
 *
 *  **不转义 `-`**：字符类**外**的 `-` 在 JS 与 Python 里都是字面量。
 *  只有把产出物塞进 `[...]` 时 `-` 才变 range（见 `charClassFor` 的注意事项）。
 *
 *  > 不要给拼出来的正则加 `u` 标志：`new RegExp('a\\ b', 'u')` 抛
 *  > `Invalid escape`（`pick-rule.test.mts` 里有这条断言钉着）。
 */
export function escapeLiteral(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\ ]/g, '\\$&')
}

/** 选中的片段 → 最小字符类正则片段。认不出来就 escape 原样（不瞎猜）。
 *
 *  返回的是**正则片段**，不是完整的字符类：前两个分支产出字符类
 *  （`[A-Za-z0-9]+` / `[\w\-\.=]+`），最后一个分支产出**字面量转义**后的串。
 *  调用方若要把它塞进 `[...]` 里，需要自己再补字符类内的转义。
 *
 *  > 注意：转义空格产出 `\ `，在**非 `u` 标志**的正则里合法；
 *  > `new RegExp('a\\ b', 'u')` 会抛 `Invalid escape`。
 *  > 任务 11 拼正则时不要加 `u` 标志。
 */
export function charClassFor(sel: string): string {
  if (!sel) return ''
  if (/^[A-Za-z0-9]+$/.test(sel)) return '[A-Za-z0-9]+'
  if (/^[\w\-=.]+$/.test(sel)) return '[\\w\\-\\.=]+'
  return escapeLiteral(sel)
}

/**
 * 捕获组的**连续同类段**：从 `selStart` 向两侧吞掉紧邻的同类字符。
 *
 * 返回 `[start, end)`；兜底分支（`S` 认不出形状）原样返回选段边界。
 * 起点非法或坐标系对不上时返回 null。
 *
 * ### 为什么必须连续，不能是「向两侧各吞一遍」的并集
 *
 * 两个独立的 while 循环在坐标系错一格时会产出**跨过非同类字符**的跨度：
 * `V = 'v_iewer1'`、`selStart` 误给 1，左吞一路吃到 0，拼出的段是 `v_iewer1`，
 * 中间的 `_` **从没被检查过**。字符类 `[A-Za-z0-9]+` 永远匹配不上它，产出的
 * 正则零命中，而用户看到的是「框得好好的却推不出来」。吞并后必须**整段同类**。
 *
 * 判据逐字对齐 `charClassFor` 的三个分支 —— 那边是唯一真源（11 条测试钉死），
 * 这边改了就等于改了它的前提。**兜底分支不吞并**：那条路上 `S` 已被
 * `escapeLiteral` 逐字转义，没有「类」的概念，吞了反而破坏它。
 */
export function sameClassRun(
  value: string, selStart: number, selected: string,
): { start: number; end: number } | null {
  if (!selected) return null
  if (!Number.isInteger(selStart) || selStart < 0) return null
  if (selStart + selected.length > value.length) return null
  if (value.slice(selStart, selStart + selected.length) !== selected) return null
  let cls: RegExp | null
  if (/^[A-Za-z0-9]+$/.test(selected)) cls = /[A-Za-z0-9]/
  else if (/^[\w\-=.]+$/.test(selected)) cls = /[A-Za-z0-9_\-.=]/
  else cls = null
  const end0 = selStart + selected.length
  if (!cls) return { start: selStart, end: end0 }
  let start = selStart
  let end = end0
  while (start > 0 && cls.test(value[start - 1])) start -= 1
  while (end < value.length && cls.test(value[end])) end += 1
  return { start, end }
}

/**
 * §4.2.2 的推导规则**已由 `2026-09-30-capture-regex-anchor-design.md` §3.2 取代**。
 *
 * ```
 * a, b = mode === 'shape' ? 同类段起止 : [selStart, selStart+|S|]
 * regex = '^' + fold(escape(V[0:a])) + '(' + 组内 + ')' + fold(escape(V[b:])) + '$'
 * 组内   shape   = charClassFor(V[a:b])   // 按形状，token 内容可变
 *       literal = fold(escape(V[a:b]))     // 逐字锁死
 * ```
 *
 * 相对旧规则（`escape(prefix) + '(' + charClass(S) + ')'`）的三处变化，
 * 各对应一个实测缺陷：
 * - **`^` / `$` 总是补**。它们的作用不是「更精确」，而是**保证一个值里只可能
 *   命中一处**（`AV123IBV123I` 上 `v([A-Za-z0-9]+)` 本会命中两处）。
 * - **容错模式下捕获组吞并同类段**（`viewer1` 里框 `iewer1` → 捕获 `viewer1`
 *   而不是 `iewer1`）。旧规则的 prefix 在捕获组**外**，永远不进来。
 * - **精确模式给连写数据一条出路**（`user-abc123` 里框 `abc123`：旧规则给
 *   `user`，精确模式给 `abc123`）。
 *
 * 四个仍然承重的设计点（都有测试钉着，别顺手改）：
 * - **返回体带 `expected`**。它是 `verifyDerived` 的判据，也是「这条正则声称
 *   自己会抠出什么」的书面承诺。
 * - **连续空白折叠成 `\s+`**。token 每次请求都可能变（JWT、时间戳），
 *   逐字锁死空白必然对不上。折叠要认 `\ ` 是**一个**空白单元，见 `fold`。
 * - **不加 flags**。消费方是后端 Python `re`，前端也不加 `u`（转义空格在 `u` 下非法）。
 * - **坐标系自检保留**。换算错一位时前锚会错、正则会静默不匹配，而用户完全
 *   看不出是哪一环坏了。
 *
 * 返回 null 的五种情况（调用方据此放弃推导 —— 宁可不给，也不给错的）：
 *  空选段 / 起点越界 / 非整数起点 / 负起点 / `V[selStart : selStart+|S|] !== S`。
 */
export function deriveSubstringRegex(
  value: string, selStart: number, selected: string, mode: DeriveMode = 'shape',
): DerivedRegex | null {
  if (!selected) return null
  if (!Number.isInteger(selStart) || selStart < 0) return null
  if (selStart + selected.length > value.length) return null
  // 坐标系自检：选段必须**真的是** V 在 selStart 处的那一段。
  // 这条断言是给「偏移换算错了一格」兜底的 —— 换算错一位时前锚会错、
  // 正则会静默不匹配，而用户完全看不出是哪一环坏了。
  if (value.slice(selStart, selStart + selected.length) !== selected) return null
  let a = selStart
  let b = selStart + selected.length
  if (mode === 'shape') {
    const run = sameClassRun(value, selStart, selected)
    if (!run) return null
    a = run.start
    b = run.end
  }
  const prefix = value.slice(0, a)
  const suffix = value.slice(b)
  // 折叠必须**认得**转义空格 `\ ` 是一个空白单元：先 escape 再按 `\s+` 折叠会
  // 被转义插进来的反斜杠劈开 —— `ab  cd` 会变成 `ab\s+\s+\s+cd`（三个 \s+）。
  // 所以用 `(?:\\ |\s)+`：交替匹配「转义空格」与「未转义的空白（Tab/换行）」
  // 组成的整个连续段，整段换成一个 `\s+`。
  const fold = (s: string): string => escapeLiteral(s).replace(/(?:\\ |\s)+/g, '\\s+')
  const inner = mode === 'shape'
    ? charClassFor(value.slice(a, b))
    : fold(value.slice(a, b))
  const regex = '^' + fold(prefix) + '(' + inner + ')' + fold(suffix) + '$'
  return { prefix, suffix, regex, expected: value.slice(a, b), mode }
}

/** 推导模式：捕获组里放什么。 */
export type DeriveMode = 'shape' | 'literal'

/** 推导产物。`prefix`/`suffix` 是**锚的原文**（未转义，供 note 条核对）。 */
export interface DerivedRegex {
  /** 前锚的原文 `V[0:a]` */
  prefix: string
  /** 后锚的原文 `V[b:]` */
  suffix: string
  regex: string
  /** 自检的期望捕获值：容错 = 同类段，精确 = 选段本身 */
  expected: string
  mode: DeriveMode
}

/** 自检结论。`ok:false` 时 `reason` 是面向用户的中文原因（可直接显示）。 */
export type VerifyOutcome =
  | { ok: true }
  | { ok: false; reason: string; actual: string }

/**
 * 推导完当场在 JS 里回跑一遍，捕获值必须**逐字等于** `expected`。
 *
 * 这是「过度捕获」唯一的防线：「应用」闸 `applyGateOpen` 只判 `tested && ok`，
 * **从不比对捕获值**，所以一条抠错的「猜的」正则本来会一路绿灯写进
 * `capture_rules`，而用户看到的只是一条永远少几个字符的规则。
 *
 * 为什么在 JS 里跑而不是发后端：推导发生在拖选那一刻，而后端求值要走
 * `test_jsonpath`（要 projectId、要先试运行），拖选时未必有 —— 拿不到就等于
 * 没有闸。自检只认「这条正则能不能在它自己声称的那个值上抠出它承诺的那段」，
 * 不需要任何外部输入。
 *
 * 抛异常一律算**没过**（`ok:false`）：测不成的闸门必须关着。
 */
export function verifyDerived(value: string, d: DerivedRegex): VerifyOutcome {
  // 空模式自检：它会匹配空串，于是 `got === expected === ''` 而「通过」——
  // 一条什么都没抓的规则被判成合格。推导链永远产不出空模式，所以这只能是
  // 调用方传了脏数据，而脏数据不该拿到绿灯。
  if (!d.regex.trim()) {
    return { ok: false, reason: tr('pickRule.verifyEmpty'), actual: '' }
  }
  let rx: RegExp
  try {
    // 不加 flags：消费方是后端 Python `re`（无 flags），加了会让「测过」与
    // 「真跑」不是一回事（`captureTargets.matchDocument` 的同一条理由）。
    rx = new RegExp(d.regex)
  } catch {
    return { ok: false, reason: tr('pickRule.verifySyntax'), actual: '' }
  }
  let m: RegExpExecArray | null
  try {
    m = rx.exec(value)
  } catch {
    return { ok: false, reason: tr('pickRule.verifyTooDeep'), actual: '' }
  }
  if (m === null) {
    return {
      ok: false,
      reason: tr('pickRule.verifyNoMatch'),
      actual: '',
    }
  }
  const got = m.length > 1 ? m[1] : m[0]
  if (got !== d.expected) {
    return {
      ok: false,
      reason: tr('pickRule.verifyMismatch', { got }),
      actual: got,
    }
  }
  return { ok: true }
}

/** 拖选截断护栏的输入：`renderSliced` 由调用方扫 DOM 得到（见下）。 */
export interface TruncationGateInput {
  /** 宿主显式告知「正文已被上游截断、不在手里」 */
  explicit: boolean
  /** 原始正文长度（未被任何前端切片动过的那个） */
  textLength: number
  /**
   * 渲染侧的预览切片上限。传 `PREVIEW_HIGHLIGHT_MAX`（`utils/highlight.ts` 的
   * `sliceForPreview` 用的同一个常量）——由调用方给，本模块不反向依赖
   * 渲染层：护栏规则本身（两个条件同时成立才禁）与具体上限无关。
   */
  maxLen: number
  /**
   * 渲染是否走了 `JsonTreeView` 的 **text / fallback** 分支。
   *
   * 只有那两条分支的入参过 `sliceForPreview`（200KB 上限，切完再建行 /
   * 着色退化 `<pre>`）；JSON / XML 树分支直接拿 `props.text` 解析出的值建树，
   * **一字不切**，叶子的渲染文本就是完整的 `JSON.stringify(v)`。
   * 调用方用 `.jt-text-line`（切行渲染）或 `.jtree-fallback`（退化 pre）
   * 在 DOM 上判这两条分支，不去重新实现一遍格式嗅探。
   */
  renderSliced: boolean
}

/**
 * 拖选推导能不能用（截断护栏）。
 *
 * **护栏的前提是「叶子上的文字可能只是正文的前缀」**，而这个前提只在
 * text / fallback 分支成立。被切过的正文上算出来的 prefix 是按截断后文本
 * 算的，与后端 1MB 值对不上 —— 那种正则落库后会静默零命中。
 *
 * 所以自算部分必须**同时**满足「超长」与「渲染确实被切过」两个条件：
 * 合法 JSON 再长（实测 300KB）走的是树分支，值是完整的、坐标系没坏，
 * 此时套护栏等于谎称「正文已截断」并静默关掉一项本来可用的功能。
 *
 * `explicit` 无条件尊重：宿主知道正文已不在手里（如被上游截断），
 * 那是它的事实陈述，本组件无从证伪，也不该证伪。
 */
export function truncationBlocksDrag(input: TruncationGateInput): boolean {
  if (input.explicit) return true
  return input.textLength > input.maxLen && input.renderSliced
}

/** 拾取事件 payload：单击某个值（不做任何正则推导）。 */
export interface PickDetail {
  /** 值的 JSONPath。纯文本 body 的虚拟叶子恒为 `$.body`（规格 §4.7 裁决 A 案） */
  path: string
  /** 整值：JSON 叶子 = 解析后的原生值；纯文本行 = 该行文本 */
  value: unknown
  /** 叶子来源：JSON/XML 树的值 span，还是纯文本 body 的虚拟行 */
  kind: 'json' | 'text'
}

/** 拖选事件 payload：在某个值里选了一段，正则已按 §4.2.2 推导好。 */
export interface PickRangeDetail extends PickDetail {
  /** 选中的子串（**原值**坐标，不是渲染坐标） */
  selected: string
  /** 按 §4.2.2 推导的正则（不带 flags；后端 `re` 消费） */
  regex: string
  /**
   * 2026-09-30（规格 §5.2）：这条正则的**作用对象**。
   *
   * - `'value'`（缺省即此值，存量形态）：正则跑在**解码后的那个值**上，
   *   坐标过了 `renderedToSourceOffsets`；`path` 恒非空。
   * - `'document'`：正则跑在**整段规范文本 T** 上（只填正则模式），坐标是
   *   **恒等**映射（选区本身就是 T 的子串），此时 `path` 恒为**空串** ——
   *   路径会钉死目标，与「只填正则」自相矛盾。
   *
   * 消费方必须**判这个字段**而不是判 `path` 空不空：`kind:'text'` 的虚拟叶子
   * path 恒为 `$.body`，判错就会把纯文本的整值拾取当成只填正则。
   */
  scope?: 'value' | 'document'
  /**
   * 2026-09-30：这条正则是**推导出来的（猜的）**。note 条据此打「猜的」标记，
   * 且「应用」在它测过之前禁用（规格 §5.4 的不可绕过闸）。
   */
  guessed?: boolean
  /**
   * 2026-09-30：「应用」前那次**测试**的命中数（0 = 没测过或没命中）。
   *
   * 它是给**落库那一步**用的：按钮的 disabled 是 UI 层的门，而 `capture_rules`
   * 真正被写进去之前还要再判一次「测过且有命中」（`applyGateOpen`）。带上命中数
   * 而不是布尔，是因为零命中与没测过必须能分开看 —— 两者都不许应用，但只有后者
   * 值得让用户去点「测试」。
   */
  testedHits?: number
}
