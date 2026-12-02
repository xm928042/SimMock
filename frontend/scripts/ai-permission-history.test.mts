/**
 * 权限历史恢复守卫（Task 8）。
 *
 * 钉两件事：
 *   1. `toChatItem` 是纯模块：不依赖 Pinia / Element Plus / @ 别名，Node 可直跑；
 *      从 `meta.permission_denied` 恢复时只接受四个白名单动作，脏值/去重由函数
 *      自己收敛，调用点不用再写第二份过滤。
 *   2. 三端构造点不漏字段：store / dock 里每一个 ChatItem 字面量与 onDone 都必须
 *      带 `permissionDenied: ... ?? []`，否则历史消息与新消息的提示卡形状不一致。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/ai-permission-history.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import {
  PERMISSION_ACTIONS,
  permissionActionsFrom,
  toChatItem,
} from '../src/utils/assistantChatItem.ts'
import { bodyOf, matchBrace, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string): void {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const pure = read('src/utils/assistantChatItem.ts')
const store = stripComments(read('src/stores/assistant.ts'))
const dock = stripComments(read('src/components/assistant/AiAssistantDock.vue'))

/** 从 marker 处定位紧跟的 `{ ... }` 对象正文（用于枚举 ChatItem 字面量）。 */
function objectAfter(src: string, marker: string): string {
  const at = src.indexOf(marker)
  if (at < 0) return ''
  const open = src.indexOf('{', at + marker.length - 1)
  if (open < 0) return ''
  const close = matchBrace(src, open)
  return close < 0 ? '' : src.slice(open + 1, close)
}

console.log('\n== 1) 白名单单一真源 ==')
yes(
  JSON.stringify([...PERMISSION_ACTIONS]) === JSON.stringify(
    ['create', 'update', 'delete', 'datasource_query'],
  ),
  'PERMISSION_ACTIONS 恰好四个动作（顺序固定）',
)
yes(
  PERMISSION_ACTIONS.every((a) => typeof a === 'string'),
  '动作值均为字符串',
)

console.log('\n== 2) 历史恢复只接受白名单值 ==')
const dirty = toChatItem({
  id: 7,
  role: 'assistant',
  content: 'denied',
  images: [],
  meta: {
    permission_denied: ['create', 'bogus', 'delete', 'create', 42, null, { x: 1 }],
  },
})
yes(
  JSON.stringify(dirty.permissionDenied) === JSON.stringify(['create', 'delete']),
  `脏值被丢弃且去重（实际 ${JSON.stringify(dirty.permissionDenied)}）`,
)
const missing = toChatItem({ id: 8, role: 'assistant', content: '', meta: null })
yes(
  Array.isArray(missing.permissionDenied) && missing.permissionDenied.length === 0,
  'meta 为 null 时 permissionDenied 回落空数组',
)
const notArray = toChatItem({
  id: 9,
  role: 'user',
  content: '',
  meta: { permission_denied: 'create' },
})
yes(notArray.permissionDenied.length === 0, '非数组脏值整体丢弃')
yes(
  JSON.stringify(permissionActionsFrom(['update', 'nope', 'update'])) === JSON.stringify(['update']),
  'permissionActionsFrom 过滤未知值并去重',
)
yes(permissionActionsFrom('create') === null, '非数组返回 null（由调用点 ?? [] 收敛）')
yes(Array.isArray(permissionActionsFrom([])), '空数组返回空数组而非 null')

