/**
 * 「只填正则」那条路的判定与求值（规格 §5.1 / §5.2 / §5.4）—— **纯函数，无 Vue 依赖**。
 *
 * 单独成文件而不是塞进 `PickableBodyBox.vue`，有三个理由：
 * 1. 这三条都是**判定**，每一条都在用户看不见的地方决定「给不给」：范围、能不能推、
 *    能不能应用。塞进组件就只剩浏览器点得出来，而 CI 挂不了真组件（规格 §9 第 ④ 条）。
 * 2. `BankOpDialog` 也要用其中两条（行的模式判定 + 测试闸），两边共用一份实现才
 *    不会出现「note 条说一种、弹窗按另一种填」。
 * 3. 正则的**作用对象**是承重的（值 vs 整段 T），必须能被单独钉住。
 *
 * ============================ 改这个文件后必须重跑 ============================
 *   cd frontend && node --experimental-strip-types scripts/capture-targets.test.mts
 *   cd frontend && npm test
 * ===========================================================================
 */

import { i18n } from '../locales/index.ts'

/** 目录取值：调用时取，切语言后立即生效。 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

/** 一行捕获规则里与「模式」有关的两个字段（后端 `CaptureRule` 的对应子集）。 */
export interface DragRuleLike {
  path?: string | null
  regex?: string | null
}

/**
 * 框选范围的三种模式（规格 §5.1）。
 *
 * | kind       | 正则跑在        | 可框范围                     |
 * |------------|----------------|------------------------------|
 * | `value`    | 那个**值**     | 只能在值内部（既有约束）     |
 * | `document` | 整段规范文本 T | 任意范围（含跨行）           |
 * | `none`     | —              | 沿用既有值内推导             |
 *
 * 判据是**本行有没有 path**，因为 path 决定正则将来作用在哪段文本上。
 * `none` 不是「不给推导」而是「这一行还不构成只填正则的行」：新建的空行落在
 * 这里，走的是与改造前一模一样的值内推导（应用后同时写入 path 与 regex），
 * 所以这条新路不会动到任何存量交互。
 */
export type DragTargetKind = 'value' | 'document' | 'none'

/**
 * 空判定：后端判的是「strip 后非空」（`has_path = bool(path and str(path).strip())`），
 * 前端必须同口径 —— 界面上看着像「只填正则」、落库却是一条带空 path 的规则，
 * 是最难排查的一类偏差。
 */
function filled(v: string | null | undefined): boolean {
  return typeof v === 'string' && v.trim() !== ''
}

export function dragTarget(
  rule: DragRuleLike | null | undefined,
  opts?: { regexRevealed?: boolean },
): { kind: DragTargetKind } {
  if (!rule) return { kind: 'none' }
  if (filled(rule.path)) return { kind: 'value' }
  // 「点过『＋正则』」也算声明：那一行把正则框露出来了、路径是空的，
  // 模式在行里是看得见的（规格 §5.1 末句）。这样用户不必先手写一条正则
  // 才能拿到跨行拖选。
  if (filled(rule.regex) || opts?.regexRevealed) return { kind: 'document' }
  return { kind: 'none' }
}

/** 一个标量在 T 里的文字。`undefined` 不可达（`JSON.parse` 产不出），兜底成 `null`。 */
function renderScalar(v: unknown): string {
  if (v === null) return 'null'
  if (typeof v === 'string') return JSON.stringify(v)
  if (typeof v === 'number') {
    // **非有限值刻意渲染成 `1e400` / `-1e400` / `NaN`**，不是 `null`：
    // 树（JsonTreeView 的非有限值分支）与后端 `canonical_text._scalar_text`
    // 都是这个约定（规格 §9 第 ① 条）。渲染成 `null` 会让含它的选区在 T 上
    // 匹配不上 —— 明明是同一段文字。
    if (!Number.isFinite(v)) return Number.isNaN(v) ? 'NaN' : (v > 0 ? '1e400' : '-1e400')
    return String(v)
  }
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  return 'null'
}

/** 递归渲染一个值 → 它在 T 里的那段文字。 */
function render(v: unknown): string {
  if (Array.isArray(v)) {
    if (!v.length) return '[]'
    return '[\n' + v.map(render).join(',\n') + '\n]'
  }
  if (typeof v === 'object' && v !== null) {
    const obj = v as Record<string, unknown>
    const keys = Object.keys(obj)
    if (!keys.length) return '{}'
    return '{\n' + keys.map((k) => `${JSON.stringify(k)}: ${render(obj[k])}`).join(',\n') + '\n}'
  }
  return renderScalar(v)
}

