/**
 * 视图形状守卫的共享词法/AST 工具（page-style / personal-center-shape 共用）。
 *
 * 2026-11-16 审计后抽出：两份手写实现必然漂移，CSS 词法与「根节点高度属性」
 * 判据必须只有一份真源。这里只放**无副作用**的工具；断言仍在各自的守卫文件。
 */
import ts from 'typescript'

export const skipCssString = (s: string, i: number): number => {
  const q = s[i]
  let j = i + 1
  while (j < s.length) {
    const c = s[j]
    if (c === '\\') { j += 2; continue }
    if (c === q) return j + 1
    if (c === '\n' || c === '\r' || c === '\f') return j
    j++
  }
  return j
}

/** 从 `s[i]` 的 `url(` 开始扫，返回 `)` 之后的下标（引号/转义感知）。 */
export const skipCssUrl = (s: string, i: number): number => {
  let j = i + 4
  while (j < s.length && /\s/.test(s[j])) j++
  if (s[j] === '"' || s[j] === "'") {
    j = skipCssString(s, j)
    while (j < s.length && /\s/.test(s[j])) j++
    if (s[j] === ')') return j + 1
    while (j < s.length && s[j] !== ')') {
      if (s[j] === '\\') j += 2
      else j++
    }
    return j < s.length ? j + 1 : j
  }
  while (j < s.length && s[j] !== ')') {
    if (s[j] === '\\') j += 2
    else j++
  }
  return j < s.length ? j + 1 : j
}

/** 从 `s[i]` 的 `(` / `[` 开始扫，返回配对闭合符之后的下标。 */
export const skipCssParens = (s: string, i: number): number => {
  const stack: string[] = [s[i] === '(' ? ')' : ']']
  let j = i + 1
  while (j < s.length) {
    const c = s[j]
    if (c === '"' || c === "'") { j = skipCssString(s, j); continue }
    if (c === '\\') { j += 2; continue }
    if ((c === 'u' || c === 'U') && s.slice(j, j + 4).toLowerCase() === 'url(') {
      j = skipCssUrl(s, j)
      continue
    }
    if (c === '/' && s[j + 1] === '*') {
      const end = s.indexOf('*/', j + 2)
      j = end === -1 ? s.length : end + 2
      continue
    }
    if (c === '(') stack.push(')')
    else if (c === '[') stack.push(']')
    else if (c === ')' || c === ']') {
      if (stack[stack.length - 1] === c) {
        stack.pop()
        if (stack.length === 0) return j + 1
      }
    }
    j++
  }
  return j
}

/** 剥掉 CSS 与 HTML 注释（字符串/URL 感知；CDO/CDC 只去 token 不删内容）。 */
export const stripCssComments = (s: string): string => {
  let out = ''
  let i = 0
  while (i < s.length) {
    const ch = s[i]
    if (ch === '"' || ch === "'") {
      const end = skipCssString(s, i)
      out += s.slice(i, end)
      i = end
      continue
    }
    if ((ch === 'u' || ch === 'U') && s.slice(i, i + 4).toLowerCase() === 'url(') {
      const end = skipCssUrl(s, i)
      out += s.slice(i, end)
      i = end
      continue
    }
    if (ch === '/' && s[i + 1] === '*') {
      const end = s.indexOf('*/', i + 2)
      i = end === -1 ? s.length : end + 2
      out += ' '
      continue
    }
    if (ch === '<' && s.startsWith('<!--', i)) { i += 4; out += ' '; continue }
    if (ch === '-' && s.startsWith('-->', i)) { i += 3; out += ' '; continue }
    out += ch
    i++
  }
  return out
}

export const norm = (s: string): string => s.replace(/\s+/g, ' ').trim()

