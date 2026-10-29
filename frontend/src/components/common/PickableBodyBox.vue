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

  ### 框选范围随「行」的模式变（2026-09-30，规格 §5.1）
  宿主要把 `captureTargets.dragTarget(row)` 的结果传进来（`targetKind`）：
  - `value`（缺省，= 存量行为）：正则跑在**那个解码后的值**上，只能框在值内部，
    坐标过 `renderedToSourceOffsets`（非线性映射，**一个字都不动**）
  - `document`：正则跑在**整段规范文本 T** 上（只填正则模式），框选**不限范围**、
    含跨行；坐标是**恒等**映射 —— 选区本身就是 T 的子串（零缩进，见 JsonTreeView
    的缩进是 CSS 不是文字）。产出的正则一律走 `synthRegexFromSelection`。
  两种模式的**截断闸都生效**（规格 §3.5）：正文被切过就一律不给推导，否则用户拿着
  截断视图推导、匹配的是全文。

  ### 为什么「应用」是一道闸而不是一句提醒（规格 §5.4）
  推导出来的正则**必然可能猜错**（同一段文字在结果里出现多次时，前缀锚定就没有
  意义）。所以 note 条给它打「猜的」标记，且**测试跑过之前「应用」是禁用的** ——
  不可绕过：判据在 `captureTargets.applyGateOpen`（纯函数，有断言），测试由宿主
  注入的 `testDerived` 提供（宿主才有样例与项目上下文），组件只负责把闸门守住。
  测试必须跑在**与规则将来会匹配的同一段文字**上，否则这道闸是假的。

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
         「点值回填路径」是骗人的。常态（没 hover、没推导、无不可用原因）同样
         整条不渲染 —— 判据在 noteVisible。 -->
    <p v-if="noteVisible" class="pbb-note">
      <template v-if="pending">
        <!-- 只填正则模式：作用对象是整段规范正文，没有「路径」也没有「前缀」两栏 -->
        <span v-if="isDocumentPending" class="pbb-txt">{{ t('pickBox.docTarget') }}</span>
        <span v-else class="pbb-txt">{{ pending.detail.path }}</span>
        <span class="pbb-txt">{{ t('pickBox.selectedLabel') }} <code :title="cut(pending.detail.selected)">{{ cut(pending.detail.selected) }}</code></span>
        <span v-if="!isDocumentPending" class="pbb-txt">{{ t('pickBox.prefixLabel') }} <code :title="cut(pending.prefix)">{{ cut(pending.prefix) || t('pickBox.none') }}</code></span>
        <!-- 容错 / 精确（规格 §3.1）：唯一的取舍是「组内按形状泛化」还是「逐字锁死」。
             切完闸门必复位 —— 换出来的是一条没测过的新正则。 -->
        <span v-if="!isDocumentPending && canSwitchMode" class="pbb-txt">{{ t('pickBox.modeLabel') }}
          <button
            type="button" class="cc-link" :class="{ 'is-on': pending.mode === 'shape' }"
            :title="t('pickBox.shapeTip')"
            @click.stop="switchMode('shape')"
          >{{ t('pickBox.shape') }}</button>
          <button
            type="button" class="cc-link" :class="{ 'is-on': pending.mode === 'literal' }"
            :title="t('pickBox.literalTip')"
            @click.stop="switchMode('literal')"
          >{{ t('pickBox.literal') }}</button>
        </span>
        <span class="pbb-txt">{{ t('pickBox.derivedRegex') }} <code :title="cut(pending.detail.regex)">{{ cut(pending.detail.regex) }}</code></span>
        <!-- 「猜的」标记：推导**必然可能猜错**，这不是免责声明而是对抗它的闸（规格 §5.4） -->
        <span class="pbb-guess" :title="t('pickBox.guessTip')">{{ t('pickBox.guess') }}</span>
        <span v-if="pending.warn" class="pbb-warn">{{ pending.warn }}</span>
        <span v-if="deriveFail" class="pbb-warn">{{ deriveFail }}</span>
        <span v-if="pending.testMsg" :class="pending.gate.ok ? 'pbb-ok' : 'pbb-warn'">{{ pending.testMsg }}</span>
        <span v-if="!pending.gate.tested && !pending.testMsg" class="pbb-warn">{{ t('pickBox.testFirst') }}</span>
        <button type="button" class="pbb-btn" :disabled="testBusy || !testDerived" @click="testPending">{{ t('pickBox.test') }}</button>
        <button
          type="button" class="pbb-btn" :class="{ 'is-off': !applyOpen }"
          :disabled="!applyOpen" @click="applyPending"
        >{{ t('pickBox.apply') }}</button>
        <button v-if="!isDocumentPending" type="button" class="pbb-btn" @click="useWholeValue">{{ t('pickBox.wholeValue') }}</button>
      </template>
      <template v-else>{{ hintText }}</template>
    </p>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import BodyPreviewBox from './BodyPreviewBox.vue'
