/**
 * Task 8 守卫：BankOpDialog 注册页面桥 provider、消费一次性 draft（统一入口）。
 *
 * 两层判据（R44/R51）：
 *   - 源码层（SFC AST 去注释）钉 provider 注册、page_state 键集合、四个 provider
 *     方法、draft prop/emit 接线与旧 AI 符号清零 —— 注释里的旧符号骗不过去；
 *   - 行为层真 import `planBankOpDraftApply`（单一真源），钉「BankOpDialog 必须
 *     import 并调用同一纯函数、组件里不得内联第二份判据」。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/bank-op-page-state.test.mts
 */
import './register-guard-hook.mjs'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parse as parseSfc } from '@vue/compiler-sfc'
import ts from 'typescript'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const src = read('src/components/workbench/BankOpDialog.vue')
const pkg = JSON.parse(read('package.json'))
const handoff = read('src/stores/assistantHandoff.ts')

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

/** 去注释后取 <script setup> 正文；防注释里的旧符号或未来留档文字骗过断言。 */
function scriptBody(sfc: string): string {
  const start = sfc.indexOf('<script setup')
  const open = sfc.indexOf('>', start)
  const end = sfc.indexOf('</script>', open)
  const text = sfc.slice(open + 1, end)
  const sf = ts.createSourceFile('component.ts', text, ts.ScriptTarget.ES2022, true)
  const printer = ts.createPrinter({ removeComments: true })
  return sf.statements.map((node) => printer.printNode(ts.EmitHint.Unspecified, node, sf)).join('\n')
}
/**
 * 去掉 HTML 注释后的**完整**模板正文。
 *
 * F2（fix round 1）：不能用 `indexOf('</template>')` 切 —— SFC 模板里到处是
 * 嵌套 `<template v-if>` / 插槽模板，第一个 `</template>` 往往在文件前 1/10，
 * 后续模板里的旧 AI 符号就永远不在扫描范围内（实测只切到 2711 字符）。
 * 走 `@vue/compiler-sfc` 的真解析器取 descriptor.template.content，不手写
 * 第二份 HTML 词法器。
 */
function templateBody(sfc: string): string {
  const { descriptor } = parseSfc(sfc, { filename: 'BankOpDialog.vue' })
  return (descriptor.template?.content ?? '').replace(/<!--[\s\S]*?-->/g, '')
}
const code = scriptBody(src)
const tpl = templateBody(src)

// ---- 0) 模板切片自证（F2：防「首个 </template>」截断导致后续模板永不被扫描）----
yes(tpl.length > 0 && tpl.includes('op-vars') && tpl.includes('op-foot'),
  '0.1 模板正文自证：解析到完整模板（含变量区与尾部 footer）',
  `实际长度 ${tpl.length}`)
const injectedSrc = src.replace('    <template #footer>', '    <button @click="openAiSql">AI</button>\n    <template #footer>')
yes(injectedSrc !== src && templateBody(injectedSrc).includes('openAiSql'),
  '0.2 模板切片自证：后续模板注入旧 AI 按钮也会被扫描到（防空串/半截切片）')

// ---- 1) provider 注册与 page_state 键集合 ----
yes(/import\s*\{[^}]*useAssistantPageBridgeStore[^}]*\}\s*from\s*'@\/stores\/assistantPageBridge\.ts'/.test(code),
  '1.1 引用页面桥 store')
