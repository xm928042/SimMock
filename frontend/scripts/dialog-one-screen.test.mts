/**
 * 一屏弹窗高度链守卫（数据银行操作 + 个人 AI 配置）。
 * Teleport 弹窗的 scoped 样式打不到 body 内部，高度链必须在 theme.css 全局写。
 * 跑法：cd frontend && node --experimental-strip-types scripts/dialog-one-screen.test.mts
 */
import { readFileSync } from 'node:fs'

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
const THEME = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
// 一屏的判据是「弹窗含外边距的高度 ≤ 视口」：EP 默认 margin 是 `15vh auto 50px`，
// 只覆盖 margin-top 时底部 50px 仍会撑出 .el-overlay 滚动条（实测 900px 视口
// 下弹窗 bottom=867 + 50 = 917）。所以上下边距必须一起覆盖，高度上限按同一口径算。
for (const cls of ['db-op-dialog', 'pa-config-dialog']) {
  const outer = ruleOf(THEME, `.${cls}`)
  yes(/margin:\s*24px auto !important/.test(outer), `${cls} 上下外边距都是 24px（底部 50px 会撑出外层滚动条）`)
  yes(/max-height:\s*calc\(100dvh - 48px\)/.test(outer), `${cls} 高度上限 = 视口 − 上下边距`)
}
const BANK = readFileSync(new URL('../src/components/workbench/BankOpDialog.vue', import.meta.url), 'utf8')
const AI = readFileSync(new URL('../src/components/assistant/PersonalAiSettingsContent.vue', import.meta.url), 'utf8')
for (const [name, src, cls] of [['数据银行操作', BANK, 'db-op-dialog'], ['个人 AI 配置', AI, 'pa-config-dialog']] as const) {
  const root = src.slice(0, src.indexOf('>', src.indexOf('<el-dialog')))
  yes(new RegExp(`class="${cls}"`).test(root), `${name}弹窗根挂 ${cls}`)
  const outer = ruleOf(THEME, `.${cls}`)
  yes(/display:\s*flex/.test(outer) && /flex-direction:\s*column/.test(outer), `${name}外层 flex column`)
  const body = ruleOf(THEME, `.${cls} \.el-dialog__body`)
  yes(/flex:\s*1/.test(body) && /min-height:\s*0/.test(body) && /overflow-y:\s*auto/.test(body), `${name}正文吃满剩余高度且内部滚`)
  const footer = ruleOf(THEME, `.${cls} \.el-dialog__footer`)
  yes(/flex:\s*none/.test(footer), `${name}footer 常驻底部`)
  yes(!/<style scoped>[\s\S]*\.[a-z-]*dialog/.test(src) || !src.slice(src.indexOf('<style scoped>')).includes(cls),
      `${name}高度链不在组件 scoped`)
}
if (fails > 0) { console.error(`\n${fails} 条断言失败`); process.exitCode = 1 }
else console.log(`\n${pass} 条断言全部通过`)
