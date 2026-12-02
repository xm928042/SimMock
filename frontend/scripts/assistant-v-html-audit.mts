/**
 * TaskStepCard v-html / innerHTML 契约的单一总入口（Ruling 44）。
 *
 * 旧守卫把「没有 v-html 指令」误当成「没有 innerHTML 注入面」：动态属性名
 * `:[htmlKey]`、对象绑定、`v-html.prop`、重复指令都会绕过。这里把模板 AST
 * 全字段递归、全部指令枚举、编译产物 innerHTML 行归类收在一个 helper 里；
 * 三套守卫只 import 本入口，不再手写第二份词法器、白名单或计数。
 */
import { compileTemplate, parse } from '@vue/compiler-sfc'

type AuditNode = Record<string, unknown> & {
  type?: number
  tag?: string
  props?: Array<{
    type: number
    name: string
    modifiers?: unknown[]
    arg?: { content?: string; isStatic?: boolean }
    exp?: { content?: string }
  }>
}

const ALLOWED_HTML = [
  {
    tag: 'div', cls: 'tsc-summary', parentCls: 'tsc',
    expr: 'renderPlanSummaryDoc(task.summary, summaryLabels)',
  },
  {
    tag: 'div', cls: 'tsc-step-preview', parentCls: 'tsc-block-body',
    expr: 'renderAssistantMarkdown(stepPreview(step))',
  },
  {
    tag: 'div', cls: 'sif-view-md', parentCls: 'sif-body',
    expr: 'renderAssistantMarkdown(viewText(field))',
  },
]

/** 白名单里允许出现在动态 innerHTML 行首的渲染函数（从白名单自身派生，不手写第二份）。
 *  导出给 prefill 发布闸门复用：那边原先手写了一份精确表达式清单，改渲染器必漂移。 */
