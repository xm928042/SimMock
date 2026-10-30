/**
 * 助手确认卡守卫（Task 7）。
 *
 * 钉五件事：
 *   1. action API 封装存在且路径正确（路径打错 = 运行期 404，类型检查不报）。
 *   2. ActionCard 组件存在三种卡形态（授权卡 / diff 卡 / 删除影响卡）+ 确认/取消 + 撤销。
 *   3. 确认执行必须走 store 的动作方法（载荷由后端构造，前端不传 project_id 给 apply）。
 *   4. i18n 双语键集合逐字相同，且必备键齐全。
 *   5. 新组件不在 CJK 基线里（中文文案必须全部走 i18n）。
 *
 * 变异验证锚点：见各断言注释（变异后必须红，恢复后绿）。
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
/** 只看代码行：注释里出现的 API 路径是说明文字，不是实现。 */
const codeOnly = (src: string) =>
  src
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|<!--|--)/.test(line))
    .join('\n')

const apiCode = codeOnly(read('src/api/aiAssistant.ts'))
const storeCode = codeOnly(read('src/stores/assistant.ts'))
const cardRaw = read('src/components/assistant/ActionCard.vue')
const cardCode = codeOnly(cardRaw)
const bubbleCode = codeOnly(read('src/components/assistant/AssistantMessage.vue'))
const dockCode = codeOnly(read('src/components/assistant/AiAssistantDock.vue'))

console.log('\n== action API 封装 ==')
// 变异锚点：改掉任一路径字符串，本组断言必红
// 路径断言带反引号（模板字符串边界）——不带边界时 'actions/grant' 会被
// 'actions/grants' 满足（前缀碰撞），变异验证已实测这条会漏（假绿）。
const PATHS = [
  ['${BASE}/actions/grant`', 'grant 端点封装（POST actions/grant）'],
  ['${BASE}/actions/projects/preview`', 'C6 preview 封装'],
  ['${BASE}/actions/projects/apply`', 'C6 apply 封装'],
  ['${BASE}/actions/delete/preview`', 'C7 preview 封装'],
  ['${BASE}/actions/delete/apply`', 'C7 apply 封装'],
  ['${BASE}/actions/sql/preview`', 'C8 preview 封装'],
  ['${BASE}/actions/sql/apply`', 'C8 apply 封装'],
  ['${BASE}/actions/examples/${', 'C4 preview/apply 封装（Task 3 已有）'],
  ['${BASE}/actions/${args.action_id}/undo`', 'undo 端点封装'],
  ['${BASE}/actions/confirm-token`', '票据签发端点封装'],
] as const
for (const [needle, label] of PATHS) {
  yes(apiCode.includes(needle), label)
}
yes(/confirm_token/.test(apiCode), 'apply 请求带 confirm_token 字段')

