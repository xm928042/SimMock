/**
 * 计划摘要（task.summary）的文档化切分与渲染。
 *
 * ## 背景
 *
 * planner 按 `_PLANNER_SYSTEM` 产出「计划」「将执行」「注意」三个小标题块，
 * 但它们是**内联文本**：前端原来整段走 `renderAssistantMarkdown`，读者看到的
 * 是「「计划」……「将执行」……」挤成一坨，三个关键字没有层级。
 *
 * 这里把旧格式解析成结构化小节，渲染成「小标题 + 缩进正文」的文档样式。
 * 只做展示层归一，不改后端契约：历史任务落库的 summary 仍是旧格式，也必须
 * 直接受益；新任务若改用 Markdown 标题（`### 计划`）也兼容。
 *
 * ## 信任边界
 *
 * summary 来自模型，属于不可信输入。小节正文仍交给
 * `renderAssistantMarkdown`（唯一安全实例：原始 HTML 转义、链接协议白名单）；
 * 本模块只拼接**静态结构**，标题取自 i18n 文案并经 `escapeHtml`。
 * `TaskStepCard` 的 v-html 白名单仍只允许两个注入点。
 */

import { escapeHtmlFull } from '../../utils/highlight.ts'
import { renderAssistantMarkdown } from '../../utils/markdown.ts'

export type PlanSummarySection =
  | { kind: 'plan' | 'steps' | 'note'; body: string }
  | { kind: 'other'; body: string }

export interface PlanSummaryLabels {
  plan: string
  steps: string
  note: string
}

/** 旧格式的中文块名 + 英文兜底；模型输出语言不改变块名入口。 */
const ALIASES: Record<string, PlanSummarySection['kind']> = {
  '计划': 'plan',
  '将执行': 'steps',
  '注意': 'note',
  'plan': 'plan',
  'steps': 'steps',
  'what i will do': 'steps',
  'note': 'note',
  'notice': 'note',
}

/** 行首横向空白：含 NBSP / 全角空格（模型偶尔带这些不可见字符）。
 *  不能直接用 `\s`：那会把换行也吃进来。 */
const HWS = '[ \\t\\u00a0\\u3000]'
/** 行首前缀：可选的 Markdown 标题井号。行首分支把它一起吃掉，
 *  否则 `### **计划**` 会把 `###` 残留到上一节正文里。 */
const HEAD = `^${HWS}*(?:#{1,6}${HWS}*)?`
/** 行首裸关键词直接从别名表派生（不手写第二份词表）；空白按 `\s+` 放宽。 */
const KEYWORDS = Object.keys(ALIASES).map((key) => key.replace(/\s+/g, '\\s+')).join('|')
/** 标记形态：行首「标题 + 粗体/括号/裸关键词」、正文中的「括号/粗体」。
 *  行首分支排在前，保证 `### **计划**` 先整体命中而不是只命中粗体。 */
const MARKER_RE = new RegExp([
  `${HEAD}\\*\\*${HWS}*([^*\\n]{1,24}?)${HWS}*\\*\\*`,
  `${HEAD}[「【《]${HWS}*([^」】》\\n]{1,24}?)${HWS}*[」】》]`,
  `[「【《]${HWS}*([^」】》\\n]{1,24}?)${HWS}*[」】》]`,
  `\\*\\*${HWS}*([^*\\n]{1,24}?)${HWS}*\\*\\*`,
  `${HEAD}(${KEYWORDS})${HWS}*(?=[:：]|$)`,
].join('|'), 'gim')

const fenceToken = (index: number): string => `\u0000FENCE${index}\u0000`

/** 围栏代码块内的「注意」不是小节标记：整块先换成哨兵，分节后再原样还原。
 *  否则代码块被拆散，``` 还会变成可见文本。 */