import { PREVIEW_HIGHLIGHT_MAX } from '@/utils/highlight'
import {
  deriveSubstringRegex, renderedToSourceOffsets, truncationBlocksDrag, synthRegexFromSelection,
  verifyDerived, type DeriveMode, type PickDetail, type PickRangeDetail,
} from '@/utils/pickRule'
import {
  applyGateOpen, canonicalTextFromSource,
  type DerivedGate, type DerivedTestRequest, type DerivedTestResult,
  crossLineRefusal,
} from '@/utils/captureTargets'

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
    /**
     * 框选范围（`utils/captureTargets` 的 `dragTarget` 结果，由宿主按**行**算出来）。
     *
     * 缺省 `'value'` = 存量行为：一个字都不变。任何没显式传这个 prop 的使用方
     * 拿到的都是改造前的那套交互 —— 新模式必须由宿主显式要。
     * `'none'` 与 `'value'` 在组件里同义（都走值内推导）：它表示「这一行还不构成
     * 只填正则的行」，而不是「不给推导入口」。
     */
    targetKind?: 'value' | 'document' | 'none'
    /**
     * 活动行的**路径**，只用于跨行选区被拒时的那句提示
     * （`captureTargets.crossLineRefusal`）—— 让用户能对上自己在填什么。
     *
     * 不传就退化成「路径为空」那条文案，功能不受影响：判据只读它来措辞，
     * 不读它来判定能不能推导（那是 `targetKind` 与 `start.el === end.el`）。
     */
    targetPath?: string
    /**
     * 测一条推导产物（规格 §5.4 的闸）。宿主注入 —— 只有宿主有样例与项目上下文
     * （后端求值接口要 projectId；只填正则模式要在预览那段 T 上本地求值）。
     *
     * 不传时「测试」是禁用的、「应用」永远打不开：宁可不给一条正则，也不给一条
     * 没测过的。测试必须跑在**与规则将来会匹配的同一段文字**上。
     */
    testDerived?: (req: DerivedTestRequest) => Promise<DerivedTestResult> | DerivedTestResult
  }>(),
  {
    format: 'auto', maxHeight: '320px', emptyText: '',
    truncated: false, pickable: true, targetKind: 'value', targetPath: '',
  },
)

