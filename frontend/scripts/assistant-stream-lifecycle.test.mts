/**
 * Assistant stream lifecycle regression guard.
 *
 * A stopped request may finish after a replacement request has started. The old
 * request must only mutate its own message and must never clear the new request's
 * controller/sending state.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const store = readFileSync(`${root}src/stores/assistant.ts`, 'utf8')
const sendStart = store.search(/async function send\([\s\S]*?\): Promise<boolean> \{/)
const sendEnd = store.indexOf('/**\n   * 挂确认卡', sendStart)
assert.ok(sendStart >= 0 && sendEnd > sendStart, 'send() source range exists')
const send = store.slice(sendStart, sendEnd)

assert.match(send, /const requestController = new AbortController\(\)/,
  'each send owns a local AbortController')
assert.match(send, /controller = requestController/,
  'the active controller points at the current request')
assert.match(send, /signal: requestController\.signal/,
  'streamAssistant receives the local request signal')
assert.match(send, /if \(requestController\.signal\.aborted\) return/,
  'late delta/done/error callbacks are ignored after abort')
assert.match(send, /if \(controller === requestController\) \{\s*controller = null\s*sending\.value = false\s*\}/,
  'only the active request may clear global sending state')
assert.match(send, /return !requestController\.signal\.aborted && reply\.error === null/,
  'an aborted request reports failure so the input draft can be restored')
assert.doesNotMatch(send, /controller\?\.signal\.aborted/,
  'catch/finally never inspect a potentially replaced global controller')

// 首次打开面板后的 bootstrap / 首次发送竞态（2026-11-02 审计）：
// toggle 只 void openAssistant()，用户可能在 bootstrap 完成前就发送。
// send 必须等同一个 in-flight Promise 再取 conversation_id，否则本次按
// null 新建会话，bootstrap 随后载入最近会话并改 id，消息数组与 id 错配。
// ⚠️ 用带行边界的正则找**代码行**：注释里也写了 `await bootstrap()`，
// 直接用 indexOf 会把注释位置当成等待点（本轮实测栽过一次）。
const sendBootstrap = send.search(/^\s*await bootstrap\(\)\s*$/m)
const sendConversationId = send.search(/^\s*conversation_id: conversationId\.value,?$/m)
assert.ok(sendBootstrap >= 0, 'send() waits for bootstrap')
assert.ok(sendConversationId >= 0 && sendBootstrap < sendConversationId,
  'bootstrap wait precedes capturing conversation_id')
// stop() 只能 abort 已绑定的 controller。若 controller 在 await bootstrap()
// 之后才创建，等待窗口内的「停止/新会话/切会话」全是空操作，send 仍会继续。
const sendController = send.search(/^\s*controller = requestController\s*$/m)
assert.ok(sendController >= 0 && sendController < sendBootstrap,
  'request controller is bound before awaiting bootstrap (stop can cancel the wait)')
assert.match(send, /await bootstrap\(\)\s*\n\s*if \(requestController\.signal\.aborted\) return finishCancelled\(\)/,
  'send re-checks cancellation immediately after the bootstrap wait')
assert.match(send, /const pendingLoad = loadPromise/,
  'send waits for an in-flight conversation load before reading conversation_id')
assert.match(send, /loadingText:\s*i18n\.global\.t\('aiAssistant\.thinking'\)/,
  'SSE reply 初始进入加载态')
assert.match(send, /onDelta: \(chunk\) => \{[\s\S]{0,300}reply\.loadingText = null/,
  '首个增量到达后退出加载态')
assert.match(
  send,
  /onDelta: \(chunk\) => \{[\s\S]{0,300}if \(chunk\.trim\(\)\)\s*reply\.loadingText = null/,
  '空/空白增量不得清掉加载胶囊（首个正文到达才退出）',
)
assert.match(send, /finally \{[\s\S]{0,600}reply\.loadingText = null/,
  'finally 兜底清空加载态')
assert.match(store, /let loadPromise: Promise<void> \| null = null/,
  'the in-flight conversation load is tracked')
// newChat 必须同时置空 loadPromise：只 ++loadSeq 的话，新会话第一条发送会
// 去等一个已作废的加载，加载失败就误拒发送（2026-11-03 三审实测）。
const newChatStart = store.search(/function newChat\(\): void \{/)
const newChatEnd = store.indexOf('\n  }', newChatStart)
const newChat = store.slice(newChatStart, newChatEnd)
assert.ok(newChatStart >= 0 && newChatEnd > newChatStart, 'newChat() source range exists')
assert.match(newChat, /loadPromise = null/, 'newChat clears the stale in-flight load')

// 2026-11-06：会话必须在长请求（/v2/plan、/stream）开始前就建立并进入
// 历史列表。否则「分析中」窗口里点新开会话，服务端已按请求建好会话并
// 落库用户消息，前端却只在请求完成时刷新列表 —— 用户看到的是新会话 +
// 搜不到刚发的内容。Playwright 实测：延迟 /v2/plan 响应 12s，期间点
// 「新开会话」，历史浮层搜不到标题；DB 里该会话与 assistant 消息都在。
const ensureStart = store.search(/async function ensureConversation\(/)
assert.ok(ensureStart >= 0, 'store exposes ensureConversation for pre-creating history entries')
const ensureEnd = store.indexOf('\n  async function ensureConfig(', ensureStart)
assert.ok(ensureEnd > ensureStart, 'ensureConversation() source range exists')
const ensure = store.slice(ensureStart, ensureEnd)
assert.match(ensure, /createAssistantConversation\(/,
  'ensureConversation calls the existing POST /conversations API')
assert.match(ensure, /conversations\.value = \[created, \.\.\.conversations\.value\]/,
  'the created conversation is prepended to the history list immediately')
assert.match(ensure, /epoch === ensureEpoch && conversationId\.value === null/,
  'a late create cannot hijack a conversation the user already switched to')
assert.match(ensure, /const pendingLoad = loadPromise[\s\S]{0,200}await pendingLoad/,
  'ensureConversation waits for an in-flight conversation load before deciding')
assert.doesNotMatch(ensure, /conversationRefreshSeq\+\+/,
  'creating a conversation does not invalidate unrelated list requests (search/rename)')
assert.match(ensure, /locallyCreated\.set\(created\.id, \{ row: created, seq: conversationRefreshSeq \}\)/,
  'the created row is registered for stale-list fallback instead')
assert.match(ensure, /^      await bootstrap\(\)$/m,
  'ensureConversation waits for the first-open list refresh before creating')
assert.match(ensure, /if \(conversationId\.value !== null && loadPromise === null\) \{/,
  'early reuse is only allowed when no conversation load is in flight')
assert.match(ensure, /if \(epoch === ensureEpoch && conversationId\.value !== null\)/,
  'after waiting, reuse is only allowed if the user did not switch away')
assert.match(newChat, /ensureEpoch\+\+[\s\S]{0,120}ensurePromise = null/,
  'newChat invalidates the in-flight ensure promise')
const selectStart = store.search(/async function selectConversation\(/)
const selectEnd = store.indexOf('\n  }', selectStart)
assert.ok(selectStart >= 0 && selectEnd > selectStart, 'selectConversation() source range exists')
const select = store.slice(selectStart, selectEnd)
assert.match(select, /ensureEpoch\+\+[\s\S]{0,120}ensurePromise = null/,
  'selectConversation invalidates the in-flight ensure promise too')
const refreshStart = store.search(/async function refreshConversations\(/)
const refreshEnd = store.indexOf('\n  /**', refreshStart)
assert.ok(refreshStart >= 0 && refreshEnd > refreshStart, 'refreshConversations() source range exists')
const refresh = store.slice(refreshStart, refreshEnd)
assert.match(refresh, /const seq = \+\+conversationRefreshSeq[\s\S]{0,240}if \(seq !== conversationRefreshSeq\) return/,
  'a stale conversation-list response cannot overwrite newer results')
assert.match(refresh, /if \(query\.trim\(\)\) \{[\s\S]{0,80}conversations\.value = rows/,
  'search results stay authoritative for their own query')
assert.match(refresh, /seq <= entry\.seq[\s\S]{0,120}missing\.push/,
  'only requests older than the create may fall back to the locally created row')

const sendEnsure = send.search(/await ensureConversation\(/)
const sendStream = send.search(/await streamAssistant\(/)
assert.ok(sendEnsure >= 0 && sendEnsure < sendStream,
  'send establishes the conversation before opening the stream')
assert.match(send, /await ensureConversation\([\s\S]{0,400}if \(requestController\.signal\.aborted[\s\S]{0,80}conversationId\.value !== ensuredId/,
  'send checks cancellation and conversation identity after creating the conversation')

const dockSource = readFileSync(`${root}src/components/assistant/AiAssistantDock.vue`, 'utf8')
const dockEnsure = dockSource.search(/await store\.ensureConversation\(/)
const dockPlan = dockSource.search(/await planV2Task\(/)
assert.ok(dockEnsure >= 0 && dockEnsure < dockPlan,
  'dock pre-creates the conversation before /v2/plan (plan can take seconds)')
assert.match(dockSource, /conversation_id: planConversationId/,
  'the plan request uses the pre-created conversation id')
assert.match(dockSource, /const planConversationId = await store\.ensureConversation\(/,
  'the pre-created id is captured locally, not re-read after the await')
const dockPush = dockSource.search(/if \(seq === planSeq\) store\.messages\.push\(localUser, pending\)/)
assert.ok(dockPush >= 0 && dockPush > dockEnsure,
  'optimistic bubbles are pushed after ensure (load replaced messages would wipe them)')
assert.match(
  dockSource,
  /if \(result\.task == null && !result\.boundary && !draft\.value\) draft\.value = text/,
  'a 0-step (non-boundary) plan finishing after the user switched away restores the draft',
)
assert.match(dockSource, /if \(!draft\.value\) draft\.value = text\s*\n\s*if \(seq !== planSeq\) return/,
  'a failed plan restores the draft even after the user switched away')

const bootStart = store.search(/async function bootstrap\(\)/)
const bootEnd = store.indexOf('\n  /** 打开面板', bootStart)
assert.ok(bootStart >= 0 && bootEnd > bootStart, 'bootstrap() source range exists')
const boot = store.slice(bootStart, bootEnd)
// 判序必须是「在途 Promise → 已完成」，不能反过来：bootstrapped 在加载
// 开始时就置 true 防重入，若先判它，并发的第二个调用方（首开即发送）拿到
// 的是 undefined，equal 没等列表落地。2026-11-06 Playwright 实测：
// bootstrap enter true true → ensure await 立即 done，列表晚到后被作废。
const bootInFlight = boot.search(/if \(bootstrapPromise\) return bootstrapPromise/)
const bootDone = boot.search(/if \(bootstrapped\) return\b/)
assert.ok(bootInFlight >= 0 && bootDone > bootInFlight,
  'bootstrap reuses the in-flight promise before short-circuiting on bootstrapped')
assert.match(boot, /bootstrapPromise = \(async/,
  'the shared promise is stored while in flight')
// spec §5.1（2026-11-04）：首开=新会话欢迎态，bootstrap 不再自动载最近
// 会话（连 conversationTouched 判据一起删除——没有自动载入就没有「覆盖
// 用户已选会话」的竞态）。守卫改为钉「自动载入确实不存在」。
assert.ok(!/const latest = conversations\.value\[0\]/.test(boot),
  'bootstrap does not auto-load the latest conversation at all (spec §5.1)')

// 加载失败/竞态不得留下「id 指向新会话、messages 还是旧会话」。
const loadStart = store.search(/function loadConversation\(id: number\)/)
const loadEnd = store.indexOf('\n  async function bootstrap', loadStart)
assert.ok(loadStart >= 0 && loadEnd > loadStart, 'loadConversation() source range exists')
const load = store.slice(loadStart, loadEnd)
assert.match(load, /const seq = \+\+loadSeq/, 'concurrent loads are sequenced')
assert.ok(load.indexOf('await fetchAssistantMessages(id)') >= 0
  && load.indexOf('await fetchAssistantMessages(id)') < load.indexOf('conversationId.value = id'),
  'conversationId is assigned only after messages load successfully')

console.log('Assistant stream lifecycle regression guard: 47 assertions passed')
