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

import ts from 'typescript'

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

/* ★ 钉住表头三列的字面值（2026-10-29 第三轮审计 P3-2 残余）。
 *
 * 只锁列数不够：把表头改成 `| 禁用译名 | 正确译名 | 原因 |`（仍是 3 列），
 * 列数断言全绿，但第 3 组从此吃到「原因」列 —— bans 里每条禁令的 fix
 * 变成一句中文解释，而守卫一切照旧绿。实测过：列序打乱后
 * 「受扫描（4）」的名单看着完全正常，骗过去。
 * 所以表头必须逐字钉死：列序漂移直接红，不靠人发现。 */
const HEADER = ['禁用译名', '原因', '正确译名']
const headerCells = (firstTable[0] ?? '').split('|').map((c) => c.trim()).slice(1, -1)
yes(headerCells.length === HEADER.length && HEADER.every((h, i) => headerCells[i] === h),
  `表头三列顺序未变（${headerCells.join(' / ')}）`,
  `期望 [${HEADER.join(' | ')}]，实测 [${headerCells.join(' | ')}]\n`
  + '    列序决定第 3 组是什么：它必须是"正确译名"，否则禁令报错时给人的修法是错的')

interface Ban { term: string; fix: string }
const bans: Ban[] = []
const NOT_MECHANICAL: string[] = []
/* ★ 按 `|` 分割并锁列数 = 3（2026-10-29 第三轮审计 P3-2 残余）。
 *
 * 原正则 `/^\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*([^|]+?)\s*\|/` 是
 * **贪婪列位假设**：加一列（`| 禁用译名 | 备注 | 原因 | 正确译名 |`）时，
 * 第 3 组会吃到「原因」列当 fix，bans 数量不变、守卫 7/7 全绿 ——
 * 列序漂移被无声吸收，而 fix 是报错时给人看的"该改成什么"。
 * 审计在 HEAD 版实测这条仍然静默（06236d2 只收窄了行范围，没管列语义）。
 *
 * 改成按 `|` split，非 3 列直接红：列数/列序错了要让人看见，
 * 而不是让它悄悄改变"这条禁令该改成什么"。 */
for (const line of firstTable) {
  const cells = line.split('|').map((c) => c.trim())
  if (cells.length < 2) continue
  const inner = cells.slice(1, cells.length - 1)
  // ★ 列数检查必须在"跳过表头/分隔行"**之前**：我第一版放在后面，
  //   于是加一列只改了表头与分隔行、数据行仍 3 列时，表头和分隔行
  //   被 term==='禁用译名' / /^-+$/ 跳过，断言一次都没跑，守卫全绿 ——
  //   变异验证当场抓到这个假绿（实测 2 例都绿）。现在先查列数再分类。
  yes(inner.length === 3,
    `表格列数正确（3 列）：${(inner[0] ?? '').slice(0, 24)}`,
    `实测 ${inner.length} 列：[${inner.join(' | ')}]\n    加列/改列序会让第 3 列被当成"正确译名"，`
    + `于是禁令报错时给人的修法是错的。要么保持 3 列，要么同步改本文件的解析。`)
  if (inner.length !== 3) continue
  const term = inner[0]
  if (term === '禁用译名' || /^-+$/.test(term)) continue
  const [, , fix] = inner
  if (term.startsWith('`@conditional`')) NOT_MECHANICAL.push(term.replace(/`@conditional`\s*/, ''))
  else bans.push({ term, fix })
}

/* ★ 两侧名单同时显式列出（2026-10-29 第三轮审计 P2-1）。
 *
 * `@conditional` 前缀是**人工标记**，于是有一个单向失效：有人给一条
 * 无条件禁令错加了前缀，它就静默退出扫描，而守卫一切照旧绿。
 * 审计实测过：把 `| Public Viewer |` 改成 `| \`@conditional\` Public Viewer |`
 * 并补一条无害禁令让计数仍 ≥4，守卫输出
 *   ✓ 「Public Viewer」确实未被本守卫扫描（有条件禁用）   ← 为错误排除背书
 * 唯一兜底是下方硬编码的 terms.includes('Public Viewer')，那不是机制。
 *
 * 修法不是"更小心地加前缀"（那还是靠人），而是把**两个名单都打出来**：
 * 谁在被扫、谁没被扫，每条断言都指名。这样错标的结果是"名单里少了一个
 * 词"，看得见；而不是"静默少扫一个词"。配合下面的数量锁，删/加都会红。 */
console.log(`\n== 禁令分拣 ==\n受扫描（${bans.length}）：${bans.map((b) => b.term).join(' / ')}`
  + `\n不扫描（${NOT_MECHANICAL.length}）：${NOT_MECHANICAL.join(' / ')}`)

/* 数量锁：不扫描的必须**恰好 1 条**（endpoint）。写成 `> 0` 的话，
   有人错标一条无条件禁令进来，计数从 1 变 2 也照样绿 —— 那正是
   P2-1 的静默失效。锁成精确值，多一条就红。 */