const { t } = useI18n()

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
/** 行 / 代码格 / 行容器：只填正则模式下按行拼出 T 时用（见 `treeText`） */
const ROW_SELECTOR = '.jt-line'
const CODE_SELECTOR = '.jt-code'
const TREE_BODY_SELECTOR = '.jtree-body'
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
  /** 前缀（原样未转义），给用户核对与原值是否对齐。document 模式恒为 '' */
  prefix: string
  /**
   * 推导的**坐标系基准**（原值）与选段起点。`switchMode` 要靠它重算另一模式的
   * 产物 —— 而 `detail` 里只有算好的 regex，没有原料，重算就无从谈起。
   * document 模式（只填正则）恒为 `null`：那条路由 `synthRegexFromSelection` 推导，
   * 锚在键上，本来就没有「容错 / 精确」之分。
   */
  source: string | null
  selStart: number
  /** 捕获组里放什么：容错=同类段字符类，精确=选段字面量（规格 §3.1） */
  mode: DeriveMode
  /**
   * 长度告警的**判长对象**（原值），存下来是为了 `switchMode` 能用**同一个**
   * 对象重算 —— `lengthWarn` 对字符串与非字符串走的是两条判据，传错对象
   * 就会拿模式长度去套值上限（那是撒谎）。
   */
  warnValue: string | null
  warn: string | null
  /** 「应用」闸的状态：测过没有 / 有没有命中（判据在 captureTargets.applyGateOpen） */
  gate: DerivedGate
  /** 测试结论（一句人话；不给引擎原文、不给英文异常类名） */
  testMsg: string | null
  /** 那次测试的命中数（0 = 没测过 / 没命中）。落库那一步还要再判一次 */
  testedHits: number
} | null>(null)
/** 只填正则模式（正则跑在整段 T 上）：note 条与 payload 都据此分派 */
const documentMode = computed(() => props.targetKind === 'document')
const isDocumentPending = computed(() => pending.value?.detail.scope === 'document')
/** 能不能切容错/精确：只有「有 path」那条推导有原料（`source`）可重算 */
const canSwitchMode = computed(() => pending.value?.source != null)
/** 「应用」能不能点：测试跑过**且**有命中。判据只有 captureTargets.applyGateOpen 一处 */
const applyOpen = computed(() => applyGateOpen(pending.value?.gate ?? { tested: false, ok: false }))
const testBusy = ref(false)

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
  [
    () => props.text, () => props.format, () => props.pickable, () => props.truncated,
    // 模式一换，之前那条推导产物的闸门状态就作废了：它是按**另一种**作用对象
    // 测的（值 vs 整段 T），留着等于给另一条正则开了后门。
    () => props.targetKind,
  ],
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
 * 树渲染出来的整段文字：所有 `.jt-code` 的 textContent，**行间补一个 `\n`**。
 *
 * 这一段就是规格 §3.1 的 T（实测：db_query 真实结果 18 行 0 不一致）。
 * 行的顺序取 DOM 顺序，缩进不在文字里（缩进是 `.jt-gs` 的 CSS 宽度），
 * 所以拼出来的与用户眼睛看到的、与后端 `canonical_text` 逐字相同。
 */
function treeText(): string | null {
  const root = rootEl.value
  if (!root) return null
  const lines = Array.from(root.querySelectorAll(TREE_BODY_SELECTOR + ' ' + CODE_SELECTOR))
  if (!lines.length) return null
  return lines.map((el) => el.textContent ?? '').join('\n')
}

/**
 * 选区端点 → 它在 `treeText()` 里的偏移。端点不在某行 `.jt-code` 内部就 null。
 *
 * ### 为什么不用 `Range.toString()` / `Selection.toString()` 当选区文本
 * **实测（Chromium，5173 真实组件）**：`Selection.toString()` 带行末 `\n`，
 * 而 `Range.toString()` **不带**（块级元素之间不插换行）—— 同一段选区两个 API
 * 给出两个不同的串，而只有带 `\n` 的那个是 T 的子串。用错 API 的后果不是
 * 「匹配不上」而是**静默地少给一条正则**（选区被判成「不在规范正文里」）。
 * 而 `Selection.toString()` 的这个行为在 Firefox 里按规范是**不插换行**的 ——
 * 靠它就是靠某一家引擎的实现细节。
 *
 * 所以改成自己算偏移：行号（`.jt-code` 在 DOM 里的次序）× 行内字符数，两段拼起来。
 * 行内没有换行，行内偏移用 `Range.toString().length` 量是安全的（这段用法与
 * 上面 `offsetWithin` 是同一条已验证的路）。
 */
