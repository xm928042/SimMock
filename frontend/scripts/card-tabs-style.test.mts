/**
 * 卡片头部页签共享样式守卫（2026-11-18）。
 *
 * 四组使用者：ExampleEditor 顶层（匹配条件/响应/前置/后置）、项目设置、
 * 系统设置、个人中心。要求：hover 有淡底块；选中字色/下划线与响应区页签同口径。
 * 视觉规则只在 theme.css 写一份，组件通过共享类 mp-card-tabs 接入。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/card-tabs-style.test.mts
 */
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

let pass = 0, fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function ruleOf(css: string, selector: string): string {
  const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const at = stripped.indexOf(selector)
  if (at < 0) return ''
  const open = stripped.indexOf('{', at), close = stripped.indexOf('}', open)
  return stripped.slice(open + 1, close)
}

const SRC = new URL('../src/', import.meta.url)
const THEME = readFileSync(new URL('styles/theme.css', SRC), 'utf8')

// 1) views 下的页签都是卡片头部页签：必须接入共享类，否则新增页面会静默掉回默认样式。
const viewDir = new URL('views/', SRC)
for (const name of readdirSync(viewDir)) {
  if (!name.endsWith('.vue')) continue
  const src = readFileSync(join(viewDir.pathname, name), 'utf8')
  for (const tag of src.matchAll(/<el-tabs\b[^>]*>/g)) {
    yes(tag[0].includes('mp-card-tabs'), `${name} 的 el-tabs 挂 mp-card-tabs`)
  }
}

// 2) 工作台里的第 4 组（ExampleEditor 顶层页签）。
const EXAMPLE = readFileSync(new URL('components/workbench/ExampleEditor.vue', SRC), 'utf8')
const eeTabs = /<el-tabs\b[^>]*class="[^"]*ee-tabs[^"]*"[^>]*>/.exec(EXAMPLE)?.[0] ?? ''
yes(eeTabs.includes('mp-card-tabs'), 'ExampleEditor 顶层 ee-tabs 挂 mp-card-tabs')

// 3) 视觉规则：hover 底块 + 选中色（字色与滑动下划线同一 token）。
//    几何与响应区页签对齐：实测 .ee-sub-tab 是 31px 高、左右内距 12px；
//    EP 默认 40px 高 / 20px 内距会让 hover 块明显更大一圈。
const item = ruleOf(THEME, '.mp-card-tabs .el-tabs__item')
yes(/height:\s*31px/.test(item), '页签高度 31px（与响应区 hover 块同高）')
yes(/padding:\s*0 12px/.test(item), '左右内距 12px（与响应区 hover 块同宽口径）')
// EP 的完整规则是 `.el-tabs--top > .el-tabs__header .el-tabs__item:nth-child(2)`
// （特异性 0,5,0），只写 `.mp-card-tabs .el-tabs__item:nth-child(2)`（0,3,0）
// 压不过：实测首尾 padding 仍是 0，hover 块窄 12px。必须用同款层级再高一级。
const first = ruleOf(THEME, '.mp-card-tabs.el-tabs--top .el-tabs__header .el-tabs__item:nth-child(2)')
yes(/padding-left:\s*12px/.test(first), '首个页签补齐左内距（否则 hover 块窄 12px）')
const last = ruleOf(THEME, '.mp-card-tabs.el-tabs--top .el-tabs__header .el-tabs__item:last-child')
yes(/padding-right:\s*12px/.test(last), '末个页签补齐右内距（否则 hover 块窄 12px）')
// 补齐后设置页 Tab 条内距同步收回，首 tab 文字仍落在原来的 20px 基线。
const header = ruleOf(THEME, '.set-page .el-tabs__header')
yes(/padding:\s*0 8px/.test(header), '设置页 Tab 条内距 8px，首 tab 文字不偏移')
const hover = ruleOf(THEME, '.mp-card-tabs .el-tabs__item:hover')
yes(/background:\s*var\(--code-bg-hover\)/.test(hover), '页签 hover 有主题 token 淡底块')
const active = ruleOf(THEME, '.mp-card-tabs .el-tabs__item.is-active')
yes(/color:\s*var\(--code-tok-key\)/.test(active), '选中页签字色与响应区页签同口径（--code-tok-key）')
const bar = ruleOf(THEME, '.mp-card-tabs .el-tabs__active-bar')
yes(/background-color:\s*var\(--code-tok-key\)/.test(bar), '选中下划线用同一 token')

// 4) 暗色主题：dark.css 的 `:root[data-theme="dark"] .el-tabs__item.is-active`
//    比 .mp-card-tabs 前缀多一级特异度，会把选中字色压回纸色（实测 rgb(233,231,226)）。
//    必须补一条同前缀 + .mp-card-tabs 的规则。
const DARK = readFileSync(new URL('styles/dark.css', SRC), 'utf8')
const darkActive = ruleOf(DARK, ':root[data-theme="dark"] .mp-card-tabs .el-tabs__item.is-active')
yes(/color:\s*var\(--code-tok-key\)/.test(darkActive), '暗色主题选中字色同样用 --code-tok-key')

// 顶层「前置/后置步骤」页签的计数用胶囊徽标（与 Headers/Params 同一形态），
// 不再把 (0) 写进文案——两种计数展示并存就是用户说的「不统一」。
{
  const editor = readFileSync(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
  for (const [name, label] of [['pre', '前置'], ['post', '后置']] as const) {
    const block = new RegExp(`name="${name}"[\\s\\S]*?<template #label>([\\s\\S]*?)</template>`).exec(editor)?.[1] ?? ''
    yes(/ee-cnt/.test(block), `${label}步骤页签用胶囊徽标（与子页签同款）`)
    yes(!/\{ n:/.test(block), `${label}步骤页签不再把计数写进括号文案`)
  }
  // 顶层四条 tab 的选中线必须只覆盖文字：EP 的 active-bar 宽度把胶囊徽标也算进去
  // （用户实测：Pre-steps ① 的蓝线伸到徽标下面）。改为文字 span 上的 ::after。
  const labCount = (editor.match(/class="ee-top-tab-label"/g) || []).length
  yes(labCount >= 4, '四个顶层页签都走 label 插槽（文字可单独定位）')
  yes(/\.ee-tabs \.el-tabs__active-bar\s*\{[^}]*display:\s*none/.test(THEME),
      '停用 EP active-bar（它把徽标算进线宽）')
  yes(/\.ee-tabs \.el-tabs__item\.is-active \.ee-top-tab-text::after/.test(editor),
      '顶层选中线挂在文字 span 上（与徽标脱钩）')
  yes(/\.ee-top-tab-text\s*\{[^}]*align-self:\s*stretch/.test(editor),
      '文字 span 撑满 item 高度（线才能贴底）')
  yes(/\.ee-tabs \.el-tabs__item\.is-active \.ee-top-tab-text::after\s*\{[^}]*bottom:\s*0/.test(editor),
      '顶层选中线贴 item 底边（bottom:0，不悬空）')
  const en = readFileSync(new URL('../src/locales/en/exampleEditor.ts', import.meta.url), 'utf8')
  yes(/preSteps:\s*'Pre-steps'/.test(en) && /postSteps:\s*'Post-steps'/.test(en),
      'en 文案去掉 {n}（计数改由徽标承担）')
}

if (fails > 0) { console.error(`\n${fails} 条断言失败`); process.exitCode = 1 }
else console.log(`\n${pass} 条断言全部通过`)
