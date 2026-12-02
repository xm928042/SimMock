/**
 * 操作弹窗 · 数据源来源标识守卫（2026-11-16）。
 *
 * 系统数据源（preset_id 非空）由系统预设托管：
 *   - 选项带 `[系统] ` 前缀（走 i18n，不硬编码中文）；
 *   - 预设停用或自身停用时选项禁用；
 *   - 选中停用项时表单下方给出警告（保存/执行由后端闸兜底）。
 *
 * 跑法：cd frontend && node --experimental-strip-types --import ./scripts/register-guard-hook.mjs scripts/bank-op-ds-source.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`) }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const strip = (s: string) => s
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/(^|[^:])\/\/[^\n]*/g, '$1')

const view = strip(read('src/components/workbench/BankOpDialog.vue'))
const zh = read('src/locales/zh-CN/bankOp.ts')
const en = read('src/locales/en/bankOp.ts')

// ---- 1) 选项：来源前缀 + 禁用条件 ----
console.log('\n== 1) 数据源选项 ==')
yes(/d\.source === 'system'/.test(view), '选项按 source 判定系统行')
yes(/t\('bankOp\.systemPrefix'\)/.test(view), '前缀走 i18n（bankOp.systemPrefix）')
yes(/d\.preset_enabled === false \|\| d\.is_enabled === false/.test(view), ':disabled 同时看预设停用与自身停用')
yes(!view.includes('[系统]'), '模板不硬编码中文前缀')

// ---- 2) 选中停用项的警告 ----
console.log('\n== 2) 停用警告 ==')
yes(/selectedDsDisabledReason/.test(view), '有选中项告警计算（selectedDsDisabledReason）')
yes(/preset_enabled === false[\s\S]{0,160}?dsPresetDisabledWarn/.test(view), '预设停用文案')
yes(/is_enabled === false[\s\S]{0,160}?dsDisabledWarn/.test(view), '数据源停用文案')
yes(/v-if="selectedDsDisabledReason"/.test(view), '告警按计算值渲染')

// ---- 3) i18n 键 ----
console.log('\n== 3) i18n ==')
yes(zh.includes("systemPrefix: '[系统] '"), 'zh systemPrefix 带方括号与尾空格')
yes(en.includes("systemPrefix: '[System] '"), 'en systemPrefix 带方括号与尾空格')
yes(zh.includes('dsPresetDisabledWarn:'), 'zh 预设停用文案存在')
yes(en.includes('dsPresetDisabledWarn:'), 'en 预设停用文案存在')
yes(zh.includes('dsDisabledWarn:'), 'zh 数据源停用文案存在')
yes(en.includes('dsDisabledWarn:'), 'en 数据源停用文案存在')

console.log(`\n${fails ? '有失败：' : '全部通过：'}${pass} passed, ${fails} failed`)
process.exit(fails ? 1 : 0)