yes(NOT_MECHANICAL.length === 1 && NOT_MECHANICAL[0] === 'endpoint',
  `不可机械判定的恰好是 endpoint 一条（实测 ${NOT_MECHANICAL.length} 条：${NOT_MECHANICAL.join(' / ')}）`,
  NOT_MECHANICAL.length !== 1
    ? `多出来的是谁？若你新加了有条件禁令，请同步这里与下方 terms 锁；`
      + `若是把无条件禁令错标成 @conditional，那就是 P2-1 的静默失效`
    : `不扫描的应该是 endpoint，实测是 ${NOT_MECHANICAL[0]}`)
for (const t of NOT_MECHANICAL) {
  yes(!bans.some((b) => b.term === t), `「${t}」确实未被本守卫扫描（有条件禁用）`)
}
yes(bans.length >= 4,
  `从 glossary 读到 ${bans.length} 条禁用译名`,
  '少于 4 条说明表格被改坏了，或本文件的解析与 glossary 漂了')

/* ---- 扫 en locales 的消息值 ----
 *
 * ★ 字面量切分用 TypeScript 官方 scanner，不自己写正则（2026-10-29 第三轮审计 P1-1/P1-2）。
 *
 * 我原来写的是 `STRING_LITERAL_RE = /(["'])((?:(?!\1)[\s\S])*?)\1/g`，审计实测两个洞：
 *
 *  P1-1 转义引号把它切成错段。`"He said \"Match Rule\" in the Folder"`
 *       切出 `He said \` 与 ` in the Folder` 两段 —— **`Match Rule` 整段丢失**。
 *       这不是理论风险：全仓 6 个 locale 文件共 10 处含 `\"`，
 *       `errors.ts:374` 的 `if_literal_value` 是 200+ 字符长文案，尾部整段被丢。
 *
 *  P1-2 反引号模板字符串完全不在字符类里，一个都不进扫描。
 *       当前 locales 里 0 处反引号定值，但同仓库 `src/utils/tplCompletion.ts`
 *       已有 `key: \`...\`` 写法，这个形态不是不可能出现在 locale 值上 ——
 *       而它一旦出现就是**静默零覆盖**，没有任何断言会提醒。
 *
 * 两个洞同源：**手写第二份词法器**。判据的权威在 TS 的词法里，抄一份正则
 * 只会得到一份更窄的近似。所以这里直接调 typescript 的 scanner：
 * `\"` 转义、反引号、注释边界全部由官方解析器判定，我不再猜。
 * （仓库已装 typescript 5.9.3，`tsconfig` 的依赖，不新增运行时负担。）
 *
 * 附带收益：`.vue` 也能直接喂给它 —— scanner 只把 `<script>` 块里的字符串
 * 当字面量，模板里的英文不在 AST 中，天然不扫（实测确认）。
 * 那部分归 visible-cjk-scope 管，两边不重叠。 */
const enDir = join(root, 'frontend/src/locales/en')
function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) walk(p, out)
    else if (/\.(ts|tsx|mts|cts|js|mjs|jsx|vue)$/.test(name)) out.push(p)
  }
  return out
}

/** 用 TS scanner 取出源码里所有字符串/模板字面量的**值**（不含引号本身）。
 *  key 名（`datasourceEmpty:`）与注释天然不在其中 —— 这是"只扫值不改键"
 *  的作用域保证，不靠细心。 */
function stringLiterals(code: string): string[] {
  const sf = ts.createSourceFile('probe.ts', code, ts.ScriptTarget.Latest, true)
  const out: string[] = []
  const visit = (n: ts.Node): void => {
    if (ts.isStringLiteralLike(n)) out.push(n.text)
    ts.forEachChild(n, visit)
  }
  visit(sf)
  return out
}

/* 自证：scanner 真的把三种引号都切对了。这条不是装饰 —— 它钉住
   P1-1/P1-2 两个洞不再回来：谁把 stringLiterals 换回手写正则，
   转义那条会立刻红。 */
const SCANNER_SELFTEST = stringLiterals(
  'a: "He said \\"Match Rule\\" in the Folder", b: \'x\', c: `Pick the Match Rule`',
)
yes(SCANNER_SELFTEST.length === 3
    && SCANNER_SELFTEST[0] === 'He said "Match Rule" in the Folder'
    && SCANNER_SELFTEST[2] === 'Pick the Match Rule',
  '字面量切分：双引号转义 / 单引号 / 反引号三种都完整取出（含转义的那条没被截断）',
  `实测切出 ${SCANNER_SELFTEST.length} 段：${JSON.stringify(SCANNER_SELFTEST)}`)

const hits: string[] = []
for (const file of walk(enDir)) {
  const rel = file.replace(`${root}/`, '')
  for (const body of stringLiterals(readFileSync(file, 'utf8'))) {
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
