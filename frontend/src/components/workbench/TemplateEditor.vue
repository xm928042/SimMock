<!--
  基于 monaco-editor 的模板编辑器。

  设计取舍：
  - 直接用 monaco-editor 包；不引 vue-monaco-editor 二次封装，
    主要为了精确控制 worker 注册与销毁。
  - 通过 v-model 与父组件交互：父组件给原始字符串，编辑器内部维护
    monaco model 自身的值；onDidChangeModelContent 时反向 emit。
  - 自定义 language=mockplant-template：在 JSON 之上叠加 ``${...}``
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
  <div ref="hostRef" class="tpl-editor"></div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
// 只引核心 editor.api，避免把 80+ 内置语言全打进产物。
// monaco 的所有 language contrib 都挂在 `monaco-editor` 主入口，
// 而 `editor.api` 只是 monaco namespace 本身 + 必要的 worker 协议；
// 我们自定义的 mockplant-template 语言通过 register 注入，不需要任何内置语言。
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api'

const props = defineProps<{
  modelValue: string
  language?: string
  readonly?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()

const hostRef = ref<HTMLDivElement | null>(null)
let editor: monaco.editor.IStandaloneCodeEditor | null = null
// 用一个标记屏蔽"watch 反写引起的内容变更事件"，避免双向同步死循环
let suppressNextEmit = false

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
// 2) 自定义语言 mockplant-template + 主题
//
//    monarch 用一个简单状态机：root -> string -> placeholder。
//    JSON 标点 / 数字 / 关键字基本沿用；额外把 ${ ... } 与
//    "$if" / "$repeat" / "$set" 等指令 token 化。
// ---------------------------------------------------------------------------
const LANG_ID = 'mockplant-template'
if (!monaco.languages.getLanguages().some((l) => l.id === LANG_ID)) {
  monaco.languages.register({ id: LANG_ID })
  monaco.languages.setMonarchTokensProvider(LANG_ID, {
    defaultToken: '',
    tokenPostfix: '.mpt',
    tokenizer: {
      root: [
        [/\/\/.*$/, 'comment'],
        [/-?\d+(\.\d+)?([eE][-+]?\d+)?/, 'number'],
        [/\b(true|false|null)\b/, 'keyword'],
        // 把 "$if" / "$repeat" 等指令 key 单独标
        [
          /"(\$if|\$then|\$else|\$repeat|\$set|\$switch|\$raw)"/,
          'type.identifier',
        ],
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
    },
  })

  monaco.editor.defineTheme('mockplant-light', {
    base: 'vs',
    inherit: true,
    rules: [
      { token: 'placeholder.bracket', foreground: 'a626a4', fontStyle: 'bold' },
      { token: 'support.function', foreground: 'c18401' },
      { token: 'variable', foreground: '0184bc' },
      { token: 'type.identifier', foreground: 'a626a4', fontStyle: 'italic' },
      { token: 'comment', foreground: '8e908c', fontStyle: 'italic' },
    ],
    colors: {},
  })
}

// ---------------------------------------------------------------------------
// 3) 生命周期
// ---------------------------------------------------------------------------
onMounted(() => {
  if (!hostRef.value) return
  editor = monaco.editor.create(hostRef.value, {
    value: props.modelValue || '',
    language: props.language || LANG_ID,
    theme: 'mockplant-light',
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
    // 关掉与 worker 相关的智能感知；JSON schema 校验留给后端 /template/validate
    quickSuggestions: { other: false, comments: false, strings: false },
    suggestOnTriggerCharacters: false,
    parameterHints: { enabled: false },
    hover: { enabled: false },
  })

  editor.onDidChangeModelContent(() => {
    if (suppressNextEmit) {
      suppressNextEmit = false
      return
    }
    emit('update:modelValue', editor?.getValue() ?? '')
  })
})

onBeforeUnmount(() => {
  editor?.dispose()
  editor = null
})

watch(
  () => props.modelValue,
  (v) => {
    if (!editor) return
    if (v === editor.getValue()) return
    suppressNextEmit = true
    editor.setValue(v ?? '')
  },
)

watch(
  () => props.readonly,
  (v) => editor?.updateOptions({ readOnly: v === true }),
)

// ---------------------------------------------------------------------------
// 4) expose 给父组件
// ---------------------------------------------------------------------------
function focus() {
  editor?.focus()
}
function getValue(): string {
  return editor?.getValue() ?? ''
}
function setValue(v: string) {
  if (!editor) return
  suppressNextEmit = true
  editor.setValue(v ?? '')
}
/**
 * 在光标处插入文本；有选区则替换。
 * "函数库 -> 插入" 调用此方法把代码片段写到光标位置。
 */
function insert(text: string) {
  if (!editor) return
  const sel = editor.getSelection()
  const range =
    sel ?? editor.getModel()!.getFullModelRange().collapseToStart()
  editor.executeEdits('insert', [{ range, text, forceMoveMarkers: true }])
  editor.focus()
}

defineExpose({ focus, getValue, setValue, insert })
</script>

<style scoped>
.tpl-editor {
  flex: 1;
  min-height: 320px;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  overflow: hidden;
}
</style>
