/**
 * 全局搜索（`GlobalSearch.vue`）的 i18n 消费守卫。
 *
 * ## 为什么需要
 * 这是**全站常驻**控件：左侧 rail 品牌下方，每个页面都在。2026-10-30 审计时
 * 它 9 处中文全部裸写 —— 占位符、四组分组标题、空态、模板兜底副标题，
 * 还有一条最容易漏的 **`aria-label` 模板字符串**（`搜索结果，${n} 条`）：
 * 不进视觉回归、不影响布局，只有读屏用户会遇到。
 *
 * ## 为什么棘轮不够
 * `no-hardcoded-cjk.test.mts` 只能保证「没有中文写回来」。有人重构时把
 * `{{ t('shell.search.groupLogs') }}` 换成写死的 `Call Logs`，棘轮**照样绿**
 * （英文不是中文）—— 而中文界面会开始出现英文。所以这里钉两层：
 *   1. 源码：8 个键逐个以 `t('shell.search.X'` 出现，且不带静态文案残形；
 *   2. 渲染：用真实 i18n 实例逐键渲染，中英各钉逐字期望值。
 *
 * 第 2 层为什么钉**逐字**而不只是「非中文」：非中文太松 —— `groupLogs`
 * 渲染成 "Logs" 也能过，但那与侧栏 `nav.logs` 的 "Call Logs" 不是一个词，
 * 同一个概念在界面上两种叫法。逐字钉住，改文案的人必须两边一起改。
 *
 * 键是否存在由 `i18n-key-usage.test.mts` 保证（它扫全部字面量）；
 * 键在两侧是否对齐由 `locales-parity.test.mts` 保证。本文件只管**接线**。
 *
 * 跑法：node --experimental-strip-types scripts/global-search-i18n.test.mts
 */
import { readFileSync } from 'node:fs'
import { i18n } from '../src/locales/index.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const FILE = 'src/components/GlobalSearch.vue'
const src = readFileSync(new URL(`../${FILE}`, import.meta.url), 'utf8')

/* ---------- 1) 源码层：接线 ---------- */

yes(/import \{[^}]*\buseI18n\b[^}]*\} from 'vue-i18n'/.test(src),
  `${FILE} 引入了 useI18n`)
yes(/const \{ t \} = useI18n\(\)/.test(src),
  `${FILE} 解构出 t()`, '没解构 t 的话模板里 t 未定义，运行时整片空白')

/** 8 个消费点。`where` 是给人看的落点描述，不参与判据。 */
const WIRED: [key: string, where: string][] = [
  ['placeholder', 'el-input 占位符'],
  ['ariaResults', 'listbox 的 aria-label（读屏唯一入口）'],
  ['empty', '无匹配结果'],
  ['groupProjects', '分组标题：项目'],
  ['groupApis', '分组标题：接口'],
  ['groupExamples', '分组标题：模板'],
  ['groupLogs', '分组标题：日志'],
  ['templateFallback', '模板行的项目名兜底'],
]
const missing = WIRED.filter(([key]) => !src.includes(`t('shell.search.${key}'`))
  .map(([key, where]) => `shell.search.${key}（${where}）`)
yes(missing.length === 0,
  `8 个消费点都走 t('shell.search.*')（缺 ${missing.length} 个）`,
  missing.join('\n    '))

/* ★ 带参键必须在**调用点**传参（2026-10-30 变异验证抓到 M4 假绿）。
 *
 * 上面「8 个消费点都走 t(...)」只匹配 `t('shell.search.ariaResults'` 这个前缀，
 * 把调用改成 `t('shell.search.ariaResults')`（漏掉 `{ n }`）**照样命中**；
 * 下面渲染层的 `PARAMS` 又是测试自己传的，与调用点无关 —— 于是漏传参数时
 * 全守卫绿，界面上却渲染出字面量 `3 条` → `{n} 条`。
 *
 * 判据：含该键的那一行里必须出现 `{ 参数名：`（允许空格）。
 */
const PARAM_CALLS: [key: string, param: string][] = [
  ['ariaResults', 'n'],
  ['templateFallback', 'id'],
]
const paramMissed: string[] = []
for (const [key, param] of PARAM_CALLS) {
  const lines = src.split('\n')
    .map((line, i) => [line, i + 1] as const)
    .filter(([line]) => line.includes(`t('shell.search.${key}'`))
  if (lines.length === 0) {
    paramMissed.push(`${key}: 找不到调用点`)
    continue
  }
  for (const [line, n] of lines) {
    if (!new RegExp(`\\{\\s*${param}\\s*:`).test(line)) {
      paramMissed.push(`${FILE}:${n} ${key} 漏传 {${param}} → ${line.trim()}`)
    }
  }
}
yes(paramMissed.length === 0,
  `带参键在调用点都传了参数（${paramMissed.length} 处漏传）`,
  paramMissed.join('\n    '))

