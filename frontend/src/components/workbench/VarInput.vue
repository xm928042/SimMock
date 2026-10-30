<!-- frontend/src/components/workbench/VarInput.vue -->
<template>
  <div v-if="monacoOk && !plain" ref="hostRef" class="var-input"></div>
  <!-- plain 分支（浅色面板：匹配条件值 / 响应头值 …）第 53 轮加联想：
       在 `${` 之后给出函数名、上下文命名空间、当前可用的 vars.interface.* /
       vars.global.*，选中后补全成 `${…}`。用 EP 的 el-autocomplete 而不是 Monaco ——
       Monaco 主题是全局单例，浅色面板里塞深色编辑器会很突兀（见下方 plain 的说明）。 -->
  <el-autocomplete
    v-else
    :model-value="modelValue"
    :fetch-suggestions="fetchPlainSuggestions"
    :trigger-on-focus="false"
    :placeholder="placeholder"
    :disabled="readonly"
    size="small"
    class="var-input-plain"
    @input="emit('update:modelValue', $event)"
    @select="onPickPlainSuggestion"
  />
</template>
<script lang="ts">
// 模块级单例（script setup 顶层是实例级的）：hover 复制 key→文本仓库 + 命令注册守卫，
// 多 VarInput 实例共享，否则后注册的命令闭包读不到先挂实例 stash 的 key。
const hoverCopyStore = new Map<string, string>()
let hoverCopySeq = 0
let hoverCopyCmdRegistered = false
</script>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { specificErrorText, templateErrorText } from '@/utils/errorText'
import { fnDescriptionOf, fnNameOf, fnSignatureOf } from '@/utils/fnText'
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'
// editor.api 不含任何 contribution（hover/suggest 全缺），需显式引入 hover 注册，
// 否则 registerHoverProvider 永不被调用（F9 实证：getSupportedActions() 为空）。
// 只引 hover（edcore.main 会连带 60+ contribution，行为面过大；内置语言仍不需要）。
import 'monaco-editor/esm/vs/editor/contrib/hover/browser/hoverContribution.js'
import type { InputInstance } from 'element-plus'
import { scanVarSpans, classifyInner } from '@/utils/varTokens'
import { listFunctions, tryExpression } from '@/api/template'
import type { FunctionMeta, RequestCtx } from '@/api/template'
import { copyToClipboard } from '@/utils/clipboard'

const { t } = useI18n()