function treeOffsetAt(container: Node, offset: number): number | null {
  const root = rootEl.value
  if (!root) return null
  const start: Element | null = container.nodeType === TEXT_NODE
    ? container.parentElement
    : (container as Element)
  const row = start?.closest(ROW_SELECTOR)
  const code = row?.querySelector(CODE_SELECTOR) ?? null
  if (!row || !code || !code.contains(container)) return null
  const lines = Array.from(root.querySelectorAll(TREE_BODY_SELECTOR + ' ' + CODE_SELECTOR))
  const i = lines.indexOf(code)
  if (i < 0) return null
  const r = document.createRange()
  try {
    r.setStart(code, 0)
    r.setEnd(container, offset)
  } catch {
    return null
  }
  const within = r.toString().length
  let base = 0
  for (let k = 0; k < i; k++) base += (lines[k].textContent ?? '').length + 1
  return base + within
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
const failNext = (): string => t('pickBox.failNext')
// 跨行选区被拒的文案在 `captureTargets.crossLineRefusal`（纯函数、可钉）：
// 它要读活动行的路径来措辞，而路径只有宿主有，所以也不能留在组件里当常量。

/** 只填正则模式的推导结果：不需要坐标（恒等映射），只需要一条合成出来的正则。 */
type DeriveDocumentResult =
  | { ok: true; selected: string; regex: string }
  | { ok: false; reason: string }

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
      return { ok: false, reason: t('pickBox.lineNotSource') + failNext() }
    }
    if (leaf.rendered !== leaf.raw) {
      return { ok: false, reason: t('pickBox.displayMismatch') }
    }
    const selected = leaf.rendered.slice(s, e)
    if (!selected) return { ok: false, reason: t('pickBox.emptySelection') }
    return { ok: true, selected, start: s }
  }
  const original = leaf.value
  // §4.2.1：拖选**仅支持字符串叶子**（数字/布尔/null 没有可抠的子串）
  if (typeof original !== 'string') {
    return { ok: false, reason: t('pickBox.notString') + failNext() }
  }
  // 渲染文本必须就是 JSON.stringify(v)，否则偏移坐标系对不上（合成显示文本）
  if (leaf.rendered !== JSON.stringify(original)) {
    return { ok: false, reason: t('pickBox.renderedMismatch') }
  }
  let decoded: string
  try {
    decoded = JSON.parse('"' + leaf.rendered.slice(s, e) + '"')
  } catch {
    return { ok: false, reason: t('pickBox.invalidJsonFragment') + failNext() }
  }
  const map = renderedToSourceOffsets(leaf.rendered, original)
  const srcStart = map[s]
  const srcEnd = map[e - 1]
  if (srcStart === undefined || srcEnd === undefined) {
    return { ok: false, reason: t('pickBox.escapeBoundary') }
  }
  const start = srcStart
  const selected = original.slice(srcStart, srcEnd + 1)
  if (!selected) return { ok: false, reason: t('pickBox.emptySelection') }
  if (selected !== decoded) {
    // 这是内部自检（换算结果必须与解码结果逐字相同），理论上不可达；真到了
    // 这里只说事实 + 下一步，不把「宁可不给」这类设计理由写进用户界面。
    return { ok: false, reason: t('pickBox.decodeMismatch') + failNext() }
  }
  return { ok: true, selected, start }
}

/**
 * 只填正则模式（规格 §5.2 / §5.3）：把选区当**整段 T 的子串**直接合成正则。
 *
 * 三道闸，任何一道不过都**带着原因**放弃（宁可不给，也不给一个静默不匹配的正则）：
 *  1. **截断**：正文被切过就一律不给 —— 用户拿的是截断视图，而规则将来匹配的是全文。
 *  2. **正文得是 JSON**：纯文本 body / 退化 pre 在 T 里是一段**转义过的字符串**
 *     （`"{\"a\": 1}"`），选区（含真换行）**不是** T 的子串 —— 那种情况下推导出来
 *     的正则一定匹配不上，所以直接不给。
 *  3. **选区必须是 T 的子串**：收起的容器渲染成 `[...]`、`{...}`，跨过它框选就
 *     出了 T。实测判据是恒等映射（`T.includes(sel)`），不是坐标换算。
 */
