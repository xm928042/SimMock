/**
 * Task 8 fix round 1 守卫：draft 消费竞态（F1）与 addCaptureDrafts 聚焦/提示（F3）。
 *
 * 为什么必须有这一组：
 *   - F1：`watch(() => props.modelValue, async ...)` 会 await 详情接口，draft watcher
 *     若同时在同一次打开里消费，`planBankOpDraftApply` 看到的 currentSql 是**空表单**，
 *     非空 SQL 被判「无需覆盖确认」，随后详情回填又把草稿行冲掉。源码正则钉不住
 *     「谁先跑」，这里用真实 Vue `watch` + 延迟 Promise 复现打开时序。
 *   - F3：provider `addCaptureDrafts` 只加行、不聚焦、不提示跳过项；这里用真实
 *     合并函数 +  spies 断言「有新增才聚焦」「跳过必有提示」「readonly 全静默」。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/bank-op-draft-race.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { effectScope, nextTick, ref, watch } from 'vue'
import ts from 'typescript'
import { createBankOpOpenDraftGate } from '../src/utils/bankOpOpenDraftGate.ts'
import { planBankOpDraftApply, bankOpFormFingerprint, bankOpPrefillPayload } from '../src/utils/bankOpDraftApply.ts'
import { applyBankOpCaptureDrafts } from '../src/utils/bankOpCaptureDrafts.ts'
import { toFormCaptureRules } from '../src/utils/opCaptureRules.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const component = read('src/components/workbench/BankOpDialog.vue')

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}
function eq(actual: unknown, expected: unknown, label: string): void {
  const a = JSON.stringify(actual)
  const e = JSON.stringify(expected)
  yes(a === e, label, a === e ? '' : `实际 ${a} / 期望 ${e}`)
}
/** 按起止标记切源码块；任一端找不到返回空串（让断言红，而不是静默通过）。 */
function sliceBetween(start: string, end: string): string {
  const a = component.indexOf(start)
  if (a < 0) return ''
  const b = component.indexOf(end, a + start.length)
  return b > a ? component.slice(a, b) : ''
}
/** 去注释后重印源码片段：注释里写符号名不算命中（与 page-state 守卫同一机制）。 */
function stripAstComments(text: string): string {
  const sf = ts.createSourceFile('fragment.ts', text, ts.ScriptTarget.ES2022, true)
  const printer = ts.createPrinter({ removeComments: true })
  return sf.statements.map((n) => printer.printNode(ts.EmitHint.Unspecified, n, sf)).join('\n')
}

// ============================================================================
// 一、F1 行为：真实 Vue watch 复现「打开与 draft 同批、详情延迟」
// ============================================================================
interface Row {
  /** 操作 id：详情回填后写进 form.id，P2 identity 比对用它。 */
  id?: number | null
  sql_text: string
  captureRules: { var: string; path: string }[]
}
interface Draft {
  project_id: number
  datasource_id?: number | null
  operation_id?: number | null
  sql: string
  suggestions: { var: string; path: string }[]
  fields?: Record<string, unknown>
  page_token_hint?: string | null
  display?: Record<string, unknown> | null
}
const prefillFields = {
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
function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}
async function flushAll(): Promise<void> {
  for (let i = 0; i < 6; i += 1) {
    await nextTick()
    await Promise.resolve()
  }
}
/**
 * pending apply 的断言必须能在「悬挂」时转红：直接 await 一个永不 resolve 的
 * Promise 会让整套守卫挂死而不是失败，变异测试也测不出「不能悬挂」。
 */
async function settleWithin<T>(p: Promise<T>, ms = 500): Promise<T | 'timeout'> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<'timeout'>((resolve) => {
    timer = setTimeout(() => resolve('timeout'), ms)
  })
  try {
    return await Promise.race([p, timeout])
  } finally {
    if (timer) clearTimeout(timer)
  }
}

/**
 * 组件编排的最小可执行镜像：watch 拓扑、门控调用与真实组件一致；
 * 判据用真实 `planBankOpDraftApply`，不复制六类规则。整单字段写入同样复用
 * 生产纯映射 `bankOpPrefillPayload` + `toFormCaptureRules`，避免镜像漂移。
 */
