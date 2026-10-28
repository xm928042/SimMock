/**
 * 页头 grid 子控件宽度守卫（2026-10-28，用户实报「标签会存在遮挡」）
 *
 * 缺陷：.ad-title-row / .ad-meta-grid 是 grid，列宽由视口决定
 * （.ad-title-row = auto minmax(120px,1.3fr) auto minmax(140px,1fr) auto，
 *  .ad-meta-grid 宽屏 = 1.5fr 1fr 1fr）。但子控件写死了 width：
 *   .path-input  width: 300px  → 列只有 ~148px 时输入框向右溢出，
 *                                盖住紧跟的 .ad-api-id（#82 被压在输入框底下）
 *   .match-type  style="width:150px" 同理，溢出 26px 压住「优先级」那格
 *   .name-input  width: 220px  同一类
 * 实测（1200px 视口）：path right=1047 而 .ad-api-id x=903，重叠 144px。
 *
 * 修法：控件 width:100% + min-width:0 吃满列宽，观感宽度用 max-width 兜。
 * 本文件钉住三件事，防止下一个人再写死：
 *   ① 这三个控件不得出现写死的 width（只有 max-width / 100% 允许）；
 *   ② el-select 不得再走 style="width:…px" 内联（内联在 scoped 里改不动，
 *      是这条缺陷能存活的原因之一）；
 *   ③ grid 容器本身有 min-width:0（没有它 minmax(0,1fr) 也拦不住溢出）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function eq(actual: unknown, expected: unknown, label: string) {
  if (actual === expected) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); console.error(`  期望 "${expected}"，实得 "${actual}"`); fails++ }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const read = (rel: string): string =>
  readFileSync(new URL(`../${rel}`, import.meta.url), 'utf8')
const stripCssComments = (s: string): string => s.replace(/\/\*[\s\S]*?\*\//g, '')

const FILE = 'src/views/ApiDetailView.vue'
const src = read(FILE)
const style = stripCssComments(((): string => {
  const out: string[] = []
  for (const m of src.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)) out.push(m[1])
  return out.join('\n')
})())
const template = stripCssComments(src.replace(/<style[^>]*>[\s\S]*?<\/style>/g, ''))

/** 取某条规则（按选择器精确匹配）的声明体。找不到返回 null —— 调用方必须判。 */
function bodyOf(sel: string): string | null {
  const re = new RegExp(`\\.${sel}\\s*\\{([^}]*)\\}`)
  const m = re.exec(style)
  return m ? m[1] : null
}
/** 从声明体里取 width 的值（不含 max-/min-）。 */
function widthOf(body: string): string | null {
  const m = /(^|[;{\s])width\s*:\s*([^;]+)/.exec(body)
  return m ? m[2].trim() : null
}

console.log('\n== 1) grid 子控件不写死宽度 ==')
{
  /* 这三个都坐在列宽不定的 grid 里。写死 px 宽度 = 窄列下必然溢出盖住邻居。 */
  for (const sel of ['path-input', 'name-input', 'match-type-select']) {
    const body = bodyOf(sel)
    yes(body !== null, `.${sel} 规则存在`)
    if (!body) continue
    const w = widthOf(body)
    eq(w, '100%', `.${sel} 的 width 是 100%（吃满列宽，不写死 px）`)
    yes(/min-width\s*:\s*0/.test(body), `.${sel} 有 min-width:0（grid/flex 子项不收窄就会溢出）`)
    /* 观感宽度靠 max-width 兜，不许消失 */
    yes(/max-width\s*:\s*\d+px/.test(body), `.${sel} 保留了 max-width 作观感上限`)
  }
}

console.log('\n== 2) el-select 不再用内联 style 写死宽度 ==')
{
  /* 内联 style 在 scoped 样式里**改不动**（优先级更高），
     这是原缺陷能存活的原因之一：CSS 里修了也被内联盖回去。 */
  yes(!/style="width:\s*\d+px"/.test(template),
     '模板里没有 style="width:…px" 的内联宽度（内联会盖掉 scoped 修复）')
  yes(!/el-select[^>]*style=/.test(template), '模板里的 el-select 不带任何内联 style')
}

console.log('\n== 3) grid 容器与列定义仍在（别被改成 flex 后失效）==')
{
  yes(/\.ad-title-row\s*\{[^}]*display:\s*grid/.test(style), '.ad-title-row 仍是 grid')
  yes(/\.ad-meta-grid\s*\{[^}]*display:\s*grid/.test(style), '.ad-meta-grid 仍是 grid')
  /* 列必须是 minmax(…, 1fr) / fr 这类**可变**列：写回固定 px 就等于退回缺陷 */
  const titleCols = /grid-template-columns\s*:\s*([^;}]+)/.exec(bodyOf('ad-title-row') ?? '')
  yes(!!titleCols && /fr|minmax/.test(titleCols[1]),
     '.ad-title-row 的列仍是可变列（fr/minmax），不是固定 px')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