yes(/registerPage\(/.test(code), '1.2 调用 registerPage 注册 provider')
yes(/kind:\s*'bank_op'/.test(code), '1.3 kind 是 bank_op')
for (const key of ['current_sql', 'operation_id', 'datasource_id', 'readonly', 'project_id', 'api_id', 'example_id', 'name', 'dirty']) {
  yes(new RegExp(`\\b${key}\\b`).test(code), `1.4.${key} page_state 载荷含 ${key}`)
}
yes(/getState:\s*getPageState|getState:\s*\(\)\s*=>/.test(code), '1.5 provider 暴露 getState')
yes(/addCaptureDrafts/.test(code), '1.6 provider 暴露 addCaptureDrafts')
yes(/getCaptureVars/.test(code), '1.7 provider 暴露 getCaptureVars')
yes(/focusCaptureArea/.test(code), '1.8 provider 暴露 focusCaptureArea')

// ---- 2) label 与 readonly 文案（brief 接口）----
yes(/t\('aiAssistant\.pageBankOpChip',\s*\{\s*name:\s*opForm\.value\.name\s*\|\|\s*t\('aiAssistant\.pageNewOp'\)/.test(code)
  || /pageBankOpChip/.test(code),
  '2.1 label 使用 pageBankOpChip（新建时用 pageNewOp 兜底）')
yes(/pageReadonly/.test(code), '2.2 readonly 时 label 追加 pageReadonly')

// ---- 3) draft prop / emit 接线（R44：真类型是 BankOpHandoffPayload）----
yes(/draft\?:\s*BankOpHandoffPayload\s*\|\s*null/.test(code),
  '3.1 props 声明 draft?: BankOpHandoffPayload | null（不是 BankOpDraftPayload）')
yes(/draft-consumed/.test(src), '3.2 emits 声明 draft-consumed')
yes(/emit\('draft-consumed'\)/.test(code), '3.3 消费后真的 emit draft-consumed')
yes(/import type\s*\{[^}]*BankOpHandoffPayload[^}]*\}\s*from\s*'@\/stores\/assistantHandoff\.ts'/.test(code)
  || /import\s*\{[^}]*type\s+BankOpHandoffPayload[^}]*\}\s*from\s*'@\/stores\/assistantHandoff\.ts'/.test(code),
  '3.4 BankOpHandoffPayload 从 assistantHandoff.ts 导入')
yes(/project_id:\s*number[\s\S]{0,120}datasource_id\?[\s\S]{0,120}operation_id\?[\s\S]{0,120}sql:\s*string[\s\S]{0,120}suggestions:\s*CaptureSuggestion\[\]/.test(handoff),
  '3.5 前置：handoff 类型含 project_id/datasource_id/operation_id/sql/suggestions')
yes(!/BankOpDraftPayload/.test(code), '3.6 组件不得引用 bridge 的 BankOpDraftPayload 类型')

// ---- 4) draft watcher 走同一纯函数（R51：单一真源，不许第二份判据）----
yes(/from\s+'@\/utils\/bankOpDraftApply\.ts'/.test(code) || /from\s+'\.\.\/\.\.\/utils\/bankOpDraftApply\.ts'/.test(code),
  '4.1 BankOpDialog import 单一真源 bankOpDraftApply.ts')
