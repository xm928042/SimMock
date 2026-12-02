/**
 * 系统设置 · 数据源预设（凭据托管）静态守卫（2026-11-16）。
 *
 * 钉住三件事：
 *   1) API 契约：预设只回 `has_password`/`last_test_ok`/`last_test_at`，
 *      写路径带 password/password_cipher/clear_password，撤销/删除返回计数。
 *   2) 预设弹窗：密码输入 + 清除密码；编辑态回显「已配置，留空保持不变」。
 *   3) 列表与授权影响面：密码/联通状态列、测试按钮、授权提示、
 *      撤销/删除确认文案说明会删除系统数据源并解绑操作。
 *
 * 跑法：cd frontend && node --experimental-strip-types --import ./scripts/register-guard-hook.mjs scripts/system-settings-ds-preset.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dsPresetNeedsPassword, dsPresetPasswordRequired } from '../src/utils/dsPresetPassword.ts'
import { filterGrantCandidates } from '../src/utils/grantFilter.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`) }
}
function has(src: string, needle: string, label: string) {
  yes(src.includes(needle), `${label}（缺 ${needle}）`)
}
function hasRe(src: string, re: RegExp, label: string) {
  yes(re.test(src), `${label}（不匹配 ${re}）`)
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const stripVue = (s: string) => s
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/(^|[^:])\/\/[^\n]*/g, '$1')

const api = read('src/api/aiProviders.ts')
const view = stripVue(read('src/views/SystemSettingsView.vue'))
const zh = read('src/locales/zh-CN/settings.ts')
const en = read('src/locales/en/settings.ts')
const zhErr = read('src/locales/zh-CN/errors.ts')
const enErr = read('src/locales/en/errors.ts')

