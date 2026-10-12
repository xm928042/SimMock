<!--
  基于 monaco-editor 的模板编辑器。

  设计取舍：
  - 直接用 monaco-editor 包；不引 vue-monaco-editor 二次封装，
    主要为了精确控制 worker 注册与销毁。
  - 通过 v-model 与父组件交互：父组件给原始字符串，编辑器内部维护
    monaco model 自身的值；onDidChangeModelContent 时反向 emit。
  - 自定义 language=mockapi-template：在 JSON 之上叠加 ``${...}``
    占位符与 ``$if/$repeat/$set`` 等指令的语法着色。
  - 不引入 monaco 的官方 worker（vite 下会让产物 +3MB）；
    给 MonacoEnvironment.getWorker 返回一个空 shim，让所有语言服务
    回退到主线程。代价是 JSON 校验在主线程跑，对几 KB 模板可接受。
  - 透露 focus / getValue / setValue / insert 给父组件，便于
    "函数库 -> 插入光标处" 等操作。

  ⚠️ 本组件不绑 Ctrl+S：保存逻辑仍在父组件，编辑器的 keydown 会冒到
     window，ExampleEditor 已经装了全局监听，所以快捷键自然能用。
-->
<template>
  <div v-if="monacoOk" ref="hostRef" class="tpl-editor"></div>
  <textarea
    v-else
    ref="taRef"
    v-model="taText"
    class="tpl-fallback"
    :readonly="readonly"
    spellcheck="false"
    @input="emit('update:modelValue', taText)"
  ></textarea>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
// 只引核心 editor.api，避免把 80+ 内置语言全打进产物。
// monaco 的所有 language contrib 都挂在 `monaco-editor` 主入口，
// 而 `editor.api` 只是 monaco namespace 本身 + 必要的 worker 协议；
// 我们自定义的 mockapi-template 语言通过 register 注入，不需要任何内置语言。
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'

let monaco: typeof MonacoType

import { listFunctions, type FunctionMeta } from '@/api/template'
import {
  matchVarsPrefix,
  buildVarsNamespaceSeeds,
  buildGlobalVarSeeds,
  typedReplaceRange,
  type BankVarMeta,
  type SeedKind,
} from '@/utils/tplCompletion'
import { loadBankVars, invalidateBankVars } from '@/utils/bankVarNames'