let monaco: typeof MonacoType
const props = defineProps<{
  modelValue: string
  placeholder?: string
  readonly?: boolean
  /**
   * 用普通输入框而不是 Monaco。
   *
   * 为什么要这个开关：Monaco 的 theme 是**全局单例**——create 时带 theme 会把
   * 全页编辑器一起切过去。本项目的主题由 TemplateEditor 统一定为 mockapi-dark
   * （响应正文是深色代码区），而 key/value 输入框（匹配条件的 value、响应头等
   * dict 字段）都在浅色面板上，继承深色就成了一个突兀的黑框。
   * 同一页面没法一半深一半浅，所以浅色场景一律走 plain：普通 el-input，
   * 与同行其它输入框同源同色。代价是这些位置没有 Monaco 的 ${变量} 彩色
   * 标注、hover 文档与自动补全（深色代码区仍由 TemplateEditor 提供）。
   */
  plain?: boolean
  /** 接口级变量名名单（`vars.interface.*` 的着色判定：在名单里才判可渲染）。
   *  ⚠️ 只含 `scope !== 'global'` 的捕获规则（global 规则写的是项目级变量）。 */
  interfaceVars?: string[]
  /** 接口级变量名→来源 op 名（hover 显示“来源：<op 名>”） */
  interfaceVarSources?: Record<string, string>
  /** 项目级变量名→来源 op 名（`vars.global.*` 的 hover 用）。
   *  ⚠️ 与 interfaceVarSources 分两张表：同一张表装两种 scope 时，同名变量会互相
   *  覆盖，hover 于是指出另一个作用域的来源。 */
  globalVarSources?: Record<string, string>
  requestCtx?: RequestCtx | Record<string, any>
  /** 项目 id：hover 回显 `${vars.global.*}` 的值要读变量表，没它就只能报未定义 */
  projectId?: number | null
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()
const hostRef = ref<HTMLDivElement | null>(null)
const inputRef = ref<InputInstance | null>(null)

/* ---------------- plain 模式的 `${…}` 联想（第 53 轮） ----------------
 * 浅色面板里的 value 输入框是普通输入框（Monaco 主题全局单例，不能半深半浅），
 * 所以这里用 el-autocomplete 自己做一份轻量联想：只在光标前是 `${xxx` 时给候选。
 * 函数名清单走 listFunctions()（已有模块级缓存，不会每个实例拉一次）。 */
/** 光标前是否处在 `${xxx` 里；是则返回已打的片段（可为空串），否则 null。 */
function typedTemplateFragment(text: string): string | null {
  const m = /\$\{([a-zA-Z_$][\w$.]*)?$/.exec(text || '')
  return m ? (m[1] ?? '') : null
}

/** 联想候选：上下文命名空间 + 函数名（复用本组件已加载的 fnNames）+ 当前可用变量名。 */
function fetchPlainSuggestions(query: string, cb: (items: { value: string }[]) => void) {
  const typed = typedTemplateFragment(query)
  if (typed === null) return cb([])
  // 顺序 = 优先级：命名空间 → 真实变量 → 函数名。
  // 之前是「全部塞进 Set 再 sort().slice(0,40)」，而函数清单有 400 条，
  // 排序后 request(第 380)/path(370)/vars.*(398) 永远被截掉 —— 打 `${` 时
  // 只能看到 base64_* / date_* / faker.*，用户根本不知道还能写 request。
  const head: string[] = ['request', 'path', 'faker']
  for (const n of props.interfaceVars || []) head.push(`vars.interface.${n}`)
  for (const n of Object.keys(props.globalVarSources || {})) head.push(`vars.global.${n}`)
  const fnPart: string[] = []
  for (const n of fnNames.value) {
    // 只收「能放进 ${...} 的标识符」：清单里混着指令（`$if`/`$raw`/`$${ 转义`）
    // 与带参展示名（`${repeat(arr)}`），插进去是非法语法。
    if (!/^[A-Za-z_][\w.]*$/.test(n)) continue
    // 文档占位名（`path.x` / `vars.global.x` / `vars.interface.x`）也是清单里的
    // 条目，但插入后运行时必然「变量未定义」—— 以 `.x` 结尾的一律不收。
    if (/(^|\.)x$/.test(n)) continue
    fnPart.push(n)
  }
  const ordered = [...new Set([...head, ...fnPart.sort()])]
  cb(
    ordered
      .filter((n) => n.startsWith(typed))
      .slice(0, 40)
      .map((n) => ({ value: n })),
  )
}

function onPickPlainSuggestion(item: { value: string }) {
  const v = props.modelValue || ''
  const m = /\$\{([a-zA-Z_$][\w$.]*)?$/.exec(v)
  const head = m ? v.slice(0, m.index) : v
  emit('update:modelValue', head + '${' + item.value + '}')
}
let editor: MonacoType.editor.IStandaloneCodeEditor | null = null
let decoIds: string[] = []
// 编程式设值时跳过 emit，避免回环（照搬 TemplateEditor 的 isSettingProgrammatically 模式）
let isSettingProgrammatically = false
// 异步 unmount 守卫：await import / listFunctions 回调后再检查
let cancelled = false
const monacoOk = ref(true)
try { new RegExp('x', 'd') } catch { monacoOk.value = false }

const LANG_ID = 'mockapi-template'
const THEME_ID = 'mockapi-light'

// 幂等自注册：语言已存在则 register 与 setMonarchTokensProvider 都跳过
// （先挂载者赢；TemplateEditor 富 provider 已完全覆盖本组件 placeholder 需求）。
// defineTheme 保持无条件（幂等覆盖安全，且该主题 ID 全库仅此一处定义）。
function registerLanguageAndTheme() {
  if (!monaco.languages.getLanguages().some((l) => l.id === LANG_ID)) {
    monaco.languages.register({ id: LANG_ID })
    monaco.languages.setMonarchTokensProvider(LANG_ID, {
      defaultToken: '',
      tokenPostfix: '.mpt',
      tokenizer: {
        root: [
          [/\$\{/, { token: 'placeholder.bracket', next: '@placeholder' }],
          [/[^$]+/, ''],
          [/\$/, ''],
        ],
        placeholder: [
          [/\}/, { token: 'placeholder.bracket', next: '@pop' }],
          // 函数：标识符紧跟 (
          [/[a-zA-Z_][a-zA-Z0-9_]*(?=\()/, 'support.function'],
          [/[a-zA-Z_][a-zA-Z0-9_]*/, 'variable'],
          [/'([^'\\]|\\.)*'/, 'string'],
          [/"([^"\\]|\\.)*"/, 'string'],
          [/-?\d+(\.\d+)?/, 'number'],
          [/[+\-*/%=!<>|&?:.,()[\]]/, 'operator'],
        ],
      },
    })
  }
  monaco.editor.defineTheme(THEME_ID, {
    base: 'vs',
    inherit: true,
    rules: [
      { token: 'placeholder.bracket', foreground: 'ea580c', fontStyle: 'bold' },
      { token: 'support.function', foreground: '0369a1' },
      { token: 'variable', foreground: '0f766e' },
    ],
    colors: {
      'editor.background': '#ffffff',
    },
  })
}

const fnNames = ref<Set<string>>(new Set())
const fnMetas = ref<FunctionMeta[]>([])
listFunctions().then((r) => { if (cancelled) return; fnMetas.value = r.data.functions || []; fnNames.value = new Set(fnMetas.value.map((f) => f.name)); refreshDeco() }).catch(() => {})

// 任务 5：悬浮预览（POST /template/try，300ms 防抖 + 成功 30s / 失败 10s 缓存，防连击）。
// 失败只浮层显示，不阻断编辑。缓存键 = 表达式 + interfaceVars 拼串 + ctx 紧凑哈希（djb2，
// 只存哈希不存全量）；Map 上限 200，超限删最旧（LRU，命中即刷新位）。
const HOVER_OK_TTL = 30000
const HOVER_FAIL_TTL = 10000
const HOVER_CACHE_MAX = 200
interface HoverCacheEntry { t: number; ttl: number; text: string; copyText: string }
const hoverCache = new Map<string, HoverCacheEntry>()
const hoverPending = new Map<string, Promise<{ text: string; copyText: string }>>()
function stableStringify(v: unknown): string {
  if (v === null || typeof v !== 'object') return JSON.stringify(v) ?? ''
  if (Array.isArray(v)) return '[' + v.map(stableStringify).join(',') + ']'
  const o = v as Record<string, unknown>
  return '{' + Object.keys(o).sort().map((k) => JSON.stringify(k) + ':' + stableStringify(o[k])).join(',') + '}'
}
function djb2(s: string): string {
  let h = 5381
  for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) >>> 0
  return h.toString(36)
}
function hoverCacheKey(inner: string, requestCtx: unknown, interfaceVars: string[] | undefined, projectId?: number | null): string {
  let ctxHash = '0'
  try { ctxHash = djb2(stableStringify(requestCtx || {})) } catch { ctxHash = '0' }
  // projectId 进 key：换项目后 vars.global 是另一批变量，不区分会命中旧项目的缓存
  return inner + '|' + (interfaceVars || []).join(',') + '|' + (projectId ?? '-') + '|' + ctxHash
}
function hoverCacheSet(key: string, entry: HoverCacheEntry) {
  if (hoverCache.has(key)) {
    hoverCache.delete(key)
  } else if (hoverCache.size >= HOVER_CACHE_MAX) {
    const oldest = hoverCache.keys().next()
    if (!oldest.done) hoverCache.delete(oldest.value)
  }
  hoverCache.set(key, entry)
}
function previewEntry(
  inner: string,
  requestCtx: Record<string, any> | RequestCtx | undefined,
  interfaceVars: string[] | undefined,
  projectId?: number | null,
): Promise<{ text: string; copyText: string }> {
  const key = hoverCacheKey(inner, requestCtx, interfaceVars, projectId)
  const hit = hoverCache.get(key)
  if (hit && Date.now() - hit.t < hit.ttl) {
    hoverCache.delete(key)
    hoverCache.set(key, hit)
    return Promise.resolve({ text: hit.text, copyText: hit.copyText })
  }
  const pending = hoverPending.get(key)
  if (pending) return pending
  const p = new Promise<{ text: string; copyText: string }>((resolve) => {
    setTimeout(async () => {
      hoverPending.delete(key)
      try {
        const { data } = await tryExpression({ expression: inner.trim(), request: (requestCtx || undefined) as RequestCtx | undefined, projectId })
        let text: string
        let copyText: string
        if (data.ok) {
          const v = typeof data.value === 'string' ? data.value : JSON.stringify(data.value)
          text = t('varInput.previewType', { type: data.type ?? 'unknown', value: v })
          copyText = v ?? ''
        } else {
          // 错误态保留单行（含 code），只浮层显示。
          // ⚠️ 不能直接读 `data.error.message`：英文界面要的是 `message_en`
          // （带变量名/表达式片段的文案由后端随错误发）。取法统一走
          // `templateErrorText`（目录键 → message_en → 中文），
          // 与 errorText.ts 的契约一致（2026-10-30 审计 P1）。
          text = `${data.error?.code ?? 'ERROR'}${t('common.sep.label')}`
            + (templateErrorText(data.error) || t('varInput.unknownError'))
          copyText = text
        }
        hoverCacheSet(key, { t: Date.now(), ttl: data.ok ? HOVER_OK_TTL : HOVER_FAIL_TTL, text, copyText })
        resolve({ text, copyText })
      } catch (e: any) {
        // `e.message` 是 axios 引擎英文，不能拼进提示（P2-6）
        // 有具体原因才加「请求失败：」前缀；否则直接用通用文案。
        // 原来写的是 t('varInput.requestFailed', { msg: userFacingErrorText(e) })，
        // 而 userFacingErrorText 自身兜底就是「请求失败，请稍后再试」→
        // 显示成「请求失败：请求失败，请稍后再试」（审计 P2-5）。
        const specific = specificErrorText(e)
        const text = specific
          ? t('varInput.requestFailed', { msg: specific })
          : t('errors.request.failed')
        hoverCacheSet(key, { t: Date.now(), ttl: HOVER_FAIL_TTL, text, copyText: text })
        resolve({ text, copyText: text })
      }
    }, 300)
  })
  hoverPending.set(key, p)
  return p
}
// hover 卡复制按钮：monaco hover 内容为 markdown，复制入口以 command 链接注入
// （`command:${COPY_HOVER_CMD}?<key>`，isTrusted），点击由注册命令捕获并调
// copyToClipboard；复制内容为预览值字符串。key→文本走模块级 hoverCopyStore（上限复用 200）。
/**
 * monaco 命令 id。**刻意**带 `mockapi.` 前缀，且只此一处定义：不带前缀时
 * `varInput.copyHoverPreview` 会被 i18n 键守卫（scripts/i18n-key-usage.test.mts）
 * 当成翻译键而报"缺键"；注册处与 markdown 链接各写一份则可能悄悄漂移，
 * 那时点复制毫无反应、也不报错。 */
const COPY_HOVER_CMD = 'mockapi.varInput.copyHoverPreview'
function stashHoverCopy(text: string): string {
  const key = 'vc' + (++hoverCopySeq) + '_' + Date.now().toString(36)
  if (hoverCopyStore.size >= HOVER_CACHE_MAX) {
    const oldest = hoverCopyStore.keys().next()
    if (!oldest.done) hoverCopyStore.delete(oldest.value)
  }
  hoverCopyStore.set(key, text)
  return key
}
async function ensureHoverCopyCommand() {
  if (hoverCopyCmdRegistered) return
  hoverCopyCmdRegistered = true
  try {
    // @ts-ignore — monaco ESM 仅 root 有 monaco.d.ts，子路径无声明文件
    const { CommandsRegistry } = await import('monaco-editor/esm/vs/platform/commands/common/commands.js')
    CommandsRegistry.registerCommand(COPY_HOVER_CMD, (_accessor: unknown, key: unknown) => {
      const text = hoverCopyStore.get(String(key))
      if (text !== undefined) copyToClipboard(text).catch(() => {})
    })
  } catch {
    /* 复制命令注册失败时 hover 照常显示，仅复制入口失效 */
  }
}

// 任务 5：hover provider（每实例注册、只响应自家 model、unmount 时 dispose）。
// 不用模块级一次守卫的原因：requestCtx / interfaceVars 是实例级 prop，首挂载者闭包会给后挂实例喂过期上下文；
// 按 model 过滤 + dispose 达到同样的“不叠加、不冲突”目标（TemplateEditor 的富 provider 仍可共存，monaco 会合并展示）。
let hoverDisposable: MonacoType.IDisposable | null = null
function registerVarHover() {
  if (!monaco || !editor) return
  hoverDisposable?.dispose()
  hoverDisposable = monaco.languages.registerHoverProvider(LANG_ID, {
    async provideHover(model, position) {
      if (model !== editor?.getModel()) return null
      const offset = model.getOffsetAt(position)
      const spans = scanVarSpans(model.getValue())
      const span = spans.find((s) => offset > s.open && offset < s.end)
      if (!span) return null
      const range = monaco.Range.fromPositions(model.getPositionAt(span.open), model.getPositionAt(span.end))
      // T2：未闭合不调接口，只给修复提示（marker 见 refreshDeco）
      if (!span.closed) {
        return { range, contents: [{ value: t('varInput.unclosedHover') }] }
      }
      const inner = span.inner.trim()
      const iface = new Set(props.interfaceVars || [])
      const k = classifyInner(span.inner, { functions: fnNames.value, interfaceVars: iface })
      // T1 三态 hover 文案：可渲染（函数签名/变量说明）/ unknown；T3 变量说明
      const head: MonacoType.IMarkdownString[] = []
      if (k === 'function') {
        const fnName = /^[a-zA-Z_][a-zA-Z0-9_]*/.exec(inner)?.[0] ?? ''
        const meta = fnMetas.value.find((f) => f.name === fnName)
        if (meta) {
          head.push({ value: t('varInput.fnHeader', { name: fnNameOf(meta) }) })
          head.push({ value: '```\n' + fnSignatureOf(meta) + ' -> ' + meta.returns + '\n```' })
          head.push({ value: fnDescriptionOf(meta) })
          head.push({ value: t('varInput.examplePrefix') + meta.example + '`' })
        } else {
          head.push({ value: t('varInput.fnHeader', { name: fnName }) })
        }
      } else if (k === 'global') {
        const varName = inner.slice('vars.global.'.length)
        const src = (props.globalVarSources || {})[varName]
        head.push({ value: src
          ? t('varInput.globalWithSource', { expr: span.inner.trim(), source: src })
          : t('varInput.globalNoSource', { expr: span.inner.trim() }) })
      } else if (k === 'interface') {
        // 2026-10-14 补的分支：此前只特判 global，接口级变量掉进最后的 unknown 支 ——
        // 着色（refreshDeco）认它是已知变量、hover 却说「未知变量，不参与渲染」，
        // 同一串字两处口径打架。
        const varName = inner.slice('vars.interface.'.length)
        const src = (props.interfaceVarSources || {})[varName]
        head.push({ value: src
          ? t('varInput.ifaceWithSource', { expr: span.inner.trim(), source: src })
          : t('varInput.ifaceNoSource', { expr: span.inner.trim() }) })
      } else if (k === 'request' || k === 'faker' || k === 'path') {
        const ns = inner.split('.')[0]
        head.push({ value: t('varInput.ctxVar', { name: ns, kind: k }) })
      } else {
        head.push({ value: t('varInput.unknownVar', { expr: span.inner.trim() }) })
      }
      // T4：requestCtx 转正为 hover 的请求上下文来源（任务 2 留的死参，在此消费；未传则调接口时缺省）
      const pv = await previewEntry(span.inner, props.requestCtx, props.interfaceVars, props.projectId)
      const copyKey = stashHoverCopy(pv.copyText)
      return {
        range,
        contents: [
          ...head,
          { value: t('varInput.previewLine', { text: pv.text }) },
          { value: `[${t('varInput.copyPreview')}](command:${COPY_HOVER_CMD}?${encodeURIComponent(JSON.stringify(copyKey))})`, isTrusted: true },
        ],
      }
    },
  })
}

function refreshDeco() {
  if (!editor || !monaco) return
  const model = editor.getModel(); if (!model) return
  const text = model.getValue()
  const iface = new Set(props.interfaceVars || [])
  const decos: MonacoType.editor.IModelDeltaDecoration[] = []
  // T2：未闭合 error marker（与着色同循环收集，无未闭合时清空）
  const markers: MonacoType.editor.IMarkerData[] = []
  for (const s of scanVarSpans(text)) {
    const r = monaco.Range.fromPositions(model.getPositionAt(s.open), model.getPositionAt(s.end))
    if (!s.closed) {
      decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill mpt-var-unclosed' } })
      const sp = model.getPositionAt(s.open)
      const ep = model.getPositionAt(s.end)
      markers.push({
        severity: monaco.MarkerSeverity.Error,
        message: t('varInput.unclosedMarker'),
        startLineNumber: sp.lineNumber, startColumn: sp.column,
        endLineNumber: ep.lineNumber, endColumn: Math.max(ep.column, sp.column + 1),
      })
      continue
    }
    const k = classifyInner(s.inner, { functions: fnNames.value, interfaceVars: iface })
    if (k === 'unknown') {
      decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill mpt-var-unknown' } })
    } else {
      decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill' } })
    }
  }
  decoIds = editor.deltaDecorations(decoIds, decos)
  monaco.editor.setModelMarkers(model, 'var-input', markers)
}

onMounted(async () => {
  if (!monacoOk.value || !hostRef.value) return
  try { monaco = await import('monaco-editor/esm/vs/editor/editor.api') }
  catch { monacoOk.value = false; return }
  if (cancelled || !hostRef.value) return
  registerLanguageAndTheme()
  editor = monaco.editor.create(hostRef.value, {
    // 注：不传 theme（继承全局）——Monaco 主题是全局单例，任一编辑器 create 时带
    // theme 都会把全页实例一起切过去。本组件挂载/重挂载频繁（KvEditor 行重建），
    // 若自带 light 主题，每次重挂都会把 TemplateEditor 也闪成白底（2026-09-20 实证：
    // 切格式→响应头对象替换→VarInput 重挂→全页翻白）。主题只由 TemplateEditor 统一设定。
    value: props.modelValue || '', language: LANG_ID,
    automaticLayout: true,
    // 单行 24px 小框（与 el-input small 同高）：hover/widget 渲染到 body 层 fixed 容器，否则被 .var-input 的 overflow:hidden 裁掉看不见
    fixedOverflowWidgets: true,
    lineNumbers: 'off', minimap: { enabled: false }, folding: false, lineDecorationsWidth: 0,
    // 与同行 el-input small 对齐：12px 系统字（非等宽）+ 行高 22px 恰好顶满内高（24-2 边框），多 1px 就会漏出第二行
    fontSize: 12, lineHeight: 22,
    fontFamily: '-apple-system, "system-ui", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", Roboto, sans-serif',
    scrollBeyondLastLine: false, overviewRulerLanes: 0,
    scrollbar: { vertical: 'hidden', horizontal: 'hidden' },
    wordWrap: 'off', readOnly: props.readonly === true,
    quickSuggestions: { other: true, comments: false, strings: true },
    suggestOnTriggerCharacters: true, hover: { enabled: true },
  })
  // F5：自有 model 标记，TemplateEditor 全局 hover provider 见此标记即让路，避免双 hover 合并
  const _m = editor.getModel()
  if (_m) (_m as any).__varInput = true
  void ensureHoverCopyCommand()
  editor.onDidChangeModelContent(() => {
    refreshDeco()
    if (isSettingProgrammatically) {
      isSettingProgrammatically = false
      return
    }
    const cur = editor?.getValue() ?? ''
    // 单行守卫：Enter/多行粘贴带入的不可见换行符替换为空格后写回，
    // 写回经 isSettingProgrammatically 旗静默，再 emit 归一化后的值（与 F2 守卫协同，无回环）
    if (/[\r\n]/.test(cur)) {
      const fixed = cur.replace(/[\r\n]+/g, ' ')
      const model = editor?.getModel()
      if (model && editor) {
        isSettingProgrammatically = true
        editor.executeEdits('var-input-single-line', [
          { range: model.getFullModelRange(), text: fixed, forceMoveMarkers: true },
        ])
        refreshDeco()
        emit('update:modelValue', editor.getValue())
      }
      return
    }
    emit('update:modelValue', cur)
  })
  refreshDeco()
  registerVarHover()
})
onBeforeUnmount(() => { cancelled = true; hoverDisposable?.dispose(); hoverDisposable = null; editor?.dispose(); editor = null })
watch(() => props.modelValue, (v) => {
  if (!editor) return
  const next = v ?? ''
  if (next !== editor.getValue()) {
    isSettingProgrammatically = true
    editor.setValue(next)
  }
})
watch(() => props.readonly, (v) => editor?.updateOptions({ readOnly: v === true }))
watch(() => props.interfaceVars, refreshDeco)
defineExpose({ focus: () => { if (editor) editor.focus(); else inputRef.value?.focus() } })
</script>
<style scoped>
.var-input { height: 24px; box-sizing: border-box; border: 0; border-radius: 8px; box-shadow: 0 0 0 1px var(--el-border-color) inset; overflow: hidden; }
.var-input:focus-within { box-shadow: 0 0 0 1px var(--el-color-primary) inset; }
:deep(.mpt-var-pill) { background: rgba(249, 115, 22, 0.16); border-radius: 4px; box-decoration-break: clone; -webkit-box-decoration-break: clone; }
:deep(.mpt-var-unclosed) { background: rgba(244, 63, 94, 0.13); border-bottom: 1px dashed #f43f5e; }
:deep(.mpt-var-unknown) { background: rgba(244,63,94,.13); border-bottom: 1px dashed #f43f5e; }

</style>