function deriveDocumentSelection(range: Range): DeriveDocumentResult {
  if (effectiveTruncated.value) {
    return { ok: false, reason: t('pickBox.truncatedDragOff') }
  }
  // 选区文本 = 树渲染文字（T）按偏移切出来的一段，见 treeText/treeOffsetAt 的注释
  // （**不能**用 Range.toString()：它在块级行之间不插换行，切出来的不是 T 的子串）
  const T = canonicalTextFromSource(props.text)
  if (T === null) {
    return { ok: false, reason: t('pickBox.docNotJson') + failNext() }
  }
  const rendered = treeText()
  if (rendered === null) {
    return { ok: false, reason: t('pickBox.docNoTree') }
  }
  const s = treeOffsetAt(range.startContainer, range.startOffset)
  const e = treeOffsetAt(range.endContainer, range.endOffset)
  if (s === null || e === null || e <= s) {
    return { ok: false, reason: t('pickBox.selectionOutside') + failNext() }
  }
  const sel = rendered.slice(s, e)
  if (!sel) return { ok: false, reason: t('pickBox.emptySelection') }
  if (!T.includes(sel)) {
    return { ok: false, reason: t('pickBox.collapsedNode') + failNext() }
  }
  try {
    return { ok: true, selected: sel, regex: synthRegexFromSelection(sel).regex }
  } catch (err) {
    return { ok: false, reason: (err as Error)?.message || t('pickBox.regexSynthFailed') }
  }
}

function onOver(e: MouseEvent): void {
  // 局部变量名避开 t：模块级 t 是 i18n 的 t，同名会静默遮蔽
  const target = e.target
  if (target instanceof Element && target.closest(CLICK_EXCLUDE)) {
    hover.value = null
    return
  }
  const leaf = leafAt(target)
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
  // ---- 只填正则模式：范围不限（含跨行）。整段在这里分流，下面是「有 path」那条
  //      既有链路，一个字都不动（规格 §5.1：有 path 时仍限制在值内）。
  if (documentMode.value) {
    deriveFail.value = null
    const picked = deriveDocumentSelection(range)
    if (!picked.ok) {
      deriveFail.value = picked.reason
      return
    }
    // 长度告警只判**模式本身**：后端在只填正则模式取消了 MAX_VALUE_LEN
    // （规格 §6），拿 8000 的值上限去警告一条 T 上的正则是在撒谎。
    pending.value = {
      detail: {
        // path 恒为空：只填正则是「路径与正则至少填一个」里的后者。写一条
        // 非空 path 会让后端走 path+正则 分支、正则作用对象整个换掉。
        path: '', value: null, kind: 'json',
        selected: picked.selected, regex: picked.regex, scope: 'document', guessed: true,
      },
      prefix: '',
      // 只填正则是 synthRegexFromSelection 的产物（锚在键上），没有两种模式可切
      source: null,
      selStart: 0,
      mode: 'shape',
      // 只填正则在后端不受 MAX_VALUE_LEN 约束（规格 §6），所以没有判长对象
      warnValue: null,
      warn: lengthWarn(null, picked.regex),
      gate: { tested: false, ok: false },
      testedHits: 0,
      testMsg: null,
    }
    return
  }
  // 有选区时以**选区**为准：mouseup 的落点与选区终点未必是同一个叶子
  // （从上一行拖到下一行松开时，落点在下一行而选区跨行）。
  const start = leafFromNode(range.startContainer)
  const end = leafFromNode(range.endContainer)
  if (!start || !end || start.el !== end.el) {
    // 文案带路径、也说清「清空路径就能跨行」（文案判据在 captureTargets）
    deriveFail.value = crossLineRefusal(props.targetPath)
    return
  }
  const s = offsetWithin(start.el, range.startContainer, range.startOffset)
  const endOff = offsetWithin(end.el, range.endContainer, range.endOffset)
  if (s === null || endOff === null || endOff <= s) {
    deriveFail.value = s === null || endOff === null
      ? t('pickBox.boundaryOutsideValue') + failNext()
      : t('pickBox.emptyRange')
    return
  }
  if (coversWholeValue(start, s, endOff)) {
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
  const picked = deriveSelection(start, s, endOff)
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
    deriveFail.value = t('pickBox.deriveFailed')
    return
  }
  // 长度告警按**原值**算：后端 apply_capture_regex 判的是 path 取到的那个值
  const warn = lengthWarn(typeof start.value === 'string' ? start.value : source, derived.regex)
  pending.value = {
    detail: { ...detailOf(start), selected: picked.selected, regex: derived.regex, guessed: true },
    prefix: derived.prefix,
    // 存下重算另一模式所需的原料（规格 §3.4 的 switchMode 靠它）
    source,
    selStart: picked.start,
    mode: 'shape',
    warnValue: typeof start.value === 'string' ? start.value : source,
    warn,
    // 新拖一次就是一条没测过的推导产物 —— 闸门随 pending 一起换掉
    gate: { tested: false, ok: false },
    testedHits: 0,
    testMsg: null,
  }
}

