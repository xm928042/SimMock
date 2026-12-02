/**
 * 中英手册结构 parity 守卫（P4 §7 / 验收表"手册 slug parity"）。
 *
 * 检查什么：
 *   1. 两份手册都存在，且 h2/h3 标题**数量相同**（漏译整章 = 数量不等）；
 *   2. 逐位 slug 相同（英文镜像必须用**同一个**锚点，否则 `?` 帮助图标在英文下跳空）；
 *   3. 中文手册的所有 slug 都是 ASCII（P4 给 34 个标题补了标记；退回中文 slug 就红）；
 *   4. 静态 `anchor="..."` 引用的锚点在两份手册里都可达（或经 ANCHOR_ALIASES 可达）；
 *   5. 别名表自身自洽：每个别名值都是现存 slug、每个别名键都不是现存 slug；
 *   6. 代码块**块数与每块行数**一一相同（译文可把块内注释改成英文，但增删代码行
 *      就是命令丢了一半；块内文本逐字比对不成立 —— 示例值按规范保留中文）。
 *   7. 显示层剥离：ASCII 锚点标记只用于 id，目录/正文标题不显示（stripSlugMarker）。
 *   8. 显示层接线：ManualDrawer 导入并使用 stripSlugMarker（源码判据）。
 *
 * slug 实现只有一份（src/utils/manualSlug.ts）；本文件不复制正则 —— 测试里抄
 * 一份解析器正是仓库已有的教训（两个解析器必然漂移）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/user-manual-i18n.test.mts
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { ANCHOR_ALIASES, slugify, stripSlugMarker } from '../src/utils/manualSlug.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const root = fileURLToPath(new URL('../..', import.meta.url))
const zh = readFileSync(join(root, 'docs/user-manual.md'), 'utf8')
let en = ''
try {
  en = readFileSync(join(root, 'docs/user-manual.en.md'), 'utf8')
} catch {
  /* 缺失单独报，别让 readFileSync 直接抛栈把其它断言一起带走 */
}