interface FormState {
  /** 当前表单对应的操作 id；null = 新建（P2 identity 比对用）。 */
  id: number | null
  name: string
  datasource_id: number | null
  sql_text: string
  timeout_ms: number | null
  max_rows: number | null
  description: string | null
  captureRules: Array<{ var: string; path: string; regex: string; global: boolean; uid: number }>
}
function blankPrefillForm(): FormState {
  return {
    id: null, name: '', datasource_id: null, sql_text: '', timeout_ms: null,
    max_rows: null, description: null, captureRules: [],
  }
}
function writePrefill(form: FormState, fields: Record<string, unknown>, nextUid: () => number): void {
  const f = bankOpPrefillPayload(fields)
  form.name = f.name
  form.datasource_id = f.datasource_id
  form.sql_text = f.sql_text
  form.timeout_ms = f.timeout_ms
  form.max_rows = f.max_rows
  form.description = f.description
  form.captureRules = toFormCaptureRules(f.capture_rules).map((r) => ({ ...r, global: !!r.global, uid: nextUid() }))
}
function createHarness(withDetail: boolean) {
  const gate = createBankOpOpenDraftGate()
  const modelValue = ref(false)
  const draft = ref<Draft | null>(null)
  const detailLoading = ref(false)
  const detailLoadFailed = ref(false)
  const sql = ref('')
  const form = ref<FormState>(blankPrefillForm())
  const rules = ref<{ var: string; path: string }[]>([])
  const pendingPrefill = ref<Draft | null>(null)
  let pendingPrefillEmitConsumed = true
  let pendingPrefillEpoch: number | null = null
  let pendingPrefillResolve: ((value: boolean) => void) | null = null
  const log: string[] = []
  const plans: Array<{ currentSql: string; confirmed?: boolean }> = []
  const pending = withDetail ? deferred<Row>() : null
  let detailPromise: Promise<Row> | null = pending?.promise ?? null
  let detailRow: Row | null = null
  let consumedKey: string | null = null
  let consumingKey: string | null = null
  let emits = 0
  let runs = 0
  let uid = 0
  const scope = effectScope()

  function clearPendingPrefill(value = false, onlyEpoch?: number): void {
    if (onlyEpoch !== undefined && pendingPrefillEpoch !== onlyEpoch) return
    pendingPrefill.value = null
    pendingPrefillEmitConsumed = true
    pendingPrefillEpoch = null
    const resolve = pendingPrefillResolve
    pendingPrefillResolve = null
    resolve?.(value)
  }

  function flushPendingPrefill(epoch: number): void {
    const d = pendingPrefill.value
    if (!d) return
    if (pendingPrefillEpoch !== epoch) return
    if (!gate.isCurrent(epoch) || !gate.canConsume(detailLoading.value, detailLoadFailed.value)) {
      clearPendingPrefill(false, epoch)
      return
    }
    // P2（fix round 2 防御行）：与生产同构——pending 落表前比对 identity 与当前
    // 表单；跨操作 pending 一律 settle 失败（跨操作用例的镜像层保护）。
    const identityMatches = d.operation_id != null
      ? d.operation_id === form.value.id
      : (form.value.id == null && d.project_id === 1)
    if (!identityMatches) {
      clearPendingPrefill(false)
      return
    }
    const emitConsumed = pendingPrefillEmitConsumed
    const resolve = pendingPrefillResolve
    pendingPrefill.value = null
    pendingPrefillEmitConsumed = true
    pendingPrefillEpoch = null
    pendingPrefillResolve = null
    void consume(epoch, d, emitConsumed, true)
      .then((value) => { resolve?.(value) })
      .catch(() => { resolve?.(false) })
  }

  async function consume(
    epoch = gate.currentEpoch(),
    overrideDraft: Draft | null = null,
    emitConsumed = true,
    trusted = false,
  ): Promise<boolean> {
    const d = overrideDraft ?? draft.value
    if (!modelValue.value || !d) return false
    if (!trusted
      && (!gate.isCurrent(epoch) || !gate.canConsume(detailLoading.value, detailLoadFailed.value))) {
      if (!gate.isCurrent(epoch)) {
        clearPendingPrefill(false, epoch)
        return false
      }
      if (detailLoadFailed.value) {
        clearPendingPrefill(false)
        return false
      }
      // 新 prefill 覆盖旧 pending：旧 apply 必须明确失败，不能悬挂。
      clearPendingPrefill(false)
      pendingPrefill.value = d
      pendingPrefillEmitConsumed = emitConsumed
      pendingPrefillEpoch = epoch
      return new Promise<boolean>((resolve) => { pendingPrefillResolve = resolve })
    }
    const key = JSON.stringify([
      d.project_id, d.datasource_id ?? null, d.operation_id ?? null, d.sql, d.suggestions,
      d.fields ?? null, d.page_token_hint ?? null, d.display ?? null,
    ])
    if (consumingKey === key) return false
    consumingKey = key
    try {
      const input = {
        currentSql: sql.value,
        draft: d as never,
        readonly: false,
        consumed: consumedKey === key,
        existingVars: [] as string[],
        currentForm: form.value as never,
        confirmed: true,
        // P1-2：显式 null 判据的作者原文随载荷走（生产 consumeDraft 同款）。
        // draft prop 路径（无 rawFields 属性）原文就是 fields 本身（未归一），
        // 与 BankOpDialog.vue consumeDraft 的 `?? (d.fields ? ... : undefined)`
        // fallback 一字不差——F2b.33 靠它守住「fields 缺键不得判显式 null」。
        rawFields: d.rawFields ?? (d.fields ? (d.fields as Record<string, unknown>) : undefined),
      }
      plans.push({ currentSql: input.currentSql })
      const plan = planBankOpDraftApply(input)
      if (plan.skipReason) return false
      log.push('consume-draft')
      if (plan.nextFields) writePrefill(form.value, plan.nextFields, () => ++uid)
      if (plan.nextSql !== undefined) sql.value = plan.nextSql
      for (const r of plan.addRules) rules.value.push(r)
      consumedKey = key
      if (emitConsumed) emits += 1
      return true
    } finally {
      if (consumingKey === key) consumingKey = null
    }
  }

  async function applyPrefill(fields: Record<string, unknown>, mode: 'fill' | 'fill_run' = 'fill'): Promise<boolean> {
    const d: Draft & { rawFields?: Record<string, unknown> } = {
      project_id: 1,
      datasource_id: 7,
      operation_id: 5,
      sql: '',
      suggestions: [],
      fields,
      // P1-2：apply 的载荷原文（生产 consumePrefill 同款）。
      rawFields: fields as Record<string, unknown>,
    }
    const ok = await consume(gate.currentEpoch(), d, false)
    if (ok && mode === 'fill_run') runs += 1
    return ok
  }

  scope.run(() => {
    watch(modelValue, async (open) => {
      if (!open) {
        gate.close()
        detailLoading.value = false
        clearPendingPrefill(false)
        return
      }
      clearPendingPrefill(false)
      const epoch = gate.begin()
      detailLoadFailed.value = false
      detailLoading.value = !!detailPromise
      if (detailPromise) {
        try {
          const row = await detailPromise
          if (!gate.isCurrent(epoch) || !modelValue.value) {
            clearPendingPrefill(false, epoch)
            return
          }
          detailRow = row
        } catch {
          if (!gate.isCurrent(epoch) || !modelValue.value) {
            clearPendingPrefill(false, epoch)
            return
          }
          detailLoadFailed.value = true
        } finally {
          if (gate.isCurrent(epoch)) detailLoading.value = false
        }
      }
      sql.value = detailRow?.sql_text ?? ''
      Object.assign(form.value, blankPrefillForm(), {
        sql_text: detailRow?.sql_text ?? '',
        // 详情回填带操作 id（P2 identity 比对的当前侧）。
        id: detailRow?.id ?? null,
      })
      rules.value = []
      log.push('reset-form')
      consumedKey = null
      if (!detailLoadFailed.value) {
        gate.markReady(epoch)
        flushPendingPrefill(epoch)
        void consume(epoch)
      } else {
        clearPendingPrefill(false)
      }
    })
    watch([modelValue, draft], () => {
      if (!modelValue.value || !draft.value) return
      void consume()
    }, { flush: 'post' })
  })

  return {
    gate, modelValue, draft, detailLoading, detailLoadFailed, sql, rules, log, plans,
    pending, pendingPrefill, form, scope, applyPrefill,
    get emits() { return emits },
    get runs() { return runs },
  }
}