function maskFences(text: string): { masked: string; blocks: string[] } {
  const lines = text.split('\n')
  const masked: string[] = []
  const blocks: string[] = []
  for (let index = 0; index < lines.length; index += 1) {
    const open = /^[ \t]*(`{3,}|~{3,})/.exec(lines[index])
    if (!open) { masked.push(lines[index]); continue }
    const fence = open[1]
    const block = [lines[index]]
    let end = index + 1
    for (; end < lines.length; end += 1) {
      block.push(lines[end])
      // CommonMark：闭合围栏后只能有空白；代码里的 ```js 不算闭合。
      const close = /^[ \t]*(`{3,}|~{3,})[ \t]*$/.exec(lines[end])
      if (close && close[1][0] === fence[0] && close[1].length >= fence.length) {
        end += 1
        break
      }
    }
    blocks.push(block.join('\n'))
    masked.push(fenceToken(blocks.length - 1))
    index = end - 1
  }
  return { masked: masked.join('\n'), blocks }
}

function restoreFences(text: string, blocks: string[]): string {
  return blocks.reduce(
    (out, block, index) => out.split(fenceToken(index)).join(block),
    text,
  )
}

function kindOf(raw: string): PlanSummarySection['kind'] {
  // `**计划：**` 这类把冒号写进标记里的形态也认；全角/半角都去。
  const key = raw.trim().replace(/[:：]+$/, '').trim().toLowerCase().replace(/\s+/g, ' ')
  return ALIASES[key] ?? 'other'
}

/**
 * 把 summary 切成小节：标记之前的前言归 `other`，每个标记之后到下一个标记
 * 之前是正文。空正文丢弃（避免只剩一个空标题）；没有任何标记时整段归 `other`。
 */
export function splitPlanSummary(summary: string | null | undefined): PlanSummarySection[] {
  // NUL 是围栏哨兵专用字符：先剥掉，模型文本无法伪造 fenceToken。
  const text = (summary ?? '').replace(/\u0000/g, '').replace(/^\ufeff/, '').replace(/\r\n?/g, '\n')
  if (!text.trim()) return []
  const { masked, blocks } = maskFences(text)

  const hits: Array<{ start: number; end: number; kind: PlanSummarySection['kind'] }> = []
  for (const match of masked.matchAll(MARKER_RE)) {
    // 每个分支各有一个捕获组，取第一个实际命中的那个。
    const raw = match.slice(1).find((value) => value != null) ?? ''
    const kind = kindOf(raw)
    if (kind === 'other') continue
    const start = match.index ?? 0
    hits.push({ start, end: start + match[0].length, kind })
  }

  // 同一位置可能被多种标记形态命中（如 `**计划**` 同时被粗体与行首规则匹配）；
  // 保留先出现且更长的那个，避免正文被吃掉半截。
  const markers = hits
    .sort((a, b) => a.start - b.start || b.end - a.end)
    .filter((hit, index, list) => index === 0 || hit.start >= list[index - 1].end)

  if (!markers.length) return [{ kind: 'other', body: restoreFences(masked, blocks).trim() }]

  const sections: PlanSummarySection[] = []
  const preamble = restoreFences(masked.slice(0, markers[0].start), blocks).trim()
  if (preamble) sections.push({ kind: 'other', body: preamble })

  markers.forEach((marker, index) => {
    const next = markers[index + 1]
    // `「将执行」：` 的冒号在标记外，属于分隔符而不是正文。
    const body = restoreFences(
      masked.slice(marker.end, next ? next.start : masked.length), blocks,
    ).replace(/^[:：]\s*/, '').trim()
    if (body) sections.push({ kind: marker.kind as 'plan' | 'steps' | 'note', body })
  })
  return sections
}

/*
 * 模型偶尔把编号列表压成一行（用户实拍：「1. …。2. …。3. …」）。
 * marked 只把行首编号识别成列表，后续 "2." 留在段落里；单项列表又被
 * 「去序号噪声」规则压平，于是 "1." 消失、2/3/4 挤成一段。
 * 这里在渲染前拆回多行，**只拆连续递增的序号序列**（1→2→3…）：不连续
 * 就不拆，「3. 0 版本」「11. 16」「3. 5 秒」这类小数/日期不会被误当成列表
 * 数字。标记必须出现在行首或句读标点之后，且不能是更长数字的一部分
 * （2026. 11 的 "26." 不算）。围栏代码块先屏蔽，块内文本逐字保留。
 */
const MARKER = /(\d{1,2})(?:[.、)][ \t\u00a0\u3000]|）[ \t\u00a0\u3000]*)/g
const HWS_CHAR = /[ \t\u00a0\u3000]/
const INLINE_SEPARATORS = new Set(['。', '；', ';', '！', '!', '？', '?', '，', ',', '：', ':'])

interface InlineMarker {
  num: number
  start: number
  end: number
  /** 标记前那枚标点的下一个下标（拆行位置）；标记在正文开头时为 null。 */
  breakAt: number | null
}

/** 标记所在行是否有表格/行内代码：表格行与反引号跨度里的编号不是列表分项。 */
function lineRejectsMarker(body: string, start: number): boolean {
  const lineStart = body.lastIndexOf('\n', start - 1) + 1
  const lineEnd = body.indexOf('\n', start)
  const line = body.slice(lineStart, lineEnd < 0 ? body.length : lineEnd)
  if (/^[ \t]*\|/.test(line)) return true
  // 同一行内反引号计数为奇数 = 标记落在行内代码里。
  const ticks = line.slice(0, start - lineStart).match(/`/g)?.length ?? 0
  return ticks % 2 === 1
}

function findInlineMarkers(body: string): InlineMarker[] {
  const markers: InlineMarker[] = []
  for (const match of body.matchAll(MARKER)) {
    const start = match.index ?? 0
    if (start > 0 && /\d/.test(body[start - 1])) continue
    if (lineRejectsMarker(body, start)) continue
    let cursor = start - 1
    while (cursor >= 0 && HWS_CHAR.test(body[cursor])) cursor -= 1
    if (cursor < 0) {
      markers.push({ num: Number(match[1]), start, end: start + match[0].length, breakAt: null })
      continue
    }
    if (!INLINE_SEPARATORS.has(body[cursor])) continue
    markers.push({
      num: Number(match[1]),
      start,
      end: start + match[0].length,
      breakAt: cursor + 1,
    })
  }
  return markers
}

/** 取最长的「从 1 开始 + 序号连续 + 中间有正文」序列；不足两项就不值得拆。
 *  必须从 1 开始：`1. 先备份。3. 0 版本，4. 0 版本` 里的 `3/4` 也递增，
 *  但那是版本号不是列表项；一旦拆进 <ol>，浏览器会重新编号（3.0 → 2.0）。 */
function longestAscendingRun(markers: InlineMarker[], body: string): InlineMarker[] {
  let best: InlineMarker[] = []
  let run: InlineMarker[] = []
  for (const marker of markers) {
    const previous = run[run.length - 1]
    const continues = previous !== undefined
      && marker.num === previous.num + 1
      && body.slice(previous.end, marker.start).trim().length > 0
    if (!continues) run = []
    run.push(marker)
    if (run[0].num === 1 && run.length > best.length) best = [...run]
  }
  return best
}

/** CommonMark 的列表标记只认 ASCII「.」「)」+ 半角空格；模型写出的全角
 *  空格/NBSP/「、」「）」都不会成为列表，序号会被当成普通文字（首项还会
 *  被单项列表压平规则吃掉）。而且同一列表内不允许混用「.」和「)」——
 *  混用会被拆成两个列表，前一个单项列表又被压平。同一递增序列内统一
 *  规范成「数字. 」：数字与顺序不变，只改分隔符。 */
function normalizeMarker(raw: string, num: number): string {
  return /^\d{1,2}\. $/.test(raw) ? raw : `${num}. `
}

export function splitInlineNumberedList(body: string): string {
  // 与 splitPlanSummary 同口径：先剥 NUL，伪造哨兵无法命中 fenceToken。
  const source = body.replace(/\u0000/g, '')
  const { masked, blocks } = maskFences(source)
  const run = longestAscendingRun(findInlineMarkers(masked), masked)
  if (run.length < 2) return body
  let out = ''
  let cursor = 0
  for (const marker of run) {
    if (marker.breakAt !== null) {
      out += masked.slice(cursor, marker.breakAt) + '\n'
    } else {
      out += masked.slice(cursor, marker.start)
    }
    out += normalizeMarker(masked.slice(marker.start, marker.end), marker.num)
    cursor = marker.end
  }
  return restoreFences(out + masked.slice(cursor), blocks)
}

/**
 * 渲染成文档 HTML：每个已知小节 = 小标题 + 缩进正文；无标记的摘要保留为一个
 * 普通正文块，视觉与改造前一致（不强行塞标题）。
 */
export function renderPlanSummaryDoc(
  summary: string | null | undefined,
  labels: PlanSummaryLabels,
): string {
  const sections = splitPlanSummary(summary)
  if (!sections.length) return ''
  return sections.map((section) => {
    const body = renderAssistantMarkdown(splitInlineNumberedList(section.body))
    if (section.kind === 'other') {
      return `<div class="tsc-doc-body tsc-doc-body--plain">${body}</div>`
    }
    return `<section class="tsc-doc-sec"><p class="tsc-doc-title">${escapeHtmlFull(labels[section.kind])}</p><div class="tsc-doc-body">${body}</div></section>`
  }).join('')
}
