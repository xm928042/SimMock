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
//
// 第四轮审计 I-8：原来的 `applySqlCard[\s\S]{0,1200}…` 窗口会跨函数误匹配，
// 5 类真实退化（交换分支/丢 ...base/before↔after/删空名拦截/摘要传空串）
// 全绿。这里改成**函数体切片**，只在本函数范围内断言；参数与取值的完整性
// 由 scripts/assistant-route.test.mts 的行为断言兜底。
const sqlCardBody = (() => {
  const start = storeCode.indexOf('async function applySqlCard')
  if (start < 0) return ''
  const rest = storeCode.slice(start)
  const next = rest.indexOf('\n  async function ', 1)
  return next < 0 ? rest : rest.slice(0, next)
})()
yes(sqlCardBody.length > 0, 'store 有 SQL 卡执行方法（applySqlCard）')
yes(/buildSqlCardRequest\(card, cid\)/.test(sqlCardBody),
  'SQL 卡载荷由共享纯函数构造（确认时重建同一份）')
yes(/kind: 'sql'/.test(sqlCardBody),
  'SQL 卡票据按 kind=sql 签发（授权键不串到模板）')
yes(/payload_digest: card\.payload_digest/.test(sqlCardBody),
  '签票只用卡片上的摘要（点击时不重算，P0）')
