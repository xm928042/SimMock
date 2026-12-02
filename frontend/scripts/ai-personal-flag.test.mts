/**
 * 系统级 AI 配置的「默认全员 / 系统默认 / 个人授权」守卫（2026-11-03 两级化）。
 *
 * 两级化后不再有 allow_personal_use：授权入口变成
 *   - 系统默认（is_default）与「默认全员」（default_all）；
 *   - 2026-11-17 起个人授权从独立页签并入 AI 配置：卡片上的「N 人」打开弹窗
 *     （搜索 / 项目筛选 / 全选 / 批量授权 / 批量取消），服务商由卡片固定。
 * 这几条任何一条只画界面不接后端，管理员都会以为授权生效。这里钉住真实调用。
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

console.log('\n== 系统配置卡片与开关 ==')
/* 2026-11-17：系统 AI 配置由表格改为与个人 AI 配置一致的卡片列表，
   默认/授权从表格列变成卡片内的徽标与按钮，文案仍必须走 i18n。 */
yes(/t\('common\.state\.default'\)/.test(view), '默认徽标走 i18n 的 common.state.default')
yes(/t\('settings\.colDefaultAll'\)/.test(view), '默认全员开关文案走 i18n 的 settings.colDefaultAll')
yes(/t\('settings\.grantCount'/.test(view), '授权人数走 i18n 的 settings.grantCount')
yes(/<el-switch[\s\S]{0,200}row\.default_all/.test(view), '开关绑定行的 default_all')
yes(/onToggleDefaultAll/.test(view), '切换走 onToggleDefaultAll')

console.log('\n== 默认与授权真接线 ==')
yes(/setDefaultAIProvider\(row\.id\)/.test(view), '设为系统默认调用 setDefaultAIProvider')
yes(/updateAIProvider\([^)]*default_all/.test(view), '切换默认全员调用 updateAIProvider')
yes(/default_all\s*=\s*prev/.test(view), '失败时回滚 default_all')
yes(/listAIGrantCandidates\(/.test(view), '授权页调用 grant-candidates')
yes(/grantAIUsers\(/.test(view), '批量授权调用 grantAIUsers')
yes(/revokeAIUsers\(/.test(view), '批量取消调用 revokeAIUsers')
yes(/grantProjectFilter/.test(view), '查询栏有按项目筛选')
/* 入口始终是同一个按钮：默认全员只切 disabled。
   旧实现用 v-if/v-else 在按钮与 span 间互换，两者宽度不同，切换时会把右侧
   操作图标整体推移（用户实测「页面会抖动，没有固定位置」）。 */
yes(/openAiGrantDialog\(row\)/.test(view), '卡片「N 人」打开个人授权弹窗')
yes(/:disabled="row\.default_all"[\s\S]{0,200}openAiGrantDialog/.test(view),
    '默认全员开启时入口禁用但保持原位')
yes(!/v-if="!row\.default_all"[\s\S]{0,300}grantCount/.test(view),
    '入口不再按默认全员在两种元素间互换（抖动回归守卫）')
yes(/v-model="aiGrantVisible"/.test(view) && /aiGrantDialogTitle/.test(view),
    '个人授权弹窗存在且标题带配置名')
yes(!/name="ai-grants"/.test(view) && !/tabAiGrants/.test(view),
    '独立「AI 个人授权」页签已并入 AI 配置')
yes(/selectGrantPage/.test(view), '有全选当前页')
yes(/onBatchGrant[\s\S]{0,400}grantAIUsers/.test(view), '批量授权按钮真的发请求')
yes(/onBatchRevoke[\s\S]{0,500}revokeAIUsers/.test(view), '批量取消按钮真的发请求')

console.log('\n== 旧模型必须彻底退场 ==')
yes(!/allow_personal_use/.test(view), '页面不再出现 allow_personal_use')
yes(!/allow_personal_use/.test(api), 'API 类型不再出现 allow_personal_use')
yes(!/listAIBindings|createAIBinding|grantAIProvider/.test(api), '旧项目级 AI API 已移除')

console.log('\n== 类型 ==')
yes(/is_default:\s*boolean/.test(api), 'AIProvider 有 is_default')
yes(/default_all:\s*boolean/.test(api), 'AIProvider 有 default_all')
yes(/user_grant_count:\s*number/.test(api), 'AIProvider 有 user_grant_count')

console.log('\n== 双语文案 ==')
const zh = zhSettings as Record<string, string>
const en = enSettings as Record<string, string>
const required = [
  'colDefault', 'colDefaultAll', 'colGrantCount', 'defaultAllHint',
  'defaultAllSaved', 'defaultAllFailed', 'defaultSet', 'defaultSetFailed',
  'grantCount', 'aiGrantsIntro', 'grantUserSearch',
  'grantProjectFilter', 'grantStatusAll', 'grantStatusNo', 'grantStatusYes',
  'query', 'selectPage', 'clearSelection', 'batchGrant', 'batchRevoke',
  'selectedCount', 'noProjects', 'batchGranted', 'batchRevoked',
  'batchRevokeConfirm', 'batchRevokeTitle',
  // 2026-11-17 并入 AI 配置后新增：弹窗标题 + 入口两种状态的提示
  'aiGrantDialogTitle', 'grantManageHint', 'grantDefaultAllHint',
]
const missZh = required.filter((k) => !(k in zh))
const missEn = required.filter((k) => !(k in en))
yes(missZh.length === 0, missZh.length === 0 ? '中文键齐全' : `中文缺键：${missZh.join(', ')}`)
yes(missEn.length === 0, missEn.length === 0 ? '英文键齐全' : `英文缺键：${missEn.join(', ')}`)
yes(/t\('settings\.defaultAllHint'\)/.test(view), '默认全员提示走 i18n')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