const draftA: Draft = {
  project_id: 1,
  datasource_id: 7,
  operation_id: 5,
  sql: 'SELECT draft',
  suggestions: [{ var: 'token', path: '$.token' }],
}

// ---- F2 整单 prefill：pending 暂存 / 详情门 / 失败与重开失效 ----
const fullPrefill: Draft = {
  ...draftA, sql: '', suggestions: [], fields: prefillFields,
  page_token_hint: 'page-9',
  display: { name: '查询最后登录用户', datasource: '本地开发库' },
}
const expectedPrefillForm = {
  // 详情回填带的操作 id（P2 identity 比对）；prefill 不改它。
  id: 5,
  name: '查询最后登录用户', datasource_id: 4,
  sql_text: 'SELECT username FROM users', timeout_ms: 3200, max_rows: 250,
  description: 'AI 整单代填',
  // P1-4 fix round 2：toFormCaptureRules 显式重建键，不再 `...r` 展开 ——
  // 陈旧 `scope` 键不进表单行（否则用户取消 global 后 scope:'global' 残留
  // 会让写回方向的 global:true 静默复活）。键序以实现为准（global 在前）。
  captureRules: [{
    global: true, var: 'last_login_username', path: '$.username', regex: '^u', uid: 1,
  }],
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  const d = { ...fullPrefill }
  h.draft.value = d
  await flushAll()
  eq(h.pendingPrefill.value, d, 'F2.1 详情 promise 未 resolve 前暂存整单 prefill')
  eq(h.form.value, blankPrefillForm(), 'F2.2 详情返回前表单零写入')
  eq(h.log, [], 'F2.3 详情返回前不重置、不消费')

  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(h.pendingPrefill.value, null, 'F2.4 详情完成后清空 pending')
  eq(h.form.value, expectedPrefillForm, 'F2.5 nextFields 七字段全落表且 scope/regex 保留')
  eq(bankOpFormFingerprint(h.form.value as never), bankOpFormFingerprint(expectedPrefillForm as never),
    'F2.6 生产指纹与预期表单一致（uid 不参与）')
  eq(h.log, ['reset-form', 'consume-draft'], 'F2.7 详情回填后才消费整单 prefill')
  eq(h.emits, 1, 'F2.8 整单 prefill 只消费一次')
  // 同一目标连续两份不同 fields：指纹必须区分，第二份不得被 consumedKey 吞掉。
  const secondPrefill: Draft = {
    ...fullPrefill,
    fields: { ...prefillFields, name: '第二份 prefill', sql_text: 'SELECT second' },
  }
  h.draft.value = secondPrefill
  await flushAll()
  eq(h.form.value.name, '第二份 prefill', 'F2.5b fields 指纹不同时第二份 prefill 不互吞')
  eq(h.emits, 2, 'F2.5c 两份不同 prefill 各自消费一次')
  eq(h.log.filter((x) => x === 'consume-draft').length, 2, 'F2.5d 两份 prefill 都在详情门之后消费')
  h.scope.stop()
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  h.draft.value = fullPrefill
  await flushAll()
  h.pending!.reject(new Error('detail down'))
  await flushAll()
  eq(h.pendingPrefill.value, null, 'F2.9 详情失败清空 pending')
  eq(h.form.value.sql_text, '', 'F2.10 详情失败不写表单')
  eq(h.emits, 0, 'F2.11 详情失败不消费 handoff')
  h.scope.stop()
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  h.draft.value = fullPrefill
  await flushAll()
  h.modelValue.value = false
  await flushAll()
  eq(h.pendingPrefill.value, null, 'F2.12 关窗清空 pending')
  // 重开带同一目标 id 但没有 draft：旧代次的 pending 不得借新详情回填落表。
  h.draft.value = { ...fullPrefill, fields: undefined }
  h.modelValue.value = true
  await flushAll()
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(h.form.value.captureRules, [], 'F2.13 旧代次 pending 在重开后不落表单')
  eq(h.form.value.name, '', 'F2.13b 旧代次 pending 不写名称')
  eq(h.log.filter((x) => x === 'consume-draft').length, 1, 'F2.14 旧代次 pending 不重复消费整单')
  h.scope.stop()
}

