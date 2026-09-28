<!--
  PickableBodyBox：可拾取的正文预览（点值回填 + 拖选子串推导正则）。

  **薄壳**：展示全部委托 `BodyPreviewBox`（行号 / 折叠 / 配色 / 三条上限
  都在那儿，一个字都不复制）。本组件只做三件事：

  1. 把 `pickable` 透传给 BodyPreviewBox（→ JsonTreeView 给叶子落 `data-jpath`）
  2. 在**自己这层**挂 hover / mouseup，处理「点值」与「拖选」
  3. 维护底部 note 条：hover 提示、推导结果预览、「应用 / 用整值」

  监听挂在祖先上就够了（选区一定在树内），所以不必改 JsonTreeView 的渲染。

  ### 为什么拖选推导出来的正则不自动 emit
  规格 §4.2.2 步骤 5：同一段文字在结果里出现多次时，前缀转义就没有意义了，
  推导**必然可能猜错**。所以推导结果只进 note 条，用户点「应用」才 emit
  `pick-range`（「用整值」则退化成纯 JSONPath 的 `pick`，不写 regex）。

  ### 为什么原值不从 DOM 之外另找
  值 span 的 `textContent` 就是它的渲染文本：字符串叶子渲染 `JSON.stringify(v)`
  （带引号带转义），数字/布尔/null 渲染 `String(v)` —— 两者 `JSON.parse` 都能
  还原同一个值。所以**不需要**给 JsonTreeView 加 `data-jval`（那会给所有
  pickable 场景的每个叶子再加一个属性，字符串叶子还会把整段值塞进 DOM 属性）。

  ### 纯文本 body（规格 §4.7 裁决 A 案）
  `format` 落到 text 时整棵树不存在，JsonTreeView 走 `v-html` 行号分支，
  一个 `data-jpath` 都没有 —— 而 `text/plain`、form-urlencoded、纯 JWT 串
  恰恰是拖选抠一段最有价值的场景。故把每行 `.jt-text-line` 当作**虚拟叶子**：
  `path` 恒为 `$.body`，单击取整行，单行内拖选才走推导，跨行不生成正则。
-->
<template>
  <div
    class="pbb"
    :onMouseover="pickable ? onOver : undefined"
    :onMouseleave="pickable ? onLeave : undefined"
    :onMouseup="pickable ? onUp : undefined"
  >
    <body-preview-box
      :text="text" :format="format" :max-height="maxHeight"
      :empty-text="emptyText" :pickable="pickable"
    />
    <!-- note 条：hover 提示 / 推导结果 / 不可用说明。样式照 JsonTreeView 的 .jtree-note -->
    <p class="pbb-note">
      <template v-if="pending">
        <span class="pbb-txt">{{ pending.detail.path }}</span>
        <span class="pbb-txt">选中 <code :title="pending.detail.selected">{{ cut(pending.detail.selected) }}</code></span>
        <span class="pbb-txt">前缀 <code :title="pending.prefix">{{ cut(pending.prefix) || '（无）' }}</code></span>
        <span class="pbb-txt">推导正则 <code :title="pending.detail.regex">{{ cut(pending.detail.regex) }}</code></span>
        <span v-if="pending.warn" class="pbb-warn">{{ pending.warn }}</span>
        <button type="button" class="pbb-btn" @click="applyPending">应用</button>
        <button type="button" class="pbb-btn" @click="useWholeValue">用整值</button>
      </template>
      <template v-else>{{ hintText }}</template>
    </p>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import BodyPreviewBox from './BodyPreviewBox.vue'
import {
  deriveSubstringRegex, renderedToSourceOffsets,
  type PickDetail, type PickRangeDetail,
} from '@/utils/pickRule'

const props = withDefaults(
  defineProps<{
    /** 原始文本 */
    text: string
    /** 强制格式；默认 auto 按内容嗅探 */
    format?: 'auto' | 'json' | 'xml' | 'html' | 'text'
    /** 盒子最大高度（超出内部滚动） */
    maxHeight?: string
    /** 空文本占位 */
    emptyText?: string
    /**
     * 正文因超长被**前端**截断（`PREVIEW_HIGHLIGHT_MAX` 200KB）。
     * 打开时禁用拖选：前缀是按截断后文本算的，而后端 capture 用的是 1MB 值
     * （规格 §4.7）。单击回填不受影响（纯 JSONPath，与文本长度无关）。
     */
    truncated?: boolean
    /** 拾取总开关。false 时**不挂任何监听**（条件绑定，不是 handler 内短路） */
    pickable?: boolean
  }>(),
  { format: 'auto', maxHeight: '320px', emptyText: '（空）', truncated: false, pickable: true },
)

const emit = defineEmits<{
  pick: [detail: PickDetail]
  'pick-range': [detail: PickRangeDetail]
}>()

