/**
 * 守卫共用的 SFC 模板 AST 读取工具（2026-11-08）。
 *
 * 为什么单独一份：`alert-contrast` 与 `card-actions-spacing` 都要按「元素 + 祖先」
 * 断言模板结构。两份手写实现必然漂移（本项目的老教训），所以只留一份。
 *
 * 只处理 `vue/compiler-sfc` 的模板 AST：
 *   RootNode(0) / Element(1) / Text(2) / Comment(3) / Interpolation(5) /
 *   Attribute(6) / Directive(7) / If(9, branches) / For(11, children)
 * 注释节点 (3) 会被遍历跳过 —— 这正是「注释掉一段模板仍假绿」的解药。
 */

export interface AstNode {
  type: number
  tag?: string
  props?: any[]
  children?: any[]
  branches?: Array<{ children?: any[] }>
  content?: any
}

/** 取子节点：v-if 的分支、v-for 的 children 都摊平。 */
export function childNodes(n: AstNode | undefined | null): any[] {
  if (!n) return []
  if (n.type === 9) return (n.branches || []).flatMap((b) => b.children || [])
  return n.children || []
}

/** 深度优先收集所有元素节点，并带上它的祖先链（根 → 直接父）。 */
export function collectElements(
  rootNode: AstNode | undefined | null,
): Array<{ node: any; ancestors: any[] }> {
  const out: Array<{ node: any; ancestors: any[] }> = []
  const walk = (n: any, stack: any[]) => {
    if (!n) return
    if (n.type === 1) {
      out.push({ node: n, ancestors: stack })
      for (const c of childNodes(n)) walk(c, [...stack, n])
    } else {
      for (const c of childNodes(n)) walk(c, stack)
    }
  }
  walk(rootNode, [])
  return out
}

/** 找指令（v-if / v-else-if / v-slot / :xxx 都是 Directive 节点）。 */
export function directiveOf(n: any, name: string): any {
  return (n?.props || []).find((p: any) => p.type === 7 && p.name === name)
}

/** `:title="expr"` / `v-bind:title="expr"` 的表达式原文。 */
export function bindExpr(n: any, arg: string): string {
  const p = (n?.props || []).find(
    (x: any) => x.type === 7 && x.name === 'bind' && (x.arg?.content ?? x.arg) === arg,
  )
  return p?.exp?.content ?? ''
}

/** 静态属性（class / name 等）的值。 */
export function staticAttr(n: any, name: string): string {
  const p = (n?.props || []).find((x: any) => x.type === 6 && x.name === name)
  return p?.value?.content ?? ''
}

/** class 属性拆成数组。 */
export function classOf(n: any): string[] {
  return staticAttr(n, 'class').split(/\s+/).filter(Boolean)
}

/** 元素内所有文本 + 插值表达式原文（用于找 i18n key）。 */
export function textOf(n: any): string {
  if (!n) return ''
  if (n.type === 2) return n.content
  if (n.type === 5) return n.content?.content ?? ''
  return childNodes(n).map(textOf).join('')
}

/** 表达式比较前统一空白（源码里的换行/缩进不算语义）。 */
export function normExpr(s: string): string {
  return s.replace(/\s+/g, ' ').trim()
}
