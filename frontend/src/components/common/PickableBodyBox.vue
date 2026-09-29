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

  ### 为什么 note 条在 mouseup 的拾取范围之外
  mouseup 挂在 `.pbb` 根上，而 note 条是它的**子元素**。note 条只有 12px 字、
  又有 `min-height: 18px` + `flex-wrap`，文字右侧的空白随手一点就中：浏览器
  顺带折叠选区 → `range.collapsed` → `emitPick(leafAt(noteEl))` → `leafAt`
  返回 null → 而 `emitPick` 无条件 `pending = null`，于是推导结果 /「应用」/
  「用整值」三个 UI 一起消失、什么也不 emit、note 无任何解释。
  更糟的是「应用」按钮**靠运气活着**（点按钮的 mouseup 也冒泡进 onUp，
  今天能用纯粹因为 Chromium 点按钮时不折叠选区）。故 note 条进 `CLICK_EXCLUDE`，
  并在 `onUp` 顶部加一道「mouseup 必须落在预览盒内」的兜底。

  ### 为什么「不可拾取」判据是「整棵树 0 个可拾取叶子」而不是「命中退化 pre」
  合法 XML 也一个叶子都没有：`walkXml*` 从不调 `primitiveVNode`（XML 不参与
  JSONPath 拾取），既无 `[data-jpath]` 也无 `.jt-text-line`。旧判据只认
  `.jtree-fallback`，于是 XML 正文给出一句**假引导**「点值回填路径」，
  照着做什么都不会发生。判据扫 DOM 而非嗅探 props：JSON 树有「全部收起」态，
  收起时 DOM 上确实 0 个叶子、展开后又有，只有扫 DOM 才知道**当下**能否拾取。
-->
<template>
  <div
    ref="rootEl"
    class="pbb"
    :onMouseover="pickable ? onOver : undefined"
    :onMouseleave="pickable ? onLeave : undefined"
    :onMouseup="pickable ? onUp : undefined"
  >
    <body-preview-box
      :text="text" :format="format" :max-height="maxHeight"
      :empty-text="emptyText" :pickable="pickable"
    />
    <!-- note 条：hover 提示 / 推导结果 / 不可用说明。样式照 JsonTreeView 的 .jtree-note。
         pickable=false 时整条不渲染：此时既没挂监听也不可拾取，留一句
         「点值回填路径」是骗人的。 -->
    <p v-if="pickable" class="pbb-note">
      <template v-if="pending">
        <span class="pbb-txt">{{ pending.detail.path }}</span>
        <span class="pbb-txt">选中 <code :title="cut(pending.detail.selected)">{{ cut(pending.detail.selected) }}</code></span>
        <span class="pbb-txt">前缀 <code :title="cut(pending.prefix)">{{ cut(pending.prefix) || '（无）' }}</code></span>
        <span class="pbb-txt">推导正则 <code :title="cut(pending.detail.regex)">{{ cut(pending.detail.regex) }}</code></span>
        <span v-if="pending.warn" class="pbb-warn">{{ pending.warn }}</span>
        <span v-if="deriveFail" class="pbb-warn">{{ deriveFail }}</span>
        <button type="button" class="pbb-btn" @click="applyPending">应用</button>
        <button type="button" class="pbb-btn" @click="useWholeValue">用整值</button>
      </template>
      <template v-else>{{ hintText }}</template>
    </p>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import BodyPreviewBox from './BodyPreviewBox.vue'
