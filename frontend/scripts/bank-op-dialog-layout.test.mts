/**
 * 数据银行「新建操作 / 编辑操作」弹窗一屏兼容守卫（2026-11-18）。
 *
 * BankOpDialog 是 append-to-body Teleport 弹窗，scoped 样式打不到；高度链必须写在
 * 全局 theme.css：外层 flex column + max-height，body 吃剩余高度并内部滚动，footer 常驻。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/bank-op-dialog-layout.test.mts
 */
import { readFileSync } from 'node:fs'

const DLG = readFileSync(new URL('../src/components/workbench/BankOpDialog.vue', import.meta.url), 'utf8')
const THEME = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')

let pass = 0, fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = DLG.slice(0, DLG.indexOf('>', DLG.indexOf('<el-dialog')))
yes(/class="db-op-dialog"|custom-class="db-op-dialog"/.test(root), 'BankOpDialog 根 el-dialog 挂 db-op-dialog')

const css = THEME.replace(/\/\*[\s\S]*?\*\//g, '')

function ruleOf(selector: string): string {
  const at = css.indexOf(selector)
  if (at < 0) return ''
  const open = css.indexOf('{', at)
  const close = css.indexOf('}', open)
  return css.slice(open + 1, close)
}

const outer = ruleOf('.db-op-dialog')
yes(/display:\s*flex/.test(outer), '外层 display:flex')
yes(/flex-direction:\s*column/.test(outer), '外层 flex-direction:column')
// 一屏口径：高度上限与上下外边距必须配套（EP 默认 margin-bottom 50px 会撑出
// .el-overlay 滚动条：900px 视口下 bottom=867 + 50 = 917）。
yes(/max-height:\s*calc\(100dvh - 48px\)/.test(outer), '外层 max-height 限制在一屏内')
yes(/margin:\s*24px auto !important/.test(outer), '外层上下 margin 与高度上限配套')

const body = ruleOf('.db-op-dialog .el-dialog__body')
yes(/flex:\s*1/.test(body), 'body flex:1 吃满剩余高度')
yes(/min-height:\s*0/.test(body), 'body min-height:0 允许收缩')
yes(/overflow-y:\s*auto/.test(body), 'body 自身纵向滚动')

const footer = ruleOf('.db-op-dialog .el-dialog__footer')
yes(/flex:\s*none/.test(footer), 'footer flex:none 常驻底部')

const scoped = DLG.slice(DLG.indexOf('<style scoped>'))
yes(!/db-op-dialog/.test(scoped), '高度链不在组件 scoped（Teleport 后打不到）')

if (fails > 0) {
  console.error(`\n${fails} 条断言失败`)
  process.exitCode = 1
} else {
  console.log(`\n${pass} 条断言全部通过`)
}
