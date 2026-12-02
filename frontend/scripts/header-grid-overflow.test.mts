/**
 * 页头控件宽度守卫（2026-10-28 建，2026-11-08 适配方案 A 两行布局）
 *
 * 原始缺陷：.ad-title-row / .ad-meta-grid 是 grid，列宽由视口决定
 * （.ad-title-row = auto minmax(120px,1.3fr) auto minmax(140px,1fr) auto，
 *  .ad-meta-grid 宽屏 = 1.5fr 1fr 1fr）。但子控件写死了 width：
 *   .path-input  width: 300px  → 列只有 ~148px 时输入框向右溢出，
 *                                盖住紧跟的 .ad-api-id（#82 被压在输入框底下）
 *   .match-type  style="width:150px" 同理，溢出 26px 压住「优先级」那格
 *   .name-input  width: 220px  同一类
 * 实测（1200px 视口）：path right=1047 而 .ad-api-id x=903，重叠 144px。
 *
 * 2026-11-08 方案 A：标题行不再是「名称 / #ID / 方法 / 路径 / 保存」同排的
 * 五列 grid —— 名称独占第一行（主标题），方法 + 路径移到第二行 .ad-addr-row。
 * 溢出缺陷的成因（子控件 vs 不定列宽）没有消失，只是换成了 flex 行：
 *   名称 / 路径都是 `flex:1 1 auto` 且 min-width:0，父级 .ad-name-wrap 也
 *   min-width:0；再写回 220/300px 的 width 仍会顶出容器。
 *
 * 本文件钉住：
 *   ① path/name/match-type 不得写死 width（width 100% + min-width 0）；
 *      max-width 语义随布局走：match-type 仍在 grid 列里，保留 px 上限；
 *      名称/路径吃满整行，必须 max-width:none（方案 A 的主标题层级）；
 *   ② el-select 不得再走 style="width:…px" 内联（内联在 scoped 里改不动，
 *      是原始缺陷能存活的原因之一）；
 *   ③ .ad-meta-grid 仍是 grid + 可变列；标题/地址两行是 flex 且不写死列宽；
 *   ④ 父容器带 min-width:0（没有它 flex/grid 子项也拦不住溢出）。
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

/** 选择器主体（最后一个组合器后的复合选择器）是否带该类。 */
function targetsClass(sel: string, cls: string): boolean {
  const last = sel.split(/[\s>+~]+/).filter(Boolean).pop() ?? ''
  if (last.includes('::')) return false
  return new RegExp(`\\.${cls}(?![\\w-])`).test(last)
}
/**
 * 选择器主体命中该类的**全部**规则体（含更具体组合器与 @media 内的）。
 * 单独按 `.path-input {` 取第一条规则时，追加更具体选择器
 * （`.ad-addr-row .path-input { min-width: 300px }`）或把写死宽度挪进
 * @media 就能绕过——原缺陷换一件衣服又回来。
 */
function ruleBodiesFor(cls: string): string[] {
  const out: string[] = []
  for (const m of style.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const sels = m[1].split(',').map((s) => s.trim())
    if (sels.some((s) => targetsClass(s, cls))) out.push(m[2])
  }
  return out
}
/** 规则体里某属性的全部声明值。 */
function declsOf(body: string, prop: string): string[] {
  const re = new RegExp(`(?:^|[;{\\s])${prop}\\s*:\\s*([^;}]+)`, 'g')
  return [...body.matchAll(re)].map((m) => m[1].trim())
}
/** 从声明体里取 width 的值（不含 max-/min-）。 */