yes(/planBankOpDraftApply\s*\(/.test(code), '4.2 BankOpDialog 真调用 planBankOpDraftApply')
yes(!/function planBankOpDraftApply/.test(code), '4.3 组件里不得内联第二份 planBankOpDraftApply')
yes(/watch\(\s*\[\s*\(\)\s*=>\s*props\.modelValue,\s*\(\)\s*=>\s*props\.draft/.test(code)
  || /watch\(\s*\(\)\s*=>\s*\[\s*props\.modelValue,\s*props\.draft/.test(code),
  '4.4 draft watcher 监听 [modelValue, draft]')
yes(/consumed/.test(code) && /planBankOpDraftApply\(/.test(code),
  '4.5 watcher 把 consumed 标志交给纯函数')

const draftKeyBody = code.match(/function draftKey\(d: BankOpHandoffPayload\): string \{[\s\S]*?\n\}/)?.[0] ?? ''
yes(draftKeyBody.length > 0, '4.6 能切出 draftKey 函数体')
if (draftKeyBody.length > 0) {
  yes(/d\.fields/.test(draftKeyBody) && /d\.page_token_hint/.test(draftKeyBody),
    '4.7 draftKey 把 fields 与 page_token_hint 纳入指纹（两份不同 prefill 不互吞）')
}

// ---- 5) draft 消费语义接线（R44：确认 / 取消 / 预选数据源）----
yes(/needsOverwriteConfirm|planBankOpDraftApply/.test(code), '5.1 needsConfirm 走同一真源规划')
yes(/needsOverwriteConfirm/.test(read('src/utils/bankOpFormApply.ts')),
  '5.2 前置：needsOverwriteConfirm 在 bankOpFormApply.ts（Task 6 迁出的真源）')
yes(/planBankOpDraftApply/.test(code) && /addRule/.test(code), '5.3 建议合并由单一真源规划后落表')
const consumeFn = code.match(/async function consumeDraft\([^]*?\n\}/)?.[0]
  ?? code.match(/async function applyBankOpDraft\([^]*?\n\}/)?.[0] ?? ''
yes(consumeFn.length > 0, '5.4 能切出 draft 消费函数体')
if (consumeFn.length > 0) {
  yes(/plan\.datasourceId\s*!=[\s\S]{0,100}opForm\.value\.datasource_id\s*=\s*plan\.datasourceId/.test(consumeFn),
    '5.5 新建且数据源为空时用 plan.datasourceId（真源规划）预选')
  yes(/planBankOpDraftApply\(/.test(consumeFn), '5.6 消费函数调用同一纯函数')
  yes(!/updateOperation|createOperation|runOperation|write_project_vars/.test(consumeFn),
    '5.7 消费路径绝不调用保存/运行端点（只写表单）')
  yes(/emit\('draft-consumed'\)/.test(consumeFn), '5.8 用户取消也 emit draft-consumed 清 handoff')
}

// ---- 6) apply('fill'|'fill_run') 委托整单代填或单 SQL 写入，不内联第二份判据 ----
/** 按 provider 键名切函数体（AST 打印后缩进会变，不能钉固定空格数）。 */
function providerMethod(name: string, next: string): string {
  const a = code.indexOf(`${name}: async (`)
  const boundary = next.endsWith(',') ? next : `${next}:`
  const b = code.indexOf(boundary, a + 1)
  return a >= 0 && b > a ? code.slice(a, b) : ''
}
const applyBody = providerMethod('apply', 'addCaptureDrafts')
yes(applyBody.length > 0, '6.1 能切出 provider.apply 函数体')
if (applyBody.length > 0) {
  yes(/mode !== 'fill' && mode !== 'fill_run'/.test(applyBody), '6.2 未知 mode 拒绝')
  yes(/payload\.sql/.test(applyBody), '6.3 从 payload.sql 取旧路径生成结果')
  yes(/consumePrefill\(payload\)/.test(applyBody), '6.4 apply 委托 consumePrefill 整单字段写入函数')
  yes(/if\s*\(props\.readonly\)\s*return\s*\{\s*ok:\s*false,\s*reason:\s*'readonly'\s*\}/.test(applyBody),
    '6.5 readonly 失败关闭')
  yes(!/opForm\.value\.(name|datasource_id|timeout_ms|max_rows|description|captureRules)\s*=/.test(applyBody),
    '6.6 apply 不内联第二份字段写入判据（旧路径单 SQL 写入除外）')
  yes(!/updateOperation|createOperation|runOperation|write_project_vars|previewOperation/.test(applyBody),
    '6.7 apply 不调用保存端点')
  yes(/onRun\(\)/.test(applyBody), '6.8 fill_run 调 onRun()')
}
const prefillFn = code.match(/async function consumePrefill\([^]*?\n\}/)?.[0] ?? ''
yes(prefillFn.length > 0, '6.9 能切出 consumePrefill 函数体')
if (prefillFn.length > 0) {
  yes(/consumeDraft\(/.test(prefillFn), '6.10 consumePrefill 走 consumeDraft 同一详情门控与写入路径')
  yes(!/planBankOpDraftApply\(/.test(prefillFn), '6.11 consumePrefill 不内联第二份规划判据')
  yes(!/opForm\.value\.(name|datasource_id|sql_text|timeout_ms|max_rows|description|captureRules)\s*=/.test(prefillFn),
    '6.12 consumePrefill 不内联第二份字段写入')
  // P1-2（fix round 2）：consumePrefill 必须把作者原文 payload.fields 随载荷带走
  //（rawFields），归一只用于写入——丢掉原文时显式 null 判据会拿归一对象当原文。
  // 第二条钉 input 侧：consumeDraft 的 plan 输入必须透传原文（变异成 undefined
  // 或归一对象都红）。TS 桥接用 `as unknown as`，正则里用 `\? ` 通配可选空白。
  yes(/const rawFields = hasFields \? \(payload\.fields as unknown as Record<string, unknown>\) : undefined/.test(prefillFn)
    && /\.\.\.\(rawFields \? \{ rawFields \} : \{\}\),/.test(prefillFn),
    '6.18 consumePrefill 保留作者原文 rawFields 随载荷传递（P1-2）')
}
yes(/\(d as \{[\s\S]{0,40}rawFields\?: Record<string, unknown>[\s\S]{0,40}\}\)\.rawFields\s*\?\?\s*\(d\.fields \? \(d\.fields as unknown as Record<string, unknown>\) : undefined\),/.test(code),
  '6.19 consumeDraft 的 plan 输入透传作者原文（不传 undefined/归一对象）')
// P2（fix round 2 防御行）：flushPendingPrefill 落表前必须比对载荷 identity 与
// 当前表单——跨操作 pending 一律 settle 失败，绝不把 A 操作的代填写进 B 表单。
const flushFn = code.match(/function flushPendingPrefill\(epoch: number\): void \{[\s\S]*?\n\}/)?.[0] ?? ''
yes(flushFn.length > 0, '6.20 能切出 flushPendingPrefill 函数体')
if (flushFn.length > 0) {
  yes(/d\.operation_id != null\s*\?\s*d\.operation_id === opForm\.value\.id/.test(flushFn)
    && /if \(!identityMatches\)\s*\{\s*clearPendingPrefill\(false\)/.test(flushFn),
    '6.21 flush 前比对 identity：不匹配 clearPendingPrefill(false)（P2）')
}
yes(/const result = await consumePrefill\(payload\)/.test(applyBody),
  '6.13 apply 等待整单消费最终结果（不是暂存即成功）')
yes(/const failure = bankOpApplyFailureReason\(result\)[\s\S]{0,60}if \(failure\)\s*return \{ ok: false, reason: failure \}/.test(applyBody),
  '6.14 用户取消覆盖确认返回可区分 reason=cancelled（统一失败映射）')
// P1-5（fix round 2）：run 失败不得报成功——onRun 的布尔要接住，失败报可区分
// 的 run_failed，让卡片给终态提示而不是红色「写回失败」（AST 打印会把 if 体
// 换行，故 `\s*` 通配空白）。
yes(/if \(mode === 'fill_run'\)\s*\{\s*const ran = await onRun\(\);\s*if \(!ran\)\s*return \{ ok: false, reason: 'run_failed' \};?\s*\}/.test(applyBody),
  '6.15 fill_run 只在 fill 最终成功后调用 onRun，且 run 失败报 run_failed')
// P1-6（fix round 2）：多字段覆盖确认必须真的换行——dangerouslyUseHTMLString +
// <br>，且字段名（i18n 译文）先 escapeHtml。纯文本 \n 在 MessageBox 里不换行。
yes(/dangerouslyUseHTMLString:\s*true/.test(code.slice(code.indexOf('async function confirmDialog'), code.indexOf('async function confirmDialog') + 500)),
  '6.16 confirmDialog 开 dangerouslyUseHTMLString（多字段换行的前提）')
yes(/escapeHtml\(t\(k\)\)/.test(code) && /\.join\('<br>'\)/.test(code)
  && !/join\('\\n'\)/.test(code),
  '6.17 字段名先 escapeHtml 再以 <br> 分行（不再用 \\n 拼接）')

// ---- 7) addCaptureDrafts：只追加草稿行，绝不保存 ----
const draftsBody = providerMethod('addCaptureDrafts', 'getCaptureVars,')
yes(draftsBody.length > 0, '7.1 能切出 provider.addCaptureDrafts 函数体')
if (draftsBody.length > 0) {
  yes(/readonly:\s*!!props\.readonly/.test(draftsBody), '7.2 readonly 失败关闭')
  yes(!/updateOperation|createOperation|runOperation|write_project_vars|previewOperation/.test(draftsBody),
    '7.3 绝不调用保存/运行端点')
  yes(/applyBankOpCaptureDrafts\(payload/.test(draftsBody),
    '7.4 provider 委托同一草稿合并函数（行为见 bank-op-draft-race.test.mts）')
  const captureSrc = read('src/utils/bankOpCaptureDrafts.ts')
  yes(/conflictNames/.test(captureSrc) && /invalidNames/.test(captureSrc) && /added/.test(captureSrc)
    && /focusCaptureArea\(\)/.test(captureSrc) && /captureMergeNote\(/.test(captureSrc),
    '7.5 合并函数返回计数/名单，且有新增聚焦 + 跳过提示')
}

// ---- 8) getState 隐藏时返回 null ----
const stateFn = code.match(/function\s+\w*PageState\(\)[^]*?\n\}/)?.[0]
  ?? code.match(/function\s+getBankOpState\(\)[^]*?\n\}/)?.[0] ?? ''
yes(stateFn.length > 0, '8.1 能切出 getState 函数体')
if (stateFn.length > 0) {
  yes(/if\s*\(!dialogVisible\.value\)\s*return\s*null/.test(stateFn), '8.2 隐藏时返回 null')
  yes(/props\.apiId\s*\?\?\s*null/.test(stateFn), '8.3 api_id 取 props.apiId ?? null')
  yes(/example_id:\s*null/.test(stateFn), '8.4 example_id 恒 null')
  yes(/function resetBaseline\(\)/.test(code), '8.7 打开/重置/保存共用 baseline 函数')
  yes(/dirty:\s*bankOpFormFingerprint\(opForm\.value\)\s*!==\s*baselineFormFingerprint\.value/.test(stateFn),
    '8.8 dirty 由当前表单指纹与打开快照比较得出')
  yes(/resetBaseline\(\)/.test(code.match(/watch\(\(\) => props\.modelValue[\s\S]*?\n\}\)/)?.[0] ?? ''),
    '8.9 详情加载完成后重置 dirty 基线')
  yes(/resetBaseline\(\)/.test(code.match(/async function onSaveOp\(\)[\s\S]*?\n\}/)?.[0] ?? ''),
    '8.10 保存成功后重置 dirty 基线')
}
const { bankOpFormFingerprint } = await import('../src/utils/bankOpDraftApply.ts')
{
  const base = {
    name: 'n', datasource_id: 4, sql_text: 'SELECT 1', timeout_ms: 3200,
    max_rows: 250, description: 'd',
    captureRules: [{ var: 'a', path: '$.a', regex: '^u', global: true, uid: 1 }],
  }
  const initial = bankOpFormFingerprint(base as never)
  yes(initial === bankOpFormFingerprint({ ...base, captureRules: [{ ...base.captureRules[0], uid: 82 }] } as never),
    '8.11 行为层：uid 变化不算 dirty')
  yes(initial !== bankOpFormFingerprint({ ...base, name: 'changed' } as never),
    '8.12 行为层：name 变化算 dirty')
  yes(initial !== bankOpFormFingerprint({ ...base, captureRules: [] } as never),
    '8.13 行为层：captureRules 变化算 dirty')
}

// ---- 9) 旧 AI 符号清零（R44 枚举清单；保留 useAssistantOverlay/onRun/addRule/captureRules）----
for (const old of [
  'AiPanelShell', 'aiSqlAssist', 'onGenerateSql', 'onBackfillAiSql', 'applyCaptureSuggestion',
  'resetAiPanelState', 'loadAiConvs', 'lateBindAiConv', 'aiGenSeq', 'aiSqlConvId',
  'aiSqlVisible', 'aiSqlIntent', 'aiSqlBrowsing', 'aiSqlLoading', 'aiClearingConv',
  'aiSessionConvIds', 'aiStatusInfo', 'aiConvs', 'aiConvsLoading', 'aiConvsSeq',
  'aiBindEpoch', 'aiSavedOpByEpoch', 'rememberAiSavedOp', 'rememberAiConv',
  'bindAiSessionsToOp', 'openAiSql', 'enterAiPanel', 'openAiConv', 'onNewAiWindow',
  'onResumeAiConv', 'onClearAiConversation', 'onAiIntentKeydown', 'loadAiSqlSources',
  'loadStatusHint', 'aiShellRef', 'aiInputRef', 'aiTurns', 'aiTurnCount', 'aiShellMessages',
  'aiTurnAt', 'aiMsgsError', 'aiMode', 'aiTip', 'aiDisabled', 'canSendAi', 'aiFillable',
  'aiBackfillTip', 'aiOpId', 'aiDatasourceLabel', 'aiHeadTitle', 'aiHistoryHint', 'aiEmptyHint',
  'bindConversationOp', 'listAIConversations', 'getAIConversationMessages',
  'deleteAIConversation', 'currentAIConfig', 'aiSources',
]) {
  yes(!new RegExp(`\\b${old}\\b`).test(code) && !new RegExp(`\\b${old}\\b`).test(tpl),
    `9.${old} 旧 AI 符号清零`)
}
for (const keep of ['useAssistantOverlay', 'onRun', 'addRule', 'captureRules', 'savedRulesFingerprint', 'planBankOpDraftApply']) {
  yes(new RegExp(`\\b${keep}\\b`).test(code), `9.保留.${keep} 主流程保留`)
}
yes(!/AiPanelShell/.test(tpl), '9.模板 AI 面板块已删')
yes(!/ai-panel-shell/.test(tpl), '9.模板 ai-panel-shell 标签已删')
const aiBtn = tpl.match(/AI\s*<\/el-button>/) ?? tpl.match(/@click="openAiSql"/) ?? []
yes(aiBtn.length === 0, '9.模板 AI 按钮已删')

// ---- 10) 组件不再 import 已无消费者的 AI API（api 面收窄）----
const importBlock = code.slice(code.indexOf("<script"), 3000)
for (const gone of ['aiSqlAssist', 'bindConversationOp', 'listAIConversations',
  'getAIConversationMessages', 'deleteAIConversation', 'currentAIConfig', 'aiSources',
  'AiSourceSelect', 'AiPanelShell']) {
  yes(!new RegExp(`\\b${gone}\\b`).test(code), `10.${gone} import 清零`)
}

// ---- 11) 新守卫必须在创建它的提交里注册进 test 链（R38）----
yes(String(pkg.scripts?.test ?? '').includes('scripts/bank-op-page-state.test.mts'),
  '11.1 bank-op-page-state.test.mts 已注册进 npm test 链')
yes(String(pkg.scripts?.test ?? '').includes('scripts/bank-op-draft-apply.test.mts'),
  '11.2 bank-op-draft-apply.test.mts 已注册进 npm test 链')

// ---- 12) 行为层：真 import 单一真源，钉住组件调用的函数确实存在 ----
const draftApply = await import('../src/utils/bankOpDraftApply.ts').catch((e) => {
  console.error(`✗ 12.1 bankOpDraftApply.ts 可导入：${(e as Error).message.split('\n')[0]}`)
  return null
})
yes(draftApply !== null && typeof draftApply?.planBankOpDraftApply === 'function',
  '12.1 planBankOpDraftApply 从 utils 真源导出')
if (draftApply) {
  // 组件内的调用形态必须与真源签名一致：input 四键、输出五键。
  const probe = draftApply.planBankOpDraftApply({
    currentSql: 'SELECT 1', draft: null, readonly: false, consumed: false, existingVars: [],
  })
  for (const key of ['needsConfirm', 'addRules', 'skipReason', 'focusCapture']) {
    yes(key in probe, `12.2.${key} 输出含 ${key}（组件按此接线）`)
  }
  yes(!('nextSql' in probe) || probe.nextSql === undefined,
    '12.3 draft 为 null 时 nextSql 缺省（不写 SQL）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
