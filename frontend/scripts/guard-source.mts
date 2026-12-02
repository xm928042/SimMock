/**
 * 守卫脚本共用的源码解析工具（2026-11-06）。
 *
 * 抽出来的原因：`ifBlocks` 这类"从 Vue 源码里找 if 块"的解析器如果每个守卫
 * 各抄一份，两份实现必然漂移（漂移的那份从此只给假绿）。这里只有一份。
 *
 * 注意：这些工具只读仓库自己的源码，不处理字符串里的伪注释/伪花括号；
 * 判据要钉的是形状，不是通用 JS 解析器。
 */

/** 去掉 // 与 block 注释；守卫只读我们自己的源码，不处理字符串里的伪注释。 */
export function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1')
}

/** 从 open 处的 `{` 找到配对 `}`（跳过引号内的括号，含模板串）。 */
export function matchBrace(src: string, open: number): number {
  let depth = 0
  let quote: string | null = null
  for (let i = open; i < src.length; i++) {
    const ch = src[i]
    if (quote) {
      if (ch === '\\') { i++; continue }
      if (ch === quote) quote = null
      continue
    }
    if (ch === "'" || ch === '"' || ch === '`') { quote = ch; continue }
    if (ch === '{') depth++
    else if (ch === '}') {
      depth--
      if (depth === 0) return i
    }
  }
  return -1
}

/** marker 之后第一个 `{...}` 的内容（找不到返回空串）。
 *
 * 先 ``stripComments``：注释里的伪实现（`// clearBankOpDraft()` 或整段
 * `/* if (false) { ... } *\/`）不能被当成真代码。返回值也来自去注释后的
 * 源码，`ifBlocks` 才能只在真实分支上判定。
 */
export function bodyOf(src: string, marker: string): string {
  const clean = stripComments(src)
  const start = clean.indexOf(marker)
  if (start < 0) return ''
  const open = clean.indexOf('{', start + marker.length)
  if (open < 0) return ''
  const close = matchBrace(clean, open)
  return close < 0 ? '' : clean.slice(open + 1, close)
}

/** 枚举源码里所有 `if (cond) { ... }`，条件压成单行。
 *
 * 先 ``stripComments``：注释掉的 if 块不算分支，否则「把真实调用注释掉、
 * 旁边留一段注释示例」仍会被当成实现（假绿）。
 */
export function ifBlocks(src: string): { cond: string; body: string }[] {
  const clean = stripComments(src)
  const out: { cond: string; body: string }[] = []
  let idx = 0
  while ((idx = clean.indexOf('if (', idx)) >= 0) {
    const condStart = idx + 4
    let depth = 0
    let end = -1
    for (let i = condStart - 1; i < clean.length; i++) {
      if (clean[i] === '(') depth++
      else if (clean[i] === ')') {
        depth--
        if (depth === 0) { end = i; break }
      }
    }
    if (end < 0) break
    const cond = clean.slice(condStart, end).replace(/\s+/g, ' ').trim()
    // 只认「if (...) { ... }」：无花括号的单语句 if 不能把后面的 try/函数体
    // 误当成自己的块（否则外层块会被算成包含 emit，条件断言全部指错对象）。
    let p = end + 1
    while (p < clean.length && /\s/.test(clean[p])) p++
    if (clean[p] !== '{') { idx = end + 1; continue }
    const close = matchBrace(clean, p)
    if (close > 0) out.push({ cond, body: clean.slice(p + 1, close) })
    idx = end + 1
  }
  return out
}

/** 子串出现次数（用于"恰好一次"类断言）。 */
export const countOf = (src: string, needle: string) => src.split(needle).length - 1