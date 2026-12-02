/**
 * 消息生命周期守卫（Task B1-03）。
 *
 * 钉四件事（都是**生产路径**的形状，不是为测试另写实现）：
 *   1. runner 的动作卡落库不再传 `answer=""`，统一走 `persist_action_card`，
 *      正文由 `action_card_answer` 生成（目标名可核对）。
 *   2. 会话服务提供 `message_kind`（text/action_card/tombstone）、
 *      `tombstone_message`、`resume_message`；墓碑保留原 meta（task_id 不丢）。
 *   3. store 的消息项带 kind/tombstoneStatus；历史恢复按服务端 kind 投影；
 *      `resumeMessage` 只调 resume 端点、**不得**在函数体内调用 send/stream。
 *   4. AssistantMessage 按 kind 渲染墓碑（取消/完成终态文案走 i18n），
 *      ActionCard 的授权卡与已执行态展示目标名。
 *
 * 判据先剥注释再匹配：注释里写“不得调用 send”不能当成实现。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) {
    pass += 1
    console.log(`✓ ${label}`)
  } else {
    fails += 1
    console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`)
  }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

/** 去掉块注释 / 行注释 / HTML 注释，避免注释冒充实现（既有守卫同口径）。 */
function stripComments(src: string): string {
  return src
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/)/.test(line))
    .join('\n')
}

/** 取一个 JS/TS 函数体（按花括号配平）；找不到返回空串。 */
function functionBody(src: string, name: string): string {
  const idx = src.indexOf(name)
  if (idx < 0) return ''
  const start = src.indexOf('{', idx)
  if (start < 0) return ''
  let depth = 0
  for (let i = start; i < src.length; i += 1) {
    if (src[i] === '{') depth += 1
    else if (src[i] === '}') {
      depth -= 1
      if (depth === 0) return src.slice(start + 1, i)
    }
  }
  return ''
}

/** Python 函数体按**缩进**取；不能用花括号配平（Python 没有花括号）。 */
function pythonFunctionBody(src: string, name: string): string {
  const lines = src.split('\n')
  const start = lines.findIndex((line) =>
    line.trimStart().startsWith(`async def ${name}(`)
    || line.trimStart().startsWith(`def ${name}(`))
  if (start < 0) return ''
  const indent = (lines[start].match(/^\s*/)?.[0].length ?? 0)
  // def 头可能跨行（参数一行一个）；先跳过签名，找到配平后以 `:` 结尾的行。
  let headerEnd = start
  let depth = 0
  for (let i = start; i < lines.length; i += 1) {
    for (const ch of lines[i]) {
      if (ch === '(') depth += 1
      else if (ch === ')') depth -= 1
    }
    if (depth <= 0 && lines[i].trimEnd().endsWith(':')) { headerEnd = i; break }
  }
  const body: string[] = []
  for (let i = headerEnd + 1; i < lines.length; i += 1) {
    const line = lines[i]
    if (!line.trim()) continue
    const current = line.match(/^\s*/)?.[0].length ?? 0
    if (current <= indent) break
    body.push(line)
  }
  return body.join('\n')
}

const runner = stripComments(read('../backend/app/services/ai_assistant/runner.py'))
const conversations = stripComments(read('../backend/app/services/ai_assistant/conversations.py'))
const store = stripComments(read('src/stores/assistant.ts'))
const messageVue = stripComments(read('src/components/assistant/AssistantMessage.vue'))
const actionCardVue = stripComments(read('src/components/assistant/ActionCard.vue'))