/** 可拾取叶子：树里 JsonTreeView 落的 `data-jpath` 值 span，或纯文本的虚拟行 */
const LEAF_SELECTOR = '[data-jpath], .jt-text-line'
/** 折叠箭头 / 行内摘要：点它们会切换折叠，浏览器通常顺带把选区折掉 → 排除 */
const CLICK_EXCLUDE = '.jt-caret, .jt-summary'
/** 退化原文展示（行数过多 / 超 1MB）：一个可拾取叶子都没有 */
const FALLBACK_SELECTOR = '.jtree-fallback'
const TEXT_NODE = 3
/** note 条里单段文本的展示上限：正文可能几百 KB，整段倾倒会把版式冲垮 */
const NOTE_CUT = 160
/**
 * 后端 `apply_capture_regex` 的两条长度上限（`regex_guard.py` 的
 * `MAX_PATTERN_LEN` / `MAX_VALUE_LEN`，都是 8000）。推导结果超了就直说，
 * 别让用户存的时候吃一个 400 再回来猜。
 */
const MAX_PATTERN_LEN = 8_000
const MAX_VALUE_LEN = 8_000

/** 悬停中的叶子（note 条提示用） */
const hover = ref<PickDetail | null>(null)
/** 悬停处是退化原文展示 → 明确禁用提示，不假装「点值可回填」 */
const hoverBlocked = ref(false)
/** 拖选推导出来的待落结果：只展示，用户点「应用」才 emit */
const pending = ref<{
  detail: PickRangeDetail
  /** 前缀（原样未转义），给用户核对与原值是否对齐 */
  prefix: string
  warn: string | null
} | null>(null)

/** 纯文本 body 按行切：与 JsonTreeView 的 `text.split('\n')` 同一坐标系 */
const textRows = computed(() => props.text.split('\n'))

watch(() => props.text, () => {
  hover.value = null
  hoverBlocked.value = false
  pending.value = null
})

interface Leaf {
  el: HTMLElement
  path: string
  kind: 'json' | 'text'
  value: unknown
  /** `el.textContent`：叶子显示的文本（拖选坐标系的「渲染」侧） */
  rendered: string
  /** 仅 kind==='text'：正文里对应的**原文行**。取不到就不做拖选推导 */
  raw: string | null
}

/**
 * `.jt-text-line` → 原文对应行。JsonTreeView 的纯文本分支按 `\n` 切行
 * （`splitHighlightedLines` 把行尾 `\r` 去掉），DOM 顺序与 `split('\n')` 一一对应。
 * 退化 `<pre>` 分支里没有这个 class，所以取不到就是「不推导」而不是「猜一行」。
 */
function rawLineAt(el: HTMLElement): string | null {
  // 行号要按「行」在 .jtree-body 里的序号算，不能按 el 在自己父节点里的序号：
  // .jt-text-line 的直接父节点是 .jt-line（它还有 .jt-gutter / .jt-fold 两个兄弟），
  // 在那个 children 里数会数出 2 而不是行号。
  const row = el.closest('.jt-line')
  const parent = row?.parentElement
  if (!row || !parent) return null
  const i = Array.prototype.indexOf.call(parent.children, row)
  if (i < 0) return null
  const raw = textRows.value[i]
  if (raw === undefined) return null
  return raw.endsWith('\r') ? raw.slice(0, -1) : raw
}

/** 事件目标（或选区端点节点）→ 可拾取的叶子；不可拾取返回 null。 */
function leafAt(target: EventTarget | Node | null): Leaf | null {
  const el = target instanceof Element ? target : null
  if (!el) return null
  const leaf = el.closest(LEAF_SELECTOR)
  if (!(leaf instanceof HTMLElement)) return null
  const rendered = leaf.textContent ?? ''
  if (leaf.classList.contains('jt-text-line')) {
    return { el: leaf, path: '$.body', kind: 'text', value: rendered, rendered, raw: rawLineAt(leaf) }
  }
  const path = leaf.getAttribute('data-jpath')
  if (!path) return null
  // 原值由渲染文本反解（见文件头注释）。解析不了的是合成显示文本 —— 路径仍然可用。
  let value: unknown = null
  try {
    value = JSON.parse(rendered)
  } catch {
    value = null
  }
  return { el: leaf, path, kind: 'json', value, rendered, raw: null }
}

/** 选区端点节点 → 它所在的叶子（文本节点取父元素）。 */
function leafFromNode(node: Node): Leaf | null {
  if (node.nodeType === TEXT_NODE) return leafAt(node.parentElement)
  return leafAt(node as unknown as EventTarget)
}

