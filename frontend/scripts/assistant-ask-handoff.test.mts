/**
 * 日志详情「问 AI」一次性槽位的接线守卫。
 *
 * 缺陷实拍：旧实现只写 `sessionStorage['simmock:ai-ask']`，面板壳重构后
 * 消费链丢失（写入方在、读方没有），提示「已带入诊断上下文」，打开助手
 * 输入框却是空的；未命中接口的日志按钮还被禁用——恰恰是这类最需要排障。
 *
 * 三类判据：
 *   1. 纯函数真实行为：解析 / 一次性消费 / 坏数据清理 / 3900 字预算；
 *   2. 日志抽屉真实模板：未命中日志不再禁用、点击直接打开助手、问题带日志 id；
 *   3. 面板/Store 接线：打开时消费草稿，已打开时靠 askRequestSeq 触发。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-ask-handoff.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parse } from '@vue/compiler-sfc'
import {
  ASK_AI_DRAFT_LIMIT,
  ASK_AI_STORAGE_KEY,
  buildAskAiDraft,
  consumeAskAiDraft,
  consumeAskAiSlot,
  mergeAskAiDraft,
  readAskAiSlot,
  type AskAiStorage,
} from '../src/utils/askAiHandoff.ts'
import { mayBeCallLogQuery } from '../src/utils/assistantIntents.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

let pass = 0
let fails = 0
function check(label: string, fn: () => void) {
  try {
    fn()
    pass += 1
    console.log(`✓ ${label}`)
  } catch (e) {
    fails += 1
    console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`)
  }
}

class FakeStorage implements AskAiStorage {
  store = new Map<string, string>()
  removed: string[] = []
  getItem(key: string): string | null {
    return this.store.get(key) ?? null
  }
  removeItem(key: string): void {
    this.removed.push(key)
    this.store.delete(key)
  }
  set(key: string, value: string): void {
    this.store.set(key, value)
  }
}

/** 剥 JS 注释供否定断言用（解释性注释里的词不算违规）。 */
function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^[ \t]*\/\/.*$/gm, '')
}

/** 从 `function name(` 起按花括号配对取整段函数。 */
function extractFunction(src: string, name: string): string {
  const marker = `function ${name}(`
  const start = src.indexOf(marker)
  if (start < 0) return ''
  const brace = src.indexOf('{', start)
  if (brace < 0) return ''
  let depth = 0
  for (let i = brace; i < src.length; i += 1) {
    const ch = src[i]
    if (ch === '{') depth += 1
    else if (ch === '}') {
      depth -= 1
      if (depth === 0) return src.slice(start, i + 1)
    }
  }
  return ''
}

// ============================================================================
// 1. 纯函数行为
// ============================================================================
check('1.1 有效槽位只解析问题，旧 context 一律忽略', () => {
  const ss = new FakeStorage()
  ss.set(ASK_AI_STORAGE_KEY, JSON.stringify({ question: '  为什么失败？ ', context: '旧版请求原文' }))
  assert.deepEqual(readAskAiSlot(ss), { question: '为什么失败？' })
  assert.equal(ss.store.has(ASK_AI_STORAGE_KEY), true, 'read 不得删除')
})

check('1.2 consume 读取后删除（一次性）', () => {
  const ss = new FakeStorage()
  ss.set(ASK_AI_STORAGE_KEY, JSON.stringify({ question: 'q' }))
  assert.equal(consumeAskAiDraft(ss), 'q')
  assert.equal(ss.store.has(ASK_AI_STORAGE_KEY), false)
  assert.equal(consumeAskAiDraft(ss), null)
})

check('1.3 坏 JSON / 空问题也删除，不反复重试脏值', () => {
  const bad = new FakeStorage()
  bad.set(ASK_AI_STORAGE_KEY, '{oops')
  assert.equal(consumeAskAiSlot(bad), null)
  assert.equal(bad.store.has(ASK_AI_STORAGE_KEY), false)

  const empty = new FakeStorage()
  empty.set(ASK_AI_STORAGE_KEY, JSON.stringify({ question: '   ', context: 'x' }))
  assert.equal(consumeAskAiSlot(empty), null)
  assert.equal(empty.store.has(ASK_AI_STORAGE_KEY), false)
})

check('1.4 存储抛异常时静默返回 null（隐私模式）', () => {
  const broken: AskAiStorage = {
    getItem() { throw new Error('denied') },
    removeItem() { throw new Error('denied') },
  }
  assert.equal(readAskAiSlot(broken), null)
  assert.equal(consumeAskAiDraft(broken), null)
})