/**
 * 切「容错 / 精确」（规格 §3.1 / §3.4）。
 *
 * 两种模式的差别只在**组内填什么 + 边界取哪段**（容错取同类段、填字符类；
 * 精确取选段、填字面量）。原料（`source` + `selStart` + `selected`）在
 * `pickRange` 里已经存下，所以这里能重算，不必让用户重新拖一次。
 *
 * ### 换完必须复位闸门 —— 这是不可绕过的一条
 *
 * 切换产出的是一条**从没测过**的新正则。留着上一轮的绿灯，就等于让
 * 「测过的是 A、放行的是 B」这条错规则通过闸门 —— 那正是本次要修的
 * 陈旧结论问题在 note 条内部的复刻。
 */
function switchMode(m: DeriveMode): void {
  const p = pending.value
  if (!p || p.mode === m || p.source === null) return
  const d = deriveSubstringRegex(p.source, p.selStart, p.detail.selected, m)
  if (!d) {
    // 推不出来就说人话，不留在一个「切了但没生效」的中间态
    deriveFail.value = t('pickBox.modeDeriveFailed', { mode: t(m === 'shape' ? 'pickBox.shape' : 'pickBox.literal') })
    return
  }
  p.mode = m
  p.detail = { ...p.detail, regex: d.regex }
  p.prefix = d.prefix
  // 长度告警要**跟着重算**：精确模式的组内是字面量，模式会比容错的长，
  // 不重算就会出现「note 条说没超长、保存时被后端拒」—— 又是一条静默失败。
  p.warn = lengthWarn(p.warnValue, d.regex)
  p.gate = { tested: false, ok: false }
  p.testedHits = 0
  p.testMsg = t('pickBox.modeSwitched')
}

/** 会被后端拒绝的已知原因；没有就 null（用户看不到多余的告警）。 */
function lengthWarn(value: string | null, regex: string): string | null {
  if (value !== null && value.length > MAX_VALUE_LEN) {
    return t('pickBox.valueTooLong', { len: value.length, max: MAX_VALUE_LEN })
  }
  if (regex.length > MAX_PATTERN_LEN) {
    return t('pickBox.regexTooLong', { len: regex.length, max: MAX_PATTERN_LEN })
  }
  return null
}

