/**
 * 响应区「响应头 / 响应体」「Header / Query」页签选中态守卫（2026-11-18）。
 * 与请求区 HttpTabs 同一口径：选中项要有圆角浅底 + 主题色下划线，徽标随选中换色；
 * 只查源码形状（组件无运行时导出）；跑法：cd frontend && node --experimental-strip-types scripts/response-tabs-selected-bg.test.mts
 */
import { readFileSync } from 'node:fs'

let pass = 0, fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function ruleOf(src: string, selector: string): string {
  const stripped = src.replace(/\/\*[\s\S]*?\*\//g, '')
  const at = stripped.indexOf(selector)
  if (at < 0) return ''
  const open = stripped.indexOf('{', at)
  const close = stripped.indexOf('}', open)
  return stripped.slice(open + 1, close)
}

const req = readFileSync(new URL('../src/components/common/HttpTabs.vue', import.meta.url), 'utf8')
const example = readFileSync(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')

const reqOn = ruleOf(req, '.htt-tab.is-on')
yes(!/background\s*:/.test(reqOn), '请求页签选中态不加整块底色（只字色+下划线）')
const exOn = ruleOf(example, '.ee-sub-tabs--in-card .ee-sub-tab.is-on')
yes(!/background\s*:/.test(exOn), '响应头/体选中态不加整块底色')
const exMatchOn = ruleOf(example, '.ee-sub-tab.is-on')
yes(!/background\s*:/.test(exMatchOn), 'Header/Query 选中态不加整块底色')
// 下划线与菜单 el-tabs 同口径：宽度 = label 文字宽。两个子页签的文字各自包在
// label span 内画线（按钮里的计数徽标即使 is-blank 隐藏也占 20px + gap 6px，
// 按按钮宽度算会拖出 26px，与菜单 active-bar 不一致）。
yes(/<span class="ee-sub-tab-label">\{\{ o\.label \}\}<\/span>/.test(example),
    '子页签文字单独包在 ee-sub-tab-label 内')
yes(/\.ee-sub-tab-label\s*\{[^}]*display:\s*inline-flex/.test(example)
    && /\.ee-sub-tab-label\s*\{[^}]*align-self:\s*stretch/.test(example)
    && /\.ee-sub-tab-label\s*\{[^}]*position:\s*relative/.test(example),
    '子页签 label 撑满按钮内容盒高度并作为下划线定位基准（线下不悬空）')
yes(/\.ee-sub-tab\.is-on \.ee-sub-tab-label::after\s*\{[^}]*left:\s*0[^}]*right:\s*0/.test(example),
    'Header/Query 下划线贴 label（与文字等宽）')
yes(/\.ee-sub-tabs--in-card \.ee-sub-tab\.is-on \.ee-sub-tab-label::after\s*\{[^}]*background:\s*var\(--code-tok-key\)/.test(example),
    '响应头/体下划线贴 label 且用主题 token')
yes(/\.ee-card-dark \.ee-sub-tab\.is-on \.ee-sub-tab-label::after\s*\{[^}]*background:\s*var\(--code-tok-key\)/.test(example),
    'Header/Query（深色卡）下划线贴 label 且用主题 token')
// 无计数时徽标零宽不占位（文字在按钮底块里居中）；有计数时 max-width 过渡展开，
// 勾选/取消不再瞬移 tab 名。间距必须用 margin：flex gap 在零宽徽标上仍占 6px。
yes(/\.ee-cnt\.is-blank[^{]*\{[^}]*max-width:\s*0/.test(example)
    && !/\.ee-cnt\.is-blank[^{]*\{[^}]*visibility:/.test(example)
    && !/\.ee-cnt\.is-blank[^{]*\{[^}]*display:\s*none/.test(example),
    '无计数徽标零宽不占位（文字在按钮底块里居中）')
yes(/\.ee-cnt\s*\{[^}]*transition:[^}]*max-width/.test(example),
    '徽标宽度可过渡（勾选/取消不跳闪）')
yes(/\.ee-sub-tab\s*\{[^}]*gap:\s*0/.test(example) && /\.ee-cnt\s*\{[^}]*margin-left:/.test(example),
    '徽标间距用 margin 而非 flex gap（零宽时不留空隙）')
for (const [name, src] of [['请求页签', req], ['响应区页签', example]] as const) {
  yes(!/\.(htt-tab|ee-sub-tab)\.is-on::after\s*\{/.test(src),
      `${name}不在按钮自身画 ::after 下划线（否则按按钮宽度算）`)
}

// hover 底块：用户要的是「鼠标移上去有一层淡淡的底」，不是选中态整块底色。
// 请求页签是基准；响应区的两套页签（深色卡内 / 卡头内）都要同款底块。
const hoverGroups: Array<[string, string, string]> = [
  ['请求页签', req, '.htt-tab:hover'],
  ['响应区基础页签', example, '.ee-sub-tab:hover'],
  ['响应头/体页签', example, '.ee-sub-tabs--in-card .ee-sub-tab:hover'],
  ['Header/Query 页签', example, '.ee-card-dark .ee-sub-tab:hover'],
]
// 必须是 background-color：选中态的下划线是 background-image，hover 若用
// background shorthand 会把背景图清掉（同元素同时 hover + is-on）。
for (const [name, src, selector] of hoverGroups) {
  yes(/background-color\s*:\s*var\(--(code|mp)-[a-z-]+\)/.test(ruleOf(src, selector)),
      `${name} hover 有主题 token 底块（${selector}）`)
}

if (fails > 0) {
  console.error(`\n${fails} 条断言失败`)
  process.exitCode = 1
} else {
  console.log(`\n${pass} 条断言全部通过`)
}
