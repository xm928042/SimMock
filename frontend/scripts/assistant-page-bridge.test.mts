/**
 * 页面桥守卫（统一入口 Task 6，设计 §5 + Controller 裁决 R25）。
 *
 * 源码层钉住「getState 包 try/catch / token 生成带 fallback / apply 不抛错」；
 * 运行时层用真实 Pinia 建栈，覆盖注册顺序、token 复用、四态、handoff 只带目标 id。
 * 跳转副作用通过 setWorkbenchNavigatorForTest 注入记录桩，守卫不拉起 SFC 路由图。
 * fix round 2：F1 跨项目严格 apply / F2 无 randomUUID 兜底 / S3 真实非栈顶 token /
 * S4 AST 判据（不写端点不落库）/ M1 trim 语义 / M3 单一注入对象 + 默认路径行为。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-page-bridge.test.mts
 */
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter, NavigationFailureType } from 'vue-router'
import {
  consumeNavigationResult,
  navigationNeedsRecovery,
  resetWorkbenchNavigatorForTest,
  setWorkbenchNavigatorForTest,
  useAssistantPageBridgeStore,
  type PageProvider,
  type PageState,
} from '../src/stores/assistantPageBridge.ts'
import { useAssistantHandoffStore } from '../src/stores/assistantHandoff.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const src = readFileSync(`${root}src/stores/assistantPageBridge.ts`, 'utf8')

