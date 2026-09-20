/**
 * 预览区语法着色（深色底通用）：JSON / XML。
 *
 * 单一来源：接口详情预览（ExampleEditor）与日志详情 Body 共用同一套
 * 配色与转义逻辑。先 escapeHtml 再套 span（防 XSS）；非法输入原样
 * 转义返回，不抛错。
 */

export function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

/** JSON 美化：能 parse 就 indent=2，否则原文。 */
export function formatPreview(out: string | null | undefined): string {
  if (!out) return ''
  const trimmed = out.trim()
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      return JSON.stringify(JSON.parse(trimmed), null, 2)
    } catch {
      return out
    }
  }
  return out
}

/**
 * JSON 语法着色（深色底，对标 Postman）：key 浅蓝 / 字符串橘 /
 * 数字浅绿 / 布尔 null 蓝。非 JSON 原样转义返回，不做着色。
 */
export function highlightJson(out: string | null | undefined): string {
  const pretty = formatPreview(out)
  if (!pretty) return ''
  const esc = escapeHtml(pretty)
  try {
    JSON.parse(pretty)
  } catch {
    return esc
  }
  return esc.replace(
    /("(?:[^"\\]|\\.)*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)/g,
    (m: string, str: string, colon: string, kw: string, num: string) => {
      if (str) return colon ? `<span class="jk-key">${str}</span>${colon}` : `<span class="jk-str">${str}</span>`
      if (kw) return `<span class="jk-bool">${kw}</span>`
      if (num) return `<span class="jk-num">${num}</span>`
      return m
    },
  )
}

/**
 * XML/HTML 通用美化：<tag>纯文本</tag> 叶子合并为一行，其余按层级缩进。
 * 自闭合 / <?声明?> / <!--注释--> / HTML 空元素只写行不进格。
 */
export function formatXml(out: string): string {
  const VOID = new Set(['meta', 'link', 'img', 'br', 'hr', 'input', 'source', 'wbr', 'embed', 'track', 'area', 'base', 'col', 'param'])
  const indent = '  '
  const tokens = out.split(/(<[^>]+>)/).map((t) => t.trim()).filter(Boolean)
  // 预合并：<tag>纯文本</tag> → 一行
  const merged: string[] = []
  for (let i = 0; i < tokens.length; i++) {
    const m = /^<([A-Za-z_][\w\-\.:]*)(\s[^>]*)?>$/.exec(tokens[i])
    const text = tokens[i + 1]
    const close = tokens[i + 2] ?? ''
    if (m && !tokens[i].endsWith('/>') && text !== undefined && !text.startsWith('<') && close === `</${m[1]}>`) {
      merged.push(`${tokens[i]}${text}${close}`)
      i += 2
      continue
    }
    merged.push(tokens[i])
  }
  let depth = 0
  let result = ''
  for (const t of merged) {
    if (t.startsWith('</')) {
      depth = Math.max(0, depth - 1)
      result += indent.repeat(depth) + t + '\n'
    } else if (t.startsWith('<')) {
      const name = /^<\/?([A-Za-z_][\w\-\.:]*)/.exec(t)?.[1]?.toLowerCase() ?? ''
      const noDepth =
        t.endsWith('/>') || t.startsWith('<?') || t.startsWith('<!') ||
        VOID.has(name) || /^<[^>]+>[^<]+<\/[^>]+>$/.test(t)
      result += indent.repeat(depth) + t + '\n'
      if (!noDepth) depth++
    } else {
      result += indent.repeat(depth) + t + '\n'
    }
  }
  return (result || out).trim()
}

/**
 * XML 着色（对标 Postman）：标签蓝 / 属性浅蓝 / 属性值橘 / 注释绿。
 * 单次 replace：一遍扫描同时处理注释 / 标签名 / 属性，避免多遍接力时
 * 后面的规则命中前面已注入的 <span class="xk-...">。
 */
export function highlightXml(out: string | null | undefined): string {
  if (!out) return ''
  const pretty = formatXml(out.trim())
  const esc = escapeHtml(pretty)
  return esc.replace(
    /(&lt;!--[\s\S]*?--&gt;)|(&lt;\/?!?)([A-Za-z_][\w\-\.:]*)|(\/?&gt;)|([\w\-\.:]+)(=)("[^"]*"|'[^']*')/g,
    (m: string, cmt: string, open: string, tag: string, close: string, attr: string, eq: string, val: string) => {
      if (cmt) return `<span class="xk-cmt">${cmt}</span>`
      if (open) return `${open}${tag ? `<span class="xk-tag">${tag}</span>` : ''}`
      if (close) return `<span class="xk-punc">${close}</span>`
      if (attr) return `<span class="xk-attr">${attr}</span>${eq}<span class="xk-val">${val}</span>`
      return m
    },
  )
}

/**
 * 按内容嗅探着色：< 开头走 XML，{ / [ 开头走 JSON，其余纯转义。
 * 空内容返回 ''（调用方决定隐藏还是占位）。
 */
export function highlightBody(out: string | null | undefined): string {
  if (!out) return ''
  const trimmed = out.trim()
  if (!trimmed) return ''
  if (trimmed.startsWith('<')) return highlightXml(trimmed)
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) return highlightJson(trimmed)
  return escapeHtml(out)
}

/** fallback 高亮输入上限（字符数）：R2 性能实测——5MB 文本全量高亮产出约
 * 9.9M 字符 HTML，首屏 15.5s、堆 107MB。超限只取前 200KB 做着色（KB 级秒出），
 * 调用方须同时展示截断提示（见 sliceForPreview 返回的 truncated）。 */
export const PREVIEW_HIGHLIGHT_MAX = 200_000

export function sliceForPreview(text: string): { text: string; truncated: boolean } {
  if (!text) return { text: '', truncated: false }
  if (text.length <= PREVIEW_HIGHLIGHT_MAX) return { text, truncated: false }
  return { text: text.slice(0, PREVIEW_HIGHLIGHT_MAX), truncated: true }
}