/** 切选择器列表：只在括号/属性选择器/字符串外的逗号处分段。 */
export const splitSelList = (s: string): string[] => {
  const out: string[] = []
  let start = 0
  let i = 0
  while (i < s.length) {
    const c = s[i]
    if (c === '"' || c === "'") { i = skipCssString(s, i); continue }
    if (c === '[' || c === '(') { i = skipCssParens(s, i); continue }
    if (c === '\\') { i += 2; continue }
    if (c === ',') {
      out.push(s.slice(start, i))
      start = i + 1
    }
    i++
  }
  out.push(s.slice(start))
  return out.map((x) => x.trim()).filter(Boolean)
}

/** 把一段 CSS 切成所有样式规则；atDepth = 被几层 at-rule 包着。 */
export function* rulesOf(css: string): Generator<{ sels: string[]; body: string; atDepth: number }> {
  const s = stripCssComments(css)
  const stack: { at: boolean; sels: string[]; bodyStart: number; atDepth: number }[] = []
  let preludeStart = 0
  let i = 0
  while (i < s.length) {
    const ch = s[i]
    if (ch === '"' || ch === "'") { i = skipCssString(s, i); continue }
    if ((ch === 'u' || ch === 'U') && s.slice(i, i + 4).toLowerCase() === 'url(') {
      i = skipCssUrl(s, i)
      continue
    }
    if (ch === '(' || ch === '[') { i = skipCssParens(s, i); continue }
    if (ch === '{') {
      const prelude = s.slice(preludeStart, i).trim()
      const at = prelude.startsWith('@')
      stack.push({
        at,
        sels: at ? [] : splitSelList(prelude),
        bodyStart: i + 1,
        atDepth: stack.filter((f) => f.at).length,
      })
      preludeStart = i + 1
    } else if (ch === '}') {
      const frame = stack.pop()
      if (frame && !frame.at && frame.sels.length) {
        yield { sels: frame.sels, body: norm(s.slice(frame.bodyStart, i)), atDepth: frame.atDepth }
      }
      preludeStart = i + 1
    } else if (ch === ';') {
      preludeStart = i + 1
    }
    i++
  }
}

/** 规则体 → 属性表；后出现的非空值覆盖前面（CSS 重复声明后者胜）。 */
export function declsOf(body: string): Map<string, string> {
  const out = new Map<string, string>()
  /* CSS 级联：`!important` 声明不会被后置普通声明覆盖。只按「后写胜」会让
     `max-height: none !important; max-height: calc(...)` 读成后者的生效值，
     而浏览器实际用 none —— 锁高静默失效。 */
  const important = new Map<string, boolean>()
  let start = 0
  let i = 0
  const push = (end: number): void => {
    const chunk = body.slice(start, end).trim()
    if (!chunk) return
    const colon = chunk.indexOf(':')
    if (colon === -1) return
    const prop = chunk.slice(0, colon).trim().toLowerCase()
    const value = norm(chunk.slice(colon + 1))
    if (value === '') return
    const imp = /!\s*important\s*$/i.test(value)
    const prevImp = important.get(prop) ?? false
    if (out.has(prop) && prevImp && !imp) return
    out.set(prop, value)
    important.set(prop, imp)
  }
  while (i < body.length) {
    const ch = body[i]
    if (ch === '"' || ch === "'") { i = skipCssString(body, i); continue }
    if ((ch === 'u' || ch === 'U') && body.slice(i, i + 4).toLowerCase() === 'url(') {
      i = skipCssUrl(body, i)
      continue
    }
    if (ch === '(' || ch === '[') { i = skipCssParens(body, i); continue }
    if (ch === ';') { push(i); start = i + 1 }
    i++
  }
  push(body.length)
  return out
}

/** 选择器的最后一段「复合选择器」（括号/属性选择器内部的空格不算分隔符）。 */
export const lastCompound = (sel: string): string => {
  let depth = 0, start = 0
  for (let i = 0; i < sel.length; i++) {
    const c = sel[i]
    if (c === '(' || c === '[') depth++
    else if (c === ')' || c === ']') depth = Math.max(0, depth - 1)
    else if (depth === 0 && /[\s>+~]/.test(c)) start = i + 1
  }
  return sel.slice(start).trim()
}