import { PREVIEW_HIGHLIGHT_MAX } from '@/utils/highlight'
import {
  deriveSubstringRegex, renderedToSourceOffsets, truncationBlocksDrag,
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
     *
     * **可以不传**：组件内自算（见 `effectiveTruncated`）—— 扫 DOM 判渲染
     * 形态确实是会被 `sliceForPreview` 切片的那两条分支（text / fallback），
     * 再叠加 `text.length > PREVIEW_HIGHLIGHT_MAX`，不必为了一条护栏去改
     * JsonTreeView 让它外抛 `sliceForPreview().truncated`。
     * 传 true 则能在 text 还没超限时**提前**无条件禁用
     * —— 用于宿主已确知正文被上游截断、正文已不在手里的情形。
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
/**
 * 折叠箭头 / 行内摘要 / 底部 note 条：点它们都不是拾取动作 → 排除。
 * note 条尤其重要：它在 mouseup 监听范围内，而空白处随手一点就会
 * 折叠选区走 `emitPick(null)`，把推导结果连同「应用」按钮一起销毁（见文件头）。
 */
const CLICK_EXCLUDE = '.jt-caret, .jt-summary, .pbb-note'
/**
 * 预览盒本体（BodyPreviewBox 的根类名）。`onUp` 的兜底闸门：拾取只可能发生
 * 在盒子内部，落在外面（典型是 note 条的「应用 / 用整值」按钮）根本不是拾取动作。
 * 排除集里哪天漏了 note 也不至于把「应用」按钮的 mouseup 当成拾取。
 */
const BOX_SELECTOR = '.mp-body-box'
/** 退化原文展示（行数过多 / 超 1MB）：一个可拾取叶子都没有 */
const FALLBACK_SELECTOR = '.jtree-fallback'
/**
 * 渲染确实被 `sliceForPreview` 切过的两条分支的产物：切行渲染（`.jt-text-line`）
 * 与退化 `<pre>`（`.jtree-fallback`）。JSON / XML 树分支**不走** `sliceForPreview`
 * （直接从 `props.text` 解析出的值建树），所以这两个 class 都不出现。
 */
const SLICED_RENDER_SELECTOR = '.jt-text-line, .jtree-fallback'
/** JsonTreeView 根：存在即代表「结构或原文已渲染」 */
const TREE_SELECTOR = '.jtree'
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

const rootEl = ref<HTMLElement | null>(null)

/** 悬停中的叶子（note 条提示用） */
const hover = ref<PickDetail | null>(null)
/**
 * 「整个预览盒里一个可拾取叶子都没有」的原因：null = 有叶子可拾取。
 *
 *  - `fallback`：退化成原文 `<pre>`（非法结构 / 行数过多 / 超 1MB）
 *  - `no-leaf`：树渲染了但叶子为 0 —— 合法 XML（walkXml* 从不落 data-jpath），
 *    或收起状态下 DOM 上确实没有叶子
 */
const unavailable = ref<'fallback' | 'no-leaf' | null>(null)
/**
 * 渲染是否走了会被 `sliceForPreview` 切片的 text / fallback 分支（扫 DOM 得到）。
 *
 * **初值 true（保守）**：扫过 DOM 之前一律当作「可能已被切过」—— 护栏只在
 * 「值可能只是正文前缀」时才需要，而在没看到 DOM 时这个可能性无法排除。
 * 宁可先禁掉一次拖选，也不要在真被切过的正文上放出一个对不上的 prefix。
 */
const renderSliced = ref(true)
/**
 * 最近一次「选区确实落在某个值里、但推不出正则」的原因。
 * 静默 return 是最糟的失败形态：用户看到自己有选区，界面却毫无变化，
 * 只能反复重拖。前提 8「宁可不给，也不给一个静默不匹配的正则」的精神
 * 要延伸到「也给个说法」。
 */
const deriveFail = ref<string | null>(null)
/** 拖选推导出来的待落结果：只展示，用户点「应用」才 emit */
const pending = ref<{
  detail: PickRangeDetail
  /** 前缀（原样未转义），给用户核对与原值是否对齐 */
  prefix: string
  warn: string | null
} | null>(null)

/** 纯文本 body 按行切：与 JsonTreeView 的 `text.split('\n')` 同一坐标系 */
const textRows = computed(() => props.text.split('\n'))

/**
 * 真正生效的截断态 = 调用方告知的 `truncated`，**或**「超长 + 渲染确实被切过」。
 *
 * 为什么不只看长度：超长**不等于**被切过。`sliceForPreview` 只在 JsonTreeView 的
 * text / fallback 分支的入参上跑；JSON / XML 树分支直接拿 `props.text` 解析出的值
 * 建树，一字不切 —— 300KB 的合法 JSON，叶子的渲染文本就是完整的
 * `JSON.stringify(v)`，坐标系没坏。旧实现只按长度自算，于是在一棵**完整**的
 * 树上宣称「正文已截断，拖选已禁用」，并把 `[10,20)` 的拖选静默退化成整值 pick：
 * 一条事实错误的用户可见声明 + 静默关掉一项本来可用的功能。
 *
 * 而长度条件本身也不能丢：210KB 纯文本确实被切过，那条路径上算出来的 prefix
 * 是按前 200KB 算的，与后端 1MB 值不符 —— 正是这个护栏要防的事。
 *
 * 判据是「扫 DOM 得到渲染形态」而不是嗅探 `props.format`：auto 模式下
 * 「是 JSON 还是纯文本」要重新 parse 一遍才知道（还会和 JsonTreeView 的嗅探
 * 产生第二处真相），而渲染形态已经写在 DOM 上了 —— 同一份文件里
 * `scanLeaves` 已经是这么判「能不能拾取」的。
 */
const effectiveTruncated = computed(
  () => truncationBlocksDrag({
    explicit: props.truncated,
    textLength: props.text.length,
    maxLen: PREVIEW_HIGHLIGHT_MAX,
    renderSliced: renderSliced.value,
  }),
)

/**
 * 「不可拾取」的判据：**树已渲染但整棵树里 0 个可拾取叶子**。
 *
 * 扫 DOM 而不是嗅探 props：JSON 树有「全部收起」态，此时 DOM 上确实 0 个叶子、
 * 展开后又有 —— 只有扫 DOM 才知道**当下**能不能拾取。折叠是 JsonTreeView 的
 * 内部状态、不可 watch，所以挂一个 MutationObserver 跟着重扫（只读 childList，
 * 一次扫描 O(节点数)，折叠/展开各触发一次）。
 */
function scanLeaves(): void {
  const el = rootEl.value
  if (!el) {
    unavailable.value = null
    // renderSliced 保持保守初值：看不到 DOM 就不撤销护栏
    return
  }
  // 先定「渲染有没有被切片」—— 这是拖选护栏的前提，判据同样只能是 DOM：
  // 只有 JsonTreeView 的 text / fallback 分支的入参过 `sliceForPreview`。
  renderSliced.value = !!el.querySelector(SLICED_RENDER_SELECTOR)
  if (el.querySelector(FALLBACK_SELECTOR)) {
    unavailable.value = 'fallback'
    return
  }
  const rendered = el.querySelector(TREE_SELECTOR)
  unavailable.value = rendered && !el.querySelector(LEAF_SELECTOR) ? 'no-leaf' : null
}

let leafObserver: MutationObserver | null = null
function attachLeafObserver(): void {
  leafObserver?.disconnect()
  leafObserver = null
  const tree = rootEl.value?.querySelector(TREE_SELECTOR)
  if (!tree) return
  leafObserver = new MutationObserver(() => scanLeaves())
  leafObserver.observe(tree, { childList: true, subtree: true })
}

/** 判 XML/HTML：与 JsonTreeView 的嗅探同口径，但只取判 XML 需要的最小信息。
 *  只用来**选文案**（XML 是合法结构、只是不支持按值回填），不参与能力判断。 */
const looksXml = computed<boolean>(() => {
  if (props.format === 'xml' || props.format === 'html') return true
  if (props.format === 'json' || props.format === 'text') return false
  return props.text.trim().startsWith('<')
})

watch(
  [() => props.text, () => props.format, () => props.pickable, () => props.truncated],
  () => {
    hover.value = null
    unavailable.value = null
    pending.value = null
    deriveFail.value = null
    // 重扫要等子组件（JsonTreeView）把新树渲染完
    void nextTick(() => {
      scanLeaves()
      attachLeafObserver()
    })
  },
)
onMounted(() => {
  scanLeaves()
  attachLeafObserver()
})
onBeforeUnmount(() => {
  leafObserver?.disconnect()
  leafObserver = null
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
  // 点到非值上（花括号 / 标点 / 盒子空白）**不是**拾取动作：一个字都不动。
  // 无条件清 pending 会让用户已经推导好的结果被一次误点销毁 ——
  // 推导结果 /「应用」/「用整值」三个 UI 一起消失且不给任何解释
  // （与 note 条落在 mouseup 范围内是同一类缺陷）。
  if (!leaf) return
  pending.value = null
  deriveFail.value = null
  emit('pick', detailOf(leaf))
}

/**
 * 选区覆盖了整个值 → 退化成纯 JSONPath 拾取（规格：整值不加正则）。
 *
 * 字符串叶子的渲染文本带首尾引号，所以「整值」有两种框法：从 `[0,n)` 全框，
 * 或只框引号之间的 `[1,n-1)`。判据放宽成 `s <= 1 && e >= n-1` 是为了吃掉
 * **从值的左边缘往右拖**这个最自然的手势：起点正好落在开引号那个字符格上
 * （渲染成 `[0,5)`，只与可用的 `[1,5)` 差一个字符），旧判据一个都认不出来，
 * 于是落进 `deriveSelection` 被 `JSON.parse('"' + slice + '"')` 判为非法片段 →
 * 静默无反应。`e >= n-1` 同理吃掉「连收引号一起框」（`[1,n)`）。
 *
 * 必须先确认是**字符串**叶子：数字/布尔/null 的渲染文本没有引号，
 * `e >= n-1` 会把「框住 1234 却整值回填 12345」这种误判放进来。
 */
function coversWholeValue(leaf: Leaf, s: number, e: number): boolean {
  const n = leaf.rendered.length
  if (s === 0 && e === n) return true
  if (leaf.kind !== 'json' || typeof leaf.value !== 'string') return false
  return s <= 1 && e >= n - 1
}

/** 推导的结果，或一句用户能懂的原因。**不返回裸 null**：静默是最糟的失败形态。 */
type DeriveResult =
  | { ok: true; selected: string; start: number }
  | { ok: false; reason: string }

/** 推导失败时附带的可执行下一步（不给结论也要给路） */
const FAIL_NEXT = '；可改为框住整个值，或直接点该值整值回填'
const FAIL_CROSS = '选区没有落在同一个值上，无法推导；请只在一个值内部拖选'

/**
 * 把渲染选区 `[s, e)` → 原值坐标下的子串。任一道校验不过就**带着原因**放弃
 * （宁可不给，也不给一个静默不匹配的正则）：
 *  1. 选段是合法的 JSON 字符串字面量片段（切在转义中间 → `parse` 失败）
 *  2. 按 `renderedToSourceOffsets` 的约定换算原值区间
 *  3. 换算结果必须与 `JSON.parse` 的解码结果**逐字相同**
 */
function deriveSelection(leaf: Leaf, s: number, e: number): DeriveResult {
  if (leaf.kind === 'text') {
    // 纯文本行：渲染文本**就是**原值（无引号无转义），偏移是恒等映射。
    // 但前提是这一行确实等于正文里的那一行 —— 退化 `<pre>` 的着色分支
    // 会重排文本（formatXml），此时前缀会算在错的位置上，不推导。
    if (leaf.raw === null) {
      return { ok: false, reason: '这一行是原文展示，坐标系对不上原正文，无法推导' + FAIL_NEXT }
    }
    if (leaf.rendered !== leaf.raw) {
      return { ok: false, reason: '选中的是重排后的展示文本，与原文不一致，无法推导' }
    }
    const selected = leaf.rendered.slice(s, e)
    if (!selected) return { ok: false, reason: '选段为空，无法推导' }
    return { ok: true, selected, start: s }
  }
  const original = leaf.value
  // §4.2.1：拖选**仅支持字符串叶子**（数字/布尔/null 没有可抠的子串）
  if (typeof original !== 'string') {
    return { ok: false, reason: '该值不是字符串，无法按子串推导（数字/布尔/null 没有可抠的子串）' + FAIL_NEXT }
  }
  // 渲染文本必须就是 JSON.stringify(v)，否则偏移坐标系对不上（合成显示文本）
  if (leaf.rendered !== JSON.stringify(original)) {
    return { ok: false, reason: '该值的展示文本与原值不一致，无法推导' }
  }
  let decoded: string
  try {
    decoded = JSON.parse('"' + leaf.rendered.slice(s, e) + '"')
  } catch {
    return { ok: false, reason: '选段从开引号起或切在引号/转义中间，不是合法的 JSON 片段，无法推导' + FAIL_NEXT }
  }
  const map = renderedToSourceOffsets(leaf.rendered, original)
  const srcStart = map[s]
  const srcEnd = map[e - 1]
  if (srcStart === undefined || srcEnd === undefined) {
    return { ok: false, reason: '选段切在转义中间，无法换算回原值' }
  }
  const start = srcStart
  const selected = original.slice(srcStart, srcEnd + 1)
  if (!selected) return { ok: false, reason: '选段为空，无法推导' }
  if (selected !== decoded) {
    // 这是内部自检（换算结果必须与解码结果逐字相同），理论上不可达；真到了
    // 这里只说事实 + 下一步，不把「宁可不给」这类设计理由写进用户界面。
    return { ok: false, reason: '选段与原值对不上，无法推导' + FAIL_NEXT }
  }
  return { ok: true, selected, start }
}

function onOver(e: MouseEvent): void {
  const t = e.target
  if (t instanceof Element && t.closest(CLICK_EXCLUDE)) {
    hover.value = null
    return
  }
  const leaf = leafAt(t)
  hover.value = leaf ? detailOf(leaf) : null
}

function onLeave(): void {
  hover.value = null
}

function onUp(e: MouseEvent): void {
  // 折叠箭头 / 行内摘要 / note 条：不是拾取动作，连「清掉旧结果」都不做。
  if (e.target instanceof Element && e.target.closest(CLICK_EXCLUDE)) return
  // 兜底闸门：拾取只可能发生在预览盒**内部**。note 条的「应用 / 用整值」
  // 在盒外，它们的 mouseup 会冒泡进来 —— 走 emitPick(null) 会先把 pending
  // 清掉，applyPending() 的 `if (!pending.value) return` 直接空转，
  // 主 CTA 静默失效（今天能工作只是因为 Chromium 点按钮时不折叠选区）。
  // 这样即使将来 note 的 class 改了，这道闸门也不会漏。
  if (!(e.target instanceof Element) || !e.target.closest(BOX_SELECTOR)) return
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
  if (!start || !end || start.el !== end.el) {
    deriveFail.value = FAIL_CROSS
    return
  }
  const s = offsetWithin(start.el, range.startContainer, range.startOffset)
  const t = offsetWithin(end.el, range.endContainer, range.endOffset)
  if (s === null || t === null || t <= s) {
    deriveFail.value = s === null || t === null
      ? '选区边界不在这个值内部，无法推导' + FAIL_NEXT
      : '选区是空的（起点落在终点之后），无法推导'
    return
  }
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
  if (effectiveTruncated.value) {
    emitPick(start)
    return
  }
  // 走到这里说明用户确实在一个值里拖了选区：上一条失败说明作废
  deriveFail.value = null
  const picked = deriveSelection(start, s, t)
  if (!picked.ok) {
    deriveFail.value = picked.reason
    return
  }
  // 坐标系基准必须是**原值**：json 叶子的原值是 `leaf.value`（不带引号无转义），
  // 纯文本行的原值就是它自己的渲染文本。传 rendered 会让 prefix 整体偏移 1
  // （字符串叶子带首尾引号）—— deriveSubstringRegex 的自检会直接拒掉。
  const source = start.kind === 'json' ? String(start.value) : start.rendered
  const derived = deriveSubstringRegex(source, picked.start, picked.selected)
  if (!derived) {
    deriveFail.value = '推导失败（选段与原值对不上），未生成正则；可改为框住整个值，或直接点该值整值回填'
    return
  }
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
  deriveFail.value = null
}

function useWholeValue(): void {
  const p = pending.value
  if (!p) return
  emit('pick', { path: p.detail.path, value: p.detail.value, kind: p.detail.kind })
  pending.value = null
  deriveFail.value = null
}

/** note 条里单段文本的展示上限：`cut()` 同时用于可见文本与 `:title`。
 *  title 拿原串时，一段几百 KB 的选段会往 DOM 里塞超长属性。 */
function cut(s: string): string {
  return s.length > NOTE_CUT ? s.slice(0, NOTE_CUT) + `…（共 ${s.length} 字符）` : s
}

const hintText = computed<string>(() => {
  // 曾经这里有一道 `if (!props.pickable) return ''`：不可达（note 本身是
  // `v-if="pickable"`，pickable=false 时整条都不渲染），已删。
  if (!props.text.trim()) return '正文为空，无法按值回填；可在变量行手写正则'
  if (unavailable.value === 'fallback') return '此响应不是 JSON，无法按值回填；可在变量行手写正则'
  if (unavailable.value === 'no-leaf') {
    // XML 是**合法结构**，只是不参与 JSONPath 拾取 —— 文案必须与上面的
    // 「不是 JSON」区分开，否则用户会去查自己写错的 XML。
    return looksXml.value
      ? '正文是 XML/HTML，不支持按值回填；可在变量行手写正则'
      : '此响应里没有可拾取的值（空结构或全部收起）；可展开后再点值，或在变量行手写正则'
  }
  const h = hover.value
  if (h) {
    return `点击回填：${h.path}${effectiveTruncated.value ? '（正文已截断，拖选已禁用）' : ''}`
  }
  if (deriveFail.value) return deriveFail.value
  return effectiveTruncated.value
    ? '点值回填路径；正文已截断，拖选推导已禁用'
    : '点值回填路径；在字符串值上拖选一段可推导正则'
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