/**
 * 产出**零缩进规范文本 T**（规格 §3.1）：每项一行、键后 `": "`、行尾 `,`、
 * **无任何前导缩进**、空容器写作 `{}` / `[]`。
 *
 * 为什么**不能**用 `JSON.stringify(v, null, 0)`：ECMA-262 规定 gap 为 0 时
 * 一律不插空白（`space` 小于 1 → 无空白），得到的是**压扁**的一行
 * `{"a":1}`，与 T 的定义差了版式 —— 那样跨行选区在 T 上立刻失配。
 *
 * 数字与字符串**必须**走 JS 原生的 `String(v)` / `JSON.stringify(v)`：
 * 树渲染叶子用的就是这两个（`JsonTreeView.primitiveVNode`），所以这一侧天然
 * 逐字一致；真正需要小心的是**版式**，而版式是与后端 `canonical_text` 共享的
 * 契约（跨语言对拍由 `canonical-fixed-point` 那条门禁负责）。
 */
export function renderCanonicalText(value: unknown): string {
  return render(value)
}

/** 预览那段文字的 T。**非 JSON（纯文本正文 / 退化 pre）→ null**。 */
export function canonicalTextFromSource(text: string): string | null {
  if (!text || !text.trim()) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    return null
  }
  try {
    return render(parsed)
  } catch {
    return null
  }
}

/** 在 T 上求值一条正则的结果。与后端 `apply_capture_regex_document` 同语义。 */
export type MatchDocumentOutcome =
  | { ok: true; values: string[] }
  | { ok: false; reason: string }

/**
 * 只填正则 → 在 `text`（T）上 `finditer` 全取。
 *
 * 与后端同语义的三处：取**全部**匹配（不是 `search` 的第一个）；有捕获组取
 * group(1)、没有取 group(0)（`m.length > 1` 就是「这个模式有组」，因为
 * `matchAll` 返回的数组长度 = 1 + 组数）；0 命中是**空结果**而不是错误。
 *
 * 0 命中算 ok：后端也是 0 命中（变量为 None），不是报错。判定「这条正则抓不到
 * 东西」是**应用闸**的职责（`applyGateOpen`），不是这里的。
 *
 * 编译失败给中文话术且**不把引擎原文抛给界面**（规格 §11）：`SyntaxError` 之类的
 * 英文类名对用户毫无操作价值，还会在换版本后变形。
 */
export function matchDocument(text: string, pattern: string): MatchDocumentOutcome {
  if (!pattern || !pattern.trim()) {
    return { ok: false, reason: tr('captureTargets.regexEmpty') }
  }
  let rx: RegExp
  try {
    // 不加任何 flags：加 g 才能取全部匹配；消费方（后端 Python re）无 flags，
    // 加了 u/i 之类的语义差异会让「测过」与「真跑」不是一回事。
    rx = new RegExp(pattern, 'g')
  } catch {
    return {
      ok: false,
      reason: tr('captureTargets.regexSyntax'),
    }
  }
  const values: string[] = []
  try {
    for (const m of text.matchAll(rx)) values.push(m.length > 1 ? String(m[1]) : String(m[0]))
  } catch {
    // 极深嵌套的分组在部分引擎上会在 exec 阶段抛 —— 与后端 RecursionError
    // 同一个成因，同样不给引擎原文。
    return { ok: false, reason: tr('captureTargets.regexTooDeep') }
  }
  return { ok: true, values }
}

/** 「应用」闸的状态：只有两个字段，多一个就多一个能被稀释的判据。 */
export interface DerivedGate {
  /** 这一条推导产物**测过没有** */
  tested: boolean
  /** 测的结果有没有命中 */
  ok: boolean
}

/**
 * 「应用」在测试跑过之前禁用（规格 §5.4）——**不可绕过的闸**，不是提醒。
 *
 * 判据是 `tested && ok` 两个字段**同时**成立：任一被去掉，闸门就形同虚设
 * （只判 ok → 没测过的推导产物永远 ok=false，只判 tested → 零命中的也能写进规则，
 * 而那条规则将来每次捕获都产出 null，用户完全看不出是哪一环坏了）。
 *
 * 之所以抽成函数而不是在模板上写 `&&`：判据必须**只有一处**，而组件层
 * 挂不了 CI 测试（无 jsdom）。这里被钉住，组件层只负责调它。
 */
