/**
 * 编辑器浮层（补全 / 详情 / hover）层叠契约守卫。
 *
 * ## 历史缺陷（2026-10-30）
 * 用户截图：响应模板里打 `faker.` 弹补全，弹窗被那条「展开/折叠」竖线穿过、
 * 被中央胶囊盖住。当时代码是 **fixed 感应条**（细线 60 / 胶囊 61），
 * monaco 出厂是 40/41/50，同根层叠上下文里比大小 → 感应条赢。
 * 修法是抬编辑器浮层到 70/71 并带 !important。
 *
 * ## 2026-11-16 结构变了，判据跟着变
 * 感应条换成**文档流内**的 36px 把手 `.mp-pane-handle`（一条竖线），
 * 不再 fixed 铺在编辑器上方——这个具体缺陷结构上不会再出现。
 * 但「浮层必须压过同层低 z-index 元素」仍然成立，所以：
 *   ① 该规则带 !important（否则被 monaco 运行时样式同特异度压掉）；
 *   ② 数值高于 monaco 自身的默认值（hover 内联 50），保证浮层在编辑区最上层；
 *   ③ 把手自身不许改回 `position: fixed`（那是旧缺陷的成因）。
 *
 * 跑法：node --experimental-strip-types scripts/editor-float-zindex.test.mts
 */
import { readFileSync } from 'node:fs'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const THEME = 'src/styles/theme.css'
const css = readFileSync(new URL(`../${THEME}`, import.meta.url), 'utf8')
  .replace(/\/\*[\s\S]*?\*\//g, '')

/** 取某条选择器的声明块。取不到返回 null —— **必须显式红**，不能默认放行：
 *  解析失败时 `body ?? ''` 会让「不含 z-index」这类否定断言永真（踩过）。 */
function block(selector: string): string | null {
  const esc = selector.replace(/[.[\]()*+?^$|\\]/g, '\\$&')
  const m = new RegExp(`${esc}\\s*\\{([^{}]*)\\}`).exec(css)
  return m ? m[1] : null
}

/** 从声明块里取 z-index 的数值与是否 !important。 */
function zOf(body: string | null): { n: number; bang: boolean } | null {
  const m = /z-index\s*:\s*(\d+)\s*(!\s*important)?/i.exec(body ?? '')
  if (!m) return null
  return { n: Number(m[1]), bang: !!m[2] }
}

console.log('\n== 1) 把手在文档流内（旧缺陷的成因是 fixed）==')
const handle = block('.mp-pane-handle')
yes(handle !== null, `${THEME} 里解析得出 .mp-pane-handle（解析不到=假绿，必须红）`)
yes(!/position\s*:\s*fixed/i.test(handle ?? ''),
  '.mp-pane-handle 不是 position:fixed（fixed 竖线会横穿编辑器浮层）')
const handleLine = block('.mp-pane-handle::before')
yes(handleLine !== null, `${THEME} 里解析得出 .mp-pane-handle::before`)
yes(/position\s*:\s*absolute/i.test(handleLine ?? ''),
  '把手竖线是 position:absolute（相对 36px 热区定位，不铺视口）')

console.log('\n== 2) 三个编辑器浮层都带 !important（不带就被 monaco 同特异度后置压掉）==')
const FLOATS: [selector: string, what: string][] = [
  ['.monaco-editor .suggest-widget', '补全列表'],
  ['.monaco-editor .suggest-details-container', '补全右侧详情'],
  ['.monaco-editor .monaco-hover', '悬停提示'],
]
const floats = new Map<string, { n: number; bang: boolean } | null>()
for (const [sel, what] of FLOATS) {
  const z = zOf(block(sel))
  floats.set(sel, z)
  yes(z !== null, `${sel} 声明了 z-index（${what}；解析不到=假绿，必须红）`)
  yes(z?.bang === true,
    `${sel} 的 z-index 带 !important（${what}）`,
    'monaco 的样式表运行时注入、排在 theme.css 之后；同特异度下没有 !important 就是它赢')
}

console.log('\n== 3) 数值下限：高于 monaco 自己的默认值 ==')
{
  // monaco：widget 40 / details 41 / hover 内联 50。低于等于 50 时同层会被出厂值压住。
  for (const [sel, what] of FLOATS) {
    const z = floats.get(sel)
    if (!z) continue
    yes(z.n > 50, `${what} ${z.n} > monaco 默认最高 50`,
      '低于等于 50 时，浮层会被 monaco 运行时注入的样式压住')
  }
  /* 详情面板必须严格高于列表：两者是相邻兄弟，详情贴在列表右侧，
     同值会在边框处互相压 1px。 */
  const list = floats.get('.monaco-editor .suggest-widget')
  const det = floats.get('.monaco-editor .suggest-details-container')
  if (list && det) {
    yes(det.n > list.n, `详情 ${det.n} 严格高于列表 ${list.n}（相邻兄弟，同值会压边框）`)
  }
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