/**
 * 把一个选区端点解析成「相对叶子 span 的文本偏移」，失败返回 null。
 *
 * **承重判定（规格 §4.2.1 第三条）**：行内值 span 只是三个兄弟之一
 * （key + 冒号 + 值 + 可能的逗号），任何触及兄弟的选区
 * `Range.commonAncestorContainer` 都是**行级外层 span** —— 用它写判定式会
 * 永远不成立。这里用 `leaf.contains(container)`：**start / end 两端都必须在
 * 那个 `data-jpath` span 内部**才算数。
 *
 * 偏移不直接取 `startOffset`：叶子内部可能还有元素（纯文本行走 v-html
 * 的 `<span>` 着色），`startOffset` 相对的是**内层**节点。用
 * 「从叶子起点到该端点的 Range 长度」换算，对任意嵌套都成立。
 */
function offsetWithin(leaf: HTMLElement, container: Node, offset: number): number | null {
  if (!leaf.contains(container)) return null
  const r = document.createRange()
  try {
    r.setStart(leaf, 0)
    r.setEnd(container, offset)
  } catch {
    return null
  }
  return r.toString().length
}

function detailOf(leaf: Leaf): PickDetail {
  return { path: leaf.path, value: leaf.value, kind: leaf.kind }
}

function emitPick(leaf: Leaf | null): void {
  pending.value = null
  if (!leaf) return
  emit('pick', detailOf(leaf))
}

/** 选区覆盖了整个值 → 退化成纯 JSONPath 拾取（规格：整值不加正则）。 */
function coversWholeValue(leaf: Leaf, s: number, e: number): boolean {
  const n = leaf.rendered.length
  if (s === 0 && e === n) return true
  // 字符串叶子：只框住引号之间的内容（不含首尾引号）也是「整值」
  return leaf.kind === 'json' && s === 1 && e === n - 1
}

/**
 * 渲染选区 `[s, e)` → 原值坐标下的子串 + §4.2.2 推导的正则。
 * 三道校验，任一不过就放弃（宁可不给，也不给一个静默不匹配的正则）：
 *  1. 选段是合法的 JSON 字符串字面量片段（切在转义中间 → `parse` 失败）
 *  2. 按 `renderedToSourceOffsets` 的约定换算原值区间
 *  3. 换算结果必须与 `JSON.parse` 的解码结果**逐字相同**
 */
function deriveSelection(
  leaf: Leaf, s: number, e: number,
): { selected: string; start: number } | null {
  if (leaf.kind === 'text') {
    // 纯文本行：渲染文本**就是**原值（无引号无转义），偏移是恒等映射。
    // 但前提是这一行确实等于正文里的那一行 —— 退化 `<pre>` 的着色分支
    // 会重排文本（formatXml），此时前缀会算在错的位置上，不推导。
    if (leaf.raw === null || leaf.rendered !== leaf.raw) return null
    const selected = leaf.rendered.slice(s, e)
    return selected ? { selected, start: s } : null
  }
  const original = leaf.value
  // §4.2.1：拖选**仅支持字符串叶子**（数字/布尔/null 没有可抠的子串）
  if (typeof original !== 'string') return null
  // 渲染文本必须就是 JSON.stringify(v)，否则偏移坐标系对不上（合成显示文本）
  if (leaf.rendered !== JSON.stringify(original)) return null
  let decoded: string
  try {
    decoded = JSON.parse('"' + leaf.rendered.slice(s, e) + '"')
  } catch {
    return null
  }
  const map = renderedToSourceOffsets(leaf.rendered, original)
  const srcStart = map[s]
  const srcEnd = map[e - 1]
  if (srcStart === undefined || srcEnd === undefined) return null
  const start = srcStart
  const selected = original.slice(srcStart, srcEnd + 1)
  if (!selected || selected !== decoded) return null
  return { selected, start }
}

function onOver(e: MouseEvent): void {
  const t = e.target
  if (t instanceof Element && t.closest(CLICK_EXCLUDE)) {
    hover.value = null
    return
  }
  const leaf = leafAt(t)
  hover.value = leaf ? detailOf(leaf) : null
  hoverBlocked.value = !leaf && t instanceof Element && t.closest(FALLBACK_SELECTOR) !== null
}

function onLeave(): void {
  hover.value = null
  hoverBlocked.value = false
}

