/**
 * 生成降级说明（notice）的渲染与透传守卫（审计 I-5）。
 *
 * 修之前：C4/C5/C8 生成失败一律静默回落手册——用户看到一段「答非所问」
 * 的文档，完全不知道生成失败过。notice 就是补上这句说明的通道，它有
 * 三个环节，任一断掉都等于没修：
 *   1. 后端 done 帧带 notice → 前端类型里有这个字段；
 *   2. store 把 done.notice 挂到当前回复上（且刷新历史时能从 meta 还原）；
 *   3. 消息气泡真的把它渲染出来。
 *
 * 这里对第 3 点做**渲染层**断言（编译 SFC 模板），不是源码文本匹配——
 * `v-if="false"` 那种假绿只有编译产物才看得出来。
 *
 * 变异锚点（必须各自变红）：
 *   - 把 notice 的 v-if 改成 `false` → 第 4 条红；
 *   - 把 notice 段挪到 error 的 v-else 子树里 → 第 5 条红；
 *   - 删掉 store 里 `reply.notice = done.notice ?? null` → 第 7 条红。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { compileTemplate, parse } from '@vue/compiler-sfc'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

// ---------------------------------------------------------------------------
// 1. 渲染层：消息气泡必须真的显示 notice
// ---------------------------------------------------------------------------
const bubbleSrc = read('src/components/assistant/AssistantMessage.vue')
const { descriptor, errors: parseErrors } = parse(bubbleSrc, {
  filename: 'AssistantMessage.vue',
})
yes(parseErrors.length === 0, `AssistantMessage 解析无错误（${parseErrors.length} 条）`)

const compiled = descriptor.template
  ? compileTemplate({
      source: descriptor.template.content,
      filename: 'AssistantMessage.vue',
      id: 'assistant-notice-guard',
    })
  : { code: '', errors: [{ message: '缺 template' }] }
yes((compiled.errors ?? []).length === 0,
  `模板编译无错误（${(compiled.errors ?? []).length} 条）`)

const render = compiled.code
yes(render.includes('message.notice'), '编译产物里出现 message.notice（删掉该段 UI 必须红）')

// AST 断言：notice 那个元素的 v-if 必须由 message.notice 驱动，且祖先链
// 不能被 message.error 的 v-if/v-else 拦住（否则「降级但仍有答案」的场景
// 恰好不渲染——error 为 null 时整棵子树被跳过）。
type AnyNode = {
  type: number
  tag?: string
  props?: any[]
  children?: AnyNode[]
  branches?: AnyNode[]
}
const ast = descriptor.template?.ast as AnyNode | undefined
const noticeChains: string[][] = []
function walk(node: AnyNode, chain: string[]) {
  const vifs: string[] = []
  for (const p of node.props ?? []) {
    if (p.type === 7 /* DIRECTIVE */ && (p.name === 'if' || p.name === 'else-if')) {
      vifs.push(String(p.exp?.content ?? ''))
    }
  }
  const nextChain = [...chain, ...vifs]
  const ownVif = vifs.join(' ')
  if (ownVif.includes('message.notice')) noticeChains.push(nextChain)
  for (const c of node.children ?? []) walk(c, nextChain)
  for (const b of node.branches ?? []) walk(b, nextChain)
}
if (ast) walk(ast, [])
yes(noticeChains.length > 0, '存在由 message.notice 驱动的 v-if 元素')
yes(
  noticeChains.every((chain) => chain.every((exp) => !exp.includes('message.error'))),
  'notice 不在 message.error 的 v-if/v-else 子树里（否则 error 为空时不渲染）',
)

// ---------------------------------------------------------------------------
// 2. store：done.notice → 当前回复；meta.notice → 历史还原
// ---------------------------------------------------------------------------
const store = read('src/stores/assistant.ts')
const chatItem = read('src/utils/assistantChatItem.ts')
yes(/reply\.notice\s*=\s*done\.notice\s*\?\?\s*null/.test(store),
  'store 把 done.notice 挂到当前回复')
yes(/from\s+['"]@\/utils\/assistantChatItem['"]/.test(store),
  'store 的历史还原继续走同一纯模块')
yes(/notice:\s*typeof meta\.notice === 'string'/.test(chatItem),
  '历史消息从 meta.notice 还原（刷新后说明不丢）')

// ---------------------------------------------------------------------------
// 3. 类型：done 帧契约里得有这个字段
// ---------------------------------------------------------------------------
const api = read('src/api/aiAssistant.ts')
yes(/notice\?:\s*string\s*\|\s*null/.test(api), 'AssistantDone 类型带 notice')

console.log(`\n${pass} passed, ${fails} failed`)
if (fails > 0) process.exit(1)
