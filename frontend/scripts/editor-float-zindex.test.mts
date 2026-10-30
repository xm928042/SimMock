/**
 * 编辑器浮层（补全 / 详情 / hover）必须压过左侧感应条 —— 层叠顺序契约守卫。
 *
 * ## 抓的是什么缺陷
 * 2026-10-30 用户截图：响应模板里打 `faker.` 弹补全，弹窗被那条「展开/折叠」
 * 竖线穿过、被中央胶囊盖住。
 *
 * 实测出来的机制（不是猜的，浏览器里逐层量过 getComputedStyle）：
 *   · `.suggest-widget` 是 `position:fixed`，祖先链 `.overflowingContentWidgets`
 *     → `.monaco-editor` → `.tpl-editor` → … 全是 `z-index:auto`，**不产生层叠
 *     上下文**；感应条胶囊 `.mp-peek-pill.mp-sysicons` 同样是 fixed，祖先
 *     `.mp-seg--taiji` / `.mp-peek-rail` / `.workbench` 也全 auto。两者在**同一
 *     个根层叠上下文**里比 z-index，所以「谁大谁在上」是确定性的。
 *   · monaco 出厂：widget 40 / details 41 / hover 是 JS 内联的 50；
 *     感应条：细线 `.mp-peek-rail--3seg::before` 60 / 胶囊 61。
 *
 * ## 为什么这里光写 z-index: 70 没用（首版就假修了一轮）
 * 我们写的 `.monaco-editor .suggest-widget{z-index:70}` 与 monaco 自己的
 * `.monaco-editor .suggest-widget{z-index:40}` **特异度完全相同**（都是 0,2,0）。
 * monaco 的样式是运行时注入的 `<style>`，排在 theme.css **之后**，于是按源码
 * 顺序 40 赢 —— 页面里查得到 `z-index: 70` 这条规则，computed 却是 40。
 * 所以判据不能只查「规则存在」，必须查 **带 !important**，并真的算一遍数值大小。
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

console.log('\n== 1) 感应条的两个层：细线 60 / 胶囊 61 ==')
const railLine = zOf(block('.mp-peek-rail--3seg::before'))
const pill = zOf(block('.mp-peek-pill.mp-sysicons'))
yes(railLine !== null, `${THEME} 里解析得出 .mp-peek-rail--3seg::before 的 z-index（解析不到=假绿，必须红）`)
yes(pill !== null, `${THEME} 里解析得出 .mp-peek-pill.mp-sysicons 的 z-index（解析不到=假绿，必须红）`)
yes(railLine?.n === 60, `细线仍是 60（实得 ${railLine?.n}）`)
yes(pill?.n === 61, `胶囊仍是 61（实得 ${pill?.n}）`)
/* 这两个数是**刻意**高的：细线要当面板分界线、胶囊要钉在视口中央可点。
   所以修法只能是抬编辑器浮层，不能反过来把感应条调低 —— 那样面板会盖住
   分界线，用户就找不到展开/折叠的抓手了。 */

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

console.log('\n== 3) 数值方向：浮层 > 感应条（同一根层叠上下文里比大小）==')
{
  const ceil = Math.max(railLine?.n ?? 0, pill?.n ?? 0)
  for (const [sel, what] of FLOATS) {
    const z = floats.get(sel)
    if (!z) continue
    yes(z.n > ceil, `${what} ${z.n} > 感应条最高层 ${ceil}`,
      'z-index 相等或更小时，弹窗又会被竖线穿过 / 被胶囊盖住')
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