console.log('\n== 3) store 只 re-export 同一纯函数 ==')
yes(/from\s+['"]@\/utils\/assistantChatItem['"]/.test(store), 'store 从纯模块导入')
yes(/export\s*\{[^}]*\btoChatItem\b[^}]*\}/.test(store), 'store re-export toChatItem')
yes(/export\s*\{[^}]*\bplanBadgesFromMeta\b[^}]*\}/.test(store), 'store re-export planBadgesFromMeta')
yes(!/function\s+toChatItem\s*\(/.test(store), 'store 不再保留第二份 toChatItem 实现')
yes(/\.map\(toChatItem\)/.test(store), 'store 继续调用同一纯函数')

console.log('\n== 4) 所有 ChatItem 构造点都带 permissionDenied ?? [] ==')
const constructionPoints: Array<[string, string]> = [
  ['store 用户消息', objectAfter(store, 'messages.value.push(')],
  ['store 助手回复', objectAfter(store, 'reactive<ChatItem>(')],
  ['dock 本地用户气泡', objectAfter(dock, 'const localUser: ChatItem = ')],
  // F2 修复后 pending 走 `reactive<ChatItem>({...})`；标记必须够长，
  // 否则会先命中 `const pendingImages`（扫描失配的假绿/假红都踩过）。
  ['dock 分析中气泡', objectAfter(dock, 'const pending = reactive<ChatItem>')],
  ['dock 任务摘要', objectAfter(dock, 'const localReply: ChatItem = ')],
  ['dock 缺实体提示', objectAfter(dock, 'store.messages.push({')],
]
for (const [label, body] of constructionPoints) {
  yes(body.length > 0, `${label}：能定位字面量（防扫描失配假绿）`)
  yes(/permissionDenied:/.test(body), `${label}：带 permissionDenied 字段`)
  yes(
    /permissionDenied:\s*permissionActionsFrom\([^)]*\)\s*\?\?\s*\[\]/.test(body),
    `${label}：用 permissionActionsFrom(...) ?? [] 收敛`,
  )
}
const toChatItemBody = bodyOf(pure, 'export function toChatItem(')
yes(toChatItemBody.length > 0, '纯模块 toChatItem 可定位')
yes(
  /permissionDenied:\s*permissionActionsFrom\(meta\.permission_denied\)\s*\?\?\s*\[\]/.test(
    toChatItemBody,
  ),
  'toChatItem 的 permissionDenied 走白名单函数 + ?? []',
)
yes(
  toChatItem({ id: 10, role: 'assistant', content: 'x', meta: {
    permission_denied: ['create'], permission_message: '步骤',
  } }).permissionMessage === '步骤',
  'toChatItem 从 meta.permission_message 恢复正文',
)
yes(
  toChatItem({ id: 11, role: 'assistant', content: 'x', meta: {
    permission_denied: ['create'], permission_message: 42,
  } }).permissionMessage === '',
  '脏 permission_message 回落空串',
)
const onDoneBody = bodyOf(store, 'onDone: (done) =>')
yes(onDoneBody.length > 0, 'onDone 可定位')
yes(
  /reply\.permissionDenied\s*=\s*permissionActionsFrom\(done\.permission_denied\)\s*\?\?\s*\[\]/.test(
    onDoneBody,
  ),
  'onDone 用 permissionActionsFrom(done.permission_denied) ?? []',
)

console.log('\n== 5) 三端类型契约 ==')
const api = read('src/api/aiAssistant.ts')
yes(/export\s*\{\s*PERMISSION_ACTIONS/.test(api) || /PERMISSION_ACTIONS/.test(api), 'api 导出 PERMISSION_ACTIONS')
yes(/PermissionAction/.test(api), 'api 导出 PermissionAction 类型')
yes(
  (api.match(/permission_denied\?: PermissionAction\[\]/g) ?? []).length === 2,
  'AssistantDone 与 AssistantMessage.meta 各有 permission_denied 字段',
)
const v2 = read('src/api/aiAssistantV2.ts')
yes(/permission_denied\?: PermissionAction\[\]/.test(v2), 'planV2Task 返回带 permission_denied')
yes(
  /generation\?: \{ capability: string; page_kind\?: string \| null \} \| null/.test(v2),
  'planV2Task 的 generation 签名正确',
)
yes(
  [...v2.matchAll(/generation\?:/g)].length === 1,
  `generation 只有一处类型声明（实际 ${[...v2.matchAll(/generation\?:/g)].length}）`,
)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.error('有断言失败')
  process.exit(1)
}
console.log('全部通过')
