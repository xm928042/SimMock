/**
 * 项目设置数据源：来源标签 + 系统行只读（2026-11-16 凭据托管模型）。
 *
 * 跑法：
 *   cd frontend && node --experimental-strip-types --import ./scripts/register-guard-hook.mjs \
 *     scripts/project-datasource-source.test.mts
 *
 * 断言（源码形状，不验运行时）：
 *   1) 预设选择/跟随语义全部移除：listGrantedDSPresets、dsPresets、dsPresetId、
 *      onPickDsPreset、presetPasswordHint、follow_preset、isFollowDs 不出现；
 *   2) 列表始终按 row.source 渲染两支来源标签；
 *   3) 系统行隐藏复制/删除（isSystemDs 条件），删除入口提示 systemManagedDelete；
 *   4) 系统行编辑弹窗禁用连接字段/名称/备注且不显示保存。
 *
 * ⚠️ 否定式断言扫「剥注释后的源码」：文件里保留的历史说明会提到这些旧标识符，
 *   全文匹配会把解释判成违规（先例见 project-vars.test.mts 头注释）。
 * ⚠️ 这里只管字符串形状，运行时兜底是 `npm run build`（vue-tsc）+ 浏览器实测。
 */
import { readFileSync } from 'node:fs'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const raw = readFileSync(
  new URL('../src/components/ProjectDatasourceTab.vue', import.meta.url), 'utf8')
const code = raw
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/(^|[^:])\/\/[^\n]*/g, '$1')

console.log('== 1. 旧预设/跟随语义必须清除 ==')
for (const token of [
  'listGrantedDSPresets', 'dsPresets', 'dsPresetId', 'onPickDsPreset',
  'presetPasswordHint', 'follow_preset', 'isFollowDs', 'onToggleDsFollow',
]) {
  yes(!code.includes(token), `不含旧标识符 ${token}`)
}

console.log('\n== 2. 来源标签两支都在模板里 ==')
yes(code.includes("row.source === 'system'"), "模板有 row.source === 'system' 分支")
yes(/preset_has_password === false && \(row\.db_type === 'mysql' \|\| row\.db_type === 'postgres'\)/.test(code), '未配密码标签只对 mysql/postgres 显示')
yes(code.includes("row.source === 'project'"), "模板有 row.source === 'project' 分支")
yes(code.includes("t('projects.ds.sourceSystem')"), 'system 标签用 sourceSystem 文案')
yes(code.includes("t('projects.ds.sourceProject')"), 'project 标签用 sourceProject 文案')

console.log('\n== 3. 系统行判定与按钮裁剪 ==')
yes(/function isSystemDs\([\s\S]{0,120}preset_id\s*!=\s*null/.test(code),
    'isSystemDs(row) = row.preset_id != null')
yes(/v-if="!readonly && !isSystemDs\(row\)"[\s\S]{0,400}?CopyDocument/.test(code),
    '复制按钮排除系统行')
yes(/v-if="!readonly && !isSystemDs\(row\)"[\s\S]{0,400}?Delete/.test(code),
    '删除按钮排除系统行')
yes(/if \(isSystemDs\(row\)\)[\s\S]{0,200}?systemManagedDelete[\s\S]{0,200}?return/.test(code),
    'onDeleteDs 对系统行提示 systemManagedDelete 后直接返回')

console.log('\n== 4. 系统行编辑弹窗只读 ==')
const disabledCount = (code.match(/:disabled="isViewingSystem"/g) || []).length
yes(disabledCount >= 7,
    `连接字段/名称/备注禁用（:disabled="isViewingSystem" ×${disabledCount}，≥7）`)
yes(/v-if="isViewingSystem"[\s\S]{0,200}?systemReadonlyHint/.test(code),
    '只读提示 systemReadonlyHint 在弹窗内')
yes(/v-if="!isViewingSystem"[\s\S]{0,160}?onSaveDs/.test(code),
    '系统行不显示保存按钮')
yes(/isViewingSystem = computed\([\s\S]{0,200}?editingSystemRow/.test(code),
    'isViewingSystem 由 editingSystemRow 派生')
yes(!/dsForm\.value\s*=\s*\{[\s\S]{0,400}?preset_id\s*:/.test(code),
    'openDsDialog 不再把 preset_id 塞进表单')

console.log(`\n${fails === 0 ? '全部通过' : '有失败'}：${pass} passed, ${fails} failed`)
process.exit(fails === 0 ? 0 : 1)
