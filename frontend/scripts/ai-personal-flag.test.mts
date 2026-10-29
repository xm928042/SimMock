/**
 * 管理端「个人可用」开关守卫（Task 14）。
 *
 * 这条开关是个人 AI 配置的**唯一授权入口**：管理员不打开它，用户在
 * 「AI 助手配置」里就一份可选配置都没有。所以它必须：
 *   - 真的调 PUT /ai-providers/{id}（只画个 switch 不改后端等于没授权）；
 *   - 失败时把行数据回滚（否则界面显示已开启、后端仍是关闭）；
 *   - 文案走 i18n（列名与提示都在表格里，硬编码中文会被 CJK 守卫单独抓）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import enSettings from '../src/locales/en/settings.ts'
import zhSettings from '../src/locales/zh-CN/settings.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

const view = read('src/views/SystemSettingsView.vue')
const api = read('src/api/aiProviders.ts')

console.log('\n== 表格列与开关 ==')
yes(/t\('settings\.colPersonalUse'\)/.test(view), '列名走 i18n 的 settings.colPersonalUse')
yes(/<el-switch[\s\S]{0,200}row\.allow_personal_use/.test(view), '开关绑定行的 allow_personal_use')
yes(/onTogglePersonalUse/.test(view), '切换走 onTogglePersonalUse')

console.log('\n== 真接线与失败回滚 ==')
yes(/updateAIProvider\([^)]*allow_personal_use/.test(view), '切换时调 updateAIProvider 并带 allow_personal_use')
yes(/allow_personal_use\s*=\s*prev/.test(view), '失败时回滚行数据（否则界面与后端不一致）')
yes(/personalUseFailed/.test(view), '失败提示走 i18n')

console.log('\n== 类型 ==')
yes(/allow_personal_use\??:\s*boolean/.test(api), 'AIProvider / Payload 类型里有 allow_personal_use')

console.log('\n== 双语文案 ==')
const zh = zhSettings as Record<string, string>
const en = enSettings as Record<string, string>
const required = ['colPersonalUse', 'personalUseHint', 'personalUseSaved', 'personalUseFailed']
const missZh = required.filter((k) => !(k in zh))
const missEn = required.filter((k) => !(k in en))
yes(missZh.length === 0, missZh.length === 0 ? '中文键齐全' : `中文缺键：${missZh.join(', ')}`)
yes(missEn.length === 0, missEn.length === 0 ? '英文键齐全' : `英文缺键：${missEn.join(', ')}`)
yes(/t\('settings\.personalUseHint'\)/.test(view), '开关提示走 i18n 的 settings.personalUseHint')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
