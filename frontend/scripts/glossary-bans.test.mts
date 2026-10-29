/**
 * 术语表禁令守卫：glossary.md「禁用译名」一节里列出的词，不得出现在
 * en locales 的**用户可见文案**里。
 *
 * 为什么需要：术语表此前只是文档。2026-10-29 对抗审计实测两条自创译名
 * （Match Rule / Public Viewer）在 locales 与手册里 0 处使用，却已经被
 * 抄进 apiDetail.ts / logs.ts 的注释去"指导"后来者 —— 一份没有守卫的
 * 规范，连自己定的规则都守不住，还会主动传播错误。
 * 另一条 datasource 一词拼写在错误文案里累积了 17 处，与 32 处正确拼写
 * 并存，用户看得出来（一个词 vs 两个词）。
 *
 * 机制：**禁令的单一真源是 glossary.md 的这一节**，本文件不手抄一份。
 * 之所以单独设一节而不是从「核心术语」表格里正则抽：那三处禁令的
 * markdown 写法各不相同，抽它就得再写一份解析器 —— 必然漂移
 * （见 glossary 里 enumerate 说明）。
 *
 * 扫描范围：只扫 en locales 的**消息值**（字符串字面量内部）。
 * 不扫 key 名（`datasourceEmpty` 这种键名带 datasource 是正确的，
 * 改了会让所有调用方瞬间失效 —— 我第一版正则就是把它当文案改了，
 * 回滚后才加这条判据）；不扫注释（注释引用禁令是为了解释，不是使用）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/glossary-bans.test.mts
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const root = fileURLToPath(new URL('../..', import.meta.url))
const glossary = readFileSync(join(root, 'docs/i18n/glossary.md'), 'utf8')

/* ---- 解析「禁用译名」一节的表格 ----
 *
 * ★ 一次解析，两个集合共用同一判据。
 *   我第二版把 bans 与 NOT_MECHANICAL 各写了一套正则，实测两套对同一条
 *   `datasource（一词）` 给出相反结论（bans 保留、NOT_MECHANICAL 也收录），
 *   于是"它确实未被扫描"的断言对一条**正在被扫描**的词通过 —— 假绿。
 *   根因：两个正则的捕获范围不同（一个匹配整格、一个匹配 term）。
 *   所以改成单次遍历，按同一个谓词分拣。
 *
 * ★ 谓词用 glossary 里的显式 `@conditional` 前缀，不靠中文猜。
 *   我先用"括号内是否含中文"当谓词，实测它把 `datasource（一词）`
 *   （括号里只是形态标注，禁令无条件）和 `endpoint（指「接口」时）`
 *   （括号里是条件说明）归成同一类，错杀前者 —— `一` 也是中文。
 *   语义区别是真实的（一个无条件、一个有条件），但静态上分不干净，
 *   所以要求 glossary 显式标记。 */
const banSection = glossary.split('## 禁用译名')[1]?.split('\n## ')[0] ?? ''
yes(banSection.length > 0, 'glossary 有「禁用译名」一节（读不到就整组失效，必须先红）')

/* ★ 只解析该节里**第一个**表格，遇到非表格行即停。
 *
 * 为什么必须有这条：我在 glossary 那节下面又写了「守卫覆盖面」表格
 * （3 列：面 / 状态）和几段说明。实测当前**没有**被误读成禁令 ——
 * 但那是因为覆盖面表恰好只有两列，而禁令表正则要求三列。
 * 这是运气，不是设计：谁把覆盖面表补成三列，`| datasource | … | … |`
 * 就会被当成一条禁令，接着「en 文案无禁用译名」对一条真文案报红，
 * 而这个红长得像"有人写了禁用词"，会把修的人引去改文案。
 * 所以解析范围收窄到第一个连续表格块。 */
const firstTable: string[] = []
for (const line of banSection.split('\n')) {
  if (!/^\s*\|/.test(line)) {
    if (firstTable.length > 0) break // 表格已开始，遇到非表格行即结束
    continue
  }
  firstTable.push(line)
}
yes(firstTable.length >= 3,
  `禁令表格读到了 ${firstTable.length} 行`,
  '少于 3 行（表头+分隔+至少一条禁令）说明表格被改坏或解析漂了')

