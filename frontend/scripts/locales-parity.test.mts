/**
 * Locale parity guard — 中英目录必须 100% 对齐。
 *
 * 检查什么（设计 §10）：
 *   1. 扁平化后的 key 集合完全相等（缺键 / 多键都红）；
 *   2. 同一个 key 的叶子类型一致（对象 vs 字符串错位）；
 *   3. `{param}` 参数集合一致（英文漏参数会在运行时显示 `{n}` 原文）；
 *   4. 空文案；
 *   5. key 命名规范（domain.section.element，小驼峰）与 key 里不得含中文；
 *   6. 英文值里不得残留中文（语言自称 `中文` 是唯一例外）。
 *   7. 每条消息都能被 vue-i18n 编译（`@` / `{` / `|` 未转义、HTML 实体、
 *      不平衡花括号都只在该语言真的渲染到它时才抛 —— 必须提前炸出来）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/locales-parity.test.mts
 */
import zhCN from '../src/locales/zh-CN.ts'
import en from '../src/locales/en.ts'
import { i18n } from '../src/locales/index.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) {
    pass += 1
    console.log(`✓ ${label}`)
  } else {
    fails += 1
    console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`)
  }
}

type Leaf = string
const KEY_RE = /^[a-z][a-zA-Z0-9]*(\.[a-z][a-zA-Z0-9_]*)+$/
const PARAM_RE = /\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g
const CJK_RE = /[㐀-䶿一-鿿豈-﫿]/

const arrayValues: string[] = []
/* 数组**不许出现在目录里**：vue-i18n 的消息必须是 `key → string`。
   原先这里对数组走 else 分支的 String(v)，实测产出
     ['<x>','plain',42,,,{}] → "<x>,plain,42,,,[object Object]"
   即数组被悄悄拼成逗号串、对象元素变成 [object Object] ——
   这是未定义行为：谁加一个数组值，please / HTML 两个守卫都对它半失明
   （[object Object] 里什么关键词都没有），而 parity 断言还会因为它
   "是个字符串"而放行。2026-10-29 对抗审计 P1-2 实测确认，
   当时全仓 0 个数组值，所以没有实际影响，但不能留着这个陷阱。 */
function flatten(obj: Record<string, unknown>, prefix = '', out = new Map<string, Leaf>()) {
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k
    if (Array.isArray(v)) {
      arrayValues.push(key)
      continue
    }
    if (v && typeof v === 'object') {
      flatten(v as Record<string, unknown>, key, out)
    } else {
      out.set(key, String(v))
    }
  }
  return out
}

const zh = flatten(zhCN as unknown as Record<string, unknown>)
const enFlat = flatten(en as unknown as Record<string, unknown>)

console.log(`\n== 目录规模 ==\nzh-CN ${zh.size} 条 / en ${enFlat.size} 条`)

const zhKeys = [...zh.keys()].sort()
const enKeys = [...enFlat.keys()].sort()

const missingEn = zhKeys.filter((k) => !enFlat.has(k))
const extraEn = enKeys.filter((k) => !zh.has(k))
yes(missingEn.length === 0, `英文不缺键（${missingEn.length} 缺失）`, missingEn.slice(0, 10).join(', '))
yes(extraEn.length === 0, `英文不多键（${extraEn.length} 多余）`, extraEn.slice(0, 10).join(', '))

const badKeyNames = zhKeys.filter((k) => !KEY_RE.test(k))
yes(badKeyNames.length === 0, `key 命名规范（${badKeyNames.length} 违规）`, badKeyNames.slice(0, 10).join(', '))

const cjkInKey = zhKeys.filter((k) => CJK_RE.test(k))
yes(cjkInKey.length === 0, `key 里不含中文（${cjkInKey.length} 条）`, cjkInKey.slice(0, 10).join(', '))

const emptyZh = zhKeys.filter((k) => zh.get(k) === '')
const emptyEn = enKeys.filter((k) => enFlat.get(k) === '')
yes(emptyZh.length === 0, `中文无空文案（${emptyZh.length} 条）`, emptyZh.join(', '))
yes(emptyEn.length === 0, `英文无空文案（${emptyEn.length} 条）`, emptyEn.join(', '))

/* 数组值：flatten 现在显式跳过并记名（原先 String() 成逗号串，
   见 flatten 上方注释）。这里必须真的断言，否则收集了不用 = 没收集。 */
yes(arrayValues.length === 0, `目录无数组值（${arrayValues.length} 条，vue-i18n 消息须为字符串）`,
  arrayValues.slice(0, 10).join(', '))

const paramMismatch: string[] = []
for (const key of zhKeys) {
  if (!enFlat.has(key)) continue
  const zp = new Set([...zh.get(key)!.matchAll(PARAM_RE)].map((m) => m[1]))
  // 双语参数：英文可用 {pN_en} 消费中文的 {pN}（后端同时下发中英标签）。
  // 归一化后再比，保证「英文没有凭空多出一个槽位」。
  const ep = new Set(
    [...enFlat.get(key)!.matchAll(PARAM_RE)]
      .map((m) => (m[1].endsWith('_en') ? m[1].slice(0, -3) : m[1])),
  )
  const same = zp.size === ep.size && [...zp].every((p) => ep.has(p))
  if (!same) {
    paramMismatch.push(`${key}: zh{${[...zp]}} en{${[...ep]}}`)
  }
}
yes(paramMismatch.length === 0, `参数名两侧一致（${paramMismatch.length} 条不一致）`, paramMismatch.slice(0, 10).join('\n    '))

/* 英文值里残留中文：语言自称允许（切换器上必须写“中文”，否则英文用户找不到它）；
   语言选择器的示例也允许（用户要按中文名搜索语言，例子必须真的可输入）。 */
const EN_CJK_ALLOW = new Set(['中文'])
const EN_CJK_KEY_ALLOW = new Set(['projects.settings.localeHint'])
const enCjk = enKeys.filter((k) => {
  const v = enFlat.get(k) || ''
  return CJK_RE.test(v) && !EN_CJK_ALLOW.has(v) && !EN_CJK_KEY_ALLOW.has(k)
})
yes(enCjk.length === 0, `英文目录无残留中文（${enCjk.length} 条）`,
  enCjk.slice(0, 10).map((k) => `${k} = ${enFlat.get(k)}`).join('\n    '))

/* 复数语法：英文含 `|` 的 key，中文也应只有一档（不需要 `|`）；
   英文有 `|` 时至少两档，避免 `{n} item |` 这种尾巴空的写法。 */
const badPlural = enKeys.filter((k) => {
  const v = enFlat.get(k) || ''
  return v.includes('|') && v.split('|').some((s) => s.trim() === '')
})
yes(badPlural.length === 0, `英文复数无空档（${badPlural.length} 条）`, badPlural.join(', '))

/* ★ 管道不得静默吃掉内容（2026-10-29 对抗审计 P0-6）。
 *
 * `|` 在 vue-i18n 里是**复数分隔符**：`t()` 会按 n 选一档，另一档整段消失。
 * 所以一条**不是复数**的文案误用了 ASCII `|`，用户就永远看不到后半句。
 *
 * 实测事故：`bankOp.globalLeadWithApi`
 *   en: 'Unchecked = … (persisted immediately) | Checked = write project-level'
 *   zh: '不勾 = …（立即落库）｜勾 = 写项目级'    ← 全角｜，普通字符
 * 中文侧完整、英文侧只剩前半句。用户在英文界面**永远不知道勾选会写项目级**。
 * 而上面的 badPlural 只查"有没有空档"，两档都非空时它全绿。
 *
 * 判据怎么区分"正当复数"与"误用管道"：
 * **正当复数必须有 `{n}`（或其它数字占位符）**，因为它就是按 n 选档的；
 * 一条文案里连数字占位符都没有，pipe 却按 n 选档 —— 用户看到哪一档
 * 完全取决于调用方碰巧传了什么，这是纯粹的缺陷。
 *
 * ⚠️ 第一版我写的是"两档去掉 {占位符} 后同形才算正当复数，否则要求两档都能
 *   被渲染出来"。变异验证时它**全绿**（假绿）：因为 n=1 渲染第一档、
 *   n=2 渲染第二档，两档确实"都能被渲染出来"—— 但用户看到的永远只有一档，
 *   而且取决于一个这条文案压根不关心的 n。判据必须问"这条文案该不该有管道"，
 *   不是"管道渲染出来的结果能不能凑齐"。
 */
const pipeEatsContent: string[] = []
i18n.global.locale.value = 'en'
for (const k of enKeys) {
  const v = enFlat.get(k) || ''
  if (!v.includes('|')) continue
  const parts = v.split('|').map((s) => s.trim())
  if (parts.some((p) => p === '')) continue // 空档由上面的 badPlural 负责
  // 没有数字占位符 → 这条文案不该有管道，用户会按调用方的 n 随机看到一档
  if (!/\{\s*n\s*\}|\{\s*count\s*\}|\{\s*num\s*\}/.test(v)) {
    pipeEatsContent.push(`${k} 文案里没有数字占位符却用了复数管道：${v}`)
    continue
  }
  // 有数字占位符，但两档**完全相同** = 管道空转（复制模板忘改）
  if (parts.length === 2 && parts[0] === parts[1]) {
    pipeEatsContent.push(`${k} 两档完全相同，管道空转：${v}`)
  }
}
yes(pipeEatsContent.length === 0,
  `英文管道不吞内容（${pipeEatsContent.length} 条）`,
  pipeEatsContent.slice(0, 10).join('\n    '))

/* ★ 句子级参数的拼接处要有分隔符（2026-10-29 对抗审计 P1-1）。
 *
 * 模板里写 `{dirHint}Every…`，而 dirHint 的值是**一整句**（以句号结尾），
 * 渲染出来就是 "…deleted as well.Every deletion…" —— 两句英文黏连。
 * 中文侧不暴露是因为中文标点自带视觉分隔；英文句号没有。
 *
 * ⚠️ 判据怎么写很重要，我写错三次（前两次记在这里，避免再踩）：
 * 1. 用"本条文案自身"当参数值 → 模板里的 `{n}` 不会被二次解析，渲染结果留着
 *    字面 `{dirHint}`，制造假形态，真正要查的黏连被淹没。变异验证全绿（假绿）。
 * 2. 布尔条件写成 `A.test(x) === false && B.test(x)`，而 A 为真时 B 必为真
 *    —— 永假。
 * 3. 给**所有**参数塞"以句号结尾的探针句"再查黏连 → 命中 21 条，逐条看过
 *    全是误报（`{p1}MB` / `{p1}s` / `:request.{p1}` 的参数真实值是数字或
 *    字段名，永远不会是句子）。静态上无法知道一个参数会拿到什么值，
 *    所以"全都当句子"必然滥杀。
 *
 * 最终口径：只对**句子级参数**生效 —— 参数名本身就是"这里会放一整句话"的
 * 约定（hint / detail / message / reason / desc / summary / note）。
 * 这些参数的模板里 `}` 后必须跟空格或句末标点，不能紧跟字母。
 */
const SENTENCE_PARAM_RE = /^(?:.*)(?:hint|detail|message|reason|desc|summary|note)$/i
const gluedParams: string[] = []
for (const k of enKeys) {
  const v = enFlat.get(k) || ''
  // `}` 后紧跟**字母或数字**才算缺分隔符。`)` / `,` / `.` / `:` 是正当的
  // （`…({reason})` 这种括号闭合；实测 4 处命中全是它，第一版滥杀了）。
  for (const m of v.matchAll(/\{([a-zA-Z_][a-zA-Z0-9_]*)\}([A-Za-z0-9])/g)) {
    const [, name, next] = m
    if (!SENTENCE_PARAM_RE.test(name)) continue
    gluedParams.push(`${k} 的 {${name}} 后紧跟 ${JSON.stringify(next)}（句子级参数后要留分隔符）`)
  }
}
yes(gluedParams.length === 0,
  `句子级参数拼接处有分隔符（${gluedParams.length} 处缺失）`,
  gluedParams.slice(0, 10).join('\n    '))

/* ★ 目录里不得有裸尖括号标签（2026-10-29 对抗审计 P1-3/P1-4）。
 *
 * vue-i18n 会把消息里的 `<xxx>` 当 HTML 标签：控制台刷
 * `[intlify] Detected HTML in '…' message`，且 dangerouslyUseHTMLString 开着时
 * 真会注入。实测修复前全仓 2 条：
 *   en/errors.ts  badScheme  "…the form 'Bearer <token>'"
 *   en/assets.ts  refHint    "…(asset:<resource ID>)…"
 * 同文件的 httpHeadersNotObject 早已用 `{'{'}` 转义，说明范式一直有，
 * 只是没人守 —— 告警只打 console，没有任何断言看它。
 *
 * ★ 判据已从「自己写正则」改成「接住 intlify 自己的告警」（见下方编译循环）。
 *   第一版我写了 `HTML_TAG_RE = /<[a-zA-Z][a-zA-Z0-9_-]*(?:\s[^<>]*)?>/`，
 *   2026-10-29 对抗审计实测它**漏 4 种 intlify 真会告警的形态**：
 *     闭标签 `</div>` / 自闭合 `<br/>` / 数字标签名 `<123>` / 标签名带空格 `< x >`
 *   （用仓库真实安装的 vue-i18n 11.4.16 逐形态编译验证，5 种告警里我只抓到 1 种）
 *   这正是「手写第二份解析器必然漂移」—— 判据的权威在 intlify 的编译器里，
 *   抄一份正则只会得到一份更窄的近似。所以改为在已有的编译循环里挂
 *   console.warn，让 intlify 自己说哪条消息是 HTML。
 */

/* ★ 英文文案不得用 "Please"（设计 §9 明文，2026-10-29 补守卫）。
 *
 * §9 原话：「英文用祈使句、sentence case（按钮 Save、Cancel），不用 "Please"；
 * 错误文案先说什么失败，再说怎么办」。
 *
 * 为什么值得一条断言：这条规则**从来没有任何守卫**。实测修完全仓 7 处
 * （common/errors×3/workbench/shell/aiAssistant），说明它可以无声累积。
 * 中文侧对应文案全部用「请」，所以这不是"英文自作主张加敬语"，而是
 * 中英语气本来就该有差别 —— 中文的「请」保留，英文走祈使句。
 *
 * 只查英文侧：中文「请」是 §9 明确要保留的工程化语气。
 * 词边界 + 大小写不敏感：Please / PLEASE / please 都算。
 */
const pleaseHits = enKeys.filter((k) => /\bplease\b/i.test(enFlat.get(k) || ''))
yes(pleaseHits.length === 0,
  `英文文案不用 Please（${pleaseHits.length} 处）`,
  pleaseHits.slice(0, 10).map((k) => `${k} = ${enFlat.get(k)}`).join('\n    '))

/* ★ 所有格撇号用弯引号 ’，代码字面量保持直引号 '（2026-10-29 P2-6）。
 *
 * 实测修前：文案内部 125 个直撇号 / 26 个弯撇号，同一语义两种写法
 * （`rule's` vs `API’s`）。用户看不出来，但英文文案里直撇号是打字机
 * 残留，正式排版用 U+2019。
 *
 * ⚠️ 不能一刀切全改：**代码字面量必须保持直引号**，改弯会让用户复制
 * 出错。实测分布：125 个里 60 个是代码字面量（前邻 `=` `(` `{` `[` `,` `:`），
 * 20 个是可机械判定的所有格，剩下的是引号对（如 'Bearer <token>'）。
 * 所以判据只认**所有格**这一形：
 *   撇号前邻 字母 / `}` / `]`，且紧跟 `s` 再接非标识符
 * 这个形状在文案里不可能是代码字面量 —— 代码里不会出现 `xxx's`。
 *
 * 只查英文侧：中文没有撇号问题。
 */
