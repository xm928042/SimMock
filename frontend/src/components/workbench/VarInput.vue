<!-- frontend/src/components/workbench/VarInput.vue -->
<template>
  <div v-if="monacoOk" ref="hostRef" class="var-input"></div>
  <el-input v-else :model-value="modelValue" :placeholder="placeholder" :disabled="readonly" size="small" @input="emit('update:modelValue', $event)" />
</template>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'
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
let editor: MonacoType.editor.IStandaloneCodeEditor | null = null
let decoIds: string[] = []
const monacoOk = ref(true)
try { new RegExp('x', 'd') } catch { monacoOk.value = false }

const fnNames = ref<Set<string>>(new Set())
listFunctions().then((r) => { fnNames.value = new Set(r.data.functions.map((f) => f.name)); refreshDeco() }).catch(() => {})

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
  editor = monaco.editor.create(hostRef.value, {
    value: props.modelValue || '', language: 'mockapi-template', theme: 'mockapi-light',
    lineNumbers: 'off', minimap: { enabled: false }, folding: false, lineDecorationsWidth: 0,
    fontSize: 12.5, scrollBeyondLastLine: false, overviewRulerLanes: 0,
    scrollbar: { vertical: 'hidden', horizontal: 'hidden' },
    wordWrap: 'off', readOnly: props.readonly === true,
    quickSuggestions: { other: true, comments: false, strings: true },
    suggestOnTriggerCharacters: true, hover: { enabled: true },
  })
  editor.onDidChangeModelContent(() => { refreshDeco(); emit('update:modelValue', editor?.getValue() ?? '') })
  refreshDeco()
})
onBeforeUnmount(() => { editor?.dispose(); editor = null })
watch(() => props.modelValue, (v) => { if (editor && v !== editor.getValue()) editor.setValue(v ?? '') })
watch(() => props.readonly, (v) => editor?.updateOptions({ readOnly: v === true }))
watch(() => props.bankVars, refreshDeco)
defineExpose({ focus: () => editor?.focus() })
</script>
<style scoped>
.var-input { height: 28px; border: 1px solid #dcdfe6; border-radius: 4px; overflow: hidden; }
.var-input:focus-within { border-color: #409eff; }
:deep(.mpt-var-pill) { background: rgba(249, 115, 22, 0.16); border-radius: 4px; box-decoration-break: clone; -webkit-box-decoration-break: clone; }
:deep(.mpt-var-unclosed) { background: rgba(244, 63, 94, 0.13); border-bottom: 1px dashed #f43f5e; }
:deep(.mpt-var-unknown) { background: rgba(244,63,94,.13); border-bottom: 1px dashed #f43f5e; }
:deep(.mpt-var-bank-missing) { background: rgba(245, 158, 11, 0.14); border-bottom: 1px dashed #d97706; }
</style>