/** 能命中设置页根节点的高度/溢出/伸缩属性。 */
export const HEIGHT_PROPS = [
  'max-height', 'min-height', 'height', 'max-block-size', 'min-block-size', 'block-size',
  'all', 'overflow', 'overflow-y', 'overflow-x', 'overflow-block', 'overflow-inline',
  'flex', 'flex-shrink', 'flex-grow', 'flex-basis',
]

/** 选择器是否可能命中设置页根节点（class token / 裸 section / #app 通配 / :is）。 */
export const rootCapable = (sel: string, tokens: string[]): boolean => {
  const last = lastCompound(sel)
  /* token 允许出现在属性选择器/函数伪类里：`[class~="sys-settings"]`、
     `:where(.sys-settings)` 同样命中根节点。按标识符边界匹配，避免
     `.personal-center-footer` 这类子串误判。 */
  if (tokens.some((t) => new RegExp(`(?<![\\w-])${t}(?![\\w-])`).test(last))) return true
  if (/^section(?![\w-])/.test(last)) return true
  const head = sel.slice(0, sel.lastIndexOf(last)).replace(/[>+~]/g, ' ').trim()
  if (last === '*' && head.split(/\s+/).filter(Boolean).every((t) => /^(#app|html|body|:root)$/.test(t))) return true
  return /:(is|where|has)\(/.test(last) && /(#app|:root)\b/.test(sel)
}

/** 扫全量规则里能改写根节点高度/溢出/伸缩属性的条目（allowed 为完整选择器豁免）。 */
export const rogueHeightRules = (css: string, tokens: string[], allowed: string[]): string[] => {
  const out: string[] = []
  for (const r of rulesOf(css)) {
    for (const s of r.sels) {
      /* 豁免只对**顶层**规范规则生效：同一选择器被条件 at-rule 再写一遍，
         在别的分辨率/特性下会真的覆盖，必须红。 */
      if (allowed.includes(s) && r.atDepth === 0) continue
      if (!rootCapable(s, tokens)) continue
      const d = declsOf(r.body)
      if (HEIGHT_PROPS.some((p) => d.has(p))) out.push(`${s} { ${r.body} }`)
    }
  }
  return out
}

/** 顶层（atDepth 0）里选择器列表含 sel 的第一条规则体。 */
export const topRuleBody = (css: string, sel: string): string | null => {
  for (const r of rulesOf(css)) if (r.atDepth === 0 && r.sels.includes(sel)) return r.body
  return null
}

export const topRuleCount = (css: string, sel: string): number =>
  [...rulesOf(css)].filter((r) => r.atDepth === 0 && r.sels.includes(sel)).length

export const callName = (n: ts.CallExpression): string => {
  const e = n.expression
  if (ts.isIdentifier(e)) return e.text
  if (ts.isPropertyAccessExpression(e)) return e.name.text
  return ''
}

/** scrollTo 的接收者必须是 rootRef.value?.querySelector('.el-tabs__content') 这条链。 */
export const isRootRefScrollChain = (call: ts.CallExpression): boolean => {
  if (!ts.isPropertyAccessExpression(call.expression)) return false
  if (call.expression.name.text !== 'scrollTo') return false
  const qs = call.expression.expression
  if (!ts.isCallExpression(qs) || !ts.isPropertyAccessExpression(qs.expression)) return false
  if (qs.expression.name.text !== 'querySelector') return false
  const arg = qs.arguments[0]
  if (!arg || !(ts.isStringLiteral(arg) || ts.isNoSubstitutionTemplateLiteral(arg)) ||
      arg.text !== '.el-tabs__content') return false
  const recv = qs.expression.expression
  if (!ts.isPropertyAccessExpression(recv) || recv.name.text !== 'value') return false
  return ts.isIdentifier(recv.expression) && recv.expression.text === 'rootRef'
}

export const isTopLevelStatement = (n: ts.Node, sf: ts.SourceFile): boolean =>
  ts.isExpressionStatement(n.parent) && n.parent.parent === sf

/**
 * watch(activeTab, cb) 必须是**顶层表达式语句**；cb 内真实调用 nextTick +
 * rootRef 链上的 scrollTo({top:0})。if(false)/未调用函数/错误目标都不能冒充。
 * 解析错误写入 errors（调用方 fail-closed）。
 */
export function hasActiveTabResetWatch(script: string, label: string, errors: string[]): boolean {
  let sf: ts.SourceFile
  try {
    sf = ts.createSourceFile(label, script, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS)
  } catch (e) {
    errors.push(`${label}: 脚本解析失败 ${String(e)}`)
    return false
  }
  const diags = (sf as unknown as { parseDiagnostics?: ts.Diagnostic[] }).parseDiagnostics ?? []
  for (const d of diags) {
    const msg = typeof d.messageText === 'string' ? d.messageText : d.messageText.messageText
    errors.push(`${label}: 脚本语法错误 ${msg}`)
  }
  let found = false
  const visit = (n: ts.Node): void => {
    if (ts.isCallExpression(n) && callName(n) === 'watch' && n.arguments.length >= 2 &&
        ts.isIdentifier(n.arguments[0]) && n.arguments[0].text === 'activeTab' &&
        isTopLevelStatement(n, sf)) {
      const cb = n.arguments[1]
      if (ts.isArrowFunction(cb) || ts.isFunctionExpression(cb)) {
        let nextTick = false, chain = false
        const walk = (x: ts.Node): void => {
          if (ts.isCallExpression(x)) {
            if (callName(x) === 'nextTick') nextTick = true
            if (callName(x) === 'scrollTo' && isRootRefScrollChain(x)) {
              const a = x.arguments[0]
              if (a && ts.isObjectLiteralExpression(a)) {
                for (const p of a.properties) {
                  if (ts.isPropertyAssignment(p) && p.name.getText(sf) === 'top') {
                    const init = p.initializer
                    if (ts.isNumericLiteral(init) && init.text === '0') chain = true
                  }
                }
              }
            }
          }
          ts.forEachChild(x, walk)
        }
        walk(cb)
        if (nextTick && chain) found = true
      }
    }
    ts.forEachChild(n, visit)
  }
  visit(sf)
  return found
}

/** 根节点上不允许出现的额外条件指令（v-else-if/v-else 也在此列）。 */
export const directiveProblems = (el: any, allowed: string[]): string[] => {
  const out: string[] = []
  for (const p of el.props ?? []) {
    if (p.type !== 7 || !['if', 'show', 'else-if', 'else'].includes(p.name)) continue
    const key = `${p.name}:${p.exp?.content ?? ''}`
    if (!allowed.includes(key)) out.push(key)
  }
  return out
}

/** 规则里出现了哪些未登记的高度/溢出/伸缩属性（canonical 规则越权即红）。 */
export const propProblems = (d: Map<string, string>, allowed: string[]): string[] =>
  HEIGHT_PROPS.filter((p) => d.has(p) && !allowed.includes(p))

/** 除 canonical 内容区选择器外，任何改写内部滚动容器高度/溢出的规则。 */
export const contentRogueRules = (css: string, canonicalSel: string, extraProps: string[] = []): string[] => {
  const props = [...HEIGHT_PROPS, ...extraProps]
  const out: string[] = []
  for (const r of rulesOf(css)) {
    for (const s of r.sels) {
      if (s === canonicalSel && r.atDepth === 0) continue
      if (!/\.el-tabs__content(?![\w-])/.test(s)) continue
      const d = declsOf(r.body)
      if (props.some((p) => d.has(p))) out.push(`${s} { ${r.body} }`)
    }
  }
  return out
}
