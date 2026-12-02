/**
 * AI 助手操作权限浮层的关闭按钮形状守卫。
 *
 * 背景：浮层是 AiPermissionsOverlay.vue（子组件），却复用了 Dock 的
 * `scoped .ai-icon-btn`。Vue scoped 选择器带 data-v 属性，命中不了子组件
 * 节点，实测 × 回退为浏览器默认按钮（2px outset / #efefef / cursor:default）。
 *
 * 本守卫钉三件事：
 *   1. `.ai-icon-btn` 的视觉规则只在 theme.css / dark.css 各存在一份；
 *      Dock 的 scoped 块里不能留第二份手写实现（两份必然漂移）。
 *   2. 全局规则覆盖默认按钮皮肤：无边框、32×32 命中区、圆角、手型光标、
 *      语义色、hover/active 与键盘 focus-visible 反馈。
 *   3. 权限浮层没有「全部关闭」动作、旧双语文案键与残留样式；历史浮层的
 *      关闭按钮仍带可读名称。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ai-permissions-close-style.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { parse as parseSfc } from '@vue/compiler-sfc'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const overlay = read('src/components/assistant/AiPermissionsOverlay.vue')
const dock = read('src/components/assistant/AiAssistantDock.vue')
const theme = read('src/styles/theme.css')
const dark = read('src/styles/dark.css')
const zh = read('src/locales/zh-CN/aiAssistant.ts')
const en = read('src/locales/en/aiAssistant.ts')
const manualZh = read('../docs/user-manual.md')
const manualEn = read('../docs/user-manual.en.md')

const cssOf = (sfc: string): string =>
  parseSfc(sfc).descriptor.styles.map((style) => style.content).join('\n')
const dockCss = cssOf(dock)
const overlayCss = cssOf(overlay)

/** 按类名取 CSS 规则体；找不到返回空串，交给下面的具体断言判红。 */
function ruleBody(css: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = new RegExp(`(^|\\n)\\s*${escaped}\\s*\\{([^}]*)\\}`).exec(css)
  return match?.[2] ?? ''
}
const declarations = (body: string): Map<string, string> => {
  const out = new Map<string, string>()
  for (const decl of body.split(';')) {
    const colon = decl.indexOf(':')
    if (colon < 0) continue
    out.set(decl.slice(0, colon).trim().toLowerCase(), decl.slice(colon + 1).trim())
  }
  return out
}

console.log('\n== 1) 图标按钮样式是跨组件的全局单一真源 ==')
const baseRule = ruleBody(theme, '.ai-icon-btn')
const base = declarations(baseRule)
yes(baseRule.length > 0, 'theme.css 定义 .ai-icon-btn（子组件也能命中）')
yes(!/\.ai-icon-btn\s*\{/.test(dockCss), 'Dock scoped 样式不再重复定义 .ai-icon-btn')
for (const [prop, value] of [
  ['display', 'inline-flex'],
  ['width', '32px'],
  ['height', '32px'],
  ['padding', '0'],
  ['border', '0'],
  ['border-radius', 'var(--mp-radius-sm)'],
  ['background', 'transparent'],
  ['color', 'var(--mp-color-text-secondary)'],
  ['cursor', 'pointer'],
  ['font-size', '16px'],
]) {
  yes(base.get(prop) === value, `全局按钮 ${prop}: ${value}（实际 ${base.get(prop) ?? '缺失'}）`)
}
yes(
  /\.ai-icon-btn:hover\s*,\s*\.ai-icon-btn\.active\s*\{[^}]*background:\s*var\(--mp-color-bg-page\)/.test(theme),
  'hover / active 用与所在面有对比的语义底色',
)
yes(
  /\.ai-icon-btn:hover\s*,\s*\.ai-icon-btn\.active\s*\{[^}]*color:\s*var\(--mp-color-text-primary\)/.test(theme),
  'hover / active 提亮文字色',
)
yes(
  /\.ai-icon-btn:hover\s*,\s*\.ai-icon-btn\.active\s*\{[^}]*transition:[^;]*background-color/.test(theme)
    || /\.ai-icon-btn\s*\{[^}]*transition:[^;]*background-color/.test(theme),
  '颜色反馈有过渡，不是瞬时跳变',
)
yes(
  /\.ai-icon-btn:focus-visible\s*\{[^}]*outline:\s*2px solid var\(--mp-color-primary\)/.test(theme),
  '键盘焦点可见且沿用主色 focus ring',
)
yes(
  /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[^}]*\.ai-icon-btn\s*\{[^}]*transition:\s*none\s*!important/.test(theme),
  '减少动效时关闭图标按钮的颜色过渡',
)
yes(
  /:root\[data-theme="dark"\]\s+\.ai-icon-btn\s*\{[^}]*color:\s*var\(--mp-color-text-secondary\)/.test(dark),
  '深色主题沿用同一套语义色',
)
yes(
  /:root\[data-theme="dark"\]\s+\.ai-icon-btn:hover\s*,[\s\S]{0,120}\.active\s*\{[^}]*background:\s*var\(--mp-color-bg-page\)/.test(dark),
  '深色主题 hover / active 背景可达',
)

