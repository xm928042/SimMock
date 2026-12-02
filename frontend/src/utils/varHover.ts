// frontend/src/utils/varHover.ts
/**
 * `${…}` 悬浮浮层的**坐标与命中**逻辑（VarInput 的 plain 分支 / VarTextArea 共用）。
 *
 * 与 `api/varPreview.ts`（预览取值）一起把原先只活在
 * VarInput.vue 里的悬浮能力拆成共享模块。两个输入组件各写一份字符偏移测量
 * 必然漂移 —— 漂移的那份会静默显示**另一个变量**的值，比不显示更坏。
 *
 * 三个原则：
 * 1. 不写第二份 `${` 词法：`spanAtOffset` 只遍历 `utils/varTokens.scanVarSpans`
 * 的结果（与后端/着色/hover 同一口径）。
 * 2. 测量不可靠时返回 `null`，由调用方隐藏浮层。宁可没有提示，也不显示错值。
 * 具体判据：无 DOM/canvas、字体取不到、textarea 的 line-height 是 `normal`、
 * 行被软换行（浏览器按词边界折行，逐字符测量对不上）、含 tab、坐标落在
 * 内容盒之外 —— 全部走 `return null`。
 * 3. 宽度测量用 `canvas.measureText`：`getComputedStyle(el).font` 拿到与输入框
 * 完全一致的字体简写；再自行补 `letterSpacing`（canvas 不认它）、扣
 * padding/border、加 scrollLeft/scrollTop。
 */
import { scanVarSpans, type VarSpan } from './varTokens.ts'

export interface HoverPoint {
  clientX: number
  clientY: number
}

/** 是否处在可以测量字符坐标的环境（node 测试 / SSR 下为 false）。 */
function canMeasure(el: Element | null): el is HTMLInputElement | HTMLTextAreaElement {
  if (!el) return false
  if (typeof window === 'undefined' || typeof window.getComputedStyle !== 'function') return false
  return el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement
}

/** 取 canvas 2D 上下文；字体设不进去（空串）就没有可靠的测量基准。 */
function measureContext(style: CSSStyleDeclaration): CanvasRenderingContext2D | null {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return null
  // computed `font` 在部分引擎（历史 Firefox）返回空串，用各分项拼一份等价简写。
  const font = style.font && style.font.trim()
    ? style.font
    : [style.fontStyle, style.fontWeight, style.fontSize, style.fontFamily].filter(Boolean).join(' ')
  if (!font || !font.trim()) return null
  try {
    const ctx = document.createElement('canvas').getContext('2d')
    if (!ctx) return null
    ctx.font = font
    return ctx
  } catch {
    return null
  }
}

function px(v: string | null | undefined): number {
  const n = parseFloat(v ?? '')
  return Number.isFinite(n) ? n : 0
}

/**
 * 鼠标位置 → 输入框文本里的字符偏移。
 *
 * 返回的偏移是「鼠标所在字符」的下标（左边界闭合）；落在内容盒之外或测量不可靠
 * 时返回 `null`。调用方拿到 null 必须隐藏浮层。
 *
 * textarea 的折行是**按词边界**的，而这里逐字符累加宽度只能还原「不折行时不
 * 换行」的坐标；所以只要目标行会软换行（宽度超过内容宽）就返回 null。
 */
