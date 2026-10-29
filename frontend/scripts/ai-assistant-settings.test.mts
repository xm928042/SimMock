/**
 * 个人 AI 配置对话框守卫（Task 13）。
 *
 * 用户菜单里的「AI 助手配置」必须真的接上两条接口：读可选列表
 * （GET /users/me/ai-configs）与保存选择（PUT /users/me/ai-config）。
 * 只画对话框不接线是最容易漏的一步 —— 构建绿、类型绿，点保存什么也不发生。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import enAssistant from '../src/locales/en/aiAssistant.ts'
import zhAssistant from '../src/locales/zh-CN/aiAssistant.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const codeOnly = (src: string) =>
  src
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|<!--|--)/.test(line))
    .join('\n')

const shellCode = codeOnly(read('src/components/AppShell.vue'))
const appCode = codeOnly(read('src/App.vue'))
const dialog = read('src/components/assistant/PersonalAiSettings.vue')
const dialogCode = codeOnly(dialog)
const api = read('src/api/aiProviders.ts')

console.log('\n== 用户菜单入口 ==')
yes(/<el-dropdown-item[^>]*command="ai"/.test(shellCode), '用户菜单有 command="ai" 的项')
// 对话框挂在 App.vue（助手面板的「去设置」也用同一个）：挂在 AppShell 里
// 的话，非 AppShell 页面上的助手面板打不开它，而且 /settings 是管理员路由。
yes(/provide\(['"]openPersonalAiSettings['"]/.test(appCode), 'App.vue 提供 openPersonalAiSettings')
yes(/<PersonalAiSettings\b/.test(appCode), 'App.vue 渲染 <PersonalAiSettings>')
yes(/inject\b[\s\S]{0,160}['"]openPersonalAiSettings['"]/.test(shellCode), 'AppShell 通过注入打开对话框')
yes(/cmd === 'ai'/.test(shellCode), 'handleMenuCmd 处理 ai 命令')

console.log('\n== 对话框接线 ==')
yes(/listMyAIConfigs\(/.test(dialogCode), '读取可选配置列表')
yes(/setMyAIConfig\(/.test(dialogCode), '保存个人默认配置')
yes(/useAssistantStore\(\)/.test(dialogCode), '保存后刷新助手面板的配置')
yes(/v-model="dialogVisible"/.test(dialogCode), '对话框受 v-model:visible 控制')

console.log('\n== API 契约 ==')
yes(/export function listMyAIConfigs/.test(api), '导出 listMyAIConfigs')
yes(/export function setMyAIConfig/.test(api), '导出 setMyAIConfig')
yes(/\/api\/v1\/users\/me\/ai-configs/.test(api), 'GET 路径正确（复数）')
yes(/\/api\/v1\/users\/me\/ai-config\b/.test(api), 'PUT 路径正确（单数）')

console.log('\n== 文案与中文硬编码 ==')
const required = ['settingsMenu', 'settingsTitle', 'settingsHint', 'settingsDefault', 'settingsEmpty', 'settingsSaved']
const zh = zhAssistant as Record<string, string>
const en = enAssistant as Record<string, string>
const missing = required.filter((k) => !(k in zh))
yes(missing.length === 0, missing.length === 0 ? '设置相关键齐全' : `缺键：${missing.join(', ')}`)
yes(required.every((k) => (en[k] ?? '').trim().length > 0), '英文同键均非空')
const baseline = JSON.parse(read('scripts/i18n-cjk-baseline.json')) as Record<string, number>
yes(!('src/components/assistant/PersonalAiSettings.vue' in baseline),
  'PersonalAiSettings 不在 CJK 基线里（中文字符串数必须为 0）')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