export function applyGateOpen(gate: DerivedGate): boolean {
  return gate.tested && gate.ok
}

/** 交给宿主去测一条推导产物的请求（规格 §5.4：测试必须跑在**同一段文字**上）。 */
export interface DerivedTestRequest {
  /** 叶子来源：JSON/XML 树的值 span，还是纯文本的虚拟行 */
  kind: 'json' | 'text'
  /** 正则的作用对象：`value` = 那个解码后的值；`document` = 整段规范文本 T */
  scope: 'value' | 'document'
  /** 将来会写进 `capture_rules` 的 path（`document` 恒为 `''`） */
  path: string
  /** 要测的正则 */
  regex: string
  /** 用户框出来的那段（只用于界面核对） */
  selected: string
}

/** 宿主回给 note 条的测试结论。文案面向用户：不给引擎原文、不给英文异常类名。 */
export interface DerivedTestResult {
  ok: boolean
  message: string
  /** 命中的值（note 条只显示条数，不倾倒内容） */
  values?: unknown[]
  /**
   * 命中**条数**，必填且必须与 `ok` 自洽（`ok:true` ⇒ `hits >= 1`）。
   * 带上它而不是让消费方数 `values`：落库那一步要判「测过且有命中」，
   * 而那条判定在组件之外（宿主），组件手上只有这一个结论对象。
   */
  hits: number
  /**
   * 这条结论是「**测过了，零命中**」，而不是「没测成 / 出错了」（2026-09-30 修缺陷 2）。
   *
   * 0 命中的 `ok` **仍然是 false** —— 它必须继续关着应用闸（`applyGateOpen`），
   * 零命中的规则落库后每次捕获都产出 `null`。所以光看 `ok` 分不开
   * 「这条正则抓不到东西」（**结果**）与「正则语法错 / 正文被截断 / 求值器报错」
   * （**故障**），而这两件事在界面上必须**不同色**。
   *
   * 缺省（undefined）= 故障。`hits` 也是 0，所以判据必须落在这个显式标记上，
   * 不能靠「有没有 values 数组」这种能从别处漏出来的形状差别。
   */
  zeroHit?: boolean
}

/** 变量表一行「测试」结论的**呈现**（组件只渲染，不再判）。 */
export interface RuleTestNote {
  /** 非空 ⇒ 红色「求值失败」+ 红框。空 ⇒ 走命中/无命中那两条中性分支。 */
  error: string
  /** 非空 ⇒ 灰色出条文案（只给 0 命中用：它是出路说明，不是报错）。 */
  hint: string
  /** 命中值（0 命中恒为空数组）。 */
  values: unknown[]
}

/**
 * 测试结论 → note 条的呈现（2026-09-30 修缺陷 2：0 命中在两种模式下必须同色）。
 *
 * ### 缺陷本体
 * 修复前 `onTestRule` 的**只填正则**分支把「0 命中」的 message 塞进 `error`，
 * 于是界面显示**红色「求值失败」**；而**有 path** 分支的 0 命中 `error` 是空串，
 * 显示**灰色「无命中」**。同一件事实、两种颜色 ⇒ 用户会以为「只填正则这条路坏了」。
 * 更糟的是它与缺陷 1 同源：绿色的「应用」闸 + 红色的「求值失败」，用户看到的
 * 是一句**关于工具的**指控，而真相是「你框的那段没匹配上」。
 *
 * ### 修法
 * 判据只有一处（`r.zeroHit`），两种模式走同一条：0 命中 ⇒ `error` 空 + `hint` 有值
 * ⇒ 灰色「无命中」；真故障 ⇒ `error` 有值 ⇒ 红色。`hint` 保留「换个框选范围或
 * 手写正则」这句出路说明 —— 丢掉它的话用户只剩一个没有下文的灰色标签。
 *
 * 之所以抽成纯函数而不是在模板上写 `error ? ... : ...`：判据必须**只有一处**
 * （与 `applyGateOpen` 同一理由），而组件层挂不了 CI 测试。`BankOpDialog` 只调它。
 */
export function ruleTestNote(r: DerivedTestResult): RuleTestNote {
  if (r.ok) return { error: '', hint: '', values: r.values ?? [] }
  if (r.zeroHit) return { error: '', hint: r.message, values: [] }
  return { error: r.message || tr('captureTargets.evalFailed'), hint: '', values: [] }
}