interface Ban { term: string; fix: string }
const bans: Ban[] = []
const NOT_MECHANICAL: string[] = []
for (const line of firstTable) {
  const m = /^\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*([^|]+?)\s*\|/.exec(line)
  if (!m) continue
  const term = m[1].trim()
  // 跳过表头与分隔行
  if (term === '禁用译名' || /^-+$/.test(term)) continue
  if (term.startsWith('`@conditional`')) NOT_MECHANICAL.push(term.replace(/`@conditional`\s*/, ''))
  else bans.push({ term, fix: m[3].trim() })
}

/* ★ 有条件禁用的词：本守卫**故意**不扫，且必须显式登记。
 *
 * 我第一版把 glossary 的 5 行全扫了，实测带中文括号的 term 拼成正则后
 * 一条都匹配不到（中文括号不在 \b 边界上）—— 它既不误杀也完全不设防，
 * 是"看似在读表、实则空转"的判据。正确做法不是把它扫起来（endpoint
 * 在 mock endpoint / endpointUnavailable 里必须放行），而是承认它不可
 * 机械判定，单独登记，并**断言它确实没被扫**。
 *
 * 将来若有人给本表加一条带中文说明的禁令，这条断言会提醒他：
 * 那条不受本守卫保护，需要另想办法（或改成人能读懂的明确判据）。 */
yes(NOT_MECHANICAL.length > 0,
  `glossary 里有 ${NOT_MECHANICAL.length} 条**不可机械判定**的禁令，已排除出扫描：${NOT_MECHANICAL.join(' / ')}`,
  '0 条说明那节被改坏了，或 endpoint 那条被删 —— 那样"没扫 endpoint"就成了真遗漏')
for (const t of NOT_MECHANICAL) {
  yes(!bans.some((b) => b.term === t), `「${t}」确实未被本守卫扫描（有条件禁用）`)
}
yes(bans.length >= 4,
  `从 glossary 读到 ${bans.length} 条禁用译名`,
  '少于 4 条说明表格被改坏了，或本文件的解析与 glossary 漂了')

/* ---- 扫 en locales 的消息值 ---- */
const enDir = join(root, 'frontend/src/locales/en')
function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) walk(p, out)
    else if (name.endsWith('.ts')) out.push(p)
  }
  return out
}

/* 只取字符串字面量**内部**：把 `"…"` / `'…'` / `…` 的内容抠出来扫。
   这样 key 名（datasourceEmpty）与注释天然被排除，不需要额外判据 ——
   我第一版用"整行替换"就是把 key 名当文案改坏了，回滚后才改成这个口径。 */
const STRING_LITERAL_RE = /(["'])((?:(?!\1)[\s\S])*?)\1/g

const hits: string[] = []
for (const file of walk(enDir)) {
  const rel = file.replace(`${root}/`, '')
  const src = readFileSync(file, 'utf8')
  // 去掉行注释与块注释，避免"注释引用禁令去解释"被当成使用
  const noComments = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1')
  for (const m of noComments.matchAll(STRING_LITERAL_RE)) {
    const body = m[2]
    for (const b of bans) {
      // 词形：禁用词本身 + 复数（datasource → datasources）
      const re = new RegExp(`\\b${b.term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}s?\\b`, 'i')
      if (re.test(body)) hits.push(`${rel}: ${JSON.stringify(body.slice(0, 90))} → 应用 ${b.fix}`)
    }
  }
}
yes(hits.length === 0,
  `en 文案无禁用译名（${hits.length} 处）`,
  hits.slice(0, 10).join('\n    '))

/* 自证：这一组不是恒真的。glossary 被掏空 / 表格解析坏掉时上面已经红，
   这里再钉一条"禁令表真的读到了 4 条具体词"—— 防止将来有人删空表格
   而守卫因为"0 处命中"而全绿。 */
const terms = bans.map((b) => b.term)
yes(terms.includes('Folder') && terms.includes('Match Rule') && terms.includes('Public Viewer') && terms.includes('datasource'),
  `禁令表内容未变（读到：${terms.join(' / ')}）`,
  `当前只读到：${terms.join(' / ')} —— 少一条就说明 glossary 被改坏或本文件解析漂了`)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