// ---- 1) API 契约 ----
console.log('\n== 1) API 契约：密码只回状态、写路径显式传递 ==')
hasRe(api, /export interface DSPreset \{[\s\S]*?has_password: boolean/, 'DSPreset 有 has_password')
hasRe(api, /export interface DSPreset \{[\s\S]*?last_test_ok: boolean/, 'DSPreset 有 last_test_ok')
hasRe(api, /export interface DSPreset \{[\s\S]*?last_test_at\?: string \| null/, 'DSPreset 有 last_test_at')
hasRe(api, /export interface DSPresetPayload \{[\s\S]*?password\?: string/, 'DSPresetPayload 有 password')
hasRe(api, /export interface DSPresetPayload \{[\s\S]*?password_cipher\?: string/, 'DSPresetPayload 有 password_cipher')
hasRe(api, /export interface DSPresetPayload \{[\s\S]*?clear_password\?: boolean/, 'DSPresetPayload 有 clear_password')
hasRe(api, /export function testDSPreset\([\s\S]{0,200}?\/datasource-presets\/\$\{id\}\/test/, 'testDSPreset 指向 /test')
hasRe(api, /export interface DSGrantRevokeResult \{[\s\S]*?removed_rows: number[\s\S]*?cleared_operations: number[\s\S]*?cleared_project_default: boolean[\s\S]*?removed_user_grants: number/, '撤销返回计数类型完整')
hasRe(api, /export interface DSPresetDeleteResult \{[\s\S]*?removed_rows: number[\s\S]*?cleared_project_defaults: number[\s\S]*?removed_grants: number/, '删除返回计数类型完整')
yes(!api.includes('affected_follow_rows'), '不再出现 affected_follow_rows')

// ---- 2) 预设弹窗：密码字段 + 清除密码 ----
console.log('\n== 2) 预设弹窗：密码输入与清除 ==')
has(view, 'v-model="dsProvForm.password"', '弹窗有密码输入')
has(view, 'v-model="dsProvForm.clear_password"', '弹窗有 clear_password 控件')
has(view, "t('settings.clearPassword')", '清除密码文案走 i18n')
hasRe(view, /dsProvRowHasPassword/, '编辑态知道预设是否已配密码')
hasRe(view, /v-model="dsProvPasswordPlaceholder"|dsProvPasswordPlaceholder/, '密码占位按已有密码切换')
hasRe(view, /withFreshPubkey[\s\S]{0,600}?encryptField/, '保存前用新鲜公钥加密密码')
hasRe(view, /password_cipher[\s\S]{0,120}?key_id|key_id[\s\S]{0,120}?password_cipher/, '提交 password_cipher/key_id')
// 2026-11-17：MySQL / PostgreSQL 密码必填；编辑已有托管密码时留空=保持。
hasRe(view, /prop="password"[\s\S]{0,160}?:required="dsProvPasswordRequired"/, '密码项接入表单校验（星号与规则同源）')
hasRe(view, /password: \[\{\s*required: dsProvPasswordRequired\.value/, '规则按类型 / 已存密码动态必填')
hasRe(view, /dsProvPasswordRequired = computed\([\s\S]{0,200}?dsPresetPasswordRequired\(/, '必填判据复用纯函数')
hasRe(view, /presetPasswordRequiredPlaceholder/, '必填型占位提示')
hasRe(view, /v-if="dsProvForm\.id && dsProvForm\.db_type === 'redis'"/, '清除已存密码只对 Redis 露出（MySQL/PG 必须始终有密码）')
hasRe(view, /if \(dsPresetNeedsPassword\(dbType\)\) dsProvForm\.value\.clear_password = false/, '切到必填类型时清掉清除标记')
hasRe(view, /clearValidate\(\['port', 'database_name', 'username', 'password'\]\)/, '切类型清掉密码旧红字')

// ---- 3) 列表：联通状态、测试按钮（密码列已于 2026-11-17 移除） ----
console.log('\n== 3) 列表状态与测试入口 ==')
has(view, 'row.has_password', '行内测试仍按 has_password 判断')
has(view, 'row.last_test_ok', '列表展示 last_test_ok')
has(view, 'row.last_test_at', '列表展示 last_test_at')
yes(!view.includes("t('settings.colPassword')"), '预设列表不再有密码列')
yes(!view.includes("t('settings.presetPwdSet')") && !view.includes("t('settings.presetPwdUnset')"),
  '已配/未配密码文案随列删除')
hasRe(view, /onTestDsProv\(row\)/, '行操作有测试按钮')
hasRe(view, /needsPassword = row\.db_type === 'mysql' \|\| row\.db_type === 'postgres'/, '仅 mysql/postgres 才要求密码')
hasRe(view, /needsPassword && !row\.has_password[\s\S]{0,160}?presetTestNoPassword[\s\S]{0,80}?return/, '无密码时提示先填写再测（仅密码型）')
hasRe(view, /testDSPreset\(row\.id/, '测试调用 testDSPreset')

// ---- 4) 授权弹窗提示（不阻止授权） ----
console.log('\n== 4) 授权弹窗风险提示 ==')
hasRe(view, /grantPresetRow/, '授权弹窗持有预设行')
hasRe(view, /grantPresetRow[\s\S]{0,400}?grantPresetDisabledWarn/, '停用预设提示')
hasRe(view, /grantPresetRow[\s\S]{0,600}?grantPresetNoPasswordWarn/, '未配密码提示')
hasRe(view, /v-if="grantPresetRow[^"]*db_type === 'mysql' \|\| grantPresetRow\.db_type === 'postgres'\)"[\s\S]{0,160}?grantPresetNoPasswordWarn/, '未配密码提示仅 mysql/postgres')
hasRe(view, /grantPresetRow[\s\S]{0,800}?grantPresetUntestedWarn/, '未测试提示')

// ---- 5) 撤销/删除影响面 ----
console.log('\n== 5) 撤销/删除影响面 ==')
has(view, 'res.data', '撤销读取返回体')
hasRe(view, /removed_rows[\s\S]{0,160}?cleared_operations/, '撤销 toast 使用计数')
hasRe(view, /deleteDSPreset\(row\.id\)[\s\S]{0,200}?presetDeleteResult/, '删除 toast 使用返回计数')
has(zh, '删除系统数据源', '撤销/删除文案说明删除系统数据源')
has(zh, '解绑', '撤销/删除文案说明解绑操作')
hasRe(zh, /grantHintDs: '[^']*删除[^']*解绑[^']*'/, '授权弹窗底部提示与选项 A 一致')
yes(!zh.includes('转快照'), '授权弹窗不再承诺转快照')
has(en, 'system data source', '英文文案说明系统数据源')
yes(!view.includes('presetNoPasswordHint'), '页面不再有 presetNoPasswordHint')
yes(!zh.includes('presetNoPasswordHint'), '中文不再有 presetNoPasswordHint')
yes(!en.includes('presetNoPasswordHint'), '英文不再有 presetNoPasswordHint')
yes(!view.includes('revokedSnap'), '页面不再有 revokedSnap')
yes(!zh.includes('revokedSnap'), '中文不再有 revokedSnap')

// ---- 6) 错误键 ----
console.log('\n== 6) 错误键与旧键清理 ==')
has(zhErr, 'systemManaged:', 'errors.datasource.systemManaged 存在（zh）')
has(enErr, 'systemManaged:', 'errors.datasource.systemManaged 存在（en）')
hasRe(zhErr, /datasourcePreset: \{[\s\S]*?passwordConflict:/, 'errors.datasourcePreset.passwordConflict（zh）')
hasRe(enErr, /datasourcePreset: \{[\s\S]*?passwordConflict:/, 'errors.datasourcePreset.passwordConflict（en）')
hasRe(zhErr, /datasourcePreset: \{[\s\S]*?passwordRequired:/, 'errors.datasourcePreset.passwordRequired（zh）')
hasRe(enErr, /datasourcePreset: \{[\s\S]*?passwordRequired:/, 'errors.datasourcePreset.passwordRequired（en）')
yes(!zhErr.includes('presetIdReadOnly'), '旧键 presetIdReadOnly 已删（zh）')
yes(!enErr.includes('presetIdReadOnly'), '旧键 presetIdReadOnly 已删（en）')

// ---- 7) 授权弹窗一屏展示（2026-11-17 用户截图：横向滚动条 + 编码列被裁） ----
// 根因是全局 `.el-dialog__body .el-table { min-width: 720px }`（为窄屏其它弹窗
// 加的）把这个四列表格撑到 720px，正文横向滚 112px。修复=弹窗挂 grant-dialog
// 类 + theme.css 用更高特异度收回下限 + 宽度 640px 让编码列不折行。
console.log('\n== 7) 授权弹窗一屏展示 ==')
const grantDialogMatch = view.match(/<el-dialog[^>]*\bgrantVisible\b[\s\S]*?<\/el-dialog>/)
const grantDialog = grantDialogMatch?.[0] ?? ''
yes(grantDialog !== '', '能定位授权弹窗（切空会让后面的断言永假）')
hasRe(grantDialog, /<el-dialog[^>]*\bclass="[^"]*\bgrant-dialog\b[^"]*"[^>]*\bwidth="\d+px"/, '授权弹窗带 grant-dialog 类且声明像素宽度')
const grantWidthMatch = grantDialog.match(/<el-dialog[^>]*\bwidth="(\d+)px"/)
const grantDialogWidth = grantWidthMatch ? Number(grantWidthMatch[1]) : 0
yes(grantDialogWidth >= 600, `授权弹窗宽度 ${grantDialogWidth}px ≥ 600（560px 时编码列会折行）`)
const grantColWidths = [...grantDialog.matchAll(/<el-table-column[^>]*\b(?:min-)?width="(\d+)"/g)]
  .map((m) => Number(m[1]))
const grantColSum = grantColWidths.reduce((a, b) => a + b, 0)
yes(grantColWidths.length === 4, `授权弹窗四列（实测 ${grantColWidths.length}）`)
yes(grantColSum <= grantDialogWidth - 80,
  `列宽合计 ${grantColSum}px ≤ 弹窗内宽 ${grantDialogWidth - 80}px（超了就出横向滚动条）`)
const theme = read('src/styles/theme.css')
hasRe(theme, /\.el-dialog__body \.el-table \{[^}]*min-width: 720px/, '全局 720px 下限还在（窄屏其它弹窗仍需要）')
hasRe(theme, /\.grant-dialog \.el-dialog__body \.el-table \{[^}]*min-width: 0/,
  '授权弹窗用更高特异度收回 720px 下限（否则正文横滚、说明文字被推出左界）')

// ---- 7b) 出站允许/禁止名单弹窗同样收回 720px 下限 ----
// 2026-11-25 用户截图：580px 弹窗里表格被全局 720px 下限撑宽，三列只看到「值」，
// 正文底部横着一条滚动条，连「新增」输入行都被推出左界。
console.log('\n== 7b) 出站名单弹窗一屏展示 ==')
const egressDialogMatch = view.match(/<el-dialog[^>]*\ballowVisible\b[\s\S]*?<\/el-dialog>/)
const egressDialog = egressDialogMatch?.[0] ?? ''
yes(egressDialog !== '', '能定位出站名单弹窗（切空会让后面的断言永假）')
hasRe(egressDialog, /<el-dialog[^>]*\bclass="[^"]*\begress-list-dialog\b/,
  '出站名单弹窗带 egress-list-dialog 类')
hasRe(egressDialog, /<el-dialog[^>]*\bwidth="\d+px"/,
  '出站名单弹窗声明像素宽度')
const egressWidthMatch = egressDialog.match(/<el-dialog[^>]*\bwidth="(\d+)px"/)
const egressDialogWidth = egressWidthMatch ? Number(egressWidthMatch[1]) : 0
const egressColWidths = [...egressDialog.matchAll(/<el-table-column[^>]*\b(?:min-)?width="(\d+)"/g)]
  .map((m) => Number(m[1]))
const egressColSum = egressColWidths.reduce((a, b) => a + b, 0)
yes(egressColWidths.length === 3, `出站名单弹窗三列（实测 ${egressColWidths.length}）`)
yes(egressColSum <= egressDialogWidth - 80,
  `列宽合计 ${egressColSum}px ≤ 弹窗内宽 ${egressDialogWidth - 80}px（超了就出横向滚动条）`)
hasRe(theme, /\.egress-list-dialog \.el-dialog__body \.el-table \{[^}]*min-width: 0/,
  '出站名单弹窗用更高特异度收回 720px 下限（否则三列只看到第一列）')

// ---- 8) 授权弹窗状态筛选：全部 / 已授权 / 未授权 ----
// 行为用例直接跑纯函数（不是源码形状断言），静态部分只钉「谁在用这份判据」。
console.log('\n== 8) 授权弹窗状态筛选 ==')
const sampleRows = [{ id: 1 }, { id: 2 }, { id: 3 }]
const sampleGranted = new Set([2])
yes(JSON.stringify(filterGrantCandidates(sampleRows, sampleGranted, null).map((r) => r.id)) === '[1,2,3]',
  '全部：原序返回三行')
yes(JSON.stringify(filterGrantCandidates(sampleRows, sampleGranted, true).map((r) => r.id)) === '[2]',
  '已授权：只留 grantedIds 内的行')
yes(JSON.stringify(filterGrantCandidates(sampleRows, sampleGranted, false).map((r) => r.id)) === '[1,3]',
  '未授权：只留不在集合内的行')
yes(filterGrantCandidates([], sampleGranted, true).length === 0, '空候选列表不炸')
const rowsBefore = sampleRows.map((r) => r.id).join(',')
filterGrantCandidates(sampleRows, sampleGranted, false)
yes(sampleRows.map((r) => r.id).join(',') === rowsBefore, '过滤不修改入参')
hasRe(view, /import \{ filterGrantCandidates \} from '@\/utils\/grantFilter'/, '视图复用纯函数（不手写第二份过滤）')
hasRe(view, /const dsGrantStatusFilter = ref<boolean \| null>\(null\)/, '筛选三态：全部 / 已授权 / 未授权')
hasRe(view, /grantVisibleRows = computed\(\(\) =>[\s\S]{0,220}?filterGrantCandidates\(grantCandidates\.value, grantedIds\.value, dsGrantStatusFilter\.value\)/,
  '表格数据经纯函数过滤')
hasRe(grantDialog, /:data="grantVisibleRows"/, '授权表格绑定过滤后的行')
hasRe(grantDialog, /v-model="dsGrantStatusFilter"/, '查询栏有状态筛选控件')
hasRe(grantDialog, /:placeholder="t\('settings.grantStatusAll'\)"/,
  '默认显示「全部状态」（EP 对 null 值显示 placeholder，不写就是「请选择」）')
hasRe(grantDialog, /grantStatusAll/, '选项：全部状态')
hasRe(grantDialog, /grantStatusNo/, '选项：未授权')
hasRe(grantDialog, /grantStatusYes/, '选项：已授权')
hasRe(view, /openGrantDialog[\s\S]{0,260}?dsGrantStatusFilter\.value = null/, '重开弹窗重置为全部（不残留上次筛选）')

// ---- 9) 密码必填判据（MySQL / PostgreSQL） ----
console.log('\n== 9) 密码必填判据 ==')
yes(dsPresetNeedsPassword('mysql') && dsPresetNeedsPassword('postgres'),
  'MySQL / PostgreSQL 属于密码必填类型')
yes(!dsPresetNeedsPassword('redis') && !dsPresetNeedsPassword('sqlite'),
  'Redis / SQLite 不要求密码')
yes(dsPresetPasswordRequired('mysql', false), '新建 MySQL：必填')
yes(dsPresetPasswordRequired('postgres', false), '新建 PostgreSQL：必填')
yes(!dsPresetPasswordRequired('mysql', true), '编辑已有托管密码（留空=保持）：不拦')
yes(!dsPresetPasswordRequired('redis', false) && !dsPresetPasswordRequired('sqlite', false),
  'Redis / SQLite：永不要求')
yes(!zh.includes('colPassword') && !en.includes('colPassword'), '目录删掉密码列文案（zh/en）')
yes(!zh.includes('presetPwdSet') && !en.includes('presetPwdSet'), '目录删掉已配/未配密码文案（zh/en）')
yes(zh.includes('presetRequiredPassword') && en.includes('presetRequiredPassword'),
  '必填错误文案两份目录都有')

console.log(`\n${fails ? '有失败：' : '全部通过：'}${pass} passed, ${fails} failed`)
process.exit(fails ? 1 : 0)