/** 变量表一行当前的路径 / 正则（判「测试结论是否过期」用）。 */
export interface CurrentRuleTarget {
  path: string
  regex: string
}

/** 一次测试结论里被快照下来的目标。 */
export interface TestedTarget {
  path: string
  regex: string
}

/**
 * 测试结论是否已**过期**。
 *
 * ### 缺陷本体
 *
 * `BankOpDialog.vue` 的 note 条渲染的是 `testState[uid].regex` ——
 * **上次测试时的快照**。而 `testState` 只在 `clearRun()`（换试运行样例）时清空，
 * 改 `v-model="r.regex"` 不会让它失效。实测截图：输入框里是
 * `v([A-Za-z0-9]+¡)`，绿标下写的却是 `命中 1 个 … + v([A-Za-z0-9]+)` ——
 * **两边不是同一条正则**，而绿标正在替一条从没测过的正则背书。
 *
 * ### 判据只有一处
 *
 * 同 `applyGateOpen` 的理由：组件层挂不了 CI 测试，判据必须能在这里钉死。
 *
 * 过期**不清空**旧结论 —— 用户要看到「上次测出 1 个」这个事实，
 * 只是不许它继续代表当前正则。
 */
export function testNoteStale(
  tested: TestedTarget | undefined, current: CurrentRuleTarget,
): boolean {
  if (!tested) return false
  return tested.path !== current.path || tested.regex !== current.regex
}

/**
 * 跨行选区被拒时的那句人话。
 *
 * ### 缺陷本体
 *
 * 原文案是「选区没有落在同一个值上，无法推导；请只在一个值内部拖选」——
 * 一条**死路**：既没说为什么被卡，也没说「清空路径就能在整段正文上跨行框选」。
 * 用户只能一次次重拖同一段（2026-09-30 实测截图就是这个场景：路径填了 `$`）。
 *
 * ### 为什么要说「清空路径」而不是放宽闸门
 *
 * 「有 path」模式的正则跑在**那个路径取到的值**上，而**任何跨行的值都是对象或
 * 数组**，正则只能作用于字符串 —— 所以那条闸拦的不是能力，是必然失败的组合。
 * 跨行推导的正确入口是「只填正则」模式（路径留空、正则跑在整段规范文本 `T` 上），
 * 那里 `synthRegexFromSelection` 本来就支持任意范围。
 *
 * 文案的**分支**也是契约，所以判据放这里（纯函数、可钉）而不是写在组件里。
 */
export function crossLineRefusal(path: string | null | undefined): string {
  const p = typeof path === 'string' ? path.trim() : ''
  if (!p) {
    return tr('captureTargets.crossLineNoPath')
  }
  // 路径可能很长（用户可以手打一长串），不整段倾倒到界面上
  const shown = p.length <= 40 ? p : p.slice(0, 40) + '…'
  return tr('captureTargets.crossLineWithPath', { path: shown })
}

/** 正则元字符。`\\` 单独处理（它引导一个转义序列，自己不是内容）。 */
const REGEX_META = new Set([
  '.', '*', '+', '?', '^', '$', '{', '}', '(', ')', '[', ']', '|', '\\',
])

/**
 * `\X` 是**字面量**吗？只有 `X` 是非字母数字时才是。
 *
 * `\.` `\+` `\(` 是「转义一个本来就当字面量用的符号」，两边语义一致。
 * 而 `\s` `\d` `\w` `\b` 是**简写类**，`\1` 是反向引用 —— 它们后面那个字符
 * **不是数据里会出现的字面量**。当成字面量会产生两类错误：
 *   - 误报：`Bearer\s+(eyJ)` 抽出 `Bearers`，而数据里根本没有「Bearers」
 *   - 漏报：`[A-Za-z0-9]+` 抽出 `A-Za-z0-9`，而数据里根本没有这串字符
 * 这条判据与 ECMAScript 的 IdentityEscape、Python `re.escape` 的做法同源。
 */
function isLiteralEscape(ch: string): boolean {
  return !/[A-Za-z0-9]/.test(ch)
}

/**
 * `\uXXXX` / `\xXX` / `\u{...}` 之后**还跟着几个字符**要一起跳过。
 *
 * 不跳的话 `\u00a1` 会把 `00a1` 当成字面量 —— 而数据里根本没有「00a1」这串
 * 字符（数据里是 `¡`），于是每次都报一个**假的**「缺失字面量」。
 * 实测踩过：这条诊断是给人看的，报错了就等于没报。
 */