// ---- F2b bridge.apply('fill')：apply 必须等最终落表；失败/关窗/覆盖不得假成功 ----
{
  const h = createHarness(true)
  h.modelValue.value = true
  await flushAll()
  let settled = false
  const pendingApply = h.applyPrefill(prefillFields).then((value) => {
    settled = true
    return value
  })
  await flushAll()
  eq(settled, false, 'F2b.1 详情未就绪时 apply 不得提前 resolve')
  eq(h.form.value, blankPrefillForm(), 'F2b.2 apply 在详情返回前表单零写入')
  eq(h.pendingPrefill.value?.fields, prefillFields, 'F2b.3 apply 的 flat fields 暂存为 handoff')
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(await settleWithin(pendingApply), true, 'F2b.4 详情回填并实际落表后 apply resolve true')
  eq(bankOpFormFingerprint(h.form.value as never), bankOpFormFingerprint(expectedPrefillForm as never),
    'F2b.5 详情回填后完整 seven fields 落表')
  eq(h.pendingPrefill.value, null, 'F2b.6 flush 后清空 pending')
  eq(h.emits, 0, 'F2b.7 apply 路径不发 draft-consumed（bridge 自己管 handoff）')
  h.scope.stop()
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  await flushAll()
  const pendingApply = h.applyPrefill(prefillFields)
  h.pending!.reject(new Error('detail down'))
  await flushAll()
  eq(await settleWithin(pendingApply), false, 'F2b.8 详情失败时 apply resolve false')
  eq(h.pendingPrefill.value, null, 'F2b.9 详情失败清空 apply 的 pending')
  eq(h.form.value, blankPrefillForm(), 'F2b.10 详情失败不写表单')
  h.scope.stop()
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  await flushAll()
  const pendingApply = h.applyPrefill(prefillFields)
  await flushAll()
  h.modelValue.value = false
  await flushAll()
  h.modelValue.value = true
  await flushAll()
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(await settleWithin(pendingApply), false, 'F2b.11 关窗重开让旧 apply resolve false')
  eq(h.form.value.name, '', 'F2b.12 旧 apply pending 不写名称')
  eq(h.form.value.captureRules, [], 'F2b.13 旧 apply pending 不写规则')
  eq(h.form.value.sql_text, 'SELECT detail', 'F2b.14 重开只回填详情 SQL，不被代填覆盖')
  eq(h.emits, 0, 'F2b.15 旧 apply pending 不误发 draft-consumed')
  h.scope.stop()
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  await flushAll()
  const first = h.applyPrefill({ ...prefillFields, name: '旧 prefill' })
  await flushAll()
  const second = h.applyPrefill({ ...prefillFields, name: '新 prefill' })
  await flushAll()
  eq(await settleWithin(first), false, 'F2b.16 被新 prefill 覆盖的旧 apply resolve false')
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(await settleWithin(second), true, 'F2b.17 新 prefill 在详情回填后 resolve true')
  eq(h.form.value.name, '新 prefill', 'F2b.18 只有新 prefill 落表')
  h.scope.stop()
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  await flushAll()
  const pendingApply = h.applyPrefill(prefillFields, 'fill_run')
  await flushAll()
  eq(h.runs, 0, 'F2b.19 fill_run 在详情未就绪时不运行旧表单')
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(await settleWithin(pendingApply), true, 'F2b.20 fill_run 的 fill 最终成功')
  eq(h.runs, 1, 'F2b.21 fill_run 只在 fill 成功后运行一次')
  h.scope.stop()
}
{
  // P2（fix round 2 防御行）：pending 挂起期间表单换了操作（operation_id 不匹配）
  // —— flush 前的 identity 比对必须拦下，旧 apply settle false，代填绝不写进 B 表单。
  const h = createHarness(true)
  h.modelValue.value = true
  await flushAll()
  const pendingApply = h.applyPrefill(prefillFields)
  await flushAll()
  // 同一弹窗里详情行换成另一条操作（id=9 ≠ 载荷的 operation_id=5）。
  h.pending!.resolve({ id: 9, sql_text: 'SELECT other op', captureRules: [] })
  await flushAll()
  eq(await settleWithin(pendingApply), false, 'F2b.22 跨操作 pending flush 前 settle false')
  eq(h.form.value.name, '', 'F2b.23 跨操作 pending 不写名称')
  eq(h.form.value.captureRules, [], 'F2b.24 跨操作 pending 不写规则')
  eq(h.form.value.sql_text, 'SELECT other op', 'F2b.25 表单仍是 B 操作详情回填值')
  eq(h.pendingPrefill.value, null, 'F2b.26 跨操作 pending 已清空')
  h.scope.stop()
}
{
  // P1-2（fix round 2）：apply 载荷的 fields **缺 description 键**——归一化把它
  // 变成 null，但显式 null 判据必须看作者原文；当前描述不能被清空、不弹确认。
  const h = createHarness(true)
  h.modelValue.value = true
  await flushAll()
  const noDescFields = { ...prefillFields } as Record<string, unknown>
  delete noDescFields.description
  const pendingApply = h.applyPrefill(noDescFields)
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(await settleWithin(pendingApply), true, 'F2b.27 缺 description 键的 prefill 正常落表')
  eq(h.form.value.description, null,
    'F2b.28 缺键时写归一默认 null（空表单下没有旧值可保，行为与 round1 相同）')
  h.scope.stop()
}
{
  // P1-2 配套：编辑态（当前 description 非空）下缺键 prefill **不得清空**当前描述。
  const h = createHarness(true)
  h.modelValue.value = true
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  // 详情已回填（flushAll 后），把当前描述改成旧值模拟编辑态，再发缺键 prefill。
  h.form.value.description = '旧描述'
  const noDescFields = { ...prefillFields } as Record<string, unknown>
  delete noDescFields.description
  const pendingApply = h.applyPrefill(noDescFields)
  await flushAll()
  eq(await settleWithin(pendingApply), true, 'F2b.29 缺键 prefill 在编辑态落表成功（不弹确认）')
  eq(h.form.value.description, '旧描述',
    'F2b.30 编辑态缺 description 键：当前描述保留，不被归一默认 null 清掉')
  h.scope.stop()
}
{
  // P1-2 显式 null 路径（真跑）：编辑态 + 作者原文 description:null → 弹确认
  //（镜像 confirmed=true 直接确认）后写 null 清空；镜像若丢 rawFields，
  // 同一载荷会按「空值回退」保留旧描述 → F2b.32 红（变异靶）。
  const h = createHarness(true)
  h.modelValue.value = true
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  h.form.value.description = '旧描述'
  const nullDescFields = { ...prefillFields, description: null }
  const pendingApply = h.applyPrefill(nullDescFields)
  await flushAll()
  eq(await settleWithin(pendingApply), true, 'F2b.31 显式 null prefill 确认后落表成功')
  eq(h.form.value.description, null,
    'F2b.32 作者原文 description:null：确认后清空（镜像丢 rawFields 此处必红）')
  h.scope.stop()
}
{
  // P1-2（fix2 follow-up）：**draft prop 路径**（无 rawFields 属性，fields 即作者
  // 原文）+ fields 缺 description 键。fallback 层若把原文换成 bankOpPrefillPayload
  // 归一对象，归一会注入 description:null → 缺键被误判成显式清空 → 旧描述被清。
  // 钉住：不弹覆盖确认（needsConfirm 分支不触发）、旧描述保留。
  const h = createHarness(true)
  h.modelValue.value = true
  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  h.form.value.description = '旧描述'
  // draft prop 路径：直接挂 draft，不走 applyPrefill（不注入 rawFields 属性）。
  const noDescFields = { ...prefillFields } as Record<string, unknown>
  delete noDescFields.description
  h.draft.value = { ...fullPrefill, fields: noDescFields }
  await flushAll()
  eq(h.form.value.name, '查询最后登录用户', 'F2b.33 draft 路径缺键 prefill 其余字段照常落表')
  eq(h.form.value.description, '旧描述',
    'F2b.34 draft 路径缺 description 键：旧描述保留（fallback 层换归一对象此处必红）')
  eq(h.plans.length, 1, 'F2b.35 缺键场景只产生一次 plan（一次消费，无第二轮确认重入）')
  h.scope.stop()
}
{
  const h = createHarness(true)
  h.modelValue.value = true
  h.draft.value = draftA
  await flushAll()
  eq(h.plans, [], 'F1.1 详情返回前不消费 draft（空表单不能当真）')
  eq(h.log, [], 'F1.2 详情返回前不重置表单，draft 也只能等')

  h.pending!.resolve({ id: 5, sql_text: 'SELECT detail', captureRules: [] })
  await flushAll()
  eq(h.plans[0]?.currentSql, 'SELECT detail', 'F1.3 首次 plan 看到的是详情回填后的 SQL')
  eq(h.log, ['reset-form', 'consume-draft'], 'F1.4 顺序必须是 reset-form → consume-draft')
  eq(h.sql.value, 'SELECT draft', 'F1.5 确认覆盖后写入草稿 SQL')
  eq(h.rules.value, [{ var: 'token', path: '$.token' }], 'F1.6 草稿行没有被详情重置吃掉')
  eq(h.emits, 1, 'F1.7 只 emit 一次 draft-consumed')
  h.scope.stop()
}

