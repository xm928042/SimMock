/**
 * 侧栏「悬停预览不推内容」回归守卫（2026-11-17）。
 *
 * 缺陷：rail 原先在 flex 文档流里做 width 过渡，悬停展开时 .app-main
 * 被逐帧挤压。实测一次悬停 main.x 扫过 14 个中间值、位移 168px，
 * 用户看到的就是「鼠标扫过左栏整页晃」。
 *
 * 修复把 rail 改成 fixed 浮层，主内容左边距只跟**常驻**状态走：
 *   .app-shell                   padding-left: 232px（常驻展开）
 *   .app-shell.is-rail-layout-narrow  padding-left: 64px（窄栏）
 *   .app-rail                    position: fixed
 *   .app-shell.is-peeking        只加阴影，宽度回基础 232（浮层预览）
 * 且预览不写 COLLAPSED_KEY —— 旧实现悬停一次就改写用户偏好。
 *
 * 本守卫钉四个不变量（每条都对应一次实测变异，见文件末）：
 *   ① 模板类绑定三件套存在且各绑对状态
 *   ② rail 必须脱离文档流（fixed），主内容边距由常驻状态给
 *   ③ onRailEnter / onRailLeave 不得写偏好或改 collapsed
 *   ④ railNarrow（视觉）必须排除预览态，railLayoutNarrow 只管布局
 *
 * 跑法：node --experimental-strip-types scripts/rail-no-jitter.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parse } from 'vue/compiler-sfc'
import { collectElements, bindExpr, directiveOf, normExpr } from './guard-sfc.mts'
import { topRule } from './guard-css.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = '') {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const src = readFileSync(`${root}src/components/AppShell.vue`, 'utf8')
const { descriptor } = parse(src)
const template = descriptor.template?.ast

/** 提取函数体（从 `function name` 到配对右括号），用于语义级断言。 */
function fnBody(code: string, name: string): string {
  const start = code.indexOf(`function ${name}(`)
  if (start < 0) return ''
  const open = code.indexOf('{', start)
  if (open < 0) return ''
  let depth = 0
  for (let i = open; i < code.length; i++) {
    const ch = code[i]
    if (ch === '{') depth++
    else if (ch === '}') {
      depth--
      if (depth === 0) return code.slice(open + 1, i)
    }
  }
  return ''
}

/** 顶层 CSS 规则：选择器 → 声明体。单一解析器见 guard-css.mts。 */
const styleCss = (descriptor.styles ?? []).map((s) => s.content).join('\n')
const bodyOf = (sel: string) => topRule(styleCss, sel)

console.log('\n== 1) 模板根节点绑定三个状态类 ==')
{
  const roots = collectElements(template).filter(({ node, ancestors }) =>
    ancestors.length === 0 && node.type === 1 && node.tag === 'div',
  )
  yes(roots.length === 1, `模板根只有一个 div（实际 ${roots.length}）`)
  const rootEl = roots[0]?.node
  const classDir = rootEl ? directiveOf(rootEl, 'bind') : null
  const expr = normExpr(bindExpr(rootEl, 'class'))
  yes(!!classDir && expr.includes("'is-collapsed': railNarrow"), `is-collapsed 绑视觉窄栏（实得 ${expr.slice(0, 160)}）`)
  yes(expr.includes("'is-rail-layout-narrow': railLayoutNarrow"), 'is-rail-layout-narrow 绑布局窄栏')
  yes(expr.includes("'is-peeking': railPeekOpen"), 'is-peeking 绑预览态')
}

console.log('\n== 2) rail 脱离文档流，主内容边距由常驻状态决定 ==')
{
  const rail = bodyOf('.app-rail')
  yes(/position:\s*fixed/.test(rail), '.app-rail 是 position: fixed（脱离文档流）',
    `实际规则体：${rail.replace(/\s+/g, ' ').slice(0, 200)}`)
  yes(!/position:\s*sticky/.test(rail), '.app-rail 不再是 sticky（sticky 会参与 flex 宽度挤压）')
  const shell = bodyOf('.app-shell')
  yes(/padding-left:\s*232px/.test(shell), '.app-shell 常驻展开留 232px（与 rail 外沿等宽）',
    `实际规则体：${shell.replace(/\s+/g, ' ').slice(0, 200)}`)
  const narrow = bodyOf('.app-shell.is-rail-layout-narrow')
  yes(/padding-left:\s*64px/.test(narrow), '布局窄栏留 64px')
  // 预览只加阴影，不得改 padding 或 width（改了就重新推内容）
  const peek = bodyOf('.app-shell.is-peeking .app-rail')
  yes(peek.length > 0, '.app-shell.is-peeking .app-rail 存在（浮层阴影）')
  yes(!/(^|;)\s*(width|padding-left|margin-left)\s*:/.test(peek),
    '预览态不写 width / 左偏移（宽度回基础 232，主内容边距不变）',
    `实际规则体：${peek.replace(/\s+/g, ' ').slice(0, 200)}`)
  // border-box：栏宽必须含 1px 边框，否则主内容与边框重叠 1px
  yes(/box-sizing:\s*border-box/.test(rail), '.app-rail 用 border-box（width 含右边框）')
}

