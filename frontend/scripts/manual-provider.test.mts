/**
 * 手册抽屉全局化守卫（Task 12）。
 *
 * 迁移目标：抽屉从 AppShell 提到 App.vue，`provide('openManual')` 也跟着上移，
 * 这样登录后的**任何**页面（包括不在 AppShell 里的助手面板）都能打开手册。
 *
 * 这里钉的是「真源只有一个」：
 *   - App.vue 提供 openManual + 渲染抽屉；
 *   - AppShell 不再 provide / 不再渲染（两处 provide 会按组件树取最近的那个，
 *     表现是「从某些页面点手册没反应」，而不是报错）；
 *   - 三个消费点的注入键必须与 provide 的字符串逐字相同（改名只改一边是静默失效）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

/**
 * 只看代码行：注释里写 `provide('openManual')` 说明「它已经搬走了」是正常的，
 * 把注释算进来会让守卫对着说明文字报假红（本仓已踩过：形状守卫跟着实现烂掉）。
 */
const codeOnly = (src: string) =>
  src
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|<!--|--)/.test(line))
    .join('\n')

const app = read('src/App.vue')
const appCode = codeOnly(app)
const shell = read('src/components/AppShell.vue')
const shellCode = codeOnly(shell)
const store = read('src/stores/manual.ts')
const help = read('src/components/common/HelpIcon.vue')
const editor = read('src/components/workbench/ExampleEditor.vue')

console.log('\n== App.vue 成为唯一真源 ==')
yes(/useManualStore\(\)/.test(app), 'App.vue 使用 useManualStore')
yes(/ManualDrawer\.vue'/.test(app), 'App.vue 引入 ManualDrawer')
yes(/<(ManualDrawer|manual-drawer)\b/.test(app), 'App.vue 渲染手册抽屉')
yes(/provide\(\s*['"]openManual['"]/.test(appCode), 'App.vue 提供 openManual')
yes(/manual\.close\(\)/.test(app), 'App.vue 在路由变化时关闭抽屉')

console.log('\n== AppShell 不再持有抽屉 ==')
yes(!/provide\(\s*['"]openManual['"]/.test(shellCode), 'AppShell 不再 provide openManual（两处真源会按树取最近）')
yes(!/<(ManualDrawer|manual-drawer)\b/.test(shell), 'AppShell 不再渲染手册抽屉')
yes(/useManualStore\(\)/.test(shell), 'AppShell 改用 useManualStore')
yes(!/manualAnchor/.test(shell), 'AppShell 不再持有 anchor 状态')

console.log('\n== store 接口 ==')
yes(/useManualStore/.test(store), '导出了 useManualStore')
for (const name of ['visible', 'anchor', 'open', 'close']) {
  yes(new RegExp(`\\b${name}\\b`).test(store), `store 暴露 ${name}`)
}

console.log('\n== 注入键三处逐字一致 ==')
yes(/inject\b[\s\S]{0,80}['"]openManual['"]/.test(help), 'HelpIcon 仍注入 openManual')
yes(/inject\b[\s\S]{0,80}['"]openManual['"]/.test(editor), 'ExampleEditor 仍注入 openManual')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
