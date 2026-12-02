/**
 * P1-2 / T3b：send() 的 turn 上下文快照守卫。
 *
 * 缺陷形态（in-turn 漂移）：send 在入口之后还要 await bootstrap / 历史加载 /
 * 建会话（各有网络窗口）。请求体若在末尾重读 store.context，用户在这段窗口
 * 切项目，本轮消息就会被发到另一个项目。修法是入口**任何 await 之前**取快照，
 * 请求体只读快照；调用方也可显式传 opts.turnContext（dock 的 submit 用它把
 * plan 时的项目贯穿到 stream）。
 *
 * 跑法（本文件自注册 @/ 别名钩子，等价于其它脚本的 --import 写法）：
 *   cd frontend && node --experimental-strip-types \
 *     scripts/assistant-context-turn-snapshot.test.mts
 *
 * 变异验证（改完源码后跑）：
 *   把 buildAssistantStreamContext(turnContext, …) 改回 (context.value, …)
 *   → 用例 1/2/4/5 红（exit 1）。
 */
import assert from 'node:assert/strict'
import { register } from 'node:module'
import { fileURLToPath } from 'node:url'

// 必须在动态 import src/ 之前注册：解析 @/ 别名、目录 index 与无扩展名相对导入。
// 自包含 data: URL 钩子（不 import 相对文件）——共用钩子对 `@/locales` 这类
// 目录别名会返回目录 URL，Node ESM 直接拒绝。
const SRC_ROOT = fileURLToPath(new URL('../src', import.meta.url))
const HOOK = `
import { existsSync, statSync } from 'node:fs'
import { dirname, join, resolve as presolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
const ROOT = ${JSON.stringify(SRC_ROOT)}
function isDir(p) { try { return statSync(p).isDirectory() } catch { return false } }
function tryFile(base) {
  const cands = isDir(base)
    ? [base + '/index.ts', base + '/index.tsx']
    : [base, base + '.ts', base + '.tsx', base + '/index.ts']
  for (const cand of cands) {
    if (existsSync(cand) && !isDir(cand)) return pathToFileURL(cand).href
  }
  return null
}
export function resolve(specifier, context, next) {
  if (specifier.startsWith('@/')) {
    const hit = tryFile(join(ROOT, specifier.slice(2)))
    if (hit) return next(hit, context)
  }
  if (specifier.startsWith('.') && context.parentURL?.startsWith('file:')) {
    const base = presolve(dirname(fileURLToPath(context.parentURL)), specifier)
    if (!existsSync(base) || isDir(base)) {
      const hit = tryFile(base)
      if (hit) return next(hit, context)
    }
  }
  return next(specifier, context)
}
`
register(`data:text/javascript,${encodeURIComponent(HOOK)}`)

type Ctx = {
  route: string
  items: Array<Record<string, unknown>>
  project_id?: number | null
  api_id?: number | null
}

const { createPinia, setActivePinia } = await import('pinia')
const { useAssistantStore, freezeAssistantContext, buildReplayFallbackContext } =
  await import('../src/stores/assistant.ts')
const { default: api } = await import('../src/api/client.ts')