console.log('\n== 1) 页头子控件不写死宽度 ==')
{
  /* 这三个的容器宽度都不由控件自己决定（grid 列 / flex 行）。
     写死 px 宽度 = 窄容器下必然溢出盖住邻居。
     按「选择器主体命中该类」扫**全部**规则体：追加更具体选择器 /
     min-width / flex-basis / @media 都不能绕过。 */
  const maxWidthOk: Record<string, (v: string) => boolean> = {
    'path-input': (v) => v === 'none',
    'name-input': (v) => v === 'none',
    'match-type-select': (v) => /^\d+px$/.test(v),
  }
  for (const sel of ['path-input', 'name-input', 'match-type-select']) {
    const bodies = ruleBodiesFor(sel)
    yes(bodies.length > 0, `.${sel} 规则存在`)
    if (!bodies.length) continue
    const widths = bodies.flatMap((b) => declsOf(b, 'width'))
    yes(widths.length > 0 && widths.every((v) => v === '100%'),
       `.${sel} 的**所有** width 都是 100%（实得 ${widths.join(' / ') || '空'}）`)
    const minWs = bodies.flatMap((b) => declsOf(b, 'min-width'))
    yes(minWs.length > 0 && minWs.every((v) => v === '0'),
       `.${sel} 的**所有** min-width 都是 0（实得 ${minWs.join(' / ') || '空'}；写死 px 同样会溢出）`)
    const maxWs = bodies.flatMap((b) => declsOf(b, 'max-width'))
    yes(maxWs.length > 0 && maxWs.every(maxWidthOk[sel]),
       sel === 'match-type-select'
         ? `.${sel} 保留了 max-width 作观感上限（实得 ${maxWs.join(' / ') || '空'}）`
         : `.${sel} 是 max-width:none（主标题吃满整行，实得 ${maxWs.join(' / ') || '空'}）`)
    yes(bodies.every((b) => !/flex-basis\s*:\s*\d+px/.test(b)),
       `.${sel} 没有写死 flex-basis（写死 px 等于换一种 width）`)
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

console.log('\n== 3) 容器布局仍在（方案 A：标题/地址两行是 flex；meta 网格仍是 grid）==')
{
  const displaysOf = (cls: string) =>
    ruleBodiesFor(cls).flatMap((b) => declsOf(b, 'display'))
  const titleDisplays = displaysOf('ad-title-row')
  yes(titleDisplays.length > 0 && titleDisplays.every((v) => v === 'flex'),
     `.ad-title-row 是 flex（方案 A：名称主标题独占第一行；实得 ${titleDisplays.join(' / ') || '空'}）`)
  const addrDisplays = displaysOf('ad-addr-row')
  yes(addrDisplays.length > 0 && addrDisplays.every((v) => v === 'flex'),
     `.ad-addr-row 是 flex（方法 + 路径独占第二行；实得 ${addrDisplays.join(' / ') || '空'}）`)
  const metaDisplays = displaysOf('ad-meta-grid')
  yes(metaDisplays.length > 0 && metaDisplays.every((v) => v === 'grid'),
     `.ad-meta-grid 仍是 grid（实得 ${metaDisplays.join(' / ') || '空'}）`)
  /* 列必须是 minmax(…, 1fr) / fr 这类**可变**列：写回固定 px 就等于退回缺陷 */
  const metaCols = ruleBodiesFor('ad-meta-grid').flatMap((b) => declsOf(b, 'grid-template-columns'))
  yes(metaCols.length > 0 && metaCols.every((v) => /fr|minmax/.test(v)),
     `.ad-meta-grid 的列仍是可变列（fr/minmax），不是固定 px（实得 ${metaCols.join(' / ') || '空'}）`)
  /* flex 行自身不得写死列宽/宽度：宽度交给子项 flex + min-width:0。 */
  for (const sel of ['ad-title-row', 'ad-addr-row']) {
    const bodies = ruleBodiesFor(sel)
    yes(bodies.length > 0 && bodies.every((b) =>
      declsOf(b, 'width').every((v) => !/^\d+px$/.test(v))
      && declsOf(b, 'min-width').every((v) => !/^\d+px$/.test(v) || v === '0px')
      && declsOf(b, 'grid-template-columns').every((v) => !/^\d+px/.test(v))),
      `.${sel} 自身不写死宽度/列宽（交给子项 flex + min-width:0）`)
  }
  /* 父容器不收窄，子项 min-width:0 也白搭（原缺陷的第三道防线）。 */
  const wrapBodies = ruleBodiesFor('ad-name-wrap')
  yes(wrapBodies.length > 0 && wrapBodies.every((b) =>
    declsOf(b, 'min-width').includes('0')),
    '.ad-name-wrap 的每条规则都有 min-width:0')
  yes(wrapBodies.some((b) => /flex\s*:\s*1\s+1\s+auto/.test(b)),
     '.ad-name-wrap 用 flex:1 1 auto 吃掉标题行剩余宽度')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