export function charOffsetAt(
  el: HTMLInputElement | HTMLTextAreaElement,
  ev: HoverPoint,
): number | null {
  if (!canMeasure(el)) return null
  const style = window.getComputedStyle(el)
  if (!style) return null

  const text = el.value ?? ''
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return null

  const padL = px(style.paddingLeft)
  const padR = px(style.paddingRight)
  const padT = px(style.paddingTop)
  const padB = px(style.paddingBottom)
  const borderL = px(style.borderLeftWidth)
  const borderT = px(style.borderTopWidth)
  const letterSpacing = style.letterSpacing === 'normal' ? 0 : px(style.letterSpacing)
  // letterSpacing 解析失败（非 px 单位）时 px() 会给 0，这会把字宽算小；
  // 只接受显式 normal 或可解析的数值，其余按不可靠处理。
  if (style.letterSpacing !== 'normal' && !Number.isFinite(parseFloat(style.letterSpacing))) return null

  const contentW = el.clientWidth - padL - padR
  const contentH = el.clientHeight - padT - padB
  if (contentW <= 0 || contentH <= 0) return null
  // 纵向上界用**内容总高**：y 已加上 scrollTop，是内容坐标；拿可视高比较会在
  // textarea 滚动后把可视区内的点全判成越界（scrollTop > 0 时悬浮预览全失效）。
  // 无 scrollHeight 的环境（老桩/非浏览器）回退到可视高。
  const scrollH = (el.scrollHeight || 0) - padT - padB
  const maxY = Math.max(contentH, scrollH)

  const x = ev.clientX - rect.left - borderL - padL + el.scrollLeft
  const y = ev.clientY - rect.top - borderT - padT + el.scrollTop
  if (x < 0 || y < 0 || y > maxY) return null

  const ctx = measureContext(style)
  if (!ctx) return null
  const widthOf = (s: string): number => ctx.measureText(s).width + letterSpacing * s.length

  const isTextarea = el instanceof HTMLTextAreaElement
  let lineStart = 0
  let lineEnd = text.length

  if (isTextarea) {
    const lineHeight = px(style.lineHeight)
    // line-height: normal 时无法把 y 映射到逻辑行 —— 调用方应给 textarea 显式行高。
    if (lineHeight <= 0) return null
    const visualRow = Math.floor(y / lineHeight)
    const lines = text.split('\n')
    let rowCursor = 0
    let targetLine = -1
    for (let i = 0; i < lines.length; i++) {
      const lineWidth = widthOf(lines[i])
      const rows = Math.max(1, Math.ceil((lineWidth - 0.01) / contentW))
      if (visualRow < rowCursor + rows) {
        // 软换行按词边界，逐字符测量的「第几个字符」在视觉行里对不上。
        if (rows > 1) return null
        targetLine = i
        break
      }
      rowCursor += rows
    }
    if (targetLine < 0) return null
    for (let i = 0; i < targetLine; i++) lineStart += lines[i].length + 1
    lineEnd = lineStart + lines[targetLine].length
  }

  const line = text.slice(lineStart, lineEnd)
  // tab 的渲染宽度依赖 tab-size 与列位置，measureText('\t') 不可信。
  if (line.includes('\t')) return null

  for (let i = 0; i < line.length; i++) {
    if (x <= widthOf(line.slice(0, i + 1))) return lineStart + i
  }
  return lineEnd
}

/**
 * 文本偏移命中的变量 span（复用 `scanVarSpans`，含未闭合 span）。
 * 左边界 `open` 命中；`end`（闭合 `}` 的下一个位置）不命中。
 */
export function spanAtOffset(text: string, offset: number): VarSpan | null {
  if (!text || !Number.isFinite(offset) || offset < 0 || offset > text.length) return null
  for (const span of scanVarSpans(text)) {
    if (offset >= span.open && offset < span.end) return span
  }
  return null
}

/**
 * `position: fixed` 悬浮卡的视口夹逼坐标（两个组件共用，禁止各写一份）。
 * 默认显示在鼠标右下方，右/下越界时翻到另一侧。
 */
export function placeHoverCard(
  clientX: number,
  clientY: number,
  viewportW: number,
  viewportH: number,
  cardWidth = 340,
  cardHeight = 48,
): { left: number; top: number } {
  const gap = 12
  const margin = 8
  const maxLeft = Math.max(margin, viewportW - margin - cardWidth)
  const left = Math.min(Math.max(clientX + gap, margin), maxLeft)
  let top = clientY + 16
  if (top + cardHeight > viewportH - margin) top = clientY - cardHeight - gap
  top = Math.max(margin, top)
  return { left, top }
}