check('1.5 超长问题按 3900 预算截断', () => {
  const draft = buildAskAiDraft({ question: 'Q'.repeat(5000) })
  assert.equal(draft.length, ASK_AI_DRAFT_LIMIT)
  assert.equal(draft, 'Q'.repeat(ASK_AI_DRAFT_LIMIT))
})

check('1.6 空问题返回空草稿', () => {
  assert.equal(buildAskAiDraft({ question: 'hello' }), 'hello')
  assert.equal(buildAskAiDraft({ question: '  ' }), '')
})

check('1.7 自定义预算同样生效', () => {
  assert.equal(buildAskAiDraft({ question: 'Q'.repeat(50) }, 20), 'Q'.repeat(20))
})

check('1.8 旧槽位 context 不进入草稿（刷新后不重新送请求原文）', () => {
  const ss = new FakeStorage()
  ss.set(
    ASK_AI_STORAGE_KEY,
    JSON.stringify({
      question: '日志 ID：123 为什么失败',
      context: '请求头：{"authorization":"Bearer secret"}\n请求体：{"password":"x"}',
    }),
  )
  const draft = consumeAskAiDraft(ss)
  assert.equal(draft, '日志 ID：123 为什么失败')
  assert.equal(draft.includes('secret'), false)
  assert.equal(draft.includes('password'), false)
})

check('1.9 merge 保留已有草稿并追加转交问题', () => {
  assert.equal(mergeAskAiDraft('我正在写', '日志 ID：9'), '我正在写\n\n日志 ID：9')
  assert.equal(mergeAskAiDraft('', '日志 ID：9'), '日志 ID：9')
  assert.equal(mergeAskAiDraft('只有我', ''), '只有我')
})

check('1.10 merge 超预算时整体截断（不撞后端 4000 上限）', () => {
  const merged = mergeAskAiDraft('C'.repeat(3000), 'H'.repeat(3000))
  assert.equal(merged.length, ASK_AI_DRAFT_LIMIT)
  assert.equal(merged.startsWith('C'.repeat(3000) + '\n\n'), true)
  assert.equal(merged.includes('H'), true)
  const full = mergeAskAiDraft('C'.repeat(5000), 'H')
  assert.equal(full.length, ASK_AI_DRAFT_LIMIT)
})

// ============================================================================
// 2. 日志抽屉真实模板 / 脚本
// ============================================================================
const drawerSrc = read('src/components/workbench/LogDetailDrawer.vue')
const drawerSfc = parse(drawerSrc, { filename: 'LogDetailDrawer.vue' })
check('2.1 LogDetailDrawer SFC 解析无错误', () => {
  assert.equal(drawerSfc.errors.length, 0)
})
const drawerTemplate = drawerSfc.descriptor.template?.content ?? ''
const drawerScript = stripComments(drawerSfc.descriptor.scriptSetup?.content ?? '')
check('2.2 取到模板与 script setup', () => {
  assert.ok(drawerTemplate.length > 1000)
  assert.ok(drawerScript.length > 1000)
})

check('2.3 未命中接口的日志不再禁用「问 AI」', () => {
  const start = drawerTemplate.indexOf("t('logs.askAiTip')")
  assert.ok(start > 0, '应存在问 AI 工具提示')
  const block = drawerTemplate.slice(start, drawerTemplate.indexOf('</el-tooltip>', start))
  assert.equal(block.includes(':disabled'), false, '问 AI 不得按 api_id 禁用')
  assert.match(block, /@click="onAskAi"/)
})