let pass = 0
let fails = 0
function check(label: string, fn: () => void | Promise<void>) {
  return Promise.resolve()
    .then(fn)
    .then(() => { pass++; console.log(`✓ ${label}`) },
      (e) => { fails++; console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`) })
}

const tasks: Array<() => Promise<void>> = []
const t = (label: string, fn: () => void | Promise<void>) => {
  tasks.push(() => check(label, fn))
}

// ---- 0) 源码层：brief 指定的四条存在性与形状 ----
t('0.1 bridge 文件存在', () => assert.ok(existsSync(`${root}src/stores/assistantPageBridge.ts`)))
t('0.2 提供 registerPage', () => assert.match(src, /function registerPage\(/))
t('0.3 提供 currentState', () => assert.match(src, /function currentState\(/))
t('0.4 提供 currentCaptureVars', () => assert.match(src, /function currentCaptureVars\(/))
t('0.5 提供 addCaptureSuggestions', () => assert.match(src, /function addCaptureSuggestions\(/))
t('0.6 提供 openBankOpSettings', () => assert.match(src, /function openBankOpSettings\(/))
t('0.7 提供 apply / matchesCard / activePage', () => {
  assert.match(src, /function apply\(/)
  assert.match(src, /function matchesCard\(/)
  assert.match(src, /function activePage\(/)
})
t('0.8 getState 调用包在 try/catch 中', () => {
  const body = src.match(/function readState\([\s\S]*?\n  \}/)?.[0] ?? ''
  assert.match(body, /try\s*\{[\s\S]*getState\(\)[\s\S]*\}\s*catch/)
})
t('0.9 token 生成：优先 randomUUID，fallback 不可删', () => {
  // F2：token 生成抽成独立可测函数；randomUUID 是其优先路径。
  assert.match(src, /function makePageToken\(/, '存在独立的 token 生成函数')
  const gen = src.match(/function makePageToken\(\): string \{[\s\S]*?\n\}/)?.[0] ?? ''
  assert.ok(gen.length > 0, '能切出 makePageToken 函数体')
  assert.match(gen, /randomUUID/, 'randomUUID 是优先路径（不得被删）')
  assert.match(gen, /getRandomValues/, 'getRandomValues fallback 不得被删（F2）')
  assert.match(gen, /try\s*\{/, 'token 生成必须兜住 randomUUID 缺失/抛错（F2）')
  const reg = src.match(/function registerPage\([\s\S]*?\n  \}/)?.[0] ?? ''
  assert.match(reg, /makePageToken/, '注册必须经由 makePageToken 生成 token')
})
t('0.10 apply 找不到 provider/handler 时返回 {ok:false} 而不是抛错', () => {
  const body = src.match(/async function apply\([\s\S]*?\n  \}/)?.[0] ?? ''
  assert.ok(body.length > 0, '能切出 apply 函数体')
  assert.match(body, /return\s*\{\s*ok:\s*false/)
  assert.match(body, /catch/)
})
t('0.11 page_token 写入 getState 返回值（单一真源）', () =>
  assert.match(src, /page_token:\s*entry\.token/))
t('0.12 默认跳转动态 import router 并 push 按项目拼好的 workbench 路径', () => {
  assert.match(src, /import\('@\/router'\)/)
  assert.match(src, /router\.push\(path\)/)
  assert.match(src, /\/projects\/\$\{[^}]+\}\/workbench/)
})

// ---- 运行时工具 ----
let navCalls: string[] = []
function fresh() {
  setActivePinia(createPinia())
  navCalls = []
  setWorkbenchNavigatorForTest((path) => { navCalls.push(path); return Promise.resolve() })
  return {
    bridge: useAssistantPageBridgeStore(),
    handoff: useAssistantHandoffStore(),
  }
}
const bankState = (over: Partial<PageState> = {}): PageState => ({
  kind: 'bank_op', page_token: '', project_id: 7,
  datasource_id: 3, operation_id: 8, api_id: null, example_id: null,
  name: '查订单', current_sql: 'SELECT 1', readonly: false, ...over,
})
const editorState = (over: Partial<PageState> = {}): PageState => ({
  kind: 'example_editor', page_token: '', project_id: 1,
  api_id: 10, example_id: 20, datasource_id: null, operation_id: null,
  readonly: false, ...over,
})
function editorProvider(over: Partial<PageProvider> = {}): PageProvider {
  return {
    kind: 'example_editor', label: '示例',
    getState: () => editorState(),
    apply: async () => ({ ok: true }),
    ...over,
  }
}
function provider(over: Partial<PageProvider> = {}): PageProvider {
  return {
    kind: 'bank_op', label: '查订单',
    getState: () => bankState(),
    apply: async () => ({ ok: true }),
    ...over,
  }
}
const draft = (over: Record<string, unknown> = {}) => ({
  project_id: 7, datasource_id: 3, operation_id: 8,
  sql: 'SELECT 1', suggestions: [{ var: 'uid', path: '$.rows[0].id' }], ...over,
})

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))
const PageStub = { template: '<div />' }
/**
 * R19-b 真实 vue-router 探针：memory history 下 push 的返回值、type=8/16、
 * aborted(4)、懒加载组件解析都走 vue-router 真实现，不是手写桩。
 */
function memoryRouter(opts: { lazy?: boolean } = {}) {
  const workbench = opts.lazy
    ? () => new Promise((resolve) => setTimeout(() => resolve(PageStub), 25))
    : PageStub
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: PageStub },
      { path: '/projects/:id/workbench', component: workbench },
    ],
  })
}
function useRealRouter(router: ReturnType<typeof memoryRouter>): void {
  setWorkbenchNavigatorForTest(
    (path) => router.push(path),
    async () => {
      const raw = router.currentRoute.value.params.id
      const value = Array.isArray(raw) ? raw[0] : raw
      const id = Number(value)
      return Number.isFinite(id) ? id : null
    },
  )
}

// ---- 1) 注册顺序 / 栈顶 / token ----
t('1.1 注册返回注销函数，注销后无 activePage', () => {
  const { bridge } = fresh()
  const off = bridge.registerPage('op-1', provider())
  assert.equal(bridge.activePage()?.kind, 'bank_op')
  off()
  assert.equal(bridge.activePage(), null)
})
t('1.2 后注册的排栈顶（activePage / currentState 同源）', () => {
  const { bridge } = fresh()
  bridge.registerPage('a', provider({ label: 'A' }))
  bridge.registerPage('b', provider({ label: 'B' }))
  assert.equal(bridge.activePage()?.label, 'B')
  assert.equal(bridge.currentState()?.kind, 'bank_op')
})
t('1.3 getState 抛错 / 返回 null 的 provider 跳过，回落到下一个', () => {
  const { bridge } = fresh()
  bridge.registerPage('a', provider({ label: 'A' }))
  bridge.registerPage('bad-null', provider({ getState: () => null }))
  bridge.registerPage('bad-throw', provider({ getState: () => { throw new Error('boom') } }))
  assert.equal(bridge.activePage()?.label, 'A')
  assert.equal(bridge.currentState()?.label, undefined)  // PageState 不含 label
  assert.equal(bridge.currentState()?.project_id, 7)
})
t('1.4 注册生成 token 并写入 currentState().page_token', () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider({ getState: () => bankState({ page_token: '伪造' }) }))
  const token = bridge.currentState()?.page_token ?? ''
  assert.ok(token.length > 0)
  assert.notEqual(token, '伪造')
  assert.equal(bridge.currentState()?.page_token, token)
})
t('1.5 同一 id 重注册覆盖 provider 但复用首次 token', () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider({ label: '旧名' }))
  const token = bridge.currentState()?.page_token
  bridge.registerPage('op-1', provider({ label: '新名' }))
  assert.equal(bridge.activePage()?.label, '新名')
  assert.equal(bridge.currentState()?.page_token, token)
})
t('1.6 注销旧注册句柄不影响同名 id 的新注册', () => {
  const { bridge } = fresh()
  const off = bridge.registerPage('op-1', provider({ label: '旧' }))
  bridge.registerPage('op-1', provider({ label: '新' }))
  off()
  assert.equal(bridge.activePage()?.label, '新')
})

// ---- 2) currentCaptureVars / matchesCard / apply ----
t('2.1 currentCaptureVars 取栈顶 bank_op provider', () => {
  const { bridge } = fresh()
  bridge.registerPage('a', provider({ getCaptureVars: () => ['a'] }))
  bridge.registerPage('b', provider({ getCaptureVars: () => ['b', 'c'] }))
  assert.deepEqual(bridge.currentCaptureVars(), ['b', 'c'])
})
t('2.2 无 provider → 空数组；getCaptureVars 抛错 → 空数组', () => {
  const a = fresh()
  assert.deepEqual(a.bridge.currentCaptureVars(), [])
  const b = fresh()
  b.bridge.registerPage('x', provider({ getCaptureVars: () => { throw new Error('boom') } }))
  assert.deepEqual(b.bridge.currentCaptureVars(), [])
})
t('2.3 matchesCard：token 不参与实体匹配（唯一实体 + 任意 token → true）', () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider())
  const token = bridge.currentState()?.page_token
  // token 未命中任何实例 → 回落实体匹配，唯一命中 → true（Ruling 12）。
  assert.equal(bridge.matchesCard('bank_op', { datasource_id: 3, operation_id: 8, page_token: 'x' }), true)
  assert.equal(bridge.matchesCard('bank_op', { datasource_id: 3, operation_id: 8, page_token: token }), true)
})
t('2.3b matchesCard：datasource_id 不同仍命中（不参与匹配）', () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider())
  assert.equal(bridge.matchesCard('bank_op', { datasource_id: 999, operation_id: 8 }), true)
})
t('2.3c matchesCard：双开同 operation → false（ambiguous，ActionCard 走 handoff）', () => {
  const { bridge } = fresh()
  bridge.registerPage('a', provider())
  bridge.registerPage('b', provider())
  assert.equal(bridge.matchesCard('bank_op', { operation_id: 8 }), false)
  // 卡片显式带其中之一的 token → 收敛到该实例 → 唯一命中。
  const tokenA = bridge.pages.find((p) => p.id === 'a')?.token
  assert.equal(bridge.matchesCard('bank_op', { operation_id: 8, page_token: tokenA }), true)
})
t('2.4 apply 无 provider → {ok:false}（不抛错）', async () => {
  const { bridge } = fresh()
  assert.deepEqual(await bridge.apply('bank_op', 'fill', { sql: 'SELECT 1' }), { ok: false, reason: 'no_provider' })
})
t('2.4b token 语义：命中但实体不匹配 → mismatch；未命中 → 回落实体匹配', async () => {
  const { bridge } = fresh()
  let calls = 0
  const apply = async () => { calls++; return { ok: true } }
  bridge.registerPage('op-8', provider({ apply }))
  bridge.registerPage('op-9', provider({ getState: () => bankState({ operation_id: 9 }), apply }))
  const token8 = bridge.pages.find((p) => p.id === 'op-8')?.token ?? ''
  const token9 = bridge.pages.find((p) => p.id === 'op-9')?.token ?? ''
  // token 命中 op-9，但 payload 实体是 operation 8 → mismatch，绝不调用 provider。
  assert.deepEqual(await bridge.apply('bank_op', 'fill',
    { datasource_id: 3, operation_id: 8, page_token: token9, sql: 'S' }),
  { ok: false, reason: 'mismatch' })
  assert.equal(calls, 0)
  // token 未命中 → 回落实体匹配：operation 8 唯一 → 应用 op-8。
  assert.equal((await bridge.apply('bank_op', 'fill',
    { datasource_id: 3, operation_id: 8, page_token: 'unknown', sql: 'S' })).ok, true)
  assert.equal(calls, 1)
  // token 命中 op-8 且实体匹配 → 应用 op-8。
  assert.equal((await bridge.apply('bank_op', 'fill',
    { datasource_id: 3, operation_id: 8, page_token: token8, sql: 'S' })).ok, true)
  assert.equal(calls, 2)
})
t('2.4c 两个新建弹窗（同 project、operation_id 均 null）→ ambiguous，两个 apply 都不得调用', async () => {
  const { bridge } = fresh()
  let calls = 0
  const apply = async () => { calls++; return { ok: true } }
  bridge.registerPage('new-a', provider({ getState: () => bankState({ operation_id: null }), apply }))
  bridge.registerPage('new-b', provider({ getState: () => bankState({ operation_id: null }), apply }))
  assert.deepEqual(await bridge.apply('bank_op', 'fill',
    { project_id: 7, operation_id: null, sql: 'S' }), { ok: false, reason: 'ambiguous' })
  assert.equal(calls, 0)
})
t('2.4d 两个同 operation 弹窗 + payload.token 指向其一 → 只应用该实例', async () => {
  const { bridge } = fresh()
  const seen: string[] = []
  bridge.registerPage('a', provider({
    apply: async () => { seen.push('A'); return { ok: true } },
  }))
  bridge.registerPage('b', provider({
    apply: async () => { seen.push('B'); return { ok: true } },
  }))
  const tokenA = bridge.pages.find((p) => p.id === 'a')?.token ?? ''
  assert.equal((await bridge.apply('bank_op', 'fill',
    { operation_id: 8, page_token: tokenA })).ok, true)
  assert.deepEqual(seen, ['A'])
  // 不给 token → 两个命中 → ambiguous，两个都不得调用。
  assert.deepEqual(await bridge.apply('bank_op', 'fill', { operation_id: 8 }),
    { ok: false, reason: 'ambiguous' })
  assert.deepEqual(seen, ['A'])
})
t('2.5 apply 无 handler → {ok:false}（不抛错）', async () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider({ apply: undefined as unknown as PageProvider['apply'] }))
  const r = await bridge.apply('bank_op', 'fill', { datasource_id: 3, operation_id: 8, sql: 'SELECT 1' })
  assert.equal(r.ok, false)
})
t('2.6 apply 匹配成功 → 透传 provider 结果；handler 抛错 → {ok:false}', async () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider({ apply: async (_m, p) => ({ ok: true, reason: p.sql }) }))
  assert.deepEqual(await bridge.apply('bank_op', 'fill', { datasource_id: 3, operation_id: 8, sql: 'S' }),
    { ok: true, reason: 'S' })
  const b = fresh()
  b.bridge.registerPage('x', provider({ apply: async () => { throw new Error('boom') } }))
  assert.equal((await b.bridge.apply('bank_op', 'fill', { datasource_id: 3, operation_id: 8 })).ok, false)
})
t('2.6b apply 的匹配与写回只读一次 getState（单 provider 1 次；多 provider 各 1 次）', async () => {
  const { bridge } = fresh()
  let reads = 0
  bridge.registerPage('op-1', provider({
    getState: () => { reads++; return bankState() },
    apply: async () => ({ ok: true }),
  }))
  await bridge.apply('bank_op', 'fill', { datasource_id: 3, operation_id: 8 })
  assert.equal(reads, 1)

  const multi = fresh()
  let readsA = 0
  let readsB = 0
  multi.bridge.registerPage('a', provider({
    getState: () => { readsA++; return bankState() },
    apply: async () => ({ ok: true }),
  }))
  multi.bridge.registerPage('b', provider({
    getState: () => { readsB++; return bankState({ operation_id: 9 }) },
    apply: async () => ({ ok: true }),
  }))
  await multi.bridge.apply('bank_op', 'fill', { operation_id: 8 })
  assert.equal(readsA, 1, '候选 A 只读一次')
  assert.equal(readsB, 1, '候选 B 只读一次（不因实体不匹配重读）')
})
t('2.7 hasDirtyOverlay：无 dirty → false；任一 dirty → true', () => {
  const { bridge } = fresh()
  bridge.registerPage('clean', provider())
  assert.equal(bridge.hasDirtyOverlay(), false)
  bridge.registerPage('dirty', provider({ getState: () => bankState({ dirty: true }) }))
  assert.equal(bridge.hasDirtyOverlay(), true)
})
t('2.8 hasDirtyOverlay(exceptToken)：排除自身后无其他 dirty → false', () => {
  const { bridge } = fresh()
  bridge.registerPage('dirty', provider({ getState: () => bankState({ dirty: true }) }))
  const ownToken = bridge.pages.find((p) => p.id === 'dirty')?.token ?? ''
  assert.equal(bridge.hasDirtyOverlay(ownToken), false, '排除自己是唯一 dirty → false')
  assert.equal(bridge.hasDirtyOverlay('unknown-token'), true, '排除别的 token 不掩盖 dirty')
})
t('2.9 F2 唯一匹配但 provider 无 apply → matchesCard false；apply → no_handler', async () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider({ apply: undefined as unknown as PageProvider['apply'] }))
  assert.equal(bridge.matchesCard('bank_op', { operation_id: 8 }), false,
    '无 apply 的 provider 不算可写匹配')
  assert.deepEqual(await bridge.apply('bank_op', 'fill', { operation_id: 8 }),
    { ok: false, reason: 'no_handler' })
})
t('2.10 matchPage 跨 kind：下层可写 example_editor + 上层只读 bank_op → 取下层状态', () => {
  const { bridge } = fresh()
  bridge.registerPage('editor', editorProvider())
  bridge.registerPage('bank', provider({ getState: () => bankState({ readonly: true }) }))
  const hit = bridge.matchPage('example_editor', { project_id: 1, api_id: 10, example_id: 20 })
  assert.equal(hit.matched, true)
  assert.equal(hit.state?.readonly, false, '必须读 example_editor 自己的 state，不是栈顶 bank_op')
  assert.equal(hit.hasProvider, true)
})
t('2.10b matchPage 跨 kind：下层只读 example_editor + 上层可写 bank_op → 仍只读', () => {
  const { bridge } = fresh()
  bridge.registerPage('editor', editorProvider({ getState: () => editorState({ readonly: true }) }))
  bridge.registerPage('bank', provider())
  const hit = bridge.matchPage('example_editor', { project_id: 1, api_id: 10, example_id: 20 })
  assert.equal(hit.matched, true)
  assert.equal(hit.state?.readonly, true, '上层可写 bank_op 不得把下层只读编辑器洗成可写')
  assert.equal(hit.hasProvider, true)
})
t('2.11 matchPage 匹配过程中每个同 kind 候选恰好读一次 getState', () => {
  const { bridge } = fresh()
  let readsA = 0
  let readsB = 0
  bridge.registerPage('a', editorProvider({
    getState: () => { readsA++; return editorState({ example_id: 20 }) },
  }))
  bridge.registerPage('b', editorProvider({
    getState: () => { readsB++; return editorState({ example_id: 21 }) },
  }))
  const hit = bridge.matchPage('example_editor', { api_id: 10, example_id: 20 })
  assert.equal(hit.matched, true)
  assert.equal(hit.state?.example_id, 20)
  assert.equal(readsA, 1, '匹配候选 A 恰好一次')
  assert.equal(readsB, 1, '未命中候选也恰好一次（单次扫描）')
})
t('2.12 F4 跨 kind 栈顶 + 同 kind 下方不匹配 → {matched:false,hasProvider:true,state:null}', () => {
  const { bridge } = fresh()
  bridge.registerPage('editor', editorProvider())
  bridge.registerPage('bank', provider())
  const hit = bridge.matchPage('example_editor', { api_id: 10, example_id: 999 })
  assert.deepEqual(hit, { matched: false, state: null, hasProvider: true })
})
t('2.13 F1 matchPage ambiguous：双开同 operation → matched false / hasProvider true / state null', () => {
  const { bridge } = fresh()
  bridge.registerPage('a', provider())
  bridge.registerPage('b', provider())
  assert.deepEqual(bridge.matchPage('bank_op', { operation_id: 8 }),
    { matched: false, state: null, hasProvider: true })
})

// ---- 3) addCaptureSuggestions 四态（R25）----
t('3.1 命中 provider + 当前 SQL 与卡片同文 → added', async () => {
  const { bridge } = fresh()
  let drafts = 0
  bridge.registerPage('op-1', provider({ addCaptureDrafts: async () => { drafts++; return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } } }))
  assert.equal(await bridge.addCaptureSuggestions(draft()), 'added')
  assert.equal(drafts, 1)
  assert.equal(navCalls.length, 0)
})
t('3.2 表单 SQL 为空 → 直接 added（不弹 stale）', async () => {
  const { bridge } = fresh()
  bridge.registerPage('op-1', provider({
    getState: () => bankState({ current_sql: '' }),
    addCaptureDrafts: async () => ({ added: 1, skipped: 0, conflictNames: [], invalidNames: [] }),
  }))
  assert.equal(await bridge.addCaptureSuggestions(draft()), 'added')
})
t('3.3 当前 SQL 非空且与卡片不同 → stale，不追加草稿、不跳转', async () => {
  const { bridge } = fresh()
  let drafts = 0
  bridge.registerPage('op-1', provider({
    getState: () => bankState({ current_sql: 'SELECT 2' }),
    addCaptureDrafts: async () => { drafts++; return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } },
  }))
  assert.equal(await bridge.addCaptureSuggestions(draft()), 'stale')
  assert.equal(drafts, 0)
  assert.equal(navCalls.length, 0)
})
t('3.4 stale 后带 force 重试 → added，且不覆盖已有 SQL', async () => {
  const { bridge } = fresh()
  let seen: unknown = null
  bridge.registerPage('op-1', provider({
    getState: () => bankState({ current_sql: 'SELECT 2' }),
    addCaptureDrafts: async (p, opts) => { seen = { p, opts }; return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } },
  }))
  assert.equal(await bridge.addCaptureSuggestions(draft({ force: true })), 'added')
  assert.deepEqual((seen as { opts?: unknown }).opts, { force: true })
  assert.equal((seen as { p?: { sql?: string } }).p?.sql, 'SELECT 1')
})
t('3.5 有 bank_op provider 但实体不匹配 → mismatch，不写 handoff、不跳转', async () => {
  const { bridge, handoff } = fresh()
  bridge.registerPage('op-1', provider())
  assert.equal(await bridge.addCaptureSuggestions(draft({ operation_id: 999 })), 'mismatch')
  assert.equal(handoff.pending, null)
  assert.equal(navCalls.length, 0)
})
t('3.6 无 provider → navigated，handoff 带 SQL/建议，跳转 workbench', async () => {
  const { bridge, handoff } = fresh()
  assert.equal(await bridge.addCaptureSuggestions(draft()), 'navigated')
  assert.equal(handoff.pending?.sql, 'SELECT 1')
  assert.equal(handoff.pending?.suggestions.length, 1)
  assert.ok(!('page_token' in (handoff.pending ?? {})), 'page_token 不进 handoff')
  assert.deepEqual(navCalls, ['/projects/7/workbench'])
})
t('3.6b toHandoff：fields/page_token_hint/display 原样保留', async () => {
  const { bridge, handoff } = fresh()
  const fields = {
    name: '查询用户', datasource_id: 4, sql_text: 'SELECT 1', timeout_ms: 3000,
    max_rows: 100, description: null,
    capture_rules: [{ var: 'uid', path: '$.id', regex: '^u', scope: 'global' }],
  }
  const display = { name: '查询用户', datasource: '本地开发库' }
  assert.equal(await bridge.addCaptureSuggestions(draft({
    fields, page_token_hint: 'hint-abc', display,
  })), 'navigated')
  assert.deepEqual(handoff.pending?.fields, fields)
  assert.equal(handoff.pending?.page_token_hint, 'hint-abc')
  assert.deepEqual(handoff.pending?.display, display)
  assert.ok(!('page_token' in (handoff.pending ?? {})), 'page_token_hint 不冒充 page_token')
})
t('3.7 多实例：真实非栈顶 token 消歧（S3），未知 token 回落栈顶', async () => {
  const { bridge } = fresh()
  const seen: string[] = []
  // A 先注册（栈底）、B 后注册（栈顶）：A 的 token 天然是「非栈顶」真实 token。
  bridge.registerPage('a', provider({
    label: 'A',
    addCaptureDrafts: async () => { seen.push('A'); return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } },
  }))
  bridge.registerPage('b', provider({
    label: 'B',
    addCaptureDrafts: async () => { seen.push('B'); return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } },
  }))
  const tokenA = bridge.pages.find((p) => p.id === 'a')?.token ?? ''
  const tokenB = bridge.pages.find((p) => p.id === 'b')?.token ?? ''
  assert.notEqual(tokenA, tokenB)
  assert.ok(tokenA.length > 0 && tokenB.length > 0, '两个实例都有真实 token')
  assert.notEqual(bridge.currentState()?.page_token, tokenA,
    'tokenA 必须是非栈顶实例的 token（栈顶是 B）')
  // S3：用真实**非栈顶** token 断言命中下层实例 —— 摘掉 candidates.find 分支
  // 会回落栈顶 B，这里红。
  assert.equal(await bridge.addCaptureSuggestions(draft({ page_token: tokenA, force: true })), 'added')
  assert.deepEqual(seen, ['A'], '真实非栈顶 token 必须命中下层实例')
  seen.length = 0
  // B 覆盖重注册（复用 token）后，A 的 token 仍消歧到 A。
  bridge.registerPage('b', provider({
    label: 'B',
    addCaptureDrafts: async () => { seen.push('B'); return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } },
  }))
  assert.equal(await bridge.addCaptureSuggestions(draft({ page_token: tokenA, force: true })), 'added')
  assert.deepEqual(seen, ['A'], '栈顶是 B，A 的 token 仍消歧到 A')
  seen.length = 0
  assert.equal(await bridge.addCaptureSuggestions(draft({ page_token: 'x', force: true })), 'added')
  assert.deepEqual(seen, ['B'], '未知 token 回落栈顶，不误报 mismatch')
})

// ---- 4) openBankOpSettings（R25：命中只聚焦、不写草稿）----
t('4.1 命中同操作 provider → 聚焦变量区、navigated、handoff 仍为 null', async () => {
  const { bridge, handoff } = fresh()
  let focused = 0
  bridge.registerPage('op-1', provider({ focusCaptureArea: () => { focused++ } }))
  assert.equal(await bridge.openBankOpSettings(draft()), 'navigated')
  assert.equal(focused, 1)
  assert.equal(handoff.pending, null)
  assert.equal(navCalls.length, 0)
})
t('4.2 无 provider → 只带目标 id / 空 SQL / 空建议，再跳转', async () => {
  const { bridge, handoff } = fresh()
  assert.equal(await bridge.openBankOpSettings(draft()), 'navigated')
  const p = handoff.pending
  assert.equal(p?.project_id, 7)
  assert.equal(p?.datasource_id, 3)
  assert.equal(p?.operation_id, 8)
  assert.equal(p?.sql, '')
  assert.deepEqual(p?.suggestions, [])
  assert.deepEqual(navCalls, ['/projects/7/workbench'])
})
t('4.3 provider 存在但不匹配 → 同样落空草稿 handoff', async () => {
  const { bridge, handoff } = fresh()
  bridge.registerPage('op-1', provider())
  assert.equal(await bridge.openBankOpSettings(draft({ operation_id: 999 })), 'navigated')
  assert.equal(handoff.pending?.sql, '')
  assert.deepEqual(handoff.pending?.suggestions, [])
})
t('4.4 AST：不写端点 / 不落库 / 任意 request 也不行（S4）', () => {
  // 文本正则能被 `api.request({method:'POST'})`、字符串拼接等形态绕过；
  // 改用 TypeScript AST 遍历两个 store 的全部 CallExpression。
  const banned: string[] = []
  for (const file of ['assistantPageBridge.ts', 'assistantHandoff.ts']) {
    const sf = ts.createSourceFile(file, readFileSync(`${root}src/stores/${file}`, 'utf8'),
      ts.ScriptTarget.ES2022, true)
    const visit = (node: ts.Node): void => {
      // ④ 浏览器存储写入面：CallExpression 可能是
      //    `localStorage.setItem(...)`（PropertyAccess）或
      //    `(globalThis as ...).localStorage?.setItem(...)`（ElementAccess /
      //    optional chain 包了一层）；保守把所有含 storage 名字的调用都判违规。
      if (ts.isCallExpression(node) && /localStorage|sessionStorage|indexedDB/.test(node.getText(sf))) {
        banned.push(`${file}: ${node.expression.getText(sf).replace(/\s+/g, '')}`)
      }
      if (ts.isCallExpression(node)) {
        const exprText = node.expression.getText(sf).replace(/\s+/g, '')
        // ① 任意 *.request(...)：不管叫 api.request 还是 http.request。
        if (/\.(request)$/.test(exprText)) banned.push(`${file}: ${exprText}()`)
        // ② fetch / axios 直调。
        if (/^(fetch|axios)$/.test(exprText)) banned.push(`${file}: ${exprText}()`)
        // ③ api.post/put/patch/delete —— get 之外一律算写。
        if (/^api\.(post|put|patch|delete)$/.test(exprText)) banned.push(`${file}: ${exprText}()`)
        // ④ 浏览器存储写入面：localStorage/sessionStorage/indexedDB 的任何成员
        //    访问，含 `(globalThis as ...).localStorage.setItem(...)` 这种带
        //    `globalThis` 前缀、AST 里是 PropertyAccessExpression 的形态。
        if (/(localStorage|sessionStorage|indexedDB)\./.test(exprText)) {
          banned.push(`${file}: ${exprText}`)
        }
        // ⑤ document.cookie。
        if (exprText === 'document.cookie') banned.push(`${file}: document.cookie`)
      }
      ts.forEachChild(node, visit)
    }
    visit(sf)
  }
  assert.deepEqual(banned, [], `bridge/handoff 不得出现写端点或落库调用：${banned.join('; ')}`)
})

// ---- 5) F1：严格 apply 跨项目写回（T2 fix round 2 运行时反例）----
t('5.1 F1 provider 与 payload 跨项目、实体 id/token 全一致 → mismatch，不调 provider', async () => {
  const { bridge } = fresh()
  let calls = 0
  bridge.registerPage('op-7', provider({
    // provider 项目 7，卡片 payload 项目 8：其余 id/token 一致也必须拒绝。
    getState: () => bankState({ project_id: 7 }),
    apply: async () => { calls++; return { ok: true } },
  }))
  const token = bridge.currentState()?.page_token
  const r = await bridge.apply('bank_op', 'fill',
    { project_id: 8, datasource_id: 3, operation_id: 8, page_token: token, sql: 'S' })
  assert.deepEqual(r, { ok: false, reason: 'mismatch' })
  assert.equal(calls, 0, '跨项目 payload 绝不能触达 provider.apply')
})
t('5.2 F1 同项目同 id 同 token → 正常写回（不误伤）', async () => {
  const { bridge } = fresh()
  let calls = 0
  bridge.registerPage('op-7', provider({
    apply: async () => { calls++; return { ok: true } },
  }))
  const token = bridge.currentState()?.page_token
  const r = await bridge.apply('bank_op', 'fill',
    { project_id: 7, datasource_id: 3, operation_id: 8, page_token: token, sql: 'S' })
  assert.equal(r.ok, true)
  assert.equal(calls, 1)
})
t('5.3 F1 示例编辑器跨项目同样拒绝（运行时）', async () => {
  const { bridge } = fresh()
  let calls = 0
  bridge.registerPage('ex-1', {
    kind: 'example_editor', label: '示例',
    getState: () => ({
      kind: 'example_editor', page_token: '', project_id: 1,
      api_id: 10, example_id: 20, readonly: false,
    }),
    apply: async () => { calls++; return { ok: true } },
  })
  const token = bridge.currentState()?.page_token
  const r = await bridge.apply('example_editor', 'fill',
    { project_id: 2, api_id: 10, example_id: 20, page_token: token })
  assert.deepEqual(r, { ok: false, reason: 'mismatch' })
  assert.equal(calls, 0)
})

// ---- 6) F2：非 secure context 无 crypto.randomUUID 的兜底 ----
/** 用 Object.defineProperty 注入假 crypto，返回恢复函数（finally 字节级还原 descriptor）。 */
function withCrypto(value: Crypto | undefined, run: () => void): void {
  const desc = Object.getOwnPropertyDescriptor(globalThis, 'crypto')
  try {
    if (value === undefined) {
      Object.defineProperty(globalThis, 'crypto', { value: undefined, configurable: true, writable: true })
    } else {
      Object.defineProperty(globalThis, 'crypto', { value, configurable: true, writable: true })
    }
    run()
  } finally {
    if (desc) Object.defineProperty(globalThis, 'crypto', desc)
    else delete (globalThis as Record<string, unknown>).crypto
  }
}
t('6.1 F2 只有 getRandomValues、无 randomUUID → 不抛错，token 非空且覆盖伪造值', () => {
  const { bridge } = fresh()
  // 先抓住真的 crypto 对象：假 getRandomValues 不能引用全局 `crypto`，
  // 否则 withCrypto 覆盖后会递归回假对象自身，被 try/catch 吞掉落到第三段
  // 纯字符串兜底 —— 第二段 fallback 就从未被真验证（本轮变异实测发现的假绿）。
  const real = globalThis.crypto
  withCrypto({ getRandomValues: (a: Uint8Array) => real.getRandomValues(a) } as Crypto, () => {
    bridge.registerPage('op-1', provider({ getState: () => bankState({ page_token: '伪造' }) }))
    const token = bridge.currentState()?.page_token ?? ''
    assert.ok(token.length > 0, 'getRandomValues 路径必须产出 token')
    assert.notEqual(token, '伪造', 'bridge token 必须覆盖 provider 自报值')
    assert.ok(token.length <= 64, 'token ≤ 64（page_token 上限）')
    // dispatch：getRandomValues 路径必须产出 UUID 形态；摘掉 fallback 落到
    // 纯字符串兜底（pt-*）时这里红，不让第三段兜底把 F2 守卫糊过去。
    assert.match(token, /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
      'getRandomValues fallback 必须产出 UUID 形态 token')
  })
})
t('6.2 F2 crypto 整个缺失 → 仍不抛错，token 非空且 ≤64', () => {
  const { bridge } = fresh()
  withCrypto(undefined, () => {
    bridge.registerPage('op-1', provider())
    const token = bridge.currentState()?.page_token ?? ''
    assert.ok(token.length > 0, '兜底路径必须产出 token')
    assert.ok(token.length <= 64)
  })
})
t('6.3 F2 randomUUID 抛错 → 落到 getRandomValues 兜底，同 id 复用 token', () => {
  const { bridge } = fresh()
  const real = globalThis.crypto
  withCrypto({
    getRandomValues: (a: Uint8Array) => real.getRandomValues(a),
    randomUUID: () => { throw new Error('boom') },
  } as unknown as Crypto, () => {
    bridge.registerPage('op-1', provider())
    const first = bridge.currentState()?.page_token ?? ''
    bridge.registerPage('op-1', provider())
    assert.equal(bridge.currentState()?.page_token, first, 'fallback 路径同样按 id 复用 token')
    assert.ok(first.length > 0 && first.length <= 64)
  })
})

// ---- 7) M1：stale 的 trim 语义（裁决：保留 trim，与 needsOverwriteConfirm 同口径）----
t('7.1 M1 current_sql 纯空白 → 视作空，直接 added（不弹 stale）', async () => {
  const { bridge } = fresh()
  let drafts = 0
  bridge.registerPage('op-1', provider({
    getState: () => bankState({ current_sql: '   \n\t ' }),
    addCaptureDrafts: async () => { drafts++; return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } },
  }))
  assert.equal(await bridge.addCaptureSuggestions(draft()), 'added')
  assert.equal(drafts, 1)
})
t('7.2 M1 仅首尾空白差异 → 同文，不弹 stale（首尾空白不算内容变化）', async () => {
  const { bridge } = fresh()
  let drafts = 0
  bridge.registerPage('op-1', provider({
    getState: () => bankState({ current_sql: '  SELECT 1  \n' }),
    addCaptureDrafts: async () => { drafts++; return { added: 1, skipped: 0, conflictNames: [], invalidNames: [] } },
  }))
  assert.equal(await bridge.addCaptureSuggestions(draft()), 'added')
  assert.equal(drafts, 1)
})

// ---- 8) M3：单一注入对象 + 默认路径行为断言 ----
t('8.1 M3 源码层：跳转 seam 是单一注入对象，不再有两个模块级可变函数', () => {
  assert.match(src, /const\s+workbenchNavigation:\s*\{/, '必须收成单一注入对象')
  assert.match(src, /setWorkbenchNavigatorForTest/, '仍要导出守卫用注入口')
  assert.ok(!/export function setWorkbenchNavigator\(/.test(src),
    '旧的模块级可变跳转函数不得残留')
  assert.ok(!/export function resetWorkbenchNavigator\(/.test(src),
    'reset 旧出口不得残留（收进单一对象）')
})
t('8.2 M3 默认路径：注入 push 桩后 openBankOpSettings 走它并拼出 workbench 路径', async () => {
  // 行为级断言默认跳转实现：把注入对象的 push 换成记录桩，证明生产代码
  // 经由该对象跳转（不依赖真实 window / router）。
  const { bridge, handoff } = fresh()
  assert.equal(await bridge.openBankOpSettings(draft()), 'navigated')
  assert.deepEqual(navCalls, ['/projects/7/workbench'])
  assert.equal(handoff.pending?.sql, '', '默认路径同样只带目标 id / 空 SQL / 空建议')
  assert.deepEqual(handoff.pending?.suggestions, [])
})
t('8.3 M3 源码层：默认 push 仍是动态 import router（node 下不炸）', () => {
  const obj = src.match(/const\s+workbenchNavigation:\s*\{[\s\S]*?\n\}/)?.[0] ?? ''
  assert.ok(obj.length > 0, '能切出注入对象')
  assert.match(obj, /import\('@\/router'\)/)
  assert.match(obj, /router\.push\(path\)/)
})

// ---- 9) R50/F2：router.push resolve 后的一次性导航结果（替代 tick 0 判据）----
t('9.1 成功（resolve undefined + 最终项目一致）→ ok，handoff 保留、不误报', async () => {
  const { bridge, handoff } = fresh()
  setWorkbenchNavigatorForTest(async () => undefined, async () => 7)
  assert.equal(await bridge.addCaptureSuggestions(draft()), 'navigated')
  assert.deepEqual(consumeNavigationResult(), {
    project_id: 7, path: '/projects/7/workbench', outcome: 'ok',
  })
  assert.equal(handoff.pending?.project_id, 7, '成功不消费 handoff（由工作台消费）')
  assert.equal(consumeNavigationResult(), null, '一次性结果读后即清')
})
t('9.2 blocked：push resolve false → blocked，项目 id 与请求一致', async () => {
  const { bridge, handoff } = fresh()
  setWorkbenchNavigatorForTest(async () => false, async () => 7)
  await bridge.addCaptureSuggestions(draft())
  assert.deepEqual(consumeNavigationResult(), {
    project_id: 7, path: '/projects/7/workbench', outcome: 'blocked', reason: 'cancelled',
  })
  assert.equal(handoff.pending?.project_id, 7, 'bridge 不静默丢 handoff（由卡片清理）')
})
t('9.3 blocked：NavigationFailure 对象 → blocked', async () => {
  const { bridge } = fresh()
  setWorkbenchNavigatorForTest(async () => ({ type: 4, from: {}, to: {} }), async () => 7)
  await bridge.openBankOpSettings(draft())
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'blocked')
  assert.equal(r?.reason, 'navigation_failure')
  assert.equal(r?.project_id, 7)
})
t('9.4 failed：push 抛错 → failed + reason，项目 id 与请求一致', async () => {
  const { bridge } = fresh()
  setWorkbenchNavigatorForTest(async () => { throw new Error('guard denied') }, async () => 7)
  await bridge.addCaptureSuggestions(draft())
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'failed')
  assert.equal(r?.reason, 'navigation_error')
  assert.equal(r?.project_id, 7)
})
t('9.5 最终路由项目不一致（守卫重定向到别处）→ blocked/project_mismatch', async () => {
  const { bridge } = fresh()
  setWorkbenchNavigatorForTest(async () => undefined, async () => 8)
  await bridge.addCaptureSuggestions(draft())
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'blocked')
  assert.equal(r?.reason, 'project_mismatch')
  assert.equal(r?.project_id, 7)
})
t('9.6 命中 provider 未跳转 → consume 为空（不误报上一轮结果）', async () => {
  const { bridge } = fresh()
  // 先制造一个未消费的 blocked 结果，再走命中 provider 的打开路径。
  setWorkbenchNavigatorForTest(async () => false, async () => 7)
  await bridge.addCaptureSuggestions(draft())
  bridge.registerPage('op-1', provider({ focusCaptureArea: () => {} }))
  assert.equal(await bridge.openBankOpSettings(draft()), 'navigated')
  assert.equal(consumeNavigationResult(), null, '命中 provider 不跳转，不得消费陈旧结果')
})
t('9.7 openBankOpSettings 无 provider 同样写结果（两个真实调用点之二）', async () => {
  const { bridge } = fresh()
  setWorkbenchNavigatorForTest(async () => false, async () => 7)
  await bridge.openBankOpSettings(draft())
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'blocked')
  assert.equal(r?.path, '/projects/7/workbench')
})
t('9.8 源码：判定读 push resolve 后的最终路由，不用 tick 0 快照', () => {
  assert.match(src, /await workbenchNavigation\.push\(path\)/)
  assert.match(src, /router\.currentRoute\.value\.params\.id/)
  assert.ok(!/setTimeout\(\s*0\s*\)/.test(src), '不得用 tick 0')
  assert.ok(!/[^.\w]route\.params\.id/.test(src), '不得读裸 route.params.id')
})
t('9.9 R19-b：duplicated(16) 视为 ok，handoff 保留、不要求恢复', async () => {
  const { bridge, handoff } = fresh()
  setWorkbenchNavigatorForTest(async () => ({ type: NavigationFailureType.duplicated }), async () => 7)
  assert.equal(await bridge.openBankOpSettings(draft()), 'navigated')
  const r = consumeNavigationResult()
  assert.deepEqual(r, { project_id: 7, path: '/projects/7/workbench', outcome: 'ok' })
  assert.equal(navigationNeedsRecovery(r, 7), false, '卡片不 toast、不清 handoff')
  assert.equal(handoff.pending?.project_id, 7, '已在目标路由时 handoff 仍保留')
})
t('9.10 R19-b：cancelled(8) 不写失败结果（没有赢家时也不误报）', async () => {
  const { bridge, handoff } = fresh()
  setWorkbenchNavigatorForTest(async () => ({ type: NavigationFailureType.cancelled }), async () => 7)
  await bridge.addCaptureSuggestions(draft())
  assert.equal(consumeNavigationResult(), null, '被接替的导航不写 blocked')
  assert.equal(navigationNeedsRecovery(null, 7), false, '卡片不 toast、不清 handoff')
  assert.equal(handoff.pending?.project_id, 7, 'handoff 保留')
})
t('9.11 真实 vue-router：已在目标路由（duplicated）→ ok，不误报', async () => {
  const { bridge, handoff } = fresh()
  const router = memoryRouter()
  await router.push('/projects/7/workbench')
  useRealRouter(router)
  assert.equal(await bridge.openBankOpSettings(draft()), 'navigated')
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'ok')
  assert.equal(r?.project_id, 7)
  assert.equal(navigationNeedsRecovery(r, 7), false, '不 toast、不清 handoff')
  assert.equal(handoff.pending?.project_id, 7)
})
t('9.12 真实 vue-router：快速双击 → 旧调用不覆盖，第二次成功导航写 ok', async () => {
  const { bridge, handoff } = fresh()
  const router = memoryRouter()
  await router.push('/')
  router.beforeEach(async () => { await sleep(30) })
  useRealRouter(router)
  let notifications = 0
  const consumeAsCard = () => {
    const r = consumeNavigationResult()
    if (navigationNeedsRecovery(r, 7)) notifications++
  }
  const first = bridge.addCaptureSuggestions(draft())
  const second = bridge.addCaptureSuggestions(draft())
  await first
  consumeAsCard()
  assert.equal(notifications, 0, '第一次（type=8）不 toast')
  await second
  consumeAsCard()
  assert.equal(notifications, 0, '第二次成功也不 toast')
  assert.equal(handoff.pending?.project_id, 7, 'handoff 保留，不被旧调用清掉')
})
t('9.12b R19-b seq：旧调用晚到的失败结果不得覆盖赢家', async () => {
  const { bridge, handoff } = fresh()
  let calls = 0
  setWorkbenchNavigatorForTest(async () => {
    calls++
    if (calls === 1) { await sleep(60); return false } // 旧调用：晚到 blocked
    await sleep(10) // 赢家：先成功
    return undefined
  }, async () => 7)
  const first = bridge.addCaptureSuggestions(draft())
  const second = bridge.addCaptureSuggestions(draft())
  await Promise.all([first, second])
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'ok', '赢家的 ok 不能被旧调用的 blocked 覆盖')
  assert.equal(navigationNeedsRecovery(r, 7), false)
  assert.equal(handoff.pending?.project_id, 7)
})
t('9.13 真实 vue-router：aborted(4) 仍按 blocked 失败处理', async () => {
  const { bridge } = fresh()
  const router = memoryRouter()
  router.beforeEach((to) => to.path.startsWith('/projects/') ? false : true)
  await router.push('/')
  useRealRouter(router)
  await bridge.openBankOpSettings(draft())
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'blocked')
  assert.equal(r?.reason, 'navigation_failure')
  assert.equal(navigationNeedsRecovery(r, 7), true, '真实 aborted 必须提示并清 handoff')
})
t('9.14 真实 vue-router：懒加载成功跳转不误报', async () => {
  const { bridge, handoff } = fresh()
  const router = memoryRouter({ lazy: true })
  await router.push('/')
  useRealRouter(router)
  await bridge.openBankOpSettings(draft())
  const r = consumeNavigationResult()
  assert.equal(r?.outcome, 'ok')
  assert.equal(r?.project_id, 7)
  assert.equal(navigationNeedsRecovery(r, 7), false)
  assert.equal(handoff.pending?.project_id, 7)
})
t('9.15 R19-b 源码：单调 seq 保护 + 8/16 分流', () => {
  assert.match(src, /let navigationSeq = 0/)
  assert.match(src, /const mySeq = \+\+navigationSeq/)
  assert.match(src, /if \(mySeq !== navigationSeq\) return/)
  assert.match(src, /NAV_DUPLICATED = 16/)
  assert.match(src, /NAV_CANCELLED = 8/)
  assert.match(src, /failureType === NAV_DUPLICATED[\s\S]*?outcome = 'ok'/)
  assert.match(src, /failureType === NAV_CANCELLED[\s\S]*?return/)
})

for (const run of tasks) await run()
resetWorkbenchNavigatorForTest()
console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