console.log('\n== 3) 悬停预览不写偏好、不改常驻状态 ==')
{
  const enter = fnBody(src, 'onRailEnter')
  const leave = fnBody(src, 'onRailLeave')
  yes(enter.length > 0 && leave.length > 0, '找到 onRailEnter / onRailLeave 函数体')
  for (const [name, body] of [['onRailEnter', enter], ['onRailLeave', leave]] as const) {
    yes(!body.includes('saveRailCollapsed'), `${name} 不调用 saveRailCollapsed（悬停不是用户偏好）`)
    yes(!body.includes('COLLAPSED_KEY'), `${name} 不碰 COLLAPSED_KEY`)
    yes(!body.includes('collapsed.value ='), `${name} 不改常驻 collapsed（只切 railPeekOpen）`)
    yes(body.includes('railPeekOpen.value'), `${name} 只操作临时预览态 railPeekOpen`)
    // 2026-11-17 追加：开/收定时器必须走模块级 scheduleRailPeek。
    // 若改回组件内 setTimeout + onUnmounted 清理，「点菜单后快速移出」会把
    // 收回定时器随卸载杀掉，rail 永久卡 232 —— 只有 runtime 的 rapid-leave
    // 场景能抓到（80ms 窗口）。这里钉静态形状，失败早于跑浏览器。
    yes(body.includes('scheduleRailPeek'), `${name} 定时器走模块级 scheduleRailPeek（组件内 setTimeout 会被重挂卸载清掉）`)
    yes(!/setTimeout\(/.test(body), `${name} 函数体内不得直接 setTimeout（必须经 scheduleRailPeek）`)
  }
  // saveRailCollapsed 已删除（d7de49c8 后零调用死函数）：整文件不得再声明它
  yes(!/function saveRailCollapsed/.test(src), 'saveRailCollapsed 死函数已删（悬停不写偏好的遗留）')
}

console.log('\n== 4) 视觉窄栏排除预览态；布局窄栏只看常驻状态 ==')
{
  const layout = /const railLayoutNarrow = computed\(\(\) =>([^\n]+)\)/.exec(src)?.[1] ?? ''
  const visual = /const railNarrow = computed\(\(\) =>([^\n]+)\)/.exec(src)?.[1] ?? ''
  yes(layout.includes('collapsed.value') && layout.includes('isRailForcedNarrow.value'),
    `railLayoutNarrow = 常驻偏好 + 视口强制（实得 ${layout.trim()}）`)
  yes(visual.includes('railLayoutNarrow.value') && visual.includes('!railPeekOpen.value'),
    `railNarrow = 布局窄栏且未预览（实得 ${visual.trim()}）`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
console.log('全部通过')

/**
 * 变异验证记录（2026-11-17，每条都在文件上实际改坏后确认本守卫转红）：
 *  A. `.app-rail` 的 position: fixed → sticky            ⇒ 第 2 组红
 *  B. onRailEnter 里加 `collapsed.value = false`          ⇒ 第 3 组红
 *  C. railNarrow 改回 `collapsed.value || isRailForcedNarrow.value` ⇒ 第 4 组红
 *  D. 模板删掉 'is-peeking': railPeekOpen                  ⇒ 第 1 组红
 *  E. `.app-shell.is-rail-layout-narrow` padding 改 65px   ⇒ 第 2 组红
 *  F. onRailEnter/Leave 的 scheduleRailPeek 改回组件内 setTimeout ⇒ 第 3 组红
 *     （同型变异 3b 在 runtime 实测：杀收回路径 ⇒ rapid-leave 卡 232，
 *      变异 4 禁安全网 ⇒ 同卡。两条防线缺一不可，静态钉形状、runtime 钉行为。）
 *  G. 恢复 function saveRailCollapsed 声明                  ⇒ 第 3 组红
 */
