/**
 * Literal 澄清的 select 兜底（2026-11-21）。
 *
 * 后端为 Literal 字段生成 options 后，正常路径走 el-select；步骤表单里
 * 空 options 的 select 不得静默降级成可提交文本（V2FormField 无类型信息，
 * datasource_id 等 int 字段会被 strict 后端拒绝），只渲染只读提示。
 *
 * 用 SFC AST 钉完整分支形状：空-options 分支无事件监听、只有只读提示；
 * 任何绑定 patch(field, value) 的控件都必须带显式条件（唯一例外是末尾
 * 默认 `v-else` 文本分支）且属于合法控件分支。文本窗口断言会被「窗口外
 * 追加可提交控件」的对抗变异绕过，故不用。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { parse } from '@vue/compiler-sfc'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail?: unknown) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`, detail ?? '') }
}

interface VDirective {
  type: number
  name: string
  arg?: { content?: string }
  exp?: { content?: string }
  value?: { content?: string }
}
interface VNode {
  type: number
  tag?: string
  props?: VDirective[]
  children?: VNode[]
}

const src = readFileSync(
  fileURLToPath(new URL('../src/components/assistant/StepInputForm.vue', import.meta.url)),
  'utf8',
)
const { descriptor } = parse(src)
const root = descriptor.template?.ast as VNode | null | undefined
if (!root) {
  console.error('✗ StepInputForm 模板 AST 不可解析')
  process.exit(1)
}

function* walk(node: VNode): Generator<VNode> {
  yield node
  for (const child of node.children ?? []) yield* walk(child)
}
const nodes = [...walk(root)]
const propsOf = (node: VNode) => node.props ?? []
const directive = (node: VNode, names: string[]) =>
  propsOf(node).find((p) => p.type === 7 && names.includes(p.name))
const conditionOf = (node: VNode) =>
  directive(node, ['if', 'else-if'])?.exp?.content ?? ''
const updateExpr = (node: VNode) => {
  const on = propsOf(node).find(
    (p) => p.type === 7 && p.name === 'on' && p.arg?.content === 'update:model-value',
  )
  return on?.exp?.content ?? ''
}
const hasUpdate = (node: VNode) => updateExpr(node).length > 0
const isEmptySelectCondition = (c: string) =>
  c.includes("field.control === 'select'") && c.includes('field.options.length === 0')

const emptyBranch = nodes.find(
  (n) => n.type === 1 && isEmptySelectCondition(conditionOf(n)),
)
yes(!!emptyBranch, '空 options 的 select 有独立分支节点')
yes(emptyBranch?.tag === 'span', '空 options 分支不是输入控件', emptyBranch?.tag)
yes(!hasUpdate(emptyBranch ?? { type: 0 }),
  '空 options 分支无事件监听')
yes(JSON.stringify(emptyBranch?.children ?? []).includes('selectNoOptions'),
  '空 options 分支只有只读提示')

// 所有会提交补丁的控件：显式条件必须在允许集；唯一的无条件分支必须是
// 末尾 `v-else` 文本输入。任何额外被追加的无条件可提交控件都会破坏这两条。
const patchNodes = nodes.filter(
  (n) => n.type === 1 && /patch\(field, value\)/.test(updateExpr(n)),
)
const conditional = patchNodes.filter((n) => conditionOf(n).length > 0)
const unconditional = patchNodes.filter((n) => conditionOf(n).length === 0)
const conditions = conditional.map(conditionOf)
yes(patchNodes.length >= 5, '可提交控件数量符合预期', patchNodes.length)
const allowed = [
  /field\.control === 'text'/,
  /field\.control === 'textarea'/,
  /field\.control === 'number'/,
  /field\.control === 'switch'/,
  /field\.control === 'select'/,
  /field\.control === 'code'/,
]
yes(conditions.every((c) => allowed.some((r) => r.test(c))),
  'patch 绑定只出现在合法控件分支', conditions)
yes(!conditions.some(isEmptySelectCondition),
  '空 options 分支不绑定 patch')
yes(unconditional.length === 1 && unconditional[0]?.tag === 'el-input'
  && !!directive(unconditional[0], ['else']),
  '唯一的无条件 patch 控件是末尾默认 v-else 文本分支',
  unconditional.map((n) => ({ tag: n.tag, dirs: propsOf(n).map((p) => p.name) })))
yes(/v-for="\(option, index\) in field\.options"/.test(src),
  '有 options 的 select 渲染保持不变')

if (fails > 0) {
  console.error(`\n${fails} 条失败`)
  process.exit(1)
}
console.log(`\n${pass} 条断言：${pass} 通过 / 0 失败`)