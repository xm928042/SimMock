/**
 * Task 8 守卫：planBankOpDraftApply 六类边界必须可执行（R18/F6）。
 *
 * 真输入覆盖六类边界（brief/裁决原文）：
 *   ① 空 SQL（且 suggestions 也空 → 只聚焦）
 *   ② 同文（不弹确认）
 *   ③ 不同文需确认（needsConfirm=true，取消时不写 SQL/草稿）
 *   ④ 非法/同名建议（跳过并提示，绝不静默覆盖）
 *   ⑤ readonly（什么都不做）
 *   ⑥ 重复 draft（consumed=true → 直接跳过）
 *
 * 并钉住「只规划 addRule({var,path}) 草稿、不调用保存端点」：本文件的**全部**
 * import 面不含任何写端点；输出 addRules 只有 {var, path} 两键。
 *
 * 变异验证锚点（R18 落盘变异的两条目标）：
 *   - M1：绕过 needsOverwriteConfirm（把 needsConfirm 恒 false）→ 3 组红；
 *   - M2：直接把建议写成已保存规则/调保存端点（在输出里塞 saveRules/返回写端点
 *     计划）→ 6 组红。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/bank-op-draft-apply.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const src = readFileSync(`${root}src/utils/bankOpDraftApply.ts`, 'utf8')

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const { planBankOpDraftApply, bankOpFormFingerprint, bankOpApplyFailureReason, bankOpPrefillPayload } = await import('../src/utils/bankOpDraftApply.ts')

type Draft = {
  project_id: number
  datasource_id?: number | null
  operation_id?: number | null
  sql: string
  suggestions: Array<{ var: string; path: string; regex?: string; scope?: string } | unknown>
  fields?: Record<string, unknown>
  page_token_hint?: string | null
  display?: Record<string, unknown> | null
}
const draft = (patch: Partial<Draft> = {}): Draft => ({
  project_id: 1,
  datasource_id: 7,
  operation_id: null,
  sql: '',
  suggestions: [],
  ...patch,
})
const run = (currentSql: string, d: Draft, opts: { readonly?: boolean; consumed?: boolean; existingVars?: string[]; confirmed?: boolean; currentForm?: Record<string, unknown>; rawFields?: Record<string, unknown> | null } = {}) =>
  planBankOpDraftApply({
    currentSql,
    draft: d as never,
    readonly: opts.readonly ?? false,
    consumed: opts.consumed ?? false,
    existingVars: opts.existingVars ?? [],
    confirmed: opts.confirmed,
    currentForm: opts.currentForm as never,
    ...(opts.rawFields !== undefined ? { rawFields: opts.rawFields } : {}),
  })

// ---- 0) 形状契约（R51：签名固定）----
yes(/export function planBankOpDraftApply/.test(src), '0.1 导出 planBankOpDraftApply')
yes(/interface BankOpDraftApplyInput/.test(src), '0.2 声明 BankOpDraftApplyInput 输入类型')
for (const key of ['currentSql', 'draft', 'readonly', 'consumed', 'existingVars']) {
  yes(new RegExp(`\\b${key}\\b`).test(src), `0.3.${key} 输入含 ${key}`)
}

// ---- 1) 边界①：空 SQL ----
yes(!('nextSql' in run('', draft())) || run('', draft()).nextSql === undefined,
  '1.1 空 SQL 不填（nextSql 缺省）')
yes(run('', draft()).focusCapture === true, '1.2 空 SQL 只聚焦变量区')
yes(run('', draft({ suggestions: [{ var: 'token', path: '$.rows[0].token' }] })).focusCapture === true,
  '1.3 有建议时同样聚焦')
{
  const p = run('', draft({ suggestions: [{ var: 'token', path: '$.rows[0].token' }] }))
  yes(JSON.stringify(p.addRules) === JSON.stringify([{ var: 'token', path: '$.rows[0].token' }]), '1.4b 空 SQL 的建议只产出草稿行')
  yes(p.needsConfirm === false && p.skipReason === null,
    '1.4 有建议且 SQL 空时：加草稿、不确认、无 skip')
}

// ---- 2) 边界②：同文 ----
{
  const p = run('SELECT id FROM users', draft({ sql: 'SELECT id FROM users' }))
  yes(p.needsConfirm === false, '2.1 同文不弹确认')
  yes(p.nextSql === 'SELECT id FROM users', '2.2 同文 nextSql 就是原文（写不写都一样）')
  yes(p.skipReason === null, '2.3 同文不跳过')
}

// ---- 3) 边界③：不同文需确认 ----
{
  const p = run('SELECT id FROM old', draft({ sql: 'SELECT id FROM users' }))
  yes(p.needsConfirm === true, '3.1 不同文 needsConfirm=true')
  yes(!('nextSql' in p) || p.nextSql === undefined,
    '3.2 待确认时不产出 nextSql（防调用方未确认就误写）')
  // 确认后（confirmed=true）：nextSql 是草稿 SQL。
  const applied = planBankOpDraftApply({
    currentSql: 'SELECT id FROM old', draft: { project_id: 1, sql: 'SELECT id FROM users', suggestions: [] } as never,
    readonly: false, consumed: false, existingVars: [], confirmed: true,
  })
  yes(applied.nextSql === 'SELECT id FROM users', '3.2b confirmed=true 后产出草稿 SQL')
  // 取消路径：调用方确认失败时不得写 SQL —— confirmed=false 的二次规划返回
  // 「什么都没发生」等价的计划（R44：取消时不写 SQL/草稿）。
  const cancelled = planBankOpDraftApply({
    currentSql: 'SELECT id FROM old', draft: { project_id: 1, sql: 'SELECT id FROM users', suggestions: [] } as never,
    readonly: false, consumed: false, existingVars: [], confirmed: false,
  })
  yes(cancelled.needsConfirm === true && (!('nextSql' in cancelled) || cancelled.nextSql === undefined),
    '3.3 confirmed=false（用户取消）不产出 nextSql')
  yes(JSON.stringify(cancelled.addRules) === '[]', '3.3b 取消时草稿也不写')
}
{
  const p = run('SELECT id FROM old', draft({ sql: 'SELECT id FROM users' }), { confirmed: true })
  yes(p.needsConfirm === true, '3.5 确认通过仍标记 needsConfirm=true（供调用方记录已确认）')
  yes(p.nextSql === 'SELECT id FROM users', '3.6 确认后写草稿 SQL')
  yes(JSON.stringify(p.addRules) === '[]', '3.7 确认后仍只写 SQL（无建议时无草稿行）')
}
{
  const p = run('SELECT id FROM old', draft({ sql: 'SELECT id FROM users', suggestions: [{ var: 'a', path: '$.b' }] }), { confirmed: true })
  yes(JSON.stringify(p.addRules) === JSON.stringify([{ var: 'a', path: '$.b' }]), '3.8 确认后草稿行一并规划')
}
{
  // 带建议的不同文：确认前不加草稿（取消时草稿也不写，R44）。
  const p = run('SELECT id FROM old', draft({ sql: 'SELECT id FROM users', suggestions: [{ var: 'a', path: '$.b' }] }))
  yes(p.needsConfirm === true && p.addRules.length === 0, '3.4 待确认时暂不加草稿（确认后由调用方再规划）')
}

// ---- 4) 边界④：非法/同名建议 ----
{
  const p = run('', draft({
    suggestions: [
      { var: 'ok', path: '$.a' },
      { var: 'ok', path: '$.dup' },
      { var: '9bad', path: '$.x' },
      'garbage',
    ],
  }))
  yes(JSON.stringify(p.addRules) === JSON.stringify([{ var: 'ok', path: '$.a' }]), '4.1 只规划合法且不重名的草稿行')
  yes(p.focusCapture === true, '4.2 跳过时仍聚焦变量区')
  yes(p.skipReason === null, '4.3 建议被跳过不算整体 skip（调用方按名单提示）')
}
{
  // existingVars 传入的既有变量名同样判重（对齐 planCaptureMerge 的裸名判据）。
  const p = run('', draft({ suggestions: [{ var: 'dup', path: '$.a' }] }), { existingVars: ['dup'] })
  yes(JSON.stringify(p.addRules) === '[]', '4.4 与现有变量同名也跳过')
}

// ---- 5) 边界⑤：readonly ----
{
  const p = run('SELECT id FROM old', draft({ sql: 'SELECT id FROM users', suggestions: [{ var: 'a', path: '$.b' }] }),
    { readonly: true })
  yes(p.skipReason === 'readonly', '5.1 readonly skipReason')
  yes(!('nextSql' in p) || p.nextSql === undefined, '5.2 readonly 不写 SQL')
  yes(JSON.stringify(p.addRules) === '[]', '5.3 readonly 不加草稿')
  yes(p.needsConfirm === false && p.focusCapture === false, '5.4 readonly 不确认不聚焦')
}

// ---- 6) 边界⑥：重复 draft（consumed=true）----
{
  const p = run('', draft({ sql: 'SELECT 1', suggestions: [{ var: 'a', path: '$.b' }] }), { consumed: true })
  yes(p.skipReason === 'consumed', '6.1 consumed skipReason')
  yes(!('nextSql' in p) || p.nextSql === undefined, '6.2 重复 draft 不写 SQL')
  yes(JSON.stringify(p.addRules) === '[]', '6.3 重复 draft 不加草稿')
  yes(p.needsConfirm === false && p.focusCapture === false, '6.4 重复 draft 不确认不聚焦')
}

// ---- 7) draft 为 null / 缺字段（防御）----
{
  const p = planBankOpDraftApply({ currentSql: '', draft: null, readonly: false, consumed: false, existingVars: [] })
  yes(p.skipReason === 'no_draft', '7.1 draft=null skipReason=no_draft')
  yes(JSON.stringify(p.addRules) === '[]', '7.2 draft=null 不加草稿')
}
{
  // 建议不是 {var,path} 形态：跳过，不让脏数据变成一行空变量。
  const p = run('', draft({ suggestions: [null, 42, {}] }))
  yes(JSON.stringify(p.addRules) === '[]', '7.3 非 {var,path} 形态的建议全部跳过')
}
{
  // 数据源预选：新建操作且 datasource_id 有值 → 提示调用方预选。
  const p = run('', draft({ datasource_id: 9 }))
  yes((p as { datasourceId?: number | null }).datasourceId === 9,
    '7.4 输出 datasourceId 供新建操作预选')
  const p2 = run('', draft({ datasource_id: 9, operation_id: 3 }))
  yes((p2 as { datasourceId?: number | null }).datasourceId === undefined,
    '7.5 已有操作（operation_id 非空）不预选数据源')
}

// ---- 8) R18 硬项：只规划草稿、不调用保存端点 ----
yes(!/previewOperation|runOperation|updateOperation|createOperation|write_project_vars|fetch\(|axios/.test(src),
  '8.1 纯函数不引用任何保存/运行端点')
const exported = Object.keys(await import('../src/utils/bankOpDraftApply.ts'))
yes(exported.every((k) => !/save|Save/.test(k)), '8.2 不导出「保存规则」类函数')
{
  // addRules 行只含 var/path（调用方只允许 addRule({var,path})）。
  const p = run('', draft({ suggestions: [{ var: 'a', path: '$.b', extra: 'x' }] }))
  const row = p.addRules[0] as Record<string, unknown> | undefined
  if (row) {
    yes(JSON.stringify(Object.keys(row).sort()) === JSON.stringify(['path', 'var']), '8.3 addRules 行只有 var/path 两键')
  } else {
    yes(false, '8.3 addRules 行只有 var/path 两键', 'addRules 为空，钉不住行形状')
  }
}

// ---- 9) 整单 fields：覆盖确认 / 全字段代填 / 规则透传 / dirty 指纹 ----
const fullFields = {
  name: '查询最后登录用户',
  datasource_id: 4,
  sql_text: 'SELECT username FROM users',
  timeout_ms: 3200,
  max_rows: 250,
  description: 'AI 整单代填',
  capture_rules: [
    { var: 'last_login_username', path: '$.username', regex: '^u', scope: 'global' },
  ],
}
const emptyForm = {
  name: '', datasource_id: null, sql_text: '', timeout_ms: null,
  max_rows: null, description: null, captureRules: [],
}
{
  const p = run('', draft({ suggestions: [
    { var: 'last_login_username', path: '$.username', regex: '^u', scope: 'global' },
  ] }))
  yes(p.addRules[0]?.scope === 'global' && p.addRules[0]?.regex === '^u',
    '9.1 prefill 建议的 scope=global 与 regex 逐字保留')
  yes(JSON.stringify(Object.keys(p.addRules[0] ?? {}).sort()) === JSON.stringify(['path', 'regex', 'scope', 'var']),
    '9.2 带扩展字段的建议不再被降级成 var/path 两键')
}
{
  const p = run('', draft({ fields: fullFields }), { currentForm: emptyForm })
  yes(p.needsConfirm === false, '9.3 空表单全字段代填无需覆盖确认')
  yes(p.nextFields != null && JSON.stringify(p.nextFields) === JSON.stringify(fullFields),
    '9.4 nextFields 七字段逐字段等值（含 capture_rules / global / regex）')
  yes(p.nextSql === undefined && p.addRules.length === 0 && p.datasourceId === undefined,
    '9.5 fields 优先时不再重复走旧 SQL / suggestions 路径')
}
{
  const occupied = {
    ...emptyForm, name: '旧名称', sql_text: 'SELECT old',
    description: '旧描述', captureRules: [{ var: 'old', path: '$.x', regex: '', global: false }],
  }
  const p = run('SELECT old', draft({ fields: fullFields }), { currentForm: occupied })
  yes(p.needsConfirm === true, '9.6 已有非空字段不同时要求覆盖确认')
  yes(JSON.stringify(p.overwriteFields) === JSON.stringify(['name', 'sql_text', 'description', 'capture_rules']),
    '9.7 overwriteFields 逐项列出值不同的字段')
  yes(p.nextSql === undefined && p.nextFields === undefined && p.addRules.length === 0,
    '9.8 首次规划不产出任何写入动作')
  const cancelled = run('SELECT old', draft({ fields: fullFields }), { currentForm: occupied, confirmed: false })
  yes(cancelled.nextFields === undefined && cancelled.nextSql === undefined && cancelled.addRules.length === 0,
    '9.9 confirmed=false 不写整单字段')
  const confirmed = run('SELECT old', draft({ fields: fullFields }), { currentForm: occupied, confirmed: true })
  yes(JSON.stringify(confirmed.nextFields) === JSON.stringify(fullFields),
    '9.10 confirmed=true 产出完整 nextFields（整单确认）')
}
{
  // 七字段（含 capture_rules）与当前表单完全一致时不应打扰用户；规则比较必须归一
  // scope/global，不能因为表单用 global:true、prefill 用 scope:'global' 就误报覆盖。
  const sameForm = {
    ...emptyForm,
    name: fullFields.name,
    datasource_id: fullFields.datasource_id,
    sql_text: fullFields.sql_text,
    timeout_ms: fullFields.timeout_ms,
    max_rows: fullFields.max_rows,
    description: fullFields.description,
    captureRules: [{ var: 'last_login_username', path: '$.username', regex: '^u', global: true }],
  }
  const p = run('SELECT username FROM users', draft({ fields: fullFields }), { currentForm: sameForm })
  yes(p.needsConfirm === false && p.overwriteFields === undefined,
    '9.15 七字段完全相同时不弹覆盖确认')
  yes(JSON.stringify(p.nextFields) === JSON.stringify(fullFields),
    '9.16 同值 prefill 直接产出完整 nextFields')
}
{
  // 后端 CaptureRule 默认 scope='interface'，且 regex 可能为 null；完整 fields 的
  // 逐字段等值不能被归一化悄悄改成「缺省 scope」或丢掉 null 语义。
  const interfaceFields = {
    ...fullFields,
    capture_rules: [{ var: 'plain_capture', path: '$.plain', regex: null, scope: 'interface' }],
  }
  const p = run('', draft({ fields: interfaceFields }), { currentForm: emptyForm })
  yes(JSON.stringify(p.nextFields) === JSON.stringify(interfaceFields),
    '9.17 nextFields 保留 interface scope 与 regex:null')
}
{
  // 空 capture_rules 对已有规则是破坏性变更：必须先确认，不能无提示清空。
  const clearRules = { ...fullFields, capture_rules: [] }
  const current = {
    ...emptyForm,
    captureRules: [{ var: 'old', path: '$.old', regex: '', global: false }],
  }
  const p = run('', draft({ fields: clearRules }), { currentForm: current })
  yes(p.needsConfirm === true && JSON.stringify(p.overwriteFields) === JSON.stringify(['capture_rules']),
    '9.18 空 capture_rules 清空既有规则前要求确认')
  yes(p.nextFields === undefined, '9.19 清空前不产出 nextFields')
  const confirmed = run('', draft({ fields: clearRules }), { currentForm: current, confirmed: true })
  yes(JSON.stringify(confirmed.nextFields?.capture_rules) === '[]',
    '9.20 确认后才允许清空既有规则')
}
{
  const onlyName = { ...fullFields, name: '' }
  const p = run('', draft({ fields: onlyName }), { currentForm: { ...emptyForm, name: '保留原名' } })
  yes(p.nextFields?.name === '保留原名' && p.overwriteFields === undefined,
    '9.11 fields 中的空值不覆盖当前非空值，且不列入覆盖确认')
  yes(p.nextFields?.capture_rules[0]?.scope === 'global' && p.nextFields?.capture_rules[0]?.regex === '^u',
    '9.12 空值回退后其余字段仍保留 global/regex')
}
{
  // P1-4 fix round 2：用户取消 global 后表单行是 global:false（toFormCaptureRules
  // 显式重建键后不再有 scope:'global' 残留）。同值 prefill（scope:'global'）必须
  // 判出差异弹覆盖确认，不能按陈旧 scope 归一成「无变化」静默复活 global:true。
  const unglobalForm = {
    ...emptyForm,
    name: fullFields.name, datasource_id: fullFields.datasource_id,
    sql_text: fullFields.sql_text, timeout_ms: fullFields.timeout_ms,
    max_rows: fullFields.max_rows, description: fullFields.description,
    captureRules: [{ var: 'last_login_username', path: '$.username', regex: '^u', global: false }],
  }
  const p = run('SELECT username FROM users', draft({ fields: fullFields }), { currentForm: unglobalForm })
  yes(p.needsConfirm === true && JSON.stringify(p.overwriteFields) === JSON.stringify(['capture_rules']),
    '9.15b 取消 global 后同值 prefill 必须弹覆盖确认（不静默判无变化）')

  // 指纹口径同真源：global 布尔不同的两份表单指纹必须不同（不能被 scope 残留糊弄）。
  const { bankOpFormFingerprint: fp } = await import('../src/utils/bankOpDraftApply.ts')
  yes(fp(unglobalForm as never) !== fp({ ...unglobalForm, captureRules: [{ var: 'last_login_username', path: '$.username', regex: '^u', global: true }] } as never),
    '9.15c 指纹以 global 布尔为准：false 与 true 指纹不同')

  // P1-4 残留形态：用户取消 global 后行内残留 scope:'global'（旧实现 ...r 展开或
  // scope 优先归一都会把它当真）——确认判据与指纹都必须以 global:false 为准。
  const staleForm = {
    ...unglobalForm,
    captureRules: [{ var: 'last_login_username', path: '$.username', regex: '^u', global: false, scope: 'global' }],
  }
  const stale = run('SELECT username FROM users', draft({ fields: fullFields }), { currentForm: staleForm })
  yes(stale.needsConfirm === true && JSON.stringify(stale.overwriteFields) === JSON.stringify(['capture_rules']),
    '9.15d scope 残留不复活 global：同值 prefill 仍弹覆盖确认（scope 优先归一必红）')
  yes(fp(staleForm as never) !== fp({ ...unglobalForm, captureRules: [{ var: 'last_login_username', path: '$.username', regex: '^u', global: true }] } as never),
    '9.15e scope 残留不改变指纹（false+残留 ≠ true）')
}
{
  // P1-B + P1-2 fix round 2：description 是显式可空字段，显式 null 判据只认**作者原文**。
  const current = { ...emptyForm, description: '旧描述' }
  const nullFields = { ...fullFields, description: null }
  // 作者原文里确实写了 description:null → 清空指令，进确认。
  const p = run('', draft({ fields: nullFields }), { currentForm: current, rawFields: nullFields })
  yes(p.needsConfirm === true && JSON.stringify(p.overwriteFields) === JSON.stringify(['description']),
    '9.21 作者原文显式 null：description 进入 overwriteFields 并要求确认')
  yes(p.nextFields === undefined, '9.22 旧值→null 首次规划不写整单')
  const confirmed = run('', draft({ fields: nullFields }), { currentForm: current, confirmed: true, rawFields: nullFields })
  yes(confirmed.nextFields?.description === null, '9.23 确认后 nextFields.description 为 null')

  // P1-2：作者原文**缺** description 键 → 不是清空指令。不弹确认、不清空当前描述。
  // 组件口径：consumePrefill 先归一再进 plan —— 所以这里同时钉「原文缺键」与
  // 「draft.fields 是归一对象 + rawFields 是原文」两种形态（P1-2 的两条变异各打一条）。
  const noDescKey = { name: fullFields.name, datasource_id: fullFields.datasource_id, sql_text: fullFields.sql_text, timeout_ms: fullFields.timeout_ms, max_rows: fullFields.max_rows, capture_rules: fullFields.capture_rules }
  const missing = run('', draft({ fields: noDescKey as never }), { currentForm: current, rawFields: noDescKey as never })
  yes(missing.overwriteFields === undefined && missing.needsConfirm === false,
    '9.21b fields 缺 description 键：不产生 OVERWRITE/确认（归一默认值不是显式 null）')
  yes(missing.nextFields?.description === '旧描述',
    '9.21c 缺键时当前描述保留，不被归一默认 null 清掉')
  // P1-2 变异靶（变异「归一对象当原文」必红）：draft.fields 已是归一对象
  //（consumePrefill 的真实形状），rawFields 是作者原文（缺键）——
  // 按原文裁决必须不弹确认、保留旧值；拿归一对象当原文就会误判显式 null。
  const normalized = bankOpPrefillPayload(noDescKey as never)
  const viaNormalized = run('', draft({ fields: normalized as never }), { currentForm: current, rawFields: noDescKey as never })
  yes(viaNormalized.overwriteFields === undefined && viaNormalized.needsConfirm === false,
    '9.21b2 draft.fields=归一对象 + rawFields=作者原文：按原文裁决，不误判显式 null')
  yes(viaNormalized.nextFields?.description === '旧描述',
    '9.21b3 归一对象形状下当前描述同样保留')

  // 没传作者原文（旧调用方）：行为与 round 1 前一致 —— 归一 null 当空值回退。
  const legacy = run('', draft({ fields: nullFields }), { currentForm: current })
  yes(legacy.overwriteFields === undefined && legacy.nextFields?.description === '旧描述',
    '9.21d 未传 rawFields（旧调用方）：归一 null 按空值回退，不弹确认')

  const fromNull = run('', draft({ fields: fullFields }), {
    currentForm: { ...emptyForm, description: null },
  })
  yes(fromNull.overwriteFields === undefined && fromNull.nextFields?.description === fullFields.description,
    '9.24 当前 null + incoming 非空：直接填值，不要求确认')

  const emptyText = run('', draft({ fields: { ...fullFields, description: '' } }), { currentForm: current, rawFields: { ...fullFields, description: '' } })
  yes(emptyText.overwriteFields === undefined && emptyText.nextFields?.description === '旧描述',
    '9.25 description 空串不覆盖当前旧值（与显式 null 区分）')

  const zero = run('', draft({ fields: { ...fullFields, max_rows: 0 } }), {
    currentForm: { ...emptyForm, max_rows: 250 },
    rawFields: { ...fullFields, max_rows: 0 },
  })
  yes(JSON.stringify(zero.overwriteFields) === JSON.stringify(['max_rows']),
    '9.26 数值 0 是有效值，必须进入 overwriteFields')
  const zeroConfirmed = run('', draft({ fields: { ...fullFields, max_rows: 0 } }), {
    currentForm: { ...emptyForm, max_rows: 250 },
    confirmed: true,
    rawFields: { ...fullFields, max_rows: 0 },
  })
  yes(zeroConfirmed.nextFields?.max_rows === 0, '9.27 确认后写入数值 0，不按空值回退')
}
{
  const base = {
    name: 'n', datasource_id: 4, sql_text: 'SELECT 1', timeout_ms: 3200,
    max_rows: 250, description: 'd',
    captureRules: [{ var: 'a', path: '$.a', regex: '^u', global: true, uid: 1 }],
  }
  const fingerprint = (patch: Record<string, unknown>) => bankOpFormFingerprint({ ...base, ...patch } as never)
  const initial = fingerprint({})
  yes(initial === fingerprint({ captureRules: [{ ...base.captureRules[0], uid: 999 }] }),
    '9.13 dirty 指纹忽略 captureRules 的 uid')
  yes(initial === fingerprint({ captureRules: [{ var: 'a', path: '$.a', regex: '^u', global: true, scope: 'interface' }] }),
    '9.13b 指纹忽略陈旧 scope 残留（P1-4：global 布尔是唯一真源）')
  for (const key of ['name', 'datasource_id', 'sql_text', 'timeout_ms', 'max_rows', 'description', 'captureRules']) {
    const patch = key === 'captureRules' ? { captureRules: [] } : { [key]: `${key}-changed` }
    yes(fingerprint(patch) !== initial, `9.14.${key} 七字段任一变化都让 dirty 指纹改变`)
  }
}

{
  // M2 行为层：用户取消覆盖确认必须与真正失败可区分，不能统一报 prefill_failed。
  yes(bankOpApplyFailureReason(true) === null, '9.28 成功结果不产生失败 reason')
  yes(bankOpApplyFailureReason('cancelled') === 'cancelled',
    '9.29 用户取消覆盖确认映射为 cancelled')
  yes(bankOpApplyFailureReason(false) === 'prefill_failed',
    '9.30 真正失败映射为 prefill_failed')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
