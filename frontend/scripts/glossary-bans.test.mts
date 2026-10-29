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

/* ★ 正交兜底：fix 列必须是英文（2026-10-29 第五轮审计 P2-3）。
 *
 * 上面那条列数断言是"第 3 列是什么"的防线之一，但它和这条**兜的不是同一个面**。
 * 我先写了句「即使列数断言被删，这里也能兜住」，然后逐面实测把它推翻了：
 *
 *   ① 基线两个断言都在                      rc=0
 *   ② 只删列数断言 + **加列**（4 列）        rc=1，但红的不是本条，
 *       是「从 glossary 读到 3 条」/「禁令表内容未变」——
 *       因为 4 列时 `inner.length !== 3` 成立、该行被 continue 跳过，
 *       bans 少一条，由**数量锁**兜住。本条看不见被跳过的行。
 *   ③ 只删本条 + **数据行换列序**（仍 3 列） rc=0 **全绿** ← 只有本条兜得住
 *       表头没动所以表头锁不响，列数仍是 3 所以列数断言不响，
 *       fix 静静吃到「原因」列，禁令报错时给人的"该改成什么"是一句中文。
 *   ④ 两个断言都删 + 加列                   rc=1（数量锁兜住，与②同理）
 *   ⑤ 只删本条 + **表头**换列序             rc=1（表头字面量锁兜住）
 *
 * 所以两条判据维度正交、覆盖面不重叠：加列→数量锁，表头换序→表头锁，
 * **数据行换列序→只有本条**。谁删了本条，③ 就是它的变异验证：必须转绿。
 *
 * 判据本身：正确译名**不可能是中文**（它们是给英文界面用的）。 */
const badFix = bans.filter((b) => !b.fix || /[一-鿿]/.test(b.fix))
yes(badFix.length === 0,
  `每条禁令的"正确译名"都是英文（${badFix.length} 条异常）`,
  badFix.map((b) => `${b.term} → ${JSON.stringify(b.fix.slice(0, 60))}`).join('\n    ')
  + '\n    fix 吃到中文说明列，多半是表格加列/改列序导致第 3 组不再是"正确译名"')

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
 * 附带收益：`.vue` 可以直接喂给 scanner。但**别以为它天然安全** ——
 * 第五轮审计实测纠正过我这句话：template 的**属性值**与 `<style>` 的
 * `content` 会被完整切出来扫，只有 template 的**纯文本**不在 AST 中：
 *   `<div title="Match Rule">`   → ["Match Rule"]    会扫到
 *   `.a::before{content:"Match Rule"}` → 同样会扫到
 *   `<p>Match Rule</p>`          → []                不扫
 * 所以 `.vue` 不是"天然不扫"，而是"扫一部分"。真要在 `.vue` 里引用
 * 禁用词去解释（template 属性里），得先想清楚会不会被本守卫判红。 */
const enDir = join(root, 'frontend/src/locales/en')
function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) walk(p, out)
    /* 只收 .ts。第五轮审计实测：`src/locales/en/` 下 45 个文件全是 .ts，
       我原先列的 8 个扩展名（ts|tsx|mts|cts|js|mjs|jsx|vue）是**死代码** ——
       删掉其中 7 个、甚至只留 ts，守卫都照旧 rc=0，没有任何断言看得见。
       死代码比没有更糟：它让人以为"其它形态也被守着"。
       真要支持新扩展名时，先确认那个目录里真有这种文件再加。 */
    else if (name.endsWith('.ts')) out.push(p)
  }
  return out
}

/** 用 TS scanner 取出源码里所有字符串/模板字面量的**值**（不含引号本身）。
 *  key 名（`datasourceEmpty:`）与注释天然不在其中 —— 这是"只扫值不改键"
 *  的作用域保证，不靠细心。
 *
 *  ★ 必须显式收 TemplateHead / TemplateMiddle / TemplateTail（2026-10-29 第五轮审计 P1-1）。
 *    只写 `ts.isStringLiteralLike(n)` 会漏掉**所有带 `${}` 插值的模板字符串**：
 *    实测 kind=16/17/18 三种 isStringLiteralLike 都是 **false**，于是
 *    `` `Pick the ${x} Folder` `` 整段进不了扫描。而且这是**净回归** ——
 *    被它替换掉的手写正则至少还能扫到插值段里的双引号禁用词。
 *    这不是理论风险：`errors.ts:358` / `:382` 已经是带插值的模板值，
 *    目前恰好不含禁用词所以守卫绿；一旦有人在插值的静态段写个 Folder，
 *    就静默放行，而 commit message 声称这个洞已封死。 */
function stringLiterals(code: string): string[] {
  const sf = ts.createSourceFile('probe.ts', code, ts.ScriptTarget.Latest, true)
  const out: string[] = []
  const visit = (n: ts.Node): void => {
    if (ts.isStringLiteralLike(n)
        || n.kind === ts.SyntaxKind.TemplateHead
        || n.kind === ts.SyntaxKind.TemplateMiddle
        || n.kind === ts.SyntaxKind.TemplateTail) {
      out.push((n as ts.StringLiteralLike).text)
    }
    ts.forEachChild(n, visit)
  }
  visit(sf)
  return out
}

/* 自证：四种形态都要切对。这条不是装饰 —— 它钉住 P1-1/P1-2 两个洞
   不再回来：谁把 stringLiterals 换回手写正则、或退回只认
   isStringLiteralLike，对应那条会立刻红。
 *
 * ★ 样本必须含**带插值的模板**（第五轮审计 P3-2 实测的教训）：
 *   我上一版样本只有「双引号转义 / 单引号 / 无插值反引号」，于是把
 *   插值漏扫那个洞原样写进实现，守卫 16/16 全绿 —— 自证的样本集比
 *   实现的能力集窄，就成了洞的掩盖机制。现在补上第四种形态。 */
const SCANNER_SELFTEST = stringLiterals(
  'a: "He said \\"Match Rule\\" in the Folder", b: \'x\','
  + ' c: `Pick the Match Rule`, d: `Pick the ${x} Folder`, e: `a ${x} b "Match Rule" c`',
)
yes(SCANNER_SELFTEST.length === 7
    && SCANNER_SELFTEST[0] === 'He said "Match Rule" in the Folder'
    && SCANNER_SELFTEST[2] === 'Pick the Match Rule'
    && SCANNER_SELFTEST[3] === 'Pick the '
    && SCANNER_SELFTEST[4] === ' Folder'
    // 插值**后面**的静态段也必须收进来：它自己又是一段
    && SCANNER_SELFTEST[5] === 'a '
    && SCANNER_SELFTEST[6] === ' b "Match Rule" c',
  '字面量切分：双引号转义 / 单引号 / 反引号 / **带插值的模板**四种都完整取出',
  `实测切出 ${SCANNER_SELFTEST.length} 段：${JSON.stringify(SCANNER_SELFTEST)}`
  + '\n    插值模板的静态段（TemplateHead/Middle/Tail）必须单独收 ——'
  + ' isStringLiteralLike 对 kind 16/17/18 返回 false')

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