/**
 * 测这条推导产物（规格 §5.4）。测试由宿主注入 —— 组件没有样例也没有项目上下文。
 *
 * 三条纪律：
 * - **只认宿主的结论**，组件不自己判「看着像能匹配」（那等于没有闸）。
 * - 期间又拖了一次选（pending 换了对象）⇒ 丢弃这一份结论，否则会把 A 的结论
 *   记到 B 的账上，B 就成了「测过」而它从没被测过。
 * - 抛异常一律算**没过**（`tested:true, ok:false`）：没测成的闸门必须关着。
 */
async function testPending(): Promise<void> {
  const p = pending.value
  const tester = props.testDerived
  if (!p || testBusy.value) return
  if (!tester) {
    p.gate = { tested: true, ok: false }
    p.testedHits = 0
    p.testMsg = t('pickBox.noTestChannel')
    return
  }
  const mine = p
  testBusy.value = true
  try {
    const r = await tester({
      kind: mine.detail.kind,
      scope: mine.detail.scope === 'document' ? 'document' : 'value',
      path: mine.detail.path,
      regex: mine.detail.regex,
      selected: mine.detail.selected,
    })
    if (pending.value !== mine) return
    // `ok` 与 `hits` 必须自洽：ok 恒由 hits>0 决定，宿主给的两者不一致时
    // 取严的那个（hits），免得出现「说命中了、闸门却不开」或反过来。
    const hits = r?.hits ?? 0
    mine.gate = { tested: true, ok: !!r?.ok && hits > 0 }
    mine.testedHits = mine.gate.ok ? hits : 0
    mine.testMsg = r?.message || (mine.gate.ok ? t('pickBox.testOk') : t('pickBox.testFail'))
  } catch {
    if (pending.value !== mine) return
    mine.gate = { tested: true, ok: false }
    mine.testedHits = 0
    mine.testMsg = t('pickBox.testError')
  } finally {
    testBusy.value = false
  }
}

function applyPending(): void {
  const p = pending.value
  if (!p) return
  // 自检：这条正则能不能在它自己声称的那个值上抠出它承诺的那段。
  // `applyGateOpen` 只判「测过且有命中」，**从不比对捕获值** —— 少了这一道，
  // 一条过度捕获的「猜的」正则会一路绿灯写进 capture_rules（规格 §3.2 第四步）。
  // 只填正则模式（source 为 null）走的是 synthRegexFromSelection，键锚唯一，
  // 不在这条链上，跳过。
  if (p.source !== null) {
    const d = deriveSubstringRegex(p.source, p.selStart, p.detail.selected, p.mode)
    if (!d) {
      deriveFail.value = t('pickBox.staleSelection')
      p.gate = { tested: false, ok: false }
      p.testedHits = 0
      return
    }
    const v = verifyDerived(p.source, d)
    if (!v.ok) {
      deriveFail.value = v.reason
      // 闸门一并复位：这条正则现在是不合格的，不许接着用上一轮的光环放行
      p.gate = { tested: false, ok: false }
      p.testedHits = 0
      return
    }
  }
  // 兜底闸：模板上 :disabled 已经拦了一道，这里再判一次 —— 这是值真正写进
  // capture_rules 之前的最后一道，判据与按钮同一个函数（applyGateOpen），
  // 将来谁把按钮的 disabled 改漏了，值也落不下去。
  if (!applyGateOpen(p.gate)) {
    deriveFail.value = t('pickBox.gateClosed')
    return
  }
  emit('pick-range', { ...p.detail, testedHits: p.testedHits })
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
  return s.length > NOTE_CUT ? s.slice(0, NOTE_CUT) + t('pickBox.cutSuffix', { n: s.length }) : s
}

