<!-- frontend/src/components/workbench/VarInput.vue -->
<template>
  <div v-if="monacoOk" ref="hostRef" class="var-input"></div>
  <el-input v-else ref="inputRef" :model-value="modelValue" :placeholder="placeholder" :disabled="readonly" size="small" @input="emit('update:modelValue', $event)" />
</template>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'
import type { InputInstance } from 'element-plus'
import { scanVarSpans, classifyInner } from '@/utils/varTokens'
import { listFunctions } from '@/api/template'

let monaco: typeof MonacoType
const props = defineProps<{
  modelValue: string
  placeholder?: string
  readonly?: boolean
  bankVars?: string[]
  requestCtx?: Record<string, any>
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()
const hostRef = ref<HTMLDivElement | null>(null)
const inputRef = ref<InputInstance | null>(null)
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

// 幂等自注册：TemplateEditor 未挂载时也能独立工作；已注册则跳过 register
// （重复注册抛错，先查 getLanguages）。tokens provider 与 defineTheme 每次重设——
// defineTheme 覆盖安全，HMR 后规则更新能生效（参照 TemplateEditor 注释的 HMR 理由）。
// 最小 monarch 规则只覆盖 varTokens 语义：placeholder 切分、函数名、变量名；
// 未知/缺失/未闭合走 decoration class，不依赖主题。
function registerLanguageAndTheme() {
  if (!monaco.languages.getLanguages().some((l) => l.id === LANG_ID)) {
    monaco.languages.register({ id: LANG_ID })
  }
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
listFunctions().then((r) => { if (cancelled) return; fnNames.value = new Set(r.data.functions.map((f) => f.name)); refreshDeco() }).catch(() => {})

function refreshDeco() {
  if (!editor || !monaco) return
  const model = editor.getModel(); if (!model) return
  const text = model.getValue()
  const bank = new Set(props.bankVars || [])
  const decos: MonacoType.editor.IModelDeltaDecoration[] = []
  for (const s of scanVarSpans(text)) {
    const r = monaco.Range.fromPositions(model.getPositionAt(s.open), model.getPositionAt(s.end))
    if (!s.closed) { decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill mpt-var-unclosed' } }); continue }
    const k = classifyInner(s.inner, { functions: fnNames.value, bankVars: bank })
    if (k === 'unknown') {
      decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill mpt-var-unknown' } })
    } else if (k === 'bank-missing') {
      decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill mpt-var-bank-missing' } })
    } else {
      decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill' } })
    }
  }
  decoIds = editor.deltaDecorations(decoIds, decos)
}

onMounted(async () => {
  if (!monacoOk.value || !hostRef.value) return
  try { monaco = await import('monaco-editor/esm/vs/editor/editor.api') }
  catch { monacoOk.value = false; return }
  if (cancelled || !hostRef.value) return
  registerLanguageAndTheme()
  editor = monaco.editor.create(hostRef.value, {
    value: props.modelValue || '', language: LANG_ID, theme: THEME_ID,
    automaticLayout: true,
    lineNumbers: 'off', minimap: { enabled: false }, folding: false, lineDecorationsWidth: 0,
    fontSize: 12.5, scrollBeyondLastLine: false, overviewRulerLanes: 0,
    scrollbar: { vertical: 'hidden', horizontal: 'hidden' },
    wordWrap: 'off', readOnly: props.readonly === true,
    quickSuggestions: { other: true, comments: false, strings: true },
    suggestOnTriggerCharacters: true, hover: { enabled: true },
  })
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
})
onBeforeUnmount(() => { cancelled = true; editor?.dispose(); editor = null })
watch(() => props.modelValue, (v) => {
  if (!editor) return
  const next = v ?? ''
  if (next !== editor.getValue()) {
    isSettingProgrammatically = true
    editor.setValue(next)
  }
})
watch(() => props.readonly, (v) => editor?.updateOptions({ readOnly: v === true }))
watch(() => props.bankVars, refreshDeco)
defineExpose({ focus: () => { if (editor) editor.focus(); else inputRef.value?.focus() } })
</script>
<style scoped>
.var-input { height: 28px; border: 1px solid #dcdfe6; border-radius: 4px; overflow: hidden; }
.var-input:focus-within { border-color: #409eff; }
:deep(.mpt-var-pill) { background: rgba(249, 115, 22, 0.16); border-radius: 4px; box-decoration-break: clone; -webkit-box-decoration-break: clone; }
:deep(.mpt-var-unclosed) { background: rgba(244, 63, 94, 0.13); border-bottom: 1px dashed #f43f5e; }
:deep(.mpt-var-unknown) { background: rgba(244,63,94,.13); border-bottom: 1px dashed #f43f5e; }
:deep(.mpt-var-bank-missing) { background: rgba(245, 158, 11, 0.14); border-bottom: 1px dashed #d97706; }
</style>