function headings(md: string): string[] {
  return md.split('\n')
    .filter((l) => /^#{2,3} /.test(l))
    .map((l) => l.replace(/^#{2,3} /, ''))
}

/** 每个围栏代码块的行数（不含 ``` 本身），按出现顺序。 */
function fences(md: string): number[] {
  const out: number[] = []
  let cur = -1
  for (const line of md.split('\n')) {
    if (line.trimStart().startsWith('```')) {
      if (cur < 0) cur = 0
      else { out.push(cur); cur = -1 }
    } else if (cur >= 0) cur += 1
  }
  if (cur >= 0) out.push(cur) // 未闭合的围栏也记下来，别让它静默消失
  return out
}

const zhHeads = headings(zh)
const enHeads = headings(en)
const zhSlugs = zhHeads.map(slugify)
const enSlugs = enHeads.map(slugify)

console.log(`\n== 手册规模 ==\nzh ${zhHeads.length} 个标题 / en ${enHeads.length} 个标题`)

yes(en.length > 0, '英文手册 docs/user-manual.en.md 存在')
yes(zhHeads.length > 0 && zhHeads.length === enHeads.length,
  `标题数量一致（zh ${zhHeads.length} / en ${enHeads.length}）`,
  `英文缺 ${zhHeads.length - enHeads.length} 个标题`)

/* ★ 术语大小写与术语表一致（2026-10-29 P2-4）。
 *
 * glossary.md 第 3 行自称「locale key 与手册共用同一套译名」，而实测修前
 * 手册里有 13 处小写 `Try it`、9 处 `Try It`。按钮真身是
 * `exampleEditor.tryBtn: 'Try It'`（exampleEditor.ts），所以引号里写
 * "Try it" 是在引用一个按钮却写错了大小写 —— 用户拿手册在界面上找，
 * 找不到这个词。
 *
 * 判据只查**引用 UI 元素**的大小写，不查普通动词短语（"try it and see"
 * 小写是对的）。即只查 `Try it` 充当**名词**的位置。
 *
 * ★ 2026-10-29 第二轮对抗审计：后随集合补全（P1-A）。
 *   审计实测原判据漏 3 种形态，但它的论证有一处是错的 ——
 *   它说「反引号是本仓库最主流的引用写法」，实测手册里 `` `Try It` ``
 *   **反引号引用 0 处**（双引号 2 / 弯引号 5 / 裸写 24），所以「反引号」
 *   本身不是这里的真缺口。真缺口是**穷举后发现的后随集合不全**：
 *     - 反引号 / 直角引号：与双引号同语义的引用符，同属一类（补）
 *     - 冒号 `Try it: opens…`：后接解释说明，只能是名词（补）
 *     - 粗体 `**Try it**`：markdown 强调内（补）
 *   反过来说明的边界（都不该抓，已穷举验证不误报）：
 *     - `try it` / `Try it` 后跟普通小写词（"try it and see"）—— 动词短语
 *     - `tryout` 之类单词 —— `\b` 已挡住
 *     - `You can Try it.` 句末 —— 动词补足语，不是引用（**这条是加
 *       `[A-Z]` 后必须验的边界，否则会把正当动词用法判红**）
 *   当前手册 0 处命中，所以这一组是「将来写错抓得到」的能力，不是现存缺陷。
 *   ⚠️ 判据变宽就有误杀风险，改动时必须跑下面双向穷举（该抓 N + 该放 M）。
 *   「The Try it button」这种限定词+名词形态我试过用 lookbehind 补，
 *   实测 lookbehind 内 `^` 不生效（matchAll 逐次匹配的 index 不重置锚点），
 *   故不纳入；留作已知边界 —— 它的后随是普通词，与动词短语同形，
 *   静态上确实分不开，除非改用词性标注。
 *
 * ★ 空白必须写 `[ \t　 ]` 不能写 `\s`（2026-10-29 第三轮审计 P2-3），
 *   但也不能只写 `[ \t]`（同日第五轮审计 P2-4：那是我修跨行时引入的新洞）。
 *
 *   `\s` 含 `\n`：`'Now Try it\nP9: x'` 命中、`'Now Try it'` 不命中，
 *   跨行误报，而手册 94 章常有段末短句，可达性不低。
 *   收成 `[ \t]` 后又漏了**全角空格 U+3000 与 nbsp U+00A0** ——
 *   这是**一个洞换另一个洞**，且新洞可达性更高（手册是中英双语、
 *   中文作者写的 markdown）。所以横向空白四种都要，纵向 `\n` 不要。
 *
 * ★ 后随集合按**中文标点**补全（2026-10-30 第六轮审计 P1-3）。
 *   原集合只含英文标点思路选出来的引用符（双引号/弯引号/反引号/直角引号/
 *   冒号/箭头/粗体）。审计补测后漏 5 种，全部实测 rc=0：
 *     全角冒号 U+FF1A / 中文分号 U+FF1B / 【】 / 《》 / ＜＞
 *   这是同一类洞的第二代：P1-A 补集时仍按"英文标点"选，而手册是中英双语。
 *   现补全后双向穷举：**该抓 16/16，该放 6/6**（该放侧含句末动词
 *   `You can Try it.`、动词短语 `try it and see`、跨行、`try itout`）。
 *
 * ★ 已知边界（诚实记录，未纳入判据）：单星号斜体 `*Try it*` 与下划线
 *   `_Try it_`。手册当前 0 处，且 `\b` 在 `_` 前不成立（`_` 是词字符），
 *   要收它得单独分支，容易误杀 `try it_` 这类 —— 留作已知边界。 */
const tryItDrift = [...en.matchAll(/\bTry it\b(?=["”`」【】《》「」＜＞]|[ \t　 ]*[→:：；]|[ \t　 ]+[A-Z]|[ \t　 ]\*\*|\*\*)/g)]
yes(tryItDrift.length === 0,
  `手册里 Try It 大小写与按钮一致（${tryItDrift.length} 处小写）`,
  (() => {
    const lines = en.split('\n')
    const out: string[] = []
    for (const m of tryItDrift.slice(0, 10)) {
      const upto = en.slice(0, m.index).split('\n').length
      out.push(`en.md:${upto}  ${lines[upto - 1].trim().slice(0, 100)}`)
    }
    return out.join('\n    ')
  })())

const firstDrift = zhSlugs.findIndex((s, i) => s !== enSlugs[i])
yes(firstDrift < 0, '逐位 slug 一致（同一章节用同一锚点）',
  firstDrift < 0 ? '' : `第 ${firstDrift + 1} 个：zh=${zhSlugs[firstDrift]} en=${enSlugs[firstDrift]}\n    zh 标题 ${zhHeads[firstDrift]}\n    en 标题 ${enHeads[firstDrift]}`)

const nonAscii = zhSlugs.filter((s) => !/^[a-z0-9-]+$/.test(s))
yes(nonAscii.length === 0, `中文手册 slug 全 ASCII（${nonAscii.length} 个不合格）`, nonAscii.slice(0, 10).join(', '))

const dupes = zhSlugs.filter((s, i) => zhSlugs.indexOf(s) !== i)
yes(dupes.length === 0, `slug 无重复（${dupes.length} 个）`, [...new Set(dupes)].slice(0, 10).join(', '))

/* 显示层剥离：标题里的 ASCII 标记只用于锚点 id，不进入目录 / 正文标题 / 搜索。
 * 标记直接删会让全部 heading id 改值，故保留标记、渲染时隐藏（2026-11-17）。 */
const displayCases: Array<[string, string]> = [
  ['1. 术语（terminology）', '1. 术语'],
  ['Terminology (terminology)', 'Terminology'],
  ['13.1 HTTP 出站（http-outbound）（模板 / 步骤 / 接口请求）', '13.1 HTTP 出站（模板 / 步骤 / 接口请求）'],
  ['9.0 图片与附件类响应（怎么显示、为什么这么显示）（image-responses）', '9.0 图片与附件类响应（怎么显示、为什么这么显示）'],
  ['可用假数据语言全表（93 个）', '可用假数据语言全表（93 个）'],
]
for (const [input, want] of displayCases) {
  yes(stripSlugMarker(input) === want, `显示剥离「${input}」→「${want}」`,
    `实际：${stripSlugMarker(input)}`)
}

/* 代码块结构：块数与每块行数必须相同。译文改注释没问题，删/并代码行就是坏命令。 */
const zhFences = fences(zh)
const enFences = fences(en)
const fenceDrift = zhFences.findIndex((n, i) => n !== enFences[i])
yes(zhFences.length === enFences.length && fenceDrift < 0,
  `代码块结构一致（zh ${zhFences.length} 块 / en ${enFences.length} 块）`,
  zhFences.length !== enFences.length
    ? `块数不同：zh=[${zhFences.join(',')}] en=[${enFences.join(',')}]`
    : `第 ${fenceDrift + 1} 块行数 zh=${zhFences[fenceDrift]} en=${enFences[fenceDrift]}`)

/* 静态 anchor：`anchor="xxx"` 的字符串字面量（动态 :anchor 不在静态检查范围）。 */
const srcDir = join(root, 'frontend/src')
function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) walk(p, out)
    else if (/\.(vue|ts)$/.test(name)) out.push(p)
  }
  return out
}
const usedAnchors = new Set<string>()
for (const file of walk(srcDir)) {
  // 前面必须是空白：`text-anchor="middle"`（SVG）也是 `anchor=`，但它不是手册锚点
  //
  // ★ 字符类从 `[a-z0-9-]+` 放宽成 `[^"]+`（2026-10-29 对抗审计）。
  //   旧正则只认 ASCII slug，于是**中文 anchor 被静默漏掉** ——
  //   ANCHOR_ALIASES 里 34 个键有 1/3 是中文（如 '441-全部满足-任一满足到底怎么算'），
  //   说明历史上真有中文 anchor 的写法。谁再写一个中文 anchor，
  //   旧正则扫不到它，"N 个静态 anchor 都可达"照样全绿，而那个链接是死的。
  //   放宽后任何字符都进集合，由后面的 reachable 判定去决定红不红。
  //   实测当前捕获数不变（4 → 4）：说明放宽没有引入假红，只是补上了漏判能力。
  for (const m of readFileSync(file, 'utf8').matchAll(/\sanchor="([^"]+)"/g)) {
    usedAnchors.add(m[1])
  }
}
const reachable = new Set(zhSlugs)
const unreachable = [...usedAnchors].filter(
  (a) => !reachable.has(a) && !reachable.has(ANCHOR_ALIASES[a] ?? ''),
)
yes(unreachable.length === 0,
  `${usedAnchors.size} 个静态 anchor 在手册里都可跳（${unreachable.length} 个不可达）`,
  unreachable.join(', '))

const aliasValuesMissing = Object.values(ANCHOR_ALIASES).filter((v) => !reachable.has(v))
yes(aliasValuesMissing.length === 0,
  `别名表 ${Object.keys(ANCHOR_ALIASES).length} 条都指向现存 slug（${aliasValuesMissing.length} 条悬空）`,
  aliasValuesMissing.slice(0, 10).join(', '))
const selfAlias = Object.keys(ANCHOR_ALIASES).filter((k) => reachable.has(k))
yes(selfAlias.length === 0, `别名键都不再是现存 slug（${selfAlias.length} 条自指）`, selfAlias.slice(0, 5).join(', '))

/* 别名表是「旧外链还能跳」的唯一保障，删一条不会有别的断言发现：
   条数锁 34（P4 由 git 历史机械生成），再钉住 §7.10 那条 —— 它的旧锚点在
   AppShell 的 `?` 图标与用户书签里出现过，正是后端 xfail 当初登记的那一条。 */
yes(Object.keys(ANCHOR_ALIASES).length === 34,
  `别名表条数未变（${Object.keys(ANCHOR_ALIASES).length} / 34）`,
  '增减别名请同步确认：删掉旧锚点 = 用户的旧书签跳空')
yes(ANCHOR_ALIASES['710-预览区行号-折叠'] === 'preview-pane',
  '§7.10 旧锚点仍在（710-预览区行号-折叠 → preview-pane）',
  `当前：${ANCHOR_ALIASES['710-预览区行号-折叠'] ?? '(缺失)'}`)

/* ★ 系统数据源预设（2026-11-16）：凭据托管与授权物化。
   这组断言钉的是「管理员读完手册能否做对」的最小集合：密码存在哪、
   授权后项目里能不能直接用、来源标签与只读边界、撤销/删除会删什么。
   漏掉任何一条，用户会按旧语义（在项目里再填密码、以为撤销后仍能跑）操作。 */
const manualNeed: [string, string, RegExp][] = [
  [zh, '密码加密托管', /密码加密存在预设/],
  [zh, '不回显', /任何接口[^。]{0,40}不回显/],
  [zh, '授权后可直接使用', /可直接使用/],
  [zh, '来源分系统与项目', /来源分「系统」与「项目」/],
  [zh, '系统数据源只读', /系统数据源[^。]{0,120}只读/],
  [zh, '删除系统数据源', /删除系统数据源/],
  [zh, '解绑操作', /解绑/],
  [en, 'encrypted password', /password is stored encrypted on the preset row/],
  [en, 'never echoed back', /reports only whether one is configured, and it is never echoed back/],
  [en, 'directly usable', /directly usable/],
  [en, 'System and Project source kinds', /source kinds, \*\*System\*\* and \*\*Project\*\*/],
  [en, 'system data source read-only', /system data source[\s\S]{0,400}?read-only/],
  [en, 'unbind operations', /operations referencing it are unbound/],
]
for (const [doc, label, re] of manualNeed) {
  yes(re.test(doc), `手册覆盖：${label}`)
}

/* 显示层接线（2026-11-17）：标题锚点标记只用于 id，目录/正文/搜索显示时剥离。
   纯函数断言在上面；这里钉组件确实调用了它，防止只改 helper 没接线。 */
const drawerSrc = readFileSync(
  join(root, 'frontend/src/components/workbench/ManualDrawer.vue'), 'utf8')
yes(drawerSrc.includes("from '@/utils/manualSlug'"),
  '组件从 manualSlug 导入 slug 工具（唯一真源）')
yes(!/function slugify\s*\(/.test(drawerSrc),
  '组件不再自建第二份 slugify 实现')
yes(drawerSrc.includes('stripSlugMarker(inner)'),
  '正文 heading 渲染时剥离锚点标记')
yes(drawerSrc.includes('text: stripSlugMarker(text)'),
  '目录文字剥离锚点标记')
yes(drawerSrc.includes('title: stripSlugMarker(title)'),
  '搜索/分节标题剥离锚点标记')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