function onUp(e: MouseEvent): void {
  if (e.target instanceof Element && e.target.closest(CLICK_EXCLUDE)) return
  const sel = window.getSelection()
  const range = sel && sel.rangeCount > 0 ? sel.getRangeAt(0) : null
  if (!range || range.collapsed) {
    emitPick(leafAt(e.target))
    return
  }
  // 有选区时以**选区**为准：mouseup 的落点与选区终点未必是同一个叶子
  // （从上一行拖到下一行松开时，落点在下一行而选区跨行）。
  const start = leafFromNode(range.startContainer)
  const end = leafFromNode(range.endContainer)
  if (!start || !end || start.el !== end.el) return
  const s = offsetWithin(start.el, range.startContainer, range.startOffset)
  const t = offsetWithin(end.el, range.endContainer, range.endOffset)
  if (s === null || t === null || t <= s) return
  if (coversWholeValue(start, s, t)) {
    emitPick(start)
    return
  }
  // 截断态禁用拖选：前缀是按截断后文本算的，与后端 1MB 值不符。
  //
  // 这里退化成**整值**拾取而不是什么都不做：浏览器的选区是粘的，上一次拖选留下的
  // 选区会让随后的**普通单击**也带着一个非折叠选区进来（实测 Chromium 点在原选区内
  // 时 mouseup 上 rangeCount 仍是 1、isCollapsed 仍为 false）。若直接 return，
  // 截断态下用户点了值却毫无反应 —— 那是比「多给一个整值回填」严重得多的错。
  // 拖选既已禁用，也就不存在「被覆盖的拖选意图」。
  if (props.truncated) {
    emitPick(start)
    return
  }
  const picked = deriveSelection(start, s, t)
  if (!picked) return
  // 坐标系基准必须是**原值**：json 叶子的原值是 `leaf.value`（不带引号无转义），
  // 纯文本行的原值就是它自己的渲染文本。传 rendered 会让 prefix 整体偏移 1
  // （字符串叶子带首尾引号）—— deriveSubstringRegex 的自检会直接拒掉。
  const source = start.kind === 'json' ? String(start.value) : start.rendered
  const derived = deriveSubstringRegex(source, picked.start, picked.selected)
  if (!derived) return
  // 长度告警按**原值**算：后端 apply_capture_regex 判的是 path 取到的那个值
  const warn = lengthWarn(typeof start.value === 'string' ? start.value : source, derived.regex)
  pending.value = {
    detail: { ...detailOf(start), selected: picked.selected, regex: derived.regex },
    prefix: derived.prefix,
    warn,
  }
}

/** 会被后端拒绝的已知原因；没有就 null（用户看不到多余的告警）。 */
function lengthWarn(value: string, regex: string): string | null {
  if (value.length > MAX_VALUE_LEN) {
    return `所选值 ${value.length} 字符，超出后端正则捕获上限（${MAX_VALUE_LEN}）`
  }
  if (regex.length > MAX_PATTERN_LEN) {
    return `推导的正则 ${regex.length} 字符，超出后端上限（${MAX_PATTERN_LEN}）`
  }
  return null
}

function applyPending(): void {
  if (!pending.value) return
  emit('pick-range', pending.value.detail)
  pending.value = null
}

function useWholeValue(): void {
  const p = pending.value
  if (!p) return
  emit('pick', { path: p.detail.path, value: p.detail.value, kind: p.detail.kind })
  pending.value = null
}

function cut(s: string): string {
  return s.length > NOTE_CUT ? s.slice(0, NOTE_CUT) + `…（共 ${s.length} 字符）` : s
}

const hintText = computed<string>(() => {
  if (!props.text.trim()) return '正文为空，无法按值回填；可在变量行手写正则'
  if (hoverBlocked.value) return '此响应不是 JSON，无法按值回填；可在变量行手写正则'
  const h = hover.value
  if (!h) {
    return props.truncated
      ? '点值回填路径；正文已截断，拖选推导已禁用'
      : '点值回填路径；在字符串值上拖选一段可推导正则'
  }
  return `点击回填：${h.path}${props.truncated ? '（正文已截断，拖选已禁用）' : ''}`
})
</script>

<style scoped>
.pbb-note {
  /* 照抄 JsonTreeView 的 .jtree-note：12px / #9ca3af，位于盒子下方 */
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin: 6px 0 0;
  min-height: 18px;
  font-size: 12px;
  color: #9ca3af;
}
.pbb-txt { white-space: nowrap; }
.pbb-note code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: #d4d4d4;
  background: #1f1f1f;
  border-radius: 3px;
  padding: 0 4px;
  word-break: break-all;
}
.pbb-warn { color: #e6a23c; }
/* 照抄 JsonTreeView 的 .jtree-btn */
.pbb-btn {
  border: none;
  background: transparent;
  color: var(--mp-color-primary, #2563eb);
  font-size: 12px;
  cursor: pointer;
  padding: 0;
}
.pbb-btn:hover { text-decoration: underline; }
/* 可拾取叶子：虚线下划线 + 指针。默认 transparent 常驻是为了 hover 时只改颜色；
   inline 盒的纵向 border 不参与行盒高度计算，所以不会引起版式抖动。 */
.pbb :deep([data-jpath]),
.pbb :deep(.jt-text-line) {
  cursor: pointer;
  border-bottom: 1px dashed transparent;
}
.pbb :deep([data-jpath]:hover),
.pbb :deep(.jt-text-line:hover) { border-bottom-color: rgba(255, 255, 255, 0.45); }
</style>