const headRule = declarations(ruleBody(theme, '.ai-history-head'))
yes(headRule.size > 0, 'theme.css 定义 .ai-history-head（权限子组件也能命中）')
yes(!/\.ai-history-head\s*\{/.test(dockCss), 'Dock scoped 不再重复定义 .ai-history-head')
for (const [prop, value] of [
  ['display', 'flex'],
  ['align-items', 'center'],
  ['justify-content', 'space-between'],
]) {
  yes(headRule.get(prop) === value, `标题行 ${prop}: ${value}（实际 ${headRule.get(prop) ?? '缺失'}）`)
}

console.log('\n== 2) 权限浮层不再提供批量关闭入口 ==')
const overlayTemplate = parseSfc(overlay).descriptor.template?.content ?? ''
yes(!/permissionDisableAll|全部关闭|Disable all/.test(overlayTemplate),
  '权限浮层模板没有「全部关闭」按钮文案')
yes(!/function\s+disableAll|ai-permission-acts/.test(overlay),
  '权限浮层没有批量关闭函数与操作栏')
yes(!/\.ai-permission-acts\s*\{/.test(overlayCss),
  '权限浮层没有残留的操作栏样式')
yes(!/permissionDisableAll\s*:/.test(zh + en), '中英目录删除了未消费的批量关闭文案键')
yes(!/permissionDisableAll/.test(manualZh + manualEn), '用户手册不再描述批量关闭按钮')
yes(
  /开关|switches/i.test(manualZh) && /开关|switches/i.test(manualEn),
  '手册仍说明逐项开关（防止整段权限说明被误删）',
)

console.log('\n== 3) 两个浮层的关闭按钮语义完整 ==')
const closeButtons = [...overlayTemplate.matchAll(/<button\b[\s\S]*?<\/button>/g)].map((m) => m[0])
yes(closeButtons.length === 1, `权限浮层恰好一个按钮（实际 ${closeButtons.length}）`)
yes(
  closeButtons.length === 1 && /class="ai-icon-btn"/.test(closeButtons[0])
    && /:aria-label="t\('aiAssistant\.close'\)"/.test(closeButtons[0])
    && /closeAssistantPermissions\(\)/.test(closeButtons[0]),
  '权限浮层 × 复用系统图标按钮、可读名称与关闭动作',
)
const dockTemplate = parseSfc(dock).descriptor.template?.content ?? ''
const historyHead = /<div class="ai-history-head">[\s\S]*?<\/div>/.exec(dockTemplate)?.[0] ?? ''
yes(
  /class="ai-icon-btn"/.test(historyHead)
    && /:aria-label="t\('aiAssistant\.close'\)"/.test(historyHead),
  '历史浮层关闭按钮也有可读名称',
)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.error('有断言失败')
  process.exit(1)
}
console.log('全部通过')