console.log('\n== 1. runner：动作卡正文非空且含目标名 ==')
yes(/^def action_card_answer\(/m.test(runner),
  '存在 action_card_answer(action, locale) 文案生成器')
yes(/^async def persist_action_card\(/m.test(runner),
  '存在 persist_action_card（动作卡唯一落库入口）')
const cardPersistCalls = runner.match(/await persist_action_card\(/g) ?? []
yes(cardPersistCalls.length >= 2,
  `两处动作卡落库都走 persist_action_card（实际 ${cardPersistCalls.length} 处）`)
yes(!/_persist\([^\n]*answer="",[^\n]*meta=\{"action"/.test(runner),
  'runner 中不存在 answer=""/meta={"action"} 的空正文落库')
yes(/name\s*=\s*_action_target_name\(action\)/.test(runner)
  && /return template\.format\(name=name\)/.test(runner),
  '文案从动作载荷取目标名并格式化（空名也有兜底文案）')

console.log('\n== 2. 会话服务：kind / 墓碑 / resume ==')
yes(/MESSAGE_KINDS\s*=\s*\(\s*"text",\s*"action_card",\s*"tombstone"/.test(conversations),
  '消息 kind 枚举为 text/action_card/tombstone')
yes(/^def message_kind\(/m.test(conversations),
  '存在 message_kind(meta) 派生函数')
yes(/"kind":\s*message_kind\(/.test(conversations),
  'list_messages 返回 kind 字段')
yes(/^async def tombstone_message\(/m.test(conversations),
  '存在 tombstone_message')
yes(/^async def resume_message\(/m.test(conversations),
  '存在 resume_message')
const tombstoneBody = pythonFunctionBody(conversations, 'tombstone_message')
yes(/tombstone_status/.test(tombstoneBody),
  '墓碑写入 tombstone_status 终态')
yes(/dict\(\s*(row\.)?meta\s*\)|meta\.copy\(\)|\*\*meta/.test(tombstoneBody),
  '墓碑合并原 meta（task_id 等字段不丢）')
yes(!/pop\(\s*["']workflow_task_id/.test(tombstoneBody),
  '墓碑不得移除 workflow_task_id')
const resumeBody = pythonFunctionBody(conversations, 'resume_message')
yes(/message_id/.test(resumeBody) && /status/.test(resumeBody),
  'resume_message 返回 status/message_id')
yes(!/AIMessage\(/.test(resumeBody),
  'resume_message 不得新建消息（跨引擎重发在这里就会被抓住）')

console.log('\n== 3. store：kind 投影与 resume 响应 ==')
yes(/kind\?:\s*'text'\s*\|\s*'action_card'\s*\|\s*'tombstone'/.test(store),
  'ChatItem 声明 kind 三态')
yes(/tombstoneStatus\?:\s*'cancelled'\s*\|\s*'completed'\s*\|\s*null/.test(store),
  'ChatItem 声明墓碑终态')
yes(/function messageLifecycleOf\(/.test(store),
  '存在服务端消息 → kind 的投影函数')
yes(/new Map\(rows\.map\(\(m\) => \[m\.id, messageLifecycleOf\(m\)\]\)\)/.test(store)
  && /Object\.assign\(item, lifecycle\)/.test(store),
  'loadConversation 投影时按消息 id 叠加 kind（历史恢复不会退回空气泡）')
const resumeStoreBody = functionBody(store, 'async function resumeMessage')
yes(/\/messages\/\$\{item\.id\}\/resume/.test(resumeStoreBody),
  'resumeMessage 调 resume 端点')
yes(/data\.message_id/.test(resumeStoreBody),
  'resumeMessage 校验服务端返回的 message_id')
yes(!/\bsend\s*\(/.test(resumeStoreBody) && !/streamAssistant\s*\(/.test(resumeStoreBody),
  'resumeMessage 函数体内不得调用 send/streamAssistant（禁止跨引擎重发）')
const tombstoneStoreBody = functionBody(store, 'async function tombstoneMessage')
yes(/status/.test(tombstoneStoreBody) && /messages\/\$\{item\.id\}/.test(tombstoneStoreBody),
  'tombstoneMessage 把终态写回服务端')

console.log('\n== 4. 渲染：墓碑与目标名 ==')
yes(/const tombstoneStatus = computed[<(]/.test(messageVue),
  'AssistantMessage 有 tombstoneStatus 派生')
yes(/watch\(\s*\(\)\s*=>\s*props\.message\.action/.test(messageVue),
  '监听 action 被摘除（dock 现有取消路径）')
yes(/ai-tombstone/.test(messageVue),
  '模板渲染墓碑行')
yes(/t\('aiAssistant\.v2Status\.cancelled'\)/.test(messageVue),
  '取消终态用既有 i18n 键')
yes(/t\('aiAssistant\.v2Status\.completed'\)/.test(messageVue),
  '完成终态用既有 i18n 键')
yes(/const targetLabel = computed\(/.test(actionCardVue),
  'ActionCard 有 targetLabel')
const grantBlock = actionCardVue.slice(
  actionCardVue.indexOf("card.kind === 'grant'"),
  actionCardVue.indexOf("card.kind === 'diff'"),
)
yes(/targetLabel/.test(grantBlock),
  '授权卡展示目标名（验收 66）')
const appliedBlock = actionCardVue.slice(actionCardVue.indexOf("card.kind === 'applied'"))
yes(/targetLabel/.test(appliedBlock),
  '已执行态展示目标名（完成态不是只有一句“已执行”）')

console.log(`\n${pass} passed, ${fails} failed`)
if (fails > 0) process.exit(1)