function escapeRunLength(pattern: string, i: number): number {
  // i 指向 `\` 之后那个字符
  const kind = pattern[i]
  if (kind === 'x') {
    return /^x[0-9A-Fa-f]{2}/.test(pattern.slice(i)) ? 3 : 1
  }
  if (kind === 'u') {
    const braced = /^u\{[0-9A-Fa-f]+\}/.test(pattern.slice(i))
    if (braced) return pattern.slice(i).indexOf('}') + 1
    return /^u[0-9A-Fa-f]{4}/.test(pattern.slice(i)) ? 5 : 1
  }
  if (kind === 'p' || kind === 'P') {
    const braced = new RegExp(`^${kind}\\{[^}]*\\}`).test(pattern.slice(i))
    if (braced) return pattern.slice(i).indexOf('}') + 1
    return 1
  }
  return 1
}

/**
 * 模式里**最长的**一段字面量，且它**不在** `text` 里；没有则 null。
 *
 * ### 用途：零命中时点名「你模式里有个字面量数据里根本没有」
 *
 * 用户实测踩到的坑：正则写成 `v([A-Za-z0-9]+¡)`，那个 `¡` 是字面量、
 * 数据里没有，于是零命中 → 变量恒为 `null` 且**不报错**（后端
 * `capture_values` 的存量语义，见规格 §2 的 D5）。运行期那条语义不许改，
 * 但**测试通道**正是用户发现自己写错的地方，所以在这里补一句人话。
 *
 * ### 三类「看着像字面量、其实不是」（前两类都实测踩过）
 *
 * 1. **字符类 `[...]` 的内容**：`[A-Za-z0-9]` 里的 `A-Za-z0-9` 是一个集合，
 *    不是一串要出现在数据里的字符。整个 `[...]` 当一个单位跳过。
 * 2. **简写类转义** `\s \d \w \b` 与反向引用 `\1`（见 `isLiteralEscape`）。
 * 3. **量词与分组** 本身（已在 `REGEX_META` 里）。
 *
 * 剩下的是真正的字面量：分组外的裸文本、`\.` `\^` 这类转义符号。
 *
 * ### 允许误报，所以只当提示用
 *
 * 抽取是启发式：`(a|b)` 这种分支里的字面量也会被算进去。所以调用方只能把它
 * 追加在原有「零命中」结论**后面**，不许改 `ok`、不许关任何闸门。
 *
 * 只取**最长**的一段：它最不可能「碰巧不在数据里」，误报率最低。
 */
export function literalInPattern(pattern: string, text: string): string | null {
  const lits: string[] = []
  let cur = ''
  const flush = (): void => {
    if (cur) lits.push(cur)
    cur = ''
  }
  for (let i = 0; i < pattern.length; i += 1) {
    const ch = pattern[i]
    if (ch === '\\' && i + 1 < pattern.length) {
      const next = pattern[i + 1]
      if (isLiteralEscape(next)) {
        cur += next
        i += 1
        continue
      }
      // `\s` `\1` `\u00a1` `\p{L}`：都不是字面量，且后面还跟着若干字符要跳过
      flush()
      i += escapeRunLength(pattern, i + 1)
      continue
    }
    if (ch === '[') {
      // 整个字符类当一个单位跳过。`[^...]` 的 `^` 与 `\]` 的 `]` 都不算元字符。
      flush()
      i += 1
      if (pattern[i] === '^') i += 1
      while (i < pattern.length && pattern[i] !== ']') {
        i += pattern[i] === '\\' ? 1 : 0
        i += 1
      }
      continue
    }
    if (REGEX_META.has(ch)) {
      flush()
      continue
    }
    cur += ch
  }
  flush()
  // 先剔掉**数据里确实有**的那几段，再从剩下的里取最长的 ——
  // 否则 `v([A-Za-z0-9]+¡)` 会因为 `v` 与 `¡` 等长而挑中 `v`（它在数据里），
  // 白白放跑真正缺失的那个字面量。判据是「最长的**缺失**字面量」。
  //
  // 次序判据（长度 → 出现位置）是为了**可复算**：等长时若只靠 `sort` 的稳定性，
  // 换一个引擎就可能挑中另一个，而这条结论是要显示给用户的。判据只有一处。
  const missing = lits.filter((l) => !text.includes(l))
  if (!missing.length) return null
  let best = missing[0]
  for (const l of missing) {
    if (l.length > best.length) best = l
  }
  return best
}