let pass = 0
let fails = 0
async function check(label: string, fn: () => Promise<void> | void) {
  try {
    await fn()
    pass++
    console.log(`✓ ${label}`)
  } catch (e) {
    fails++
    console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`)
  }
}

function ctx(projectId: number | null, route = `/projects/${projectId}/workbench`,
            items: Array<Record<string, unknown>> = []): Ctx {
  return { route, items, project_id: projectId, api_id: null }
}

function axiosResponse(config: unknown, data: unknown) {
  return { data, status: 200, statusText: 'OK', headers: {}, config, request: {} }
}

/** fetch mock：只认 /stream，把请求体记进 streamBodies。 */
const streamBodies: Array<Record<string, any>> = []
globalThis.fetch = (async (input: any, init?: any) => {
  const url = String(input)
  if (url.endsWith('/stream')) {
    streamBodies.push(JSON.parse(String(init?.body ?? '{}')))
    return new Response(
      // error/conversation_id 必须显式给出：reply.error=null 才算成功；
      // 缺 conversation_id 会触发额外的会话列表刷新（无妨但没必要）。
      'event: done\ndata: {"answer":"ok","citations":[],"navigate":null,'
      + '"error":null,"notice":null,"conversation_id":9001,'
      + '"plan_targets":[],"plan_context_usage":{}}\n\n',
      { status: 200, headers: { 'content-type': 'text/event-stream' } },
    )
  }
  throw new Error(`unexpected fetch: ${url}`)
}) as typeof fetch

/** 建一个全新的 store（每个用例独立，避免会话 id 串味）。 */
function freshStore() {
  setActivePinia(createPinia())
  const store: any = useAssistantStore()
  // 跳过 bootstrap 的配置请求：非 null 即视为已解析。
  store.config = { source: 'personal', name: 't', model: 'm', configured: true }
  return store
}

async function sendAndCapture(
  store: any, text: string, opts?: Record<string, unknown>,
) {
  const before = streamBodies.length
  const pending = store.send(text, undefined, opts)
  return { pending, body: () => streamBodies[before] }
}

// ---------------------------------------------------------------------------
// 1. 隐式快照：建会话 await 窗口里切项目，请求体仍是发送时的项目
// ---------------------------------------------------------------------------
await check('1 隐式快照：await 窗口内切项目，context.project_id 不变', async () => {
  const store = freshStore()
  store.context = ctx(82, '/projects/82/workbench', [{ client_id: 'c1', kind: 'api', id: 524 }])
  let startedResolve: () => void = () => {}
  const started = new Promise<void>((r) => { startedResolve = r })
  const gateHold = new Promise<void>((r) => { (globalThis as any).__gateOpen = r })
  api.defaults.adapter = async (config: any) => {
    const url = String(config.url ?? '')
    const method = String(config.method ?? 'get').toLowerCase()
    if (url.includes('/conversations') && method === 'get') return axiosResponse(config, [])
    if (url.includes('/conversations') && method === 'post') {
      startedResolve()
      await gateHold
      return axiosResponse(config, { id: 9001, title: 't', updated_at: '' })
    }
    return axiosResponse(config, {})
  }
  const { pending, body } = await sendAndCapture(store, '打开审计')
  await started
  // 窗口内切到 75 —— 若实现重读 context.value，请求体会变成 75。
  store.context = ctx(75, '/projects/75/workbench', [{ client_id: 'c9', kind: 'api', id: 999 }])
  ;(globalThis as any).__gateOpen()
  assert.equal(await pending, true)
  const sent = body()
  assert.equal(sent.context.project_id, 82)
  assert.equal(sent.context.route, '/projects/82/workbench')
  assert.deepEqual(sent.context.items, [{ client_id: 'c1', kind: 'api', id: 524 }])
})

// ---------------------------------------------------------------------------
// 2. 显式 turnContext：调用方快照优先，且与调用方对象解耦（深拷贝）
// ---------------------------------------------------------------------------
await check('2 显式 turnContext 优先，且深拷贝隔离调用方后续修改', async () => {
  const store = freshStore()
  store.context = ctx(75)
  const supplied: any = ctx(74, '/projects/74/workbench', [{ client_id: 'c2', kind: 'page', key: 'workbench-home' }])
  const pending = store.send('打开审计', undefined, { turnContext: supplied })
  // 调用方在发送后改同一对象：快照必须已复制。
  supplied.project_id = 999
  supplied.route = '/projects/999'
  supplied.items.push({ client_id: 'c3', kind: 'api', id: 1 })
  store.context = ctx(75)
  assert.equal(await pending, true)
  const sent = streamBodies.at(-1)!
  assert.equal(sent.context.project_id, 74)
  assert.equal(sent.context.route, '/projects/74/workbench')
  assert.deepEqual(sent.context.items, [{ client_id: 'c2', kind: 'page', key: 'workbench-home' }])
})

// ---------------------------------------------------------------------------
// 3. 无切换 + 不传 turnContext：行为与旧版一致（等价于入口处快照）
// ---------------------------------------------------------------------------
await check('3 旧调用方行为不变：不传 turnContext 时用入口 context', async () => {
  const store = freshStore()
  store.context = ctx(70, '/projects/70/workbench')
  assert.equal(await store.send('打开审计'), true)
  const sent = streamBodies.at(-1)!
  assert.equal(sent.context.project_id, 70)
  assert.equal(sent.context.route, '/projects/70/workbench')
})

// ---------------------------------------------------------------------------
// 4. 无上下文页：null 快照保持 null（不被后续切项目污染）
// ---------------------------------------------------------------------------
await check('4 /projects 的 null 上下文在窗口内不被改成项目 id', async () => {
  const store = freshStore()
  store.context = { route: '/projects', items: [], project_id: null, api_id: null }
  let startedResolve: () => void = () => {}
  const started = new Promise<void>((r) => { startedResolve = r })
  const gateHold = new Promise<void>((r) => { (globalThis as any).__gateOpen4 = r })
  api.defaults.adapter = async (config: any) => {
    const url = String(config.url ?? '')
    const method = String(config.method ?? 'get').toLowerCase()
    if (url.includes('/conversations') && method === 'get') return axiosResponse(config, [])
    if (url.includes('/conversations') && method === 'post') {
      startedResolve()
      await gateHold
      return axiosResponse(config, { id: 9002, title: 't', updated_at: '' })
    }
    return axiosResponse(config, {})
  }
  const pending = store.send('打开审计')
  await started
  store.context = ctx(82)
  ;(globalThis as any).__gateOpen4()
  assert.equal(await pending, true)
  assert.equal(streamBodies.at(-1)!.context.project_id, null)
})

// ---------------------------------------------------------------------------
// 5. 快照点必须在**第一个 await 之前**（bootstrap 会话列表窗口内切项目）
// ---------------------------------------------------------------------------
await check('5 bootstrap 窗口内切项目：快照仍取发送入口的值', async () => {
  const store = freshStore()
  store.context = ctx(82)
  let startedResolve: () => void = () => {}
  const started = new Promise<void>((r) => { startedResolve = r })
  const gateHold = new Promise<void>((r) => { (globalThis as any).__gateOpen5 = r })
  api.defaults.adapter = async (config: any) => {
    const url = String(config.url ?? '')
    const method = String(config.method ?? 'get').toLowerCase()
    if (url.includes('/conversations') && method === 'get') {
      startedResolve()
      await gateHold
      return axiosResponse(config, [])
    }
    if (url.includes('/conversations') && method === 'post') {
      return axiosResponse(config, { id: 9003, title: 't', updated_at: '' })
    }
    return axiosResponse(config, {})
  }
  const pending = store.send('打开审计')
  await started
  store.context = ctx(75)
  ;(globalThis as any).__gateOpen5()
  assert.equal(await pending, true)
  assert.equal(streamBodies.at(-1)!.context.project_id, 82)
})

// ---------------------------------------------------------------------------
// 6. F1（审计 C）：快照深冻结——就地改写必须抛错，请求体保持入口值
// ---------------------------------------------------------------------------
await check('6 F1 冻结：改 project_id/route/items 抛错且请求体不变', async () => {
  const frozen = freezeAssistantContext(
    ctx(82, '/projects/82/workbench', [{ client_id: 'c1', kind: 'api', id: 524 }]),
  )!
  assert.equal(Object.isFrozen(frozen), true)
  assert.equal(Object.isFrozen(frozen.items), true)
  assert.equal(Object.isFrozen(frozen.items[0]), true)
  // ES module 严格模式：写冻结对象/数组/条目都抛 TypeError。
  assert.throws(() => { (frozen as any).project_id = 75 }, TypeError)
  assert.throws(() => { (frozen as any).route = '/projects/75/workbench' }, TypeError)
  assert.throws(() => { (frozen.items as any).push({ client_id: 'c9' }) }, TypeError)
  assert.throws(() => { (frozen.items[0] as any).id = 999 }, TypeError)

  const store = freshStore()
  store.context = ctx(75, '/projects/75/workbench')
  assert.equal(await store.send('打开审计', undefined, { turnContext: frozen }), true)
  const sent = streamBodies.at(-1)!
  assert.equal(sent.context.project_id, 82)
  assert.equal(sent.context.route, '/projects/82/workbench')
  assert.deepEqual(sent.context.items, [{ client_id: 'c1', kind: 'api', id: 524 }])
})

// ---------------------------------------------------------------------------
// 7. store 入口深拷贝：await 窗口内**就地**改 store.context 也不影响本轮
// ---------------------------------------------------------------------------
await check('7 store 快照深拷贝：await 窗口内就地改 context 不影响请求', async () => {
  const store = freshStore()
  store.context = ctx(82, '/projects/82/workbench',
                      [{ client_id: 'c1', kind: 'api', id: 524 }])
  let startedResolve: () => void = () => {}
  const started = new Promise<void>((r) => { startedResolve = r })
  const gateHold = new Promise<void>((r) => { (globalThis as any).__gateOpen7 = r })
  api.defaults.adapter = async (config: any) => {
    const url = String(config.url ?? '')
    const method = String(config.method ?? 'get').toLowerCase()
    if (url.includes('/conversations') && method === 'get') return axiosResponse(config, [])
    if (url.includes('/conversations') && method === 'post') {
      startedResolve()
      await gateHold
      return axiosResponse(config, { id: 9004, title: 't', updated_at: '' })
    }
    return axiosResponse(config, {})
  }
  const pending = store.send('打开审计')
  await started
  // 就地改写同一个对象（引用不变）：浅拷贝/不拷贝实现会在这里泄漏进请求体。
  store.context.project_id = 75
  store.context.route = '/projects/75/workbench'
  store.context.items.push({ client_id: 'c9', kind: 'api', id: 999 })
  ;(globalThis as any).__gateOpen7()
  assert.equal(await pending, true)
  const sent = streamBodies.at(-1)!
  assert.equal(sent.context.project_id, 82)
  assert.equal(sent.context.route, '/projects/82/workbench')
  assert.deepEqual(sent.context.items, [{ client_id: 'c1', kind: 'api', id: 524 }])
})

// ---------------------------------------------------------------------------
// 8. H1：递归深冻结——嵌套 plain object/array 也必须不可改；循环引用不挂死
// ---------------------------------------------------------------------------
await check('8 H1 递归冻结：嵌套对象/数组改写抛错，循环引用安全', async () => {
  const nested: any = freezeAssistantContext({
    route: '/projects/82/workbench',
    items: [{
      client_id: 'c1', kind: 'api', id: 524,
      meta: { deep: { value: 1 }, list: ['a', { b: 2 }] },
    }],
  } as any)
  assert.equal(Object.isFrozen(nested), true)
  assert.equal(Object.isFrozen(nested.items[0]), true)
  assert.equal(Object.isFrozen(nested.items[0].meta), true)
  assert.equal(Object.isFrozen(nested.items[0].meta.deep), true)
  assert.equal(Object.isFrozen(nested.items[0].meta.list), true)
  assert.equal(Object.isFrozen(nested.items[0].meta.list[1]), true)
  assert.throws(() => { nested.items[0].meta.deep.value = 2 }, TypeError)
  assert.throws(() => { nested.items[0].meta.list.push('x') }, TypeError)
  assert.throws(() => { nested.items[0].meta.list[1].b = 3 }, TypeError)

  // 循环引用：不能无限递归；副本自引用且被冻结。
  const cyclic: any = { name: 'root' }
  cyclic.self = cyclic
  const frozenCyclic: any = freezeAssistantContext({
    route: '', items: [cyclic],
  } as any)
  assert.equal(frozenCyclic.items[0].self, frozenCyclic.items[0])
  assert.throws(() => { frozenCyclic.items[0].self.name = 'x' }, TypeError)

  // 非 plain 对象（Date）不复制不冻结，原样透传。
  const when = new Date('2026-11-20T00:00:00Z')
  const withDate: any = freezeAssistantContext({
    route: '', items: [{ client_id: 'd', kind: 'api', id: 1, at: when }],
  } as any)
  assert.equal(withDate.items[0].at, when)
})

// ---------------------------------------------------------------------------
// 9. H7：旧授权卡兜底上下文——只用卡片 project_id，不读当前上下文
// ---------------------------------------------------------------------------
await check('9 H7 兜底上下文只用卡片 project_id，非法时才空', async () => {
  const fallback: any = buildReplayFallbackContext({ project_id: 82 })
  assert.deepEqual(fallback, {
    route: '', items: [], project_id: 82, api_id: null,
  })
  assert.equal(Object.isFrozen(fallback), true)
  assert.equal(Object.isFrozen(fallback.items), true)
  for (const bad of [undefined, null, 0, -1, 82.5, '82' as any]) {
    assert.equal(
      buildReplayFallbackContext({ project_id: bad as any }), null,
      `非法 project_id=${String(bad)} 必须返回 null（提示重发）`,
    )
  }
  // 兜底上下文可直接作为 turnContext 发送，请求体只带卡片项目。
  const store = freshStore()
  store.context = ctx(75, '/projects/75/workbench')
  assert.equal(
    await store.send('打开审计', undefined,
                     { turnContext: buildReplayFallbackContext({ project_id: 82 }) }),
    true,
  )
  const sent = streamBodies.at(-1)!
  assert.equal(sent.context.project_id, 82)
  assert.equal(sent.context.route, '')
})

console.log(`\n${pass} passed, ${fails} failed`)
process.exitCode = fails === 0 ? 0 : 1