check('2.4 点击后直接打开助手，不再只跳模板页', () => {
  const block = extractFunction(drawerScript, 'onAskAi')
  assert.ok(block.length > 100)
  assert.match(block, /assistant\.openAssistant\(/)
  assert.equal(block.includes('router.push'), false, '等待用户手动打开=断链')
  assert.match(block, /sessionStorage\.setItem\(ASK_AI_STORAGE_KEY/)
})

check('2.5 问题里带日志 id（后端据此精确诊断）且不再要求 api_id', () => {
  const block = extractFunction(drawerScript, 'onAskAi')
  assert.match(block, /t\('logs\.aiPromptId', \{ id: d\.id \}\)/)
  assert.equal(block.includes('if (!d?.api_id'), false)
})

check('2.6 带上下文问 AI 的入口已接线到 store', () => {
  assert.match(drawerScript, /useAssistantStore/)
  assert.match(drawerScript, /const assistant = useAssistantStore\(\)/)
})

check('2.7 不把请求/响应原文拼进用户消息（防提示注入）', () => {
  const block = extractFunction(drawerScript, 'onAskAi')
  for (const banned of [
    'request_headers', 'request_body', 'request_query',
    'response_body', 'JSON.stringify({ question, context })',
  ]) {
    assert.equal(block.includes(banned), false, `onAskAi 不得拼接 ${banned}`)
  }
  assert.equal(block.includes('context'), false, '槽位只写 question')
  assert.equal(block.includes('example_name'), true, '只用于判断命中/未命中，不传名称')
})

// ============================================================================
// 3. 面板消费 + Store 触发序号
// ============================================================================
const dockSrc = read('src/components/assistant/AiAssistantDock.vue')
const dockScript = stripComments(
  parse(dockSrc, { filename: 'AiAssistantDock.vue' }).descriptor.scriptSetup?.content ?? '',
)
check('3.1 面板在打开 watcher 里消费草稿并按预算合并', () => {
  assert.match(dockScript, /consumeAskAiDraft/)
  assert.match(dockScript, /\[store\.open, store\.askRequestSeq\] as const/)
  assert.match(dockScript, /const handoff = consumeAskAiDraft\(\)/)
  assert.match(dockScript, /mergeAskAiDraft\(draft\.value, handoff\)/)
})

check('3.3 无模型配置时日志问题仍可发送（否则后端事实回答不可达）', () => {
  const start = dockScript.indexOf('const canSend = computed(')
  assert.ok(start > 0, '应存在 canSend')
  const block = dockScript.slice(start, dockScript.indexOf('})', start))
  assert.match(block, /mayBeCallLogQuery\(text\)/)
})

check('3.4 前端放行判据覆盖日志/异常/状态码问法', () => {
  for (const text of [
    '帮我排查接口调用异常', '那最近有异常的调用记录吗', '最近哪个项目调用接口数量最多',
    '过去半小时 5xx', '最近有慢请求吗', '日志 ID：123 为什么失败',
    'any failed requests recently',
    // 与后端 looks_like_call_log_query 同口径的变体（审计二轮 P1-1）：
    '帮我排查接口异常', '接口报错怎么办', '哪个接口最慢',
    'Help me troubleshoot an API failure',
    'Please troubleshoot this request',
    'My mock request returned 200; it matched a response template. Log ID: 123.',
  ]) {
    assert.equal(mayBeCallLogQuery(text), true, `应放行：${text}`)
  }
  for (const text of ['打开审计', '你能做什么', '我有哪些项目']) {
    assert.equal(mayBeCallLogQuery(text), false, `不应放行：${text}`)
  }
})

const storeSrc = stripComments(read('src/stores/assistant.ts'))
check('3.2 openAssistant 递增 askRequestSeq（已打开也能触发消费）', () => {
  const block = extractFunction(storeSrc, 'openAssistant')
  assert.match(block, /askRequestSeq\.value \+= 1/)
  assert.match(storeSrc, /askRequestSeq,/)
})

// ============================================================================
// 4. 文案中英双侧
// ============================================================================
const zhLogs = read('src/locales/zh-CN/logs.ts')
const enLogs = read('src/locales/en/logs.ts')
check('4.1 日志 id 文案中英都有（缺键会把 key 显示给用户）', () => {
  assert.match(zhLogs, /aiPromptId: '日志 ID：\{id\}。'/)
  assert.match(enLogs, /aiPromptId: 'Log ID: \{id\}\.'/)
})
check('4.2 未命中接口的提示不再说「无法提问」', () => {
  assert.doesNotMatch(zhLogs, /askAiTipDisabled: '未命中任何接口/)
  assert.doesNotMatch(enLogs, /askAiTipDisabled: 'No API matched/)
})
check('4.3 问 AI 提示不再声称会自动带上请求与响应原文', () => {
  assert.doesNotMatch(zhLogs, /askAiTip: '.*请求\+响应/)
  assert.doesNotMatch(enLogs, /askAiTip: '.*request \+ response/i)
  assert.match(zhLogs, /askAiTip: '.*日志 ID/)
  assert.match(enLogs, /askAiTip: '.*log ID/i)
})

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