/* 静态绑定残形：`:placeholder="t(...)"` 一旦被改回 `placeholder="⋯"`，
   中文界面修好了但英文界面会显示中文静态值，且棘轮只在静态值含中文时才红。
   这里反向钉「不许有静态 placeholder」与「不许有反引号直拼的 aria-label」。 */
const staticPlaceholder = src.split('\n')
  .map((line, i) => [line, i + 1] as const)
  .filter(([line]) => /^\s*placeholder="/.test(line))
yes(staticPlaceholder.length === 0,
  'placeholder 没有退化成静态绑定',
  staticPlaceholder.map(([l, n]) => `${FILE}:${n} ${l.trim()}`).join('\n    '))

const rawAriaLabel = src.split('\n')
  .map((line, i) => [line, i + 1] as const)
  .filter(([line]) => /:aria-label="`/.test(line))
yes(rawAriaLabel.length === 0,
  'aria-label 不再用模板字符串直拼中文',
  rawAriaLabel.map(([l, n]) => `${FILE}:${n} ${l.trim()}`).join('\n    '))

/* ---------- 2) 渲染层：逐字钉中英 ---------- */

const EXPECT: Record<string, { zh: string; en: string }> = {
  placeholder: { zh: '搜索项目 / 接口 / 模板…', en: 'Search projects / APIs / templates…' },
  empty: { zh: '无匹配结果', en: 'No matches' },
  groupProjects: { zh: '项目', en: 'Projects' },
  groupApis: { zh: '接口', en: 'APIs' },
  groupExamples: { zh: '模板', en: 'Templates' },
  groupLogs: { zh: '日志', en: 'Call Logs' },
  templateFallback: { zh: '模板 #7', en: 'Template #7' },
}

const prev = i18n.global.locale.value
for (const loc of ['zh-CN', 'en'] as const) {
  i18n.global.locale.value = loc as typeof prev
  const wrong: string[] = []
  for (const [key, want] of Object.entries(EXPECT)) {
    const got = i18n.global.t(`shell.search.${key}`, { id: 7 })
    const expect = want[loc === 'zh-CN' ? 'zh' : 'en']
    if (got !== expect) wrong.push(`${key}: 期望 ${JSON.stringify(expect)} 实得 ${JSON.stringify(got)}`)
    if (loc === 'en' && /[一-鿿]/.test(got)) wrong.push(`${key}: 英文界面渲染出中文 ${JSON.stringify(got)}`)
  }
  yes(wrong.length === 0, `${loc} 下 7 条逐字匹配且无中文泄漏（${wrong.length} 条不符）`,
    wrong.join('\n    '))
}
i18n.global.locale.value = prev

/* `ariaResults` 是**唯一带复数**的一条：单数说 "1 items" 是英文界面最显眼的
   破绽，而它又只出现在读屏输出里，肉眼验收永远看不到。所以按 n 逐档钉死。
   ⚠️ 判据必须真跑一遍 vue-i18n 的选档（不是看源码里有没有 `|`）：`|` 的选档
   由 `{n}` 驱动，写错占位符名会退化成永远取第一档。 */
const ARIA_EXPECT: Array<[n: number, zh: string, en: string]> = [
  [1, '搜索结果，1 条', 'Search results: 1 item'],
  [3, '搜索结果，3 条', 'Search results: 3 items'],
]
const ariaWrong: string[] = []
for (const [n, zh, en] of ARIA_EXPECT) {
  i18n.global.locale.value = 'zh-CN' as typeof prev
  const gz = i18n.global.t('shell.search.ariaResults', { n })
  i18n.global.locale.value = 'en' as typeof prev
  const ge = i18n.global.t('shell.search.ariaResults', { n })
  if (gz !== zh) ariaWrong.push(`zh n=${n}: 期望 ${JSON.stringify(zh)} 实得 ${JSON.stringify(gz)}`)
  if (ge !== en) ariaWrong.push(`en n=${n}: 期望 ${JSON.stringify(en)} 实得 ${JSON.stringify(ge)}`)
  if (/[一-鿿]/.test(ge)) ariaWrong.push(`en n=${n}: 渲染出中文 ${JSON.stringify(ge)}`)
}
i18n.global.locale.value = prev
yes(ariaWrong.length === 0,
  `ariaResults 单复数两档都正确（${ariaWrong.length} 条不符）`, ariaWrong.join('\n    '))

/* 参数真的被吃掉：`ariaResults` 漏传 `{n}` 时渲染结果里没有数字，
   上面的断言已经会红 —— 这条单独留着，是为了让失败信息直接指向
   「参数没传」而不是「文案不一样」。 */
i18n.global.locale.value = 'en' as typeof prev
const withCount = i18n.global.t('shell.search.ariaResults', { n: 42 })
i18n.global.locale.value = prev
yes(withCount.includes('42'),
  'ariaResults 的 {n} 真被插值（结果条数没有丢）', `实得 ${JSON.stringify(withCount)}`)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
