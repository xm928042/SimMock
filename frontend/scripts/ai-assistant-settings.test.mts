/**
 * 个人 AI 配置入口守卫（2026-11-25 弹窗下线后重写）。
 *
 * 配置列表/表单只在 PersonalAiSettingsContent.vue 一份，入口统一到
 * 个人中心 →「AI 配置」Tab。这里钉住：
 *  - 弹窗外壳与 openPersonalAiSettings 注入已从全仓消失；
 *  - 内容组件仍真的接上两条接口（读可选列表 / 保存默认）并刷新助手面板；
 *  - API 契约与文案键不变。
 * 只画页面不接线是最容易漏的一步 —— 构建绿、类型绿，点保存什么也不发生。
 */
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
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

const appCode = codeOnly(read('src/App.vue'))
const shellCode = codeOnly(read('src/components/AppShell.vue'))
const contentCode = codeOnly(read('src/components/assistant/PersonalAiSettingsContent.vue'))
const api = read('src/api/aiProviders.ts')

console.log('\n== 入口统一 ==')
yes(!existsSync(`${root}src/components/assistant/PersonalAiSettings.vue`), '弹窗外壳已删除')
yes(!/provide\(['"]openPersonalAiSettings['"]/.test(appCode), 'App.vue 不再提供 openPersonalAiSettings')
yes(!/<PersonalAiSettings\b/.test(appCode), 'App.vue 不再挂载 <PersonalAiSettings>')
const srcFiles: string[] = []
const walk = (dir: string) => {
  for (const name of readdirSync(dir)) {
    const p = `${dir}/${name}`
    if (statSync(p).isDirectory()) walk(p)
    else if (/\.(vue|ts|mts)$/.test(name)) srcFiles.push(p)
  }
}
walk(`${root}src`)
const injected = srcFiles.filter((p) => readFileSync(p, 'utf8').includes('openPersonalAiSettings'))
yes(injected.length === 0, `★全仓无 openPersonalAiSettings 残留（${injected.join(',') || 'none'}）`)
yes(/cmd === 'preferences'/.test(shellCode), "用户菜单仍进入个人中心")
yes(/router\.push\('\/preferences'\)/.test(shellCode), '个人中心导航接线未变')

console.log('\n== 内容接线 ==')
yes(/listMyAIConfigs\(/.test(contentCode), '读取可选配置列表')
yes(/setMyAIConfig\(/.test(contentCode), '保存个人默认配置')
yes(/useAssistantStore\(\)/.test(contentCode), '保存后刷新助手面板的配置')

console.log('\n== API 契约 ==')
yes(/export function listMyAIConfigs/.test(api), '导出 listMyAIConfigs')
yes(/export function setMyAIConfig/.test(api), '导出 setMyAIConfig')
yes(/\/api\/v1\/users\/me\/ai-configs/.test(api), 'GET 路径正确（复数）')
yes(/\/api\/v1\/users\/me\/ai-config\b/.test(api), 'PUT 路径正确（单数）')

console.log('\n== 文案与中文硬编码 ==')
const required = ['settingsMenu', 'settingsTitle', 'settingsHint', 'settingsDefault', 'settingsEmpty', 'settingsSaved', 'personalGrantedManaged', 'personalGrantedNoKey', 'personalSourcePersonal', 'personalSourceSystem']
const zh = zhAssistant as Record<string, string>
const en = enAssistant as Record<string, string>
const missing = required.filter((k) => !(k in zh))
yes(missing.length === 0, missing.length === 0 ? '设置相关键齐全' : `缺键：${missing.join(', ')}`)
yes(required.every((k) => (en[k] ?? '').trim().length > 0), '英文同键均非空')
yes(zh.notConfigured.includes('个人中心') && en.notConfigured.includes('Personal center'),
  '未配置提示指向个人中心')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
