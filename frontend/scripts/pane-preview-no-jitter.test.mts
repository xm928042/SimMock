/**
 * 工作台 / 接口详情左侧面板「悬停预览不推内容」回归守卫（2026-11-17）。
 *
 * 与 AppShell 侧栏同一类缺陷：面板收起态仍占 flex 文档流，悬停预览展开时
 * 用 max-width 过渡挤压编辑区。实测工作台 .wb-main 一次悬停扫过 12 个
 * 中间几何值、位移 316px；接口详情 .ad-editor 同构。
 *
 * 修复口径（两页一致）：
 *   未固定（pinned=false）    → 面板 absolute 浮层，编辑区位置固定；
 *   固定（pinned=true）       → 面板回到流内，内容才是主动让位；
 *   浮层模式（isOverlay）     → 沿用既有 --overlay，不受本守卫约束。
 *
 * 本守卫钉四个不变量：
 *   ① 模板 aside 的 floating 类与 computed 绑定存在
 *   ② floating = 非浮层 且 未固定
 *   ③ CSS 里 floating 是 absolute（且接口详情在 collapsed 之前，收起优先）
 *   ④ 把手与 resize handle 的判据不得再把「预览展开」当固定态
 *
 * 跑法：node --experimental-strip-types scripts/pane-preview-no-jitter.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parse } from 'vue/compiler-sfc'
import { collectElements, bindExpr, directiveOf, normExpr, staticAttr } from './guard-sfc.mts'
import { cssRules, topRule } from './guard-css.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = '') {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

interface Case {
  file: string
  asideId: string
  cls: string
  floatingVar: string
  pinnedVar: string
  cssSelector: string
  /** 收起规则必须排在 floating 之后（后定义者胜，保证 max-width:0 生效） */
  collapsedAfterFloating: boolean
  handleHasFloating: boolean
}

const CASES: Case[] = [
  {
    file: 'src/views/WorkbenchView.vue',
    asideId: 'wb-dir-panel',
    cls: 'wb-side--floating',
    floatingVar: 'dirFloating',
    pinnedVar: 'dirPinned',
    cssSelector: '.wb-side--floating',
    collapsedAfterFloating: false,
    handleHasFloating: true,
  },
  {
    file: 'src/views/ApiDetailView.vue',
    asideId: 'stub-panel',
    cls: 'stub-list--floating',
    floatingVar: 'stubFloating',
    pinnedVar: 'stubPinned',
    cssSelector: '.stub-list--floating',
    collapsedAfterFloating: true,
    handleHasFloating: true,
  },
]

for (const c of CASES) {
  const src = read(c.file)
  const { descriptor } = parse(src)
  const ast = descriptor.template?.ast
  const els = collectElements(ast)
  console.log(`\n== ${c.file} ==`)

  // ① aside 的 floating 类
  {
    const aside = els.find(({ node }) => node.type === 1 && node.tag === 'aside' && staticAttr(node, 'id') === c.asideId)
    yes(!!aside, `找到 #${c.asideId} 面板`)
    const expr = normExpr(bindExpr(aside?.node, 'class'))
    yes(expr.includes(`'${c.cls}': ${c.floatingVar}`),
      `${c.cls} 绑 ${c.floatingVar}（实得 ${expr.slice(0, 200)}）`)
  }

  // ② floating = 布局内 且 未固定
  {
    const body = new RegExp(`const ${c.floatingVar} = computed\\(\\(\\) =>([^\\n]+)\\)`).exec(src)?.[1] ?? ''
    yes(body.includes('isOverlay.value') && body.includes(`${c.pinnedVar}.value`),
      `${c.floatingVar} = 非浮层且未固定（实得 ${body.trim()}）`)
    yes(body.includes('!isOverlay.value') && body.includes(`!${c.pinnedVar}.value`),
      `${c.floatingVar} 两个条件都是取反（实得 ${body.trim()}）`)
  }

  // ③ CSS：absolute + 顺序
  {
    const css = (descriptor.styles ?? []).map((s) => s.content).join('\n')
    const body = topRule(css, c.cssSelector)
    yes(/position:\s*absolute/.test(body), `${c.cssSelector} 是 absolute（脱离 flex 挤压）`,
      `实际规则体：${body.replace(/\s+/g, ' ').slice(0, 200)}`)
    yes(/z-index:\s*3[0-9]/.test(body), `${c.cssSelector} 有浮层层级（z-index 30–39）`)
    if (c.collapsedAfterFloating) {
      const rules = cssRules(css)
      const flat = rules.findIndex((r) => r.selector === c.cssSelector)
      const collapsed = rules.findIndex((r) => r.selector === '.stub-list--collapsed')
      yes(flat >= 0 && collapsed > flat,
        'floating 规则排在 collapsed 之前（收起时 max-width:0 才能后定义胜出）',
        `floating@${flat} collapsed@${collapsed}`)
    }
  }

  // ④ 把手 / resize handle 不得把预览当固定
  {
    const handle = els.find(({ node }) => node.type === 1 && node.tag === 'pane-handle')
    const vIf = normExpr(directiveOf(handle?.node, 'if')?.exp?.content ?? '')
    const ghost = normExpr(bindExpr(handle?.node, 'ghost'))
    yes(vIf.includes(c.floatingVar), `把手 v-if 保留 floating 态的占位（实得 ${vIf}）`)
    yes(ghost.includes(`!${c.floatingVar}`), `floating 态不再走 ghost（ghost 会脱流，实得 ${ghost}）`)
    if (c.file.endsWith('WorkbenchView.vue')) {
      const resize = els.find(({ node }) => node.type === 1 && node.tag === 'div' && normExpr(staticAttr(node, 'class')).includes('wb-resize-handle'))
      const rIf = normExpr(directiveOf(resize?.node, 'if')?.exp?.content ?? '')
      yes(rIf.includes(c.pinnedVar) && !rIf.includes('dirOpen'),
        `拖拽把手只在固定态出现（实得 ${rIf}）`,
        '预览/收起态出现拖拽条会多占 4px，且拖的是浮层宽度')
    }
  }
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
console.log('全部通过')

/**
 * 变异验证记录（2026-11-17，逐条改坏后确认本守卫转红并立即还原）：
 *  A. dirFloating 去掉 `!dirPinned` 条件                    ⇒ Workbench 第 ② 组红
 *  B. .wb-side--floating 的 position: absolute → static      ⇒ Workbench 第 ③ 组红
 *  C. .stub-list--floating 移到 .stub-list--collapsed 之后   ⇒ ApiDetail 第 ③ 组红
 *  D. 把手 v-if 删掉 stubFloating                            ⇒ ApiDetail 第 ④ 组红
 *  E. resize handle 判据改回 dirOpen                         ⇒ Workbench 第 ④ 组红
 */