const POSSESSIVE_RE = /(?<=[A-Za-z}\]])'(?=s(?![A-Za-z0-9_]))/
const straightApostrophe = enKeys.filter((k) => POSSESSIVE_RE.test(enFlat.get(k) || ''))
yes(straightApostrophe.length === 0,
  `所有格撇号用弯引号（${straightApostrophe.length} 处残留直撇号）`,
  straightApostrophe.slice(0, 10).map((k) => `${k} = ${enFlat.get(k)}`).join('\n    '))

/* 每条消息都要真的编译一次。vue-i18n 的编译是**惰性**的：加载目录不编译，
   直到某个用户在页面上真的看到那句话才编译并抛错（2026-10 实际踩过两次：
   `&quot;name&quot;` 被当成占位符、`{'@'}id` 引号未转义把整条字符串截断）。
   所以这里按语言逐条 t() 一遍，把「运行时才炸」提前成「测试就红」。

   ★ 同一个循环同时接住 intlify 的 HTML 告警（见上方关于判据为何不用
     自己写正则的说明）：编译期间 console.warn 一律收进 rawHtmlWarn。
     这是 intlify 自己的口径，我抄正则只会得到更窄的近似。 */
const compileErrors: string[] = []
const rawHtmlWarn: string[] = []
const realWarn = console.warn
console.warn = (...args: unknown[]) => {
  const text = args.map((a) => (typeof a === 'string' ? a : String(a))).join(' ')
  if (/Detected HTML/.test(text)) rawHtmlWarn.push(text)
}
for (const [loc, flat] of [['zh-CN', zh], ['en', enFlat]] as const) {
  i18n.global.locale.value = loc
  for (const key of flat.keys()) {
    try {
      i18n.global.t(key)
    } catch (e) {
      compileErrors.push(`${loc} ${key}: ${(e as Error).message}`)
    }
  }
}
console.warn = realWarn
yes(compileErrors.length === 0, `每条消息都能编译（${compileErrors.length} 条失败）`,
  compileErrors.slice(0, 10).join('\n    '))

/* ★ 目录无裸 HTML 标签：判据是 intlify 自己的告警（第一版的自写正则漏 4 种
 *   形态，已废）。intlify 的告警文本形如
 *   `[intlify] Detected HTML in '<消息内容>' message. Recommend not using…`
 *   直接把它打出来，人就能看出是哪条 key。 */
yes(rawHtmlWarn.length === 0,
  `目录无裸 HTML 标签（intlify 告警 ${rawHtmlWarn.length} 条）`,
  rawHtmlWarn.slice(0, 10).map((w) => w.replace(/\s+/g, ' ').slice(0, 160)).join('\n    '))

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