{
  const h = createHarness(false)
  h.modelValue.value = true
  h.draft.value = { ...draftA, sql: 'SELECT new', operation_id: null }
  await flushAll()
  eq(h.plans[0]?.currentSql, '', 'F1.8 新建操作无详情请求：空表单可直接消费')
  eq(h.log, ['reset-form', 'consume-draft'], 'F1.9 无详情时同样是 reset-form → consume-draft')
  eq(h.sql.value, 'SELECT new', 'F1.10 新建操作写入草稿 SQL')
  eq(h.rules.value.length, 1, 'F1.11 新建操作草稿行保留')
  h.scope.stop()
}

{
  const h = createHarness(true)
  h.modelValue.value = true
  h.draft.value = draftA
  await flushAll()
  h.pending!.reject(new Error('detail down'))
  await flushAll()
  eq(h.plans, [], 'F1.12 详情失败 fail-closed：不拿列表行/空表单消费 draft')
  eq(h.log, ['reset-form'], 'F1.13 详情失败只重置表单，不进入 consume-draft')
  eq(h.rules.value, [], 'F1.14 详情失败不加草稿行')
  eq(h.emits, 0, 'F1.15 详情失败不 emit（handoff 留给下次打开）')
  h.scope.stop()
}

{
  const h = createHarness(false)
  h.modelValue.value = true
  h.draft.value = draftA
  await flushAll()
  const ruleCount = h.rules.value.length
  const emitCount = h.emits
  h.draft.value = { ...draftA, suggestions: [...draftA.suggestions] }
  await flushAll()
  eq(h.rules.value.length, ruleCount, 'F1.16 同一 draft 重复触发不重复加行')
  eq(h.emits, emitCount, 'F1.17 同一 draft 重复触发不重复 emit')
  h.scope.stop()
}