yes(/applySqlAction\(\{ \.\.\.base, confirm_token/.test(sqlCardBody),
  'SQL 卡执行把同一组载荷原样交给 applySqlAction')
// 变异锚点：把 conversation_id 从 grant 调用里删掉 → 此断言红
yes(/grantAction[\s\S]{0,400}conversation_id/.test(storeCode), '授权签发带 conversation_id（授权按会话隔离 M5）')

// ---------------------------------------------------------------------------
// C5：前置步骤卡按 payload_kind 分流（不能复用 C4 的 response_body 字段）
// ---------------------------------------------------------------------------
// C5 的 after 是 pre_steps 的 JSON 文本，按 C4 的 response_body 发出去等于
// 把 JSON 数组写进响应模板——与 I-3 同源的错配，只是方向反过来。解析失败
// 必须整体失败（不部分采纳）。分流逻辑在共享小函数里，hydrate 与 apply
// 都只能通过它取载荷。
const payloadFnBody = (() => {
  const start = storeCode.indexOf('function templatePayloadOf')
  if (start < 0) return ''
  const rest = storeCode.slice(start)
  const next = rest.indexOf('\n  /**', 1)
  return next < 0 ? rest : rest.slice(0, next)
})()
yes(/card\.payload_kind === 'pre_steps'/.test(payloadFnBody),
  'C5 卡按 payload_kind 分流（不把 JSON 数组写进响应模板）')
yes(/parsePreSteps\(card\.after\)/.test(payloadFnBody),
  'C5 载荷由共享纯函数解析（解析失败整体失败）')
const templateCardBody = (() => {
  const start = storeCode.indexOf('async function applyTemplateCard')
  if (start < 0) return ''
  const rest = storeCode.slice(start)
  const next = rest.indexOf('\n  async function ', 1)
  return next < 0 ? rest : rest.slice(0, next)
})()
yes(templateCardBody.length > 0, 'store 有模板卡执行方法（applyTemplateCard）')
yes(/templatePayloadOf\(card\)/.test(templateCardBody),
  'applyTemplateCard 用同一份载荷构造（不在执行时另解一遍）')
const spreadCount = (templateCardBody.match(/\.\.\.payload/g) ?? []).length
yes(spreadCount === 2,
  `签票 / apply 两处用同一组载荷（实测 ${spreadCount} 处；preview 在卡片出现时已跑）`)
yes(/kind: 'template'/.test(templateCardBody),
  'C5 票据仍按 kind=template 签发（服务端按载荷类型路由授权键）')

console.log('\n== C8 SQL 卡派发（M-3 接线）==')
// diff 卡被三条能力共用（C4 模板 / C5 前置步骤 / C8 SQL）。SQL 必须走
// 自己的载荷通道，否则卡片显示的是 SQL、提交的却是 response_body。
// 判定收敛在 utils/assistantActionRoute 的纯函数里（第四轮审计 I-3/I-8），
// 这里只验「接线接上了」；真值表与默认拒绝在 assistant-route.test.mts 里跑。
// 变异锚点：交换两个分支 → 第 2/3 条红；把 routeDiffCard 换成内联条件 → 第 1 条红。
yes(/routeDiffCard\(card\)/.test(dockCode), 'dock 用共享纯函数判定通道')
yes(/route === 'sql'[\s\S]{0,80}applySqlCard/.test(dockCode),
  'SQL 分支调 applySqlCard')
yes(/route === 'template'[\s\S]{0,80}applyTemplateCard/.test(dockCode),
  '模板分支调 applyTemplateCard（不误落到 SQL 通道）')
// 审计 D 面（2026-11-04 更新）：卡片字段仍全部走插值；助手回答改由
// markdown 渲染后，v-html 的安全边界从「全禁」收紧为「唯一入口」——
// 模板里只许绑定 renderedContent，且该值必须来自 renderAssistantMarkdown
// 的安全实例（原始 HTML 转义 + 链接协议白名单，行为由
// assistant-markdown.test.mts 的 19 条断言钉住）。用户消息不得进该分支。
// ⚠️ 不能再用 `!/v-html/` 的整文件黑名单：它同时禁止了安全渲染，
// 又对注释里的字样误报（2026-11-04 实测）。
yes(!/v-html/.test(cardRaw), '助手卡片不使用 v-html')
const vHtmlExps = [...bubbleCode.matchAll(/\sv-html="([^"]*)"/g)].map((m) => m[1])
yes(vHtmlExps.length > 0 && vHtmlExps.every((e) => e === 'renderedContent'),
  `消息气泡的 v-html 只绑定 renderedContent（实际：${vHtmlExps.join('/') || '无'}）`)
const renderedDecl = bubbleCode.match(/const renderedContent = computed\(([\s\S]{0,240})/)?.[1] ?? ''
yes(/message\.role === 'assistant'/.test(renderedDecl) && /renderAssistantMarkdown\(/.test(renderedDecl),
  'renderedContent 只对助手消息调用安全 markdown 渲染器')
yes(/import \{ renderAssistantMarkdown \} from '@\/utils\/markdown'/.test(bubbleCode),
  '安全渲染器来自 utils/markdown（防同名本地实现）')

console.log('\n== 面板配置按项目解析（审计 I-6 / MIN-6 变异 C）==')
// 丢掉 project_id 后，只配了项目级模型的用户会看到「发送被禁用」，
// 而同一项目的 C8 生成其实能工作（功能不可达）。变异锚点：把两处
// getAssistantConfig(...) 改成 getAssistantConfig() → 下面两条都红。
const cfgCalls = storeCode.match(/getAssistantConfig\([^)]*\)/g) ?? []
yes(cfgCalls.length >= 2, `配置读取出现在 ensure/refresh 两处（${cfgCalls.length}）`)
yes(cfgCalls.length > 0 && cfgCalls.every((s) => s.includes('project_id')),
  '每次读取配置都带当前项目 id（I-6 接线）')

console.log('\n== 确认卡与执行载荷同源（第四轮审计 P0/P1）==')
// 卡片出现时 preview 一次，把服务端摘要与执行清单写进卡片；点击确认只用
// 卡片上的摘要签票。点击时现调 preview 会让「用户看到的旧卡」按
// 「点击时刻的新基线」执行（C4/C5/C8 覆盖未展示版本，C7 多删子项）。
yes(/async function runHydrate\(card: ActionCardState, cid: number\)/.test(storeCode),
  '卡片出现时执行 preview（runHydrate）')
yes(/card\.targets = prev\.targets/.test(storeCode),
  'C7 卡片回填服务端影响范围计数（runner 只给 id/type/name）')
yes(/card\.payload_digest = prev\.payload_digest/.test(storeCode),
  'preview 摘要写回卡片')
// SQL 卡同样在卡片出现时取服务端摘要；点击时不再 preview。
yes(/previewSqlOperation\(base\)/.test(storeCode),
  'SQL 摘要来自服务端 preview（卡片出现时算一次）')
const sliceFn = (name: string) => {
  const start = storeCode.indexOf(`async function ${name}`)
  if (start < 0) return ''
  const rest = storeCode.slice(start)
  const next = rest.indexOf('\n  async function ', 1)
  return next < 0 ? rest : rest.slice(0, next)
}
for (const [fn, previewCall] of [
  ['applyTemplateCard', 'previewTemplateApply('],
  ['applySqlCard', 'previewSqlOperation('],
  ['applyProjectCard', 'previewProjectCreate('],
  ['applyDeleteCard', 'previewDeleteTargets('],
] as const) {
  const body = sliceFn(fn)
  yes(body.length > 0 && !body.includes(previewCall),
    `${fn} 点击时不再重算 preview（旧卡不能按新基线执行）`)
  // 第五轮审计 P0 残留：apply 不能「摘要为空就现补一次 preview」——
  // 那在初始核对失败/慢网络时又退回点击时换基线。没有卡片摘要就拒绝执行。
  yes(!body.includes('hydrateActionCard(card'),
    `${fn} 不在点击时补 preview（失败后只能重新展示，不能继续）`)
  yes(body.includes('if (!card.payload_digest) return'),
    `${fn} 摘要缺失直接失败（不签票、不 apply）`)
}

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
const irrecoverableUses = [
  ...cardCode.matchAll(/t\('aiAssistant\.(actionIrrecoverable|actionRecoverableFalse)'\)/g),
].length
yes(irrecoverableUses === 1, '删除卡只渲染一处不可恢复提示（D10）')
// diff 展示 before/after
yes(cardCode.includes('before') && cardCode.includes('after'), 'diff 卡展示 before/after')
// C8：SQL 卡标题/试运行结果与模板卡分开（用户要知道自己确认的是「保存
// 一条查询操作」，不是「改一个响应模板」）。
yes(cardCode.includes("t('aiAssistant.actionSqlDiffTitle')"), 'SQL 卡标题走独立 i18n 键')
yes(cardCode.includes("t('aiAssistant.actionSqlRunFailed')"), 'SQL 卡展示试运行未通过')
// 变异锚点：把影响范围渲染删掉 → 此断言红
yes(cardCode.includes("t('aiAssistant.actionImpact')"), '删除卡渲染影响范围标签（actionImpact）')
// 删除没有撤销实现（M15：C7 依赖回收站）：applied 卡不能摆一个点了必失败的按钮。
yes(/v-if="undoable"/.test(cardCode) && /capability !== 'delete'/.test(cardCode),
  '删除动作的已执行卡不显示撤销按钮')
// 第五轮审计 P0：核对完成前确认按钮必须禁用；核对失败给出可读提示。
yes(/:disabled="!card\.payload_digest"/.test(cardCode),
  '确认按钮在 preview 摘要就绪前禁用（禁止点击时补基线）')
yes(cardCode.includes("t('aiAssistant.actionPreviewing')"),
  '核对中状态走 i18n（actionPreviewing）')
yes(cardCode.includes("t('aiAssistant.actionPreviewFailed')"),
  '核对失败提示走 i18n（actionPreviewFailed）')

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
  'actionPreviewing', 'actionPreviewFailed', 'actionPreviewRetry',
  // C8 SQL 卡（M-3 接线）：标题、保存说明、名称、试运行两态、生成说明
  'actionSqlDiffTitle', 'actionSqlSaveHint', 'actionSqlName',
  'actionSqlRunOk', 'actionSqlRunFailed', 'actionSqlExplain',
  // 第四轮审计 I-5/M-6：目标披露与授权范围（只给 id 等于没披露）
  'actionSqlTargetProject', 'actionSqlTargetApi', 'actionSqlTargetExample',
  'actionSqlTargetDatasource', 'actionSqlRequiredStep', 'actionGrantScope',
  'capabilitySql', 'capabilityProject', 'capabilityDelete',
  'capabilityActionCreate', 'capabilityActionUpdate', 'capabilityActionDelete',
  // Task 11：页面写回按钮 + 变量推荐 + 跨项目导航失败提示
  'actionApplyEditor', 'actionApplyEditorRun', 'actionApplyEditorSave',
  'actionApplyEditorDone', 'actionPageClosed', 'actionFillForm',
  'actionFillFormRun', 'actionFillFormDone', 'actionOpenSqlSettings',
  'actionAddSelectedVars', 'actionSelectAllVars', 'actionRecommendedVars',
  'actionIgnoreVars', 'actionVarExists', 'actionVarInvalid',
  'actionConfirmCreateFirst', 'actionOpenMatchingOp', 'actionSqlMismatchConfirm',
  'actionSqlMismatchTitle', 'actionDraftAdded', 'actionDraftAddedPartial',
  'actionOpenSqlSettingsFailed', 'handoffNavigationFailed', 'actionBankOpMismatch',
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