const props = defineProps<{
  modelValue: string
  language?: string
  readonly?: boolean
  /** 项目 id：补全据此拉「当前项目」的全局变量名（0 = 未选中项目，不拉） */
  projectId?: number
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()

const hostRef = ref<HTMLDivElement | null>(null)
let editor: MonacoType.editor.IStandaloneCodeEditor | null = null
// Postman 式变量药丸：${...} 整段 inline decoration id（按编辑器实例持有）
let varDecoIds: string[] = []
let varDecoTimer: ReturnType<typeof setTimeout> | null = null
const monacoOk = ref(true)
const taRef = ref<HTMLTextAreaElement | null>(null)
const taText = ref(props.modelValue || '')
// 用一个标记屏蔽"watch 反写引起的内容变更事件"，避免双向同步死循环
// 编程式设值时跳过 emit，避免回环
let isSettingProgrammatically = false

// ---------------------------------------------------------------------------
// 1) Monaco "无 worker" 兜底
//    给 MonacoEnvironment 一个空 worker shim，规避 vite 下额外打 worker
//    的复杂度；语言服务全部回退到主线程跑。
// ---------------------------------------------------------------------------
if (typeof window !== 'undefined' && !(window as any).MonacoEnvironment) {
  ;(window as any).MonacoEnvironment = {
    getWorker: () =>
      ({
        postMessage: () => {},
        terminate: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        onmessage: null,
        onerror: null,
      } as unknown as Worker),
  }
}

// ---------------------------------------------------------------------------
// 2) 自定义语言 mockapi-template + 主题
//
//    monarch 用一个简单状态机：root -> string -> placeholder，
//    root 另兼容 XML/HTML 标签 + 文本区 ${...}（JSON 字符串外的变量）。
//    JSON 标点 / 数字 / 关键字基本沿用；额外把 ${ ... } 与
//    "$if" / "$repeat" / "$set" 等指令 token 化。
// ---------------------------------------------------------------------------
const LANG_ID = 'mockapi-template'
function registerLanguageAndTheme() {
// register 只做一次（重复注册会抛错），但 tokens provider 和 theme 每次都重设：
// Monaco 单例在 Vite HMR 时不会重建，旧的守卫会导致改了标色规则后不生效。
if (!monaco.languages.getLanguages().some((l) => l.id === LANG_ID)) {
  monaco.languages.register({ id: LANG_ID })
}
{
  monaco.languages.setMonarchTokensProvider(LANG_ID, {
    defaultToken: '',
    tokenPostfix: '.mpt',
    tokenizer: {
      root: [
        [/\/\/.*$/, 'comment'],
        // XML/HTML：注释 / 声明 / DOCTYPE 先吃掉，避免被 tag 规则拆开
        [/<!--/, 'comment', '@xmlComment'],
        [/<\?/, { token: 'comment', next: '@xmlDecl' }],
        [/<![A-Z]+[^>]*>/, 'comment'],
        [/<!\[CDATA\[/, 'comment', '@xmlCdata'],
        // XML 文本里的 ${...}：root 层直接进 placeholder，否则变量会被
        // root 的 number 规则拆开（uuid_v + 4 变绿即来源于此）
        [/\$\{/, { token: 'placeholder.bracket', next: '@placeholder' }],
        // XML/HTML 标签：<tag /</tag，连同 < 一起染 tag 色；> / /> 走 delimiter
        [/<\/?[A-Za-z_][\w\-\.:]*/, 'tag'],
        [/\/?>/, 'delimiter'],
        // 属性名：bare-name 后跟 =（JSON key 都是带引号的，不冲突）
        [/[A-Za-z_][\w\-\.:]*(?=\s*=)/, 'attribute.name'],
        [/=/, 'delimiter'],
        // 单引号属性值（JSON 不用单引号，可安全整段染红，与双引号 string 同色）
        [/'([^'\\]|\\.)*'/, 'attribute.value'],
        [/-?\d+(\.\d+)?([eE][-+]?\d+)?/, 'number'],
        [/\b(true|false|null)\b/, 'keyword'],
        // 把 "$if" / "$repeat" 等指令 key 单独标（放前面优先匹配）
        [
          /"(\$if|\$then|\$else|\$repeat|\$set|\$switch|\$raw)"/,
          'type.identifier',
        ],
        // JSON 属性名 key 单独着色（蓝色），与字符串值（暗红）区分
        [/"([^"\\]|\\.)*"(?=\s*:)/, 'key'],
        [/"/, { token: 'string.quote', next: '@string' }],
        [/[{}\[\],:]/, 'delimiter'],
      ],
      string: [
        [/\\./, 'string.escape'],
        // 字符串里遇到 ${ → 切到 placeholder
        [/\$\{/, { token: 'placeholder.bracket', next: '@placeholder' }],
        [/"/, { token: 'string.quote', next: '@pop' }],
        [/[^"\\$]+/, 'string'],
        [/\$/, 'string'],
      ],
      placeholder: [
        [/\}/, { token: 'placeholder.bracket', next: '@pop' }],
        // 函数：标识符紧跟 (
        [/[a-zA-Z_][a-zA-Z0-9_]*(?=\()/, 'support.function'],
        [/[a-zA-Z_][a-zA-Z0-9_]*/, 'variable'],
        [/'([^'\\]|\\.)*'/, 'string'],
        [/"([^"\\]|\\.)*"/, 'string'],
        [/-?\d+(\.\d+)?/, 'number'],
        [/[+\-*/%=!<>|&?:.,()\[\]]/, 'operator'],
      ],
      xmlComment: [
        [/-->/, { token: 'comment', next: '@pop' }],
        [/[^-]+/, 'comment'],
        [/./, 'comment'],
      ],
      xmlDecl: [
        [/\?>/, { token: 'comment', next: '@pop' }],
        [/[^?]+/, 'comment'],
        [/./, 'comment'],
      ],
      xmlCdata: [
        [/\]\]>/, { token: 'comment', next: '@pop' }],
        [/[^\]]+/, 'comment'],
        [/./, 'comment'],
      ],
    },
  })

  // 深色主题（对标 Postman 响应视图）：key 浅蓝 / 字符串橘 / 数字浅绿 /
  // 布尔蓝 / 标签蓝 / 属性浅蓝 / 属性值橘 / 注释绿 / 占位符紫
  monaco.editor.defineTheme('mockapi-dark', {
    base: 'vs-dark',
    inherit: true,
    rules: [
      { token: 'placeholder.bracket', foreground: 'c586c0', fontStyle: 'bold' },
      { token: 'support.function', foreground: 'dcdcaa' },
      { token: 'variable', foreground: '4ec9b0' },
      { token: 'type.identifier', foreground: 'c586c0', fontStyle: 'italic' },
      { token: 'key', foreground: '9cdcfe' },
      { token: 'tag', foreground: '569cd6' },
      { token: 'attribute.name', foreground: '9cdcfe' },
      { token: 'attribute.value', foreground: 'ce9178' },
      { token: 'string', foreground: 'ce9178' },
      { token: 'string.quote', foreground: 'ce9178' },
      { token: 'string.escape', foreground: 'd7ba7d' },
      { token: 'operator', foreground: '808080' },
      { token: 'delimiter', foreground: '808080' },
      { token: 'number', foreground: 'b5cea8' },
      { token: 'keyword', foreground: '569cd6' },
      { token: 'comment', foreground: '6a9955', fontStyle: 'italic' },
    ],
    colors: {
      'editor.background': '#1e1e1e',
    },
  })
}
}
// registerLanguageAndTheme() called inside onMounted after monaco is loaded
// ---------------------------------------------------------------------------
// 2.5) 补全：函数 + 上下文变量
//
//    - 函数清单从后端 /template/functions 拉一次，缓存在模块级；
//    - 触发条件：当前 ${ ... } 内部输入字母 / 触发字符 . / $；
//    - 范围限制：仅在 placeholder.bracket 之间触发，避免普通字符串污染。
// ---------------------------------------------------------------------------
let _functionsCache: FunctionMeta[] | null = null
let _functionsPromise: Promise<FunctionMeta[]> | null = null

async function ensureFunctions(): Promise<FunctionMeta[]> {
  if (_functionsCache) return _functionsCache
  if (!_functionsPromise) {
    _functionsPromise = listFunctions()
      .then((r) => {
        _functionsCache = r.data.functions
        return _functionsCache
      })
      .catch(() => [])
  }
  return _functionsPromise
}

// 上下文里能直接访问的变量名（来自 build_default_context）
const CTX_VARS = [
  { label: 'request', detail: '请求对象（method/path/headers/query/body/...）' },
  { label: 'path', detail: '路径参数 dict' },
  { label: 'faker', detail: 'faker 命名空间（faker.name() 等）' },
  { label: 'client_ip', detail: '客户端 IP' },
]

const REQUEST_PROPS = [
  { label: 'method', detail: 'HTTP 方法' },
  { label: 'path', detail: '请求路径（不含 query）' },
  { label: 'headers', detail: '请求头 dict（key 大小写敏感）' },
  { label: 'query', detail: '查询参数 dict' },
  { label: 'body', detail: '原始 body 字符串' },
  { label: 'path_params', detail: '路径参数 dict' },
  { label: 'client_ip', detail: '客户端 IP 字符串' },
]

// 是否已经注册过补全 provider，避免组件多次 mount 时重复注入
let _completionRegistered = false
let _hoverRegistered = false

/** 当前项目的全局变量元数据。由 refreshBankVars 写入；provider 闭包是模块级的，
 *  拿不到实例 prop，所以数据经这条通道进来。 */
let bankVars: BankVarMeta[] = []

/**
 * 拉取（或复用缓存）当前项目的全局变量名。
 * 调用时机：编辑器挂载、projectId 变化、父组件在变量增删改后显式调用。
 */
async function refreshBankVars(force = false) {
  const pid = props.projectId || 0
  if (!pid) {
    bankVars = []
    return
  }
  bankVars = await loadBankVars(pid, { force })
}

/**
 * CompletionSeed.kind 是字符串字面量（纯逻辑层刻意不 import monaco 的枚举），
 * 这里映射回 monaco 的 CompletionItemKind。
 * 只能在 provider 内调用：monaco 是挂载时动态 import 的，模块顶层还没有值。
 */
function seedKindToMonaco(kind: SeedKind): MonacoType.languages.CompletionItemKind {
  return monaco.languages.CompletionItemKind[kind]
}

// Mock API Platform 指令 key 的描述（hover 时展示）；与 monarch tokenizer 同步维护
const DIRECTIVE_DOCS: Record<string, { signature: string; description: string }> = {
  $if: {
    signature: '"$if": "<expr>", "$then": <node>, "$else": <node>',
    description:
      '条件分支：表达式为真取 $then，否则取 $else；缺 $else 时该节点被移除。',
  },
  $then: {
    signature: '"$then": <node>',
    description: '$if 为真时使用的子节点。',
  },
  $else: {
    signature: '"$else": <node>',
    description: '$if 为假时使用的子节点。可省略。',
  },
  $repeat: {
    signature: '["${repeat(<count|items>[, as=\'x\'])}", <template>]',
    description:
      '循环展开：写在数组首位，可传整数次数或 list；as= 命名循环变量。',
  },
  $set: {
    signature: '"$set": { "name": <value>, ... }',
    description: '声明局部变量；同对象其它键可直接引用这些名字。',
  },
  $switch: {
    signature: '"$switch": "<expr>", "branches": { "<value>": <node>, ... }',
    description: '多分支选择：按表达式结果挑分支；可加 "$default" 兜底。',
  },
  $raw: {
    signature: '"$raw": <node>',
    description: '原样输出，跳过模板渲染。常用于把整段 JSON 直接透出。',
  },
}

function registerCompletion() {
  if (_completionRegistered) return
  _completionRegistered = true

  monaco.languages.registerCompletionItemProvider(LANG_ID, {
    // ., $ 都触发；其它字母靠 quickSuggestions
    triggerCharacters: ['.', '$', '{'],
    // ⚠️ incomplete:true 是**承重**的，不是可选的礼貌标记。
    // monaco 的 suggestModel._onNewContext 只在两种情况下重新调用 provider：
    //   1) 打了触发字符（. $ {）
    //   2) 上一次的结果标了 incomplete
    // 否则它只拿「缓存下来的条目」按模糊子序列重新过滤。2026-10-12 实测：
    // 输入 ${vars.global.beta 时列表仍显示 t5_beta_id —— 纯逻辑层按 startsWith
    // 早返回空了，provider 根本没被再调用；输入 ${vars 时列表停在通用分支的
    // vars.* 文档条目上，vars 分支的 global 从未露面。
    // 标了 incomplete 后每敲一键都重新问 provider，本层自己做的前缀收窄才生效。
    async provideCompletionItems(model, position) {
      // 仅在 ${ ... } 内部触发：往前扫到本行起点，看最近一个 ${ 是否
      // 早于最近一个 }；否则不补
      const line = model.getLineContent(position.lineNumber)
      const prefix = line.slice(0, position.column - 1)
      const lastOpen = prefix.lastIndexOf('${')
      const lastClose = prefix.lastIndexOf('}')
      if (lastOpen < 0 || lastOpen < lastClose) return { suggestions: [] }

      // 触发段：${ 之后到光标
      const inner = prefix.slice(lastOpen + 2)
      // 末尾单词
      const wordMatch = /([a-zA-Z_][a-zA-Z0-9_.]*)$/.exec(inner)
      const word = wordMatch?.[1] ?? ''
      const wordInfo = model.getWordUntilPosition(position)
      const range = new monaco.Range(
        position.lineNumber,
        wordInfo.startColumn,
        position.lineNumber,
        wordInfo.endColumn,
      )

      // request.xxx 场景：直接给 REQUEST_PROPS
      if (word.startsWith('request.')) {
        return {
          incomplete: true,
          suggestions: REQUEST_PROPS.map((p) => ({
            label: p.label,
            kind: monaco.languages.CompletionItemKind.Field,
            insertText: p.label,
            detail: p.detail,
            range,
          })),
        }
      }

      // vars. 家族：命名空间级提示 global，members 级提示变量名。
      // 必须单独分支：若只并进下面的通用列表，用户输入 vars.global. 时 word
      // 就是 'vars.global.'，monaco 按它前缀过滤函数/变量列表得空集，弹窗不出现。
      const varsMatch = matchVarsPrefix(inner)
      if (varsMatch) {
        const seeds =
          varsMatch.level === 'members'
            ? buildGlobalVarSeeds(bankVars, varsMatch.typed)
            : buildVarsNamespaceSeeds(word)
        if (!seeds.length) return { suggestions: [] }
        // 区间只覆盖用户已打的那几个字符：monaco 默认的取词口径按点断词，
        // 会把 vars.global.au 切成 au，插下去就剩半个名字。
        const r = typedReplaceRange(position.lineNumber, position.column, varsMatch.typed)
        return {
          incomplete: true,
          suggestions: seeds.map((s) => ({
            ...s,
            kind: seedKindToMonaco(s.kind),
            range: new monaco.Range(
              r.startLineNumber,
              r.startColumn,
              r.endLineNumber,
              r.endColumn,
            ),
          })),
        }
      }

      // 通用：函数 + 上下文变量
      const functions = await ensureFunctions()
      const fnItems = functions.map((f) => ({
        label: f.name,
        kind: monaco.languages.CompletionItemKind.Function,
        // 用 snippet 在补全后把光标放进括号内（$0 是 monaco 的占位符）
        insertText: f.signature.includes('(')
          ? `${f.name}($0)`
          : `${f.name}()`,
        insertTextRules:
          monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet,
        detail: `${f.signature} -> ${f.returns}`,
        documentation: { value: f.description + '\n\n示例：`' + f.example + '`' },
        range,
      }))
      const varItems = CTX_VARS.map((v) => ({
        label: v.label,
        kind: monaco.languages.CompletionItemKind.Variable,
        insertText: v.label,
        detail: v.detail,
        range,
      }))
      return { incomplete: true, suggestions: [...fnItems, ...varItems] }
    },
  })
}

/**
 * Hover 提示：
 *   - 把光标放到 ``"$if"`` / ``"$repeat"`` 等指令 key 上，弹出文档片段
 *   - 把光标放到 ``${ ... }`` 内的函数名上，弹出函数签名 + 描述
 * 不在 placeholder 内的标识符不响应，避免普通字符串里的英文单词被误判。
 */
function registerHover() {
  if (_hoverRegistered) return
  _hoverRegistered = true

  monaco.languages.registerHoverProvider(LANG_ID, {
    async provideHover(model, position) {
      if ((model as any).__varInput) return null // VarInput 自有 hover 已覆盖同 model，全局 provider 让路（RULING-2 共存延续）
      const word = model.getWordAtPosition(position)
      if (!word) return null
      const line = model.getLineContent(position.lineNumber)
      const token = word.word

      // 1) 指令 key：当前 token 形如 $if/$repeat/...，且前面紧跟 "
      //    （即 JSON 对象 key 形式 "$if"）。token 本身被 monaco 切成
      //    不带 $ 的部分，所以我们额外检查 word.startColumn-2 的字符
      //    是不是 $。
      const charBefore =
        word.startColumn >= 2 ? line.charAt(word.startColumn - 2) : ''
      const dollarKey = charBefore === '$' ? '$' + token : null
      if (dollarKey && DIRECTIVE_DOCS[dollarKey]) {
        const d = DIRECTIVE_DOCS[dollarKey]
        return {
          range: new monaco.Range(
            position.lineNumber,
            word.startColumn - 1,
            position.lineNumber,
            word.endColumn,
          ),
          contents: [
            { value: `**${dollarKey}** — Mock API Platform 指令` },
            { value: '```\n' + d.signature + '\n```' },
            { value: d.description },
          ],
        }
      }

      // 2) 占位符内函数 / 变量：仅在 ${...} 内才响应
      const prefix = line.slice(0, word.startColumn - 1)
      const lastOpen = prefix.lastIndexOf('${')
      const lastClose = prefix.lastIndexOf('}')
      if (lastOpen < 0 || lastOpen < lastClose) return null

      // 2.1 函数（从缓存里找）
      const functions = await ensureFunctions()
      const fn = functions.find((f) => f.name === token)
      if (fn) {
        return {
          contents: [
            { value: `**${fn.name}** — \`${fn.category}\`` },
            { value: '```\n' + fn.signature + ' -> ' + fn.returns + '\n```' },
            { value: fn.description },
            { value: '示例：`' + fn.example + '`' },
          ],
        }
      }

      // 2.2 上下文变量
      const ctx = CTX_VARS.find((v) => v.label === token)
      if (ctx) {
        return {
          contents: [{ value: `**${ctx.label}** — ${ctx.detail}` }],
        }
      }

      return null
    },
  })
}

// ---------------------------------------------------------------------------
// 3) 生命周期
// ---------------------------------------------------------------------------
/**
 * 能力探测：Monaco 的 editor.api 产物里用了 RegExp 的 `d` 标志（match
 * indices，Chrome 90+ 才支持）。老内核（生产机 Chrome 87 / V8 8.7）会在
 * 模块顶层 `new RegExp(..., "d")` 处直接抛 "Invalid flags"，导致整个
 * 动态 import 失败。提前探测：不支持就根本不加载 Monaco，直接走 textarea，
 * 避免白下载 2.2MB、报错、还留一个挂不上编辑器的空 div（即"一片空白无法
 * 选中"的来源）。
 */
function monacoSupported(): boolean {
  try {
    // eslint-disable-next-line no-new
    new RegExp('x', 'd')
    return true
  } catch {
    return false
  }
}

/**
 * Postman 式变量药丸：把每个 ${...} 整段标上浅橙圆角底。
 * - 括号配对扫描（支持嵌套 ${}，跳过引号内 }），未闭合的标红虚线底
 * - 只画背景 + 圆角，内部函数名/变量的 token 颜色保留
 * - 内容变化后 debounce 250ms 重刷，避免每键一次全量扫描
 */
function refreshVarDecorations() {
  if (!editor || !monaco) return
  const model = editor.getModel()
  if (!model) return
  const text = model.getValue()
  const decorations: MonacoType.editor.IModelDeltaDecoration[] = []
  let i = 0
  while (i < text.length) {
    const open = text.indexOf('${', i)
    if (open < 0) break
    let depth = 1
    let j = open + 2
    let inS = false
    let inD = false
    while (j < text.length && depth > 0) {
      const ch = text[j]
      if (inS) {
        if (ch === '\\') j++
        else if (ch === "'") inS = false
      } else if (inD) {
        if (ch === '\\') j++
        else if (ch === '"') inD = false
      } else if (ch === "'") inS = true
      else if (ch === '"') inD = true
      else if (ch === '$' && text[j + 1] === '{') {
        depth++
        j++
      } else if (ch === '}') depth--
      j++
    }
    if (depth === 0) {
      decorations.push({
        range: monaco.Range.fromPositions(
          model.getPositionAt(open),
          model.getPositionAt(j),
        ),
        options: { inlineClassName: 'mpt-var-pill' },
      })
      i = j
    } else {
      decorations.push({
        range: monaco.Range.fromPositions(
          model.getPositionAt(open),
          model.getPositionAt(text.length),
        ),
        options: { inlineClassName: 'mpt-var-pill mpt-var-unclosed' },
      })
      break
    }
  }
  varDecoIds = editor.deltaDecorations(varDecoIds, decorations)
}
function scheduleVarDecorations() {
  if (varDecoTimer) clearTimeout(varDecoTimer)
  varDecoTimer = setTimeout(refreshVarDecorations, 250)
}

onMounted(async () => {
  if (!monacoSupported()) {
    monacoOk.value = false
    return
  }
  if (!hostRef.value) return
  try {
    monaco = await import('monaco-editor/esm/vs/editor/editor.api')
  } catch (e) {
    console.warn('[TemplateEditor] Monaco 加载失败，回退到纯文本编辑器', e)
    monacoOk.value = false
    return
  }
  // 折叠 contribution：editor.api 精简入口只带了 format（包内 editor.api.js 的
  // contrib 引入可查），不引入则 folding:true 形同虚设——行号区永无三角。
  // 2026-09-20 实证：裸编辑器 + folding:true 依然零折叠区，引入后对照全出三角。
  // 动态引入（与 editor.api 同模块图），失败不阻断编辑器（降级为无折叠）。
  try {
    await import('monaco-editor/esm/vs/editor/contrib/folding/browser/folding.js')
  } catch (e) {
    console.warn('[TemplateEditor] folding contribution 加载失败，折叠不可用', e)
  }
  // suggest contribution：**补全弹窗的渲染部件**。
  // editor.api 精简入口只带 format/folding 这类，不含 suggest 控制器。
  // 2026-10-12 实证（/tmp vite + Playwright 三变体对照）：只引 editor.api 时
  //   getContribution('editor.contrib.suggestController') === false，
  //   registerCompletionItemProvider 注册的 provider 是**死代码**（provider 在，
  // 但调用它并渲染列表的部件不存在，弹窗不可能出现）；补引 suggestController
  // 后为 true，键入 'he' 后 .suggest-widget 实际弹出。
  // 动态引入（与 editor.api 同模块图），失败不阻断编辑器（降级为无补全）。
  try {
    await import('monaco-editor/esm/vs/editor/contrib/suggest/browser/suggestController.js')
  } catch (e) {
    console.warn('[TemplateEditor] suggest contribution 加载失败，补全不可用', e)
  }
  registerLanguageAndTheme()
  // 编辑器挂载时先打开补全注册（仅首次生效）
  registerCompletion()
  registerHover()
  // 触发一次预拉，让首次输入时已经能用
  ensureFunctions()
  // 全局变量名册同样预热：首次输入 ${vars.global. 时名单已在手
  refreshBankVars()
  editor = monaco.editor.create(hostRef.value, {
    value: props.modelValue || '',
    language: props.language || LANG_ID,
    theme: 'mockapi-dark',
    automaticLayout: true,
    fontFamily:
      'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
    fontSize: 12.5,
    minimap: { enabled: false },
    scrollBeyondLastLine: false,
    smoothScrolling: true,
    tabSize: 2,
    renderLineHighlight: 'gutter',
    readOnly: props.readonly === true,
    // 折叠（对标 Postman gutter 箭头）：缩进策略 + 箭头常显 + 高亮折叠区
    folding: true,
    foldingStrategy: 'indentation',
    showFoldingControls: 'always',
    foldingHighlight: true,
    // 关掉与 worker 相关的智能感知；JSON schema 校验留给后端 /template/validate
    // M9-B：把字符串内补全打开，因为我们的 ${...} 一定在字符串中。
    // other / comments 仍然关；strings 打开让 quickSuggestions 在字符串里触发。
    quickSuggestions: { other: true, comments: false, strings: true },
    suggestOnTriggerCharacters: true,
    parameterHints: { enabled: false },
    // M10：开启 hover，让 registerHoverProvider 的提示能显示出来
    hover: { enabled: true },
  })

  editor.onDidChangeModelContent(() => {
    scheduleVarDecorations()
    if (isSettingProgrammatically) {
      isSettingProgrammatically = false
      return
    }
    emit('update:modelValue', editor?.getValue() ?? '')
  })
  // 换行开关透传时 monaco 可能尚未就绪（如放大抽屉刚打开）：先收进 pending，
  // 挂载后补下发，避免开关丢失
  if (pendingOptions) {
    editor.updateOptions(pendingOptions)
    pendingOptions = null
  }
  refreshVarDecorations()
})

onBeforeUnmount(() => {
  if (varDecoTimer) clearTimeout(varDecoTimer)
  editor?.dispose()
  editor = null
})

watch(
  () => props.modelValue,
  (v) => {
    if (editor) {
      if (v !== editor.getValue()) {
        isSettingProgrammatically = true
        editor.setValue(v ?? '')
      }
    } else if (v !== taText.value) {
      taText.value = v ?? ''
    }
  },
)

watch(
  () => props.readonly,
  (v) => editor?.updateOptions({ readOnly: v === true }),
)

// 项目切换：旧项目的变量名必须立刻失效，不能留着被联想出来。
// invalidateBankVars() 省略参数 = 全清；传 0 是静默 no-op（0 被当作「无项目」），
// 所以这里宁可全清也不拿 props.projectId 去调。
watch(
  () => props.projectId,
  () => {
    invalidateBankVars()
    refreshBankVars(true)
  },
)

// ---------------------------------------------------------------------------
// 4) expose 给父组件
// ---------------------------------------------------------------------------
// 换行开关等编辑器选项透传：monaco 未就绪时先排队，挂载后补下发
let pendingOptions: Pick<MonacoType.editor.IEditorOptions, 'wordWrap'> | null = null
function updateOptions(opts: Pick<MonacoType.editor.IEditorOptions, 'wordWrap'>) {
  if (editor) editor.updateOptions({ wordWrap: opts.wordWrap })
  else pendingOptions = { ...(pendingOptions || {}), ...opts }
}
function focus() {
  if (editor) editor.focus()
  else taRef.value?.focus()
}
function getValue(): string {
  if (editor) return editor.getValue()
  return taText.value
}
function setValue(v: string) {
  const val = v ?? ''
  if (editor) {
    isSettingProgrammatically = true
    editor.setValue(val)
  } else {
    taText.value = val
  }
}
/**
 * 在光标处插入文本；有选区则替换。
 * "函数库 -> 插入" 调用此方法把代码片段写到光标位置。
 */
function insert(text: string) {
  if (editor) {
    const sel = editor.getSelection()
    const range =
      sel ?? editor.getModel()!.getFullModelRange().collapseToStart()
    editor.executeEdits('insert', [{ range, text, forceMoveMarkers: true }])
    editor.focus()
    return
  }
  const ta = taRef.value
  const s = ta?.selectionStart ?? taText.value.length
  const e = ta?.selectionEnd ?? taText.value.length
  taText.value = taText.value.slice(0, s) + text + taText.value.slice(e)
  emit('update:modelValue', taText.value)
  ta?.focus()
  const pos = s + text.length
  ta?.setSelectionRange(pos, pos)
}

/**
 * 给 monaco 模型挂"问题标记"。
 *
 * 入参用通用形状（line/column 1-based、severity 'error'|'warning'），
 * 内部映射到 monaco.MarkerSeverity；marker.source 固定为 mockapi，
 * 这样如果以后接入其它语言服务也容易区分来源。
 *
 * 没有 line 的 issue 会落到第 1 行整行高亮，避免"看不见"。
 */
export interface EditorMarker {
  message: string
  severity: 'error' | 'warning' | 'info'
  line?: number | null
  column?: number | null
  endLine?: number | null
  endColumn?: number | null
  code?: string
}

function setMarkers(markers: EditorMarker[]) {
  if (!editor) return
  const model = editor.getModel()
  if (!model) return
  const sev = (s: EditorMarker['severity']) =>
    s === 'error'
      ? monaco.MarkerSeverity.Error
      : s === 'warning'
      ? monaco.MarkerSeverity.Warning
      : monaco.MarkerSeverity.Info
  const items: MonacoType.editor.IMarkerData[] = markers.map((m) => {
    const line = m.line && m.line > 0 ? m.line : 1
    const col = m.column && m.column > 0 ? m.column : 1
    const endLine =
      m.endLine && m.endLine > 0 ? m.endLine : line
    // 没给 endColumn 时尽量扩到行尾，让红线更显眼
    const endColumn =
      m.endColumn && m.endColumn > 0
        ? m.endColumn
        : model.getLineMaxColumn(endLine)
    return {
      severity: sev(m.severity),
      message: m.message,
      startLineNumber: line,
      startColumn: col,
      endLineNumber: endLine,
      endColumn,
      source: 'mockapi',
      code: m.code,
    }
  })
  monaco.editor.setModelMarkers(model, 'mockapi', items)
}

function clearMarkers() {
  if (!editor) return
  const model = editor.getModel()
  if (!model) return
  monaco.editor.setModelMarkers(model, 'mockapi', [])
}

defineExpose({
  focus,
  getValue,
  setValue,
  insert,
  setMarkers,
  clearMarkers,
  updateOptions,
  /** 供父组件在「数据银行变量增删改」成功后调用，让补全立刻拿到新名单 */
  refreshBankVars: (force = true) => refreshBankVars(force),
})
</script>

<style scoped>
.tpl-editor {
  flex: 1;
  min-height: 320px;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
  overflow: hidden;
  background: #1e1e1e;
}
/* Postman 式变量药丸：${...} 浅橙底 + 圆角；未闭合标红虚线底 */
:deep(.mpt-var-pill) {
  background: rgba(249, 115, 22, 0.16);
  border-radius: 4px;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
}
:deep(.mpt-var-unclosed) {
  background: rgba(244, 63, 94, 0.13);
  border-bottom: 1px dashed #f43f5e;
}
.tpl-fallback {
  flex: 1;
  width: 100%;
  min-height: 320px;
  padding: 8px;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
  background: #1e1e1e;
  color: #d4d4d4;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  resize: vertical;
  outline: none;
}
</style>