export const SAFE_RENDERERS = [...new Set(
  ALLOWED_HTML
    .map((entry) => entry.expr.match(/^([A-Za-z_$][\w$]*)\(/)?.[1])
    .filter((name): name is string => Boolean(name)),
)]

/** 静态或模板字面量 HTML 都视为绕过安全渲染器。 */
const DYNAMIC_HTML_RE = new RegExp(`innerHTML: _ctx\\.(?:${SAFE_RENDERERS.join('|')})\\(`)

/** 全字段递归：children + 若存在的 branches/codegenNode/consequent/alternate。
 *  同时记录最近的元素祖先（`<template>` 等非元素节点向上穿透），
 *  否则 v-if 分支里的 v-html 节点会拿不到父块类名、白名单被迫放宽。 */
function collectElements(root: unknown): {
  elements: AuditNode[]
  parentOf: Map<AuditNode, AuditNode>
} {
  const seen = new Set<object>()
  const out: AuditNode[] = []
  const parentOf = new Map<AuditNode, AuditNode>()
  function walk(node: unknown, parent: AuditNode | undefined): void {
    if (!node || typeof node !== 'object' || seen.has(node)) return
    seen.add(node)
    const n = node as AuditNode
    if (n.type === 1) out.push(n)
    // `<template v-if>` 也是 ELEMENT(1)，但它不渲染 DOM 容器：父块必须继续
    // 向上穿透到真实元素，否则白名单会读到 parent=""。
    const isDomElement = n.type === 1 && n.tag !== 'template'
    if (isDomElement && parent) parentOf.set(n, parent)
    const nextParent = isDomElement ? n : parent
    for (const [key, value] of Object.entries(n)) {
      if (key === 'loc' || key === 'ast') continue
      if (Array.isArray(value)) value.forEach((child) => walk(child, nextParent))
      else if (value && typeof value === 'object') walk(value, nextParent)
    }
  }
  walk(root, undefined)
  return { elements: out, parentOf }
}

function staticClass(node: AuditNode): string {
  const prop = Array.isArray(node.props)
    ? node.props.find((p) => p.type === 6 && p.name === 'class')
    : undefined
  return (prop as { value?: { content?: string } } | undefined)?.value?.content ?? ''
}

function parentClass(parentOf: Map<AuditNode, AuditNode>, node: AuditNode): string {
  const parent = parentOf.get(node)
  return parent ? staticClass(parent) : ''
}

export type AssistantVhtmlAuditOptions = {
  /** 该 SFC 允许的 v-html 站点数；缺省 2（TaskStepCard 的 summary + preview）。 */
  expectedHtmlSites?: number
  /** TaskStepCard 专属契约（摘要导入、SQL <pre>、已修改标记）；默认按文件名启用。 */
  taskCardContract?: boolean
}

/**
 * 返回问题列表；空数组代表当前 SFC 满足白名单。除本函数外，对外仅暴露一个
 * 运行时复现函数，供 F-01 的 Vue SSR 负向证据使用。
 * filename 只用于 parse 报错定位；白名单由全部助手 SFC 共用，避免为每个组件
 * 手写第二份清单（TaskStepCard / StepInputForm 都走这里）。
 */
export function auditAssistantVhtml(
  sfcSource: string,
  filename = 'TaskStepCard.vue',
  options: AssistantVhtmlAuditOptions = {},
): string[] {
  const expectedHtmlSites = options.expectedHtmlSites ?? 2
  const taskCardContract = options.taskCardContract ?? filename === 'TaskStepCard.vue'
  const parsed = parse(sfcSource, { filename })
  if (parsed.errors.length) return [`parseErrors=${parsed.errors.length}`]
  const tpl = parsed.descriptor.template?.content
  if (!tpl) return ['missing template']
  const problems: string[] = []

  // parse(...).descriptor.template.ast 在本 Vue 版本把 v-if/v-else 表达为
  // 元素 props 指令，分支内容仍在 children；全字段递归同时覆盖未来 AST 形状。
  const templateAst = parse(`<template>${tpl}</template>`, { filename })
    .descriptor.template?.ast
  const { elements, parentOf } = collectElements(templateAst)
  const htmlNodes: Array<{ node: AuditNode; prop: NonNullable<AuditNode['props']>[number] }> = []
  for (const node of elements) {
    const tag = node.tag ?? '<unknown>'
    for (const prop of Array.isArray(node.props) ? node.props : []) {
      if (prop.type !== 7) continue
      if (prop.name === 'html') {
        htmlNodes.push({ node, prop })
        if ((prop.modifiers ?? []).length > 0) {
          problems.push(`html modifier on <${tag}>: ${JSON.stringify(prop.modifiers)}`)
        }
        const expr = prop.exp?.content ?? ''
        const cls = staticClass(node)
        const parentCls = parentClass(parentOf, node)
        if (!ALLOWED_HTML.some((a) => a.tag === tag && a.cls === cls
          && a.parentCls === parentCls && a.expr === expr)) {
          problems.push(`unexpected html directive <${tag} class="${cls}" parent="${parentCls}">: ${expr}`)
        }
      }
      if (prop.name === 'bind') {
        const arg = prop.arg
        const argText = arg?.content ?? ''
        const exp = prop.exp?.content ?? ''
        if (!arg || arg.isStatic !== true) problems.push(`dynamic/object bind on <${tag}>: ${exp}`)
        else if (/innerHTML/i.test(argText)) problems.push(`innerHTML bind arg on <${tag}>: ${argText}`)
        else if (/innerHTML/i.test(exp)) problems.push(`innerHTML bind expression on <${tag}>: ${exp}`)
      }
    }
    for (const prop of Array.isArray(node.props) ? node.props : []) {
      if (prop.type === 6 && /innerHTML/i.test(prop.name)) {
        problems.push(`static innerHTML attribute on <${tag}>`)
      }
    }
  }
  if (htmlNodes.length !== expectedHtmlSites) {
    problems.push(`html directive count=${htmlNodes.length} expected=${expectedHtmlSites}`)
  }
  const foundExprs = htmlNodes.map(({ prop }) => prop.exp?.content ?? '')
  if (new Set(foundExprs).size !== expectedHtmlSites) {
    problems.push(`duplicate/unsafe html expressions=${JSON.stringify(foundExprs)}`)
  }

  if (!/import \{ renderAssistantMarkdown \} from '@\/utils\/markdown'/.test(sfcSource)) {
    problems.push('missing safe renderAssistantMarkdown import')
  }
  if (taskCardContract) {
    // 摘要文档渲染器是第二个注入面：必须来自 planSummary（内部复用安全实例），
    // 不能在组件里手写 HTML 拼接。
    if (!/import \{ renderPlanSummaryDoc \} from '@\/components\/assistant\/planSummary'/.test(sfcSource)) {
      problems.push('missing safe renderPlanSummaryDoc import')
    }
    if (!/<pre>\{\{ sqlDisplayText\(step\) \}\}<\/pre>/.test(tpl)) {
      problems.push('SQL <pre> text interpolation missing')
    }
    const modified = elements.find((node) => staticClass(node) === 'tsc-modified')
    if (!modified || modified.tag !== 'em'
      || (Array.isArray(modified.props) && modified.props.some((p) => p.name === 'html'))) {
      problems.push('modified <em> is not a pure text sibling')
    }
  }

  const compiled = compileTemplate({ source: tpl, filename: 'TaskStepCard.vue', id: 'v-html-audit' })
  if ((compiled.errors ?? []).length) problems.push(`compileErrors=${(compiled.errors ?? []).length}`)
  const code = compiled.code
  const innerLines = code.split('\n').filter((line) => /innerHTML/i.test(line))
  const hoisted = innerLines.filter((line) => /^const _hoisted_\d+ = \["innerHTML"\]$/.test(line.trim()))
  const dynamic = innerLines.filter((line) => DYNAMIC_HTML_RE.test(line))
  const rest = innerLines.filter((line) => !hoisted.includes(line) && !dynamic.includes(line))
  if (hoisted.length !== expectedHtmlSites) problems.push(`hoisted innerHTML lines=${hoisted.length}`)
  if (dynamic.length !== expectedHtmlSites) problems.push(`safe dynamic innerHTML lines=${dynamic.length}`)
  if (countOf(code, 'innerHTML: _ctx.') !== expectedHtmlSites) {
    problems.push(`innerHTML: _ctx. exact count != ${expectedHtmlSites}`)
  }
  if (rest.length) problems.push(`unaccounted innerHTML lines=${JSON.stringify(rest.map((l) => l.trim()))}`)
  // 动态属性名与对象绑定在编译产物中表现为 normalizeProps / 计算属性键；
  // 它们可能完全不含 innerHTML 字面量，必须单独归类为未授权动态属性面。
  if (/_normalizeProps|_guardReactiveProps/.test(code)) problems.push('unauthorized dynamic/object props')
  const computedPropLines = code.split('\n').filter((line) => /^\s*\[.*\]:\s*_ctx\./.test(line))
  if (computedPropLines.length) problems.push(`computed prop lines=${JSON.stringify(computedPropLines.map((l) => l.trim()))}`)
  const { elements: compiledElements } = collectElements(compiled.ast)
  for (const node of compiledElements) {
    for (const prop of Array.isArray(node.props) ? node.props : []) {
      if (prop.name === 'bind' && (!prop.arg || prop.arg.isStatic !== true)) {
        problems.push(`compiled dynamic/object bind on <${node.tag ?? '?'}>`)
      }
    }
  }
  return problems
}

function countOf(text: string, needle: string): number {
  return text.split(needle).length - 1
}