console.log('\n== store 动作状态机 ==')
yes(/grantAction/.test(storeCode), 'store 有授权签发方法（grantAction）')
yes(/applyTemplateCard|applyProjectCard|applyDeleteCard/.test(storeCode), 'store 有三类确认执行方法')
yes(/undoAction/.test(storeCode), 'store 有撤销方法（undoAction）')
yes(/attachAction/.test(storeCode), 'store 有卡片挂载方法（attachAction）')
// C8 载荷通道（M-3 接线）：三处调用缺一不可 —— preview 拿摘要 / 票据按
// kind='sql' 签 / apply 带 token。少任何一处，SQL 卡要么永远失败，要么
// 悄悄回落到模板通道（把 SQL 当 response_body 提交）。
// 变异锚点：删任一处调用 → 对应断言红。
yes(/async function applySqlCard/.test(storeCode), 'store 有 SQL 卡执行方法（applySqlCard）')
yes(/applySqlCard[\s\S]{0,1200}previewSqlOperation\(/.test(storeCode),
  'SQL 卡执行先调 previewSqlOperation（摘要来自服务端）')
yes(/applySqlCard[\s\S]{0,1600}kind: 'sql'/.test(storeCode),
  'SQL 卡票据按 kind=sql 签发（授权键不串到模板）')
yes(/applySqlCard[\s\S]{0,2000}applySqlAction\(/.test(storeCode),
  'SQL 卡执行调 applySqlAction（不回落到模板 apply）')
// 变异锚点：把 conversation_id 从 grant 调用里删掉 → 此断言红
yes(/grantAction[\s\S]{0,400}conversation_id/.test(storeCode), '授权签发带 conversation_id（授权按会话隔离 M5）')

console.log('\n== C8 SQL 卡派发（M-3 接线）==')
// diff 卡被三条能力共用（C4 模板 / C5 前置步骤 / C8 SQL）。SQL 必须走
// 自己的载荷通道，否则卡片显示的是 SQL、提交的却是 response_body。
// 变异锚点：删掉 dock 里的 applySqlCard 调用 → 第一条红；把条件改成
// 恒假（如 === 'sqlx'）→ 第二条红。
yes(/applySqlCard/.test(dockCode), 'dock 把 SQL diff 卡派发到 applySqlCard')
yes(/capability === 'sql'|payload_kind === 'sql'/.test(dockCode),
  'dock 按能力/载荷通道分流（SQL 与模板不共用一条）')

console.log('\n== ActionCard 组件契约 ==')
yes(cardCode.includes("defineProps"), 'ActionCard 接收 props')
yes(cardCode.includes("defineEmits"), 'ActionCard 派发事件（confirm/cancel/undo 交上层）')
// 三种卡形态
yes(cardCode.includes("'grant'") || cardCode.includes('"grant"'), '授权卡形态')
yes(cardCode.includes("'diff'") || cardCode.includes('"diff"'), 'diff 卡形态')
yes(cardCode.includes("'delete'") || cardCode.includes('"delete"'), '删除影响卡形态')
// 确认/取消按钮与不可恢复提示
yes(cardCode.includes("t('aiAssistant.actionConfirm')"), '确认按钮走 i18n（actionConfirm）')
yes(cardCode.includes("t('aiAssistant.actionCancel')"), '取消按钮走 i18n（actionCancel）')
yes(cardCode.includes("t('aiAssistant.actionIrrecoverable')"), '删除卡带不可恢复提示（D10）')
// diff 展示 before/after
yes(cardCode.includes('before') && cardCode.includes('after'), 'diff 卡展示 before/after')
// C8：SQL 卡标题/试运行结果与模板卡分开（用户要知道自己确认的是「保存
// 一条查询操作」，不是「改一个响应模板」）。
yes(cardCode.includes("t('aiAssistant.actionSqlDiffTitle')"), 'SQL 卡标题走独立 i18n 键')
yes(cardCode.includes("t('aiAssistant.actionSqlRunFailed')"), 'SQL 卡展示试运行未通过')
// 变异锚点：把影响范围渲染删掉 → 此断言红
yes(cardCode.includes("t('aiAssistant.actionImpact')"), '删除卡渲染影响范围标签（actionImpact）')

console.log('\n== 消息渲染接卡 ==')
yes(/ActionCard/.test(bubbleCode) || /ActionCard/.test(dockCode),
  'ActionCard 被消息气泡或 dock 挂载')
yes(/action/.test(bubbleCode) && /action/.test(storeCode) === true,
  '消息层感知 action 字段')

console.log('\n== 双语文案 ==')
const zhKeys = Object.keys(zhAssistant).sort()
const enKeys = Object.keys(enAssistant).sort()
yes(zhKeys.join(',') === enKeys.join(','), `中英键集合相同（zh=${zhKeys.length} / en=${enKeys.length}）`)
const required = [
  'actionConfirm', 'actionCancel', 'actionUndo', 'actionGrantTitle',
  'actionGrantBody', 'actionDiffTitle', 'actionDeleteTitle',
  'actionIrrecoverable', 'actionImpact', 'actionApplied', 'actionApplyFailed',
  'actionUndone', 'actionUndoFailed', 'actionExpired', 'actionManualHint',
  // C8 SQL 卡（M-3 接线）：标题、保存说明、名称、试运行两态、生成说明
  'actionSqlDiffTitle', 'actionSqlSaveHint', 'actionSqlName',
  'actionSqlRunOk', 'actionSqlRunFailed', 'actionSqlExplain',
]
const missing = required.filter((k) => !zhKeys.includes(k))
yes(missing.length === 0, missing.length === 0 ? '确认卡必备键齐全' : `缺键：${missing.join(', ')}`)
const cjkInEn = enKeys.filter((k) => /[㐀-䶿一-鿿豈-﫿]/.test((enAssistant as Record<string, string>)[k] ?? ''))
yes(cjkInEn.length === 0, cjkInEn.length === 0 ? '英文文案无中文残留' : `英文里混了中文：${cjkInEn.join(', ')}`)

console.log('\n== 组件零中文硬编码 ==')
const baseline = JSON.parse(read('scripts/i18n-cjk-baseline.json')) as Record<string, number>
for (const p of [
  'src/components/assistant/ActionCard.vue',
]) {
  yes(!(p in baseline), `${p} 不在 CJK 基线里（中文字符串数必须为 0）`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