const hintText = computed<string>(() => {
  // 曾经这里有一道 `if (!props.pickable) return ''`：不可达（note 本身是
  // `v-if="pickable"`，pickable=false 时整条都不渲染），已删。
  if (!props.text.trim()) return t('pickBox.emptyBody')
  if (unavailable.value === 'fallback') return t('pickBox.notJsonBody')
  if (unavailable.value === 'no-leaf') {
    // XML 是**合法结构**，只是不参与 JSONPath 拾取 —— 文案必须与上面的
    // 「不是 JSON」区分开，否则用户会去查自己写错的 XML。
    return looksXml.value
      ? t('pickBox.xmlBody')
      : t('pickBox.noLeaf')
  }
  // 只填正则模式：框选范围与作用对象都与「有 path」不同，提示必须说清。
  // 推导失败的原因排在最前面：这条分支在 pending 为空时也会走到，而
  // deriveFail 只在 pending 分支里渲染 —— 不在这里返回的话，用户框了选区却
  // 什么都看不到（静默是最糟的失败形态，见 deriveFail 的注释）。
  if (documentMode.value) {
    if (deriveFail.value) return deriveFail.value
    return effectiveTruncated.value
      ? t('pickBox.docTruncated')
      : t('pickBox.docHint')
  }
  const h = hover.value
  if (h) {
    return t('pickBox.clickBackfill', { path: h.path })
      + (effectiveTruncated.value ? t('pickBox.clickBackfillTruncated') : '')
  }
  if (deriveFail.value) return deriveFail.value
  if (effectiveTruncated.value) return t('pickBox.dragOff')
  // 2026-10-10 用户原话「这一段提示我觉得也没有必要，用户点击已测试就行了」：
  // 常态那句「点值回填路径；在字符串值上拖选一段可推导正则」删掉。它是**操作
  // 教学**而不是状态说明 —— 而拾取是唯一会改变界面的动作（结果预览立刻多出
  // 一行变量），用户点一次就懂了；长期挂着一句教学只是噪声，还把下面真正
  // 要说的话（hover 路径、推导结论、闸门状态）挤到第二行。
  // 上面那几条**不能**跟着删：它们各自解释一个「为什么现在做不到」（正文空 /
  // 不是 JSON / XML 不参与拾取 / 被截断），没它们就是静默失败。
  return ''
})

/**
 * note 条渲不渲染。
 *
 * 常态那句教学提示删掉后（见 hintText 末尾），常态下 hintText 是空串。
 * 此时**整条不渲染**，而不是留一条 18px 的空壳 —— 空壳会在预览盒下面留一道
 * 空白，看起来像渲染坏了（`.pbb-note` 自带 `min-height: 18px`）。
 * pending 分支仍要渲染：那里是闸门、按钮与推导结论，不是提示。
 */
const noteVisible = computed<boolean>(
  () => props.pickable && (!!pending.value || hintText.value !== ''),
)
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
.pbb-warn { color: var(--mp-chip-template); }
.pbb-ok { color: var(--mp-chip-get); }
/* 「猜的」标记（规格 §5.4）：推导出来的正则**必然可能猜错**。
   它不是免责声明 —— 「应用」在测过之前是禁用的，这枚标记只是让人在测试前
   就知道自己拿到的是一条机器猜的。 */
.pbb-guess {
  padding: 0 5px;
  border: 1px solid rgba(230, 162, 60, 0.55);
  border-radius: 3px;
  color: var(--mp-chip-template);
  font-size: 11px;
  line-height: 15px;
  white-space: nowrap;
}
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
/* 禁用态：不能只靠「点不动」—— 看得出来的灰才是解释。`:disabled` 不派发
   hover，所以颜色挂在按钮自身的类上。 */
.pbb-btn:disabled,
.pbb-btn.is-off {
  color: #6b7280;
  cursor: not-allowed;
  text-decoration: none;
}
/* 可拾取节点：虚线下划线 + 指针。2026-09-30 起 data-jpath 也落在**键名**与
   **容器括号**上（规格 §4.1 的四类节点），所以这一条同时覆盖三种颜色。 */
.pbb :deep([data-jpath]),
.pbb :deep(.jt-text-line) {
  cursor: pointer;
  border-bottom: 1px dashed transparent;
}
.pbb :deep([data-jpath]:hover),
.pbb :deep(.jt-text-line:hover) { border-bottom-color: rgba(255, 255, 255, 0.45); }
</style>