// ---- F1 接线：组件必须真的用门控 + flush post（防止只改测试不改实现）----
const openWatch = sliceBetween('watch(() => props.modelValue', 'watch(() => [opForm.value.id')
yes(openWatch.includes('openDraftGate.begin()'), 'F1.18 打开 watcher 建立打开代次')
yes(openWatch.includes('openDraftGate.markReady'), 'F1.19 打开完成才 markReady')
yes(openWatch.includes('void consumeDraft(myDetailEpoch)'), 'F1.20 详情完成后显式补一次消费')
yes(/if \(!detailLoadFailed\.value\)[\s\S]{0,260}(openDraftGate\.markReady|flushPendingPrefill)/.test(openWatch),
  'F1.21 详情失败不 markReady / 不 flush pending（fail-closed）')
yes(openWatch.includes('flushPendingPrefill(myDetailEpoch)'), 'F1.21b 详情完成后 flush 暂存的整单 prefill')
yes(/if \(!open\)\s*\{[\s\S]{0,220}clearPendingPrefill\(/.test(openWatch),
  'F1.21c 关窗必须 clearPendingPrefill settle 旧 pending（不能只清槽位）')
yes(/if \(!detailLoadFailed\.value\)[\s\S]{0,320}\}\s*else\s*\{\s*clearPendingPrefill\(/.test(openWatch),
  'F1.21g 详情失败分支必须 clearPendingPrefill settle 为 false（不能只清槽位）')
const flushBlock = sliceBetween('function flushPendingPrefill', 'async function consumeDraft')
yes(flushBlock.includes('isCurrent(epoch)'), 'F1.21d flushPendingPrefill 必须校验打开代次')
const draftWatch = sliceBetween('watch(() => [props.modelValue, props.draft]', 'watch(() => [opForm.value.id')
yes(draftWatch.includes("flush: 'post'"), 'F1.22 draft watcher 使用 flush post')
const consumeBlock = sliceBetween('async function consumeDraft', 'watch(() => [props.modelValue, props.draft]')
yes(consumeBlock.includes('canConsume('), 'F1.23 消费函数检查 loading/failure 双门控')
yes(consumeBlock.includes('isCurrent('), 'F1.24 消费函数检查打开代次')
yes(consumeBlock.includes('new Promise<') && consumeBlock.includes('pendingPrefillResolve'),
  'F1.21e 暂存 pending 必须返回延后 resolve 的 Promise（不能暂存即 true）')
yes(/clearPendingPrefill\(false(?:,|\))/.test(flushBlock),
  'F1.21f 详情失败/代次失效必须把 pending apply settle 为 false')
// P1-1（fix round 2）：prefill 落表不得同步 savedRulesFingerprint——AI 代填的规则
// 还没保存，对齐指纹会让 onRunAndWrite 的「未保存规则不得写入变量」门把 prefill
// 值当库里那份（界面 R2、后端按库里 R1 写变量）。指纹只允许两处对齐：打开详情
// 回填后、保存成功后。守卫读**去注释后的 AST**：注释里写符号名不算命中。
const prefillWriteBlock = sliceBetween('if (plan.nextFields) {', '} else {')
yes(prefillWriteBlock.length > 0, 'F1.29 能切出 nextFields 写入块')
const prefillWriteAst = stripAstComments(prefillWriteBlock)
yes(!/savedRulesFingerprint/.test(prefillWriteAst),
  'F1.30 prefill 落表不得同步 savedRulesFingerprint（P1-1，去注释后判定）')
yes(/savedRulesFingerprint\.value = rulesFingerprint/.test(openWatch)
  || /savedRulesFingerprint\.value\s*=/.test(sliceBetween('async function onSaveOp', 'watch(() => [props.modelValue')),
  'F1.31 指纹对齐仍存在于打开/保存路径（不误删真对齐点）')
// F1 生产顺序（final review P2-1）：上面的镜像只证明测试编排；生产里把
// markReady + consumeDraft 挪到表单 reset 之前，行为用例仍会全绿。直接按
// 源码字符位置钉 reset < markReady < consume（约在 BankOpDialog.vue 的
// opForm 重置 / 详情回填后的门控段）。
const resetAt = openWatch.indexOf('opForm.value = row ? fillForm(row) : blankForm()')
const markReadyAt = openWatch.indexOf('openDraftGate.markReady(myDetailEpoch)')
const consumeAt = openWatch.indexOf('void consumeDraft(myDetailEpoch)')
yes(resetAt >= 0, 'F1.25 打开 watcher 内有表单 reset 锚点')
yes(markReadyAt >= 0 && consumeAt >= 0, 'F1.26 打开 watcher 内有 markReady / consume 锚点')
yes(resetAt < markReadyAt, 'F1.27 表单 reset 必须先于 markReady（提前消费会拿空表单）')
yes(markReadyAt < consumeAt, 'F1.28 markReady 必须先于 consumeDraft（消费前门控已就绪）')

// ============================================================================
// 二、F3 行为：addCaptureDrafts 的新增聚焦 / 跳过提示 / readonly 静默
// ============================================================================
function runCapture(
  payload: { suggestions: unknown[] },
  opts: { readonly?: boolean; existing?: { var?: string | null }[] } = {},
) {
  const added: { var: string; path: string }[] = []
  const notes: Array<{ msg: string; kind: string }> = []
  let focus = 0
  const result = applyBankOpCaptureDrafts(payload, {
    readonly: opts.readonly ?? false,
    existing: opts.existing ?? [],
    addRule: (r) => { added.push(r) },
    focusCaptureArea: () => { focus += 1 },
    notify: (msg, kind) => { notes.push({ msg, kind }) },
  })
  return { result, added, notes, focus }
}

{
  const r = runCapture({
    suggestions: [
      { var: 'token', path: '$.token' },
      { var: 'sid', path: '$.sid' },
    ],
  })
  eq(r.result.added, 2, 'F3.1 两条合法建议都追加为草稿行')
  eq(r.added.map((x) => x.var), ['token', 'sid'], 'F3.2 addRule 逐条收到建议')
  eq(r.focus, 1, 'F3.3 有新增行时聚焦变量区')
  eq(r.notes.length, 1, 'F3.4 有新增行时给出回填提示')
  eq(r.notes[0]?.kind, 'success', 'F3.5 没有跳过项时是成功提示')
  yes(r.notes[0]?.msg.includes('已回填 2 个变量') === true, 'F3.6 提示报出新增数量')
}

{
  const r = runCapture({
    suggestions: [
      { var: 'token', path: '$.token' },
      { var: '1bad', path: '$.bad' },
      { var: 'sid', path: '$.sid' },
    ],
  }, { existing: [{ var: 'token' }] })
  eq(r.result.added, 1, 'F3.7 同名与非法建议不追加')
  eq(r.added.map((x) => x.var), ['sid'], 'F3.8 只追加真正可用的建议')
  eq(r.result.conflictNames, ['token'], 'F3.9 同名项点名返回')
  eq(r.result.invalidNames, ['1bad'], 'F3.10 非法项点名返回')
  eq(r.focus, 1, 'F3.11 仍有新增时聚焦一次')
  eq(r.notes.length, 1, 'F3.12 跳过项必须有提示，不能静默')
  eq(r.notes[0]?.kind, 'warning', 'F3.13 有跳过项时是警告提示')
  yes(r.notes[0]?.msg.includes('同名未覆盖：token') === true, 'F3.14 提示点名同名项')
  yes(r.notes[0]?.msg.includes('名字不合法已跳过：1bad') === true, 'F3.15 提示点名非法项')
}

{
  const r = runCapture({
    suggestions: [{ var: 'token', path: '$.token' }],
  }, { existing: [{ var: 'token' }] })
  eq(r.result.added, 0, 'F3.16 全部跳过时不加行')
  eq(r.focus, 0, 'F3.17 一条都没加时不聚焦（没有可高亮的新行）')
  eq(r.notes.length, 1, 'F3.18 一条都没加也必须提示跳过原因')
  eq(r.notes[0]?.kind, 'warning', 'F3.19 全跳过是警告提示')
}

{
  const r = runCapture({
    suggestions: [{ var: 'token', path: '$.token' }],
  }, { readonly: true })
  eq(r.result, { added: 0, skipped: 0, conflictNames: [], invalidNames: [] },
    'F3.20 readonly 失败关闭：计数全零')
  eq(r.added, [], 'F3.21 readonly 不写任何草稿行')
  eq(r.focus, 0, 'F3.22 readonly 不聚焦')
  eq(r.notes, [], 'F3.23 readonly 不弹提示')
}

{
  const r = runCapture({ suggestions: [null, { var: 'token', path: '$.token' }] as unknown[] })
  eq(r.result.skipped, 1, 'F3.24 脏建议计入 skipped')
  eq(r.result.added, 1, 'F3.25 同一批里的合法建议仍追加')
  yes(r.notes[0]?.msg.includes('条建议格式不合法已跳过') === true, 'F3.26 脏建议也要提示')
}

{
  const r = runCapture({ suggestions: [] })
  eq(r.result.added, 0, 'F3.27 空建议不加行')
  eq(r.notes, [], 'F3.28 空建议不弹空提示')
  eq(r.focus, 0, 'F3.29 空建议不聚焦')
}

// ---- F3 接线：生产代码必须真的调用聚焦/提示，而不是只在测试里做 ----
const captureSrc = read('src/utils/bankOpCaptureDrafts.ts')
yes(/if \(deps\.readonly\)/.test(captureSrc), 'F3.30 合并函数自身做 readonly 失败关闭')
yes(/planCaptureMerge\(/.test(captureSrc), 'F3.31 复用 Task 6 的同一判重口径')
yes(/r\.action === 'add'[\s\S]{0,80}deps\.addRule/.test(captureSrc), 'F3.32 只对 add 行调用 addRule')
yes(/plan\.added > 0\) deps\.focusCaptureArea\(\)/.test(captureSrc), 'F3.33 有新增才调用聚焦')
yes(/captureMergeNote\(plan\)/.test(captureSrc), 'F3.34 复用既有 captureMergeNote 文案')
const draftsBody = sliceBetween('addCaptureDrafts: async (', 'getCaptureVars,')
yes(draftsBody.includes('applyBankOpCaptureDrafts(payload'), 'F3.35 provider 委托同一合并函数')
yes(!/updateOperation|createOperation|runOperation|write_project_vars|previewOperation/.test(draftsBody),
  'F3.36 provider 绝不调用保存/运行端点')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
