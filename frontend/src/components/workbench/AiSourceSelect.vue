<!--
  AI 源切换器（授权模型 Phase 5）：
  - 默认选中项目默认位（default），可选队列行 / 系统默认 / 环境变量
  - 禁用源置灰不可选；抽屉级状态，切会话保留
  - AiAssistDrawer 与 DataBankDrawer(SQL 生成)复用
-->
<template>
  <el-select
    :model-value="modelValue"
    value-key="key"
    size="small"
    style="width: 100%"
    placeholder="AI 源（默认自动）"
    @change="$emit('update:modelValue', $event)"
  >
    <el-option :value="defaultValue" label="默认（项目默认位）">
      <span>默认（项目默认位）</span>
      <span v-if="defaultName" class="ass-opt-sub"> — {{ defaultName }}</span>
    </el-option>
    <el-option
      v-for="s in sortedSources"
      :key="`${s.kind}:${s.binding_id ?? ''}`"
      :value="optionValue(s)"
      :disabled="!s.enabled"
      :label="optionLabel(s)"
    >
      <span>{{ sourceIcon(s) }} {{ s.name }}{{ s.model ? `（${s.model}）` : '' }}</span>
      <el-tag v-if="s.is_default" size="small" type="success" style="margin-left: 6px">默认</el-tag>
      <span v-if="!s.enabled" class="ass-opt-sub"> — {{ s.disabled_reason }}</span>
    </el-option>
  </el-select>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { AISourceItem } from '@/api/bank'

export interface SourceValue {
  kind: 'default' | 'binding' | 'system' | 'env'
  binding_id?: number | null
  /** el-select value-key 比对用（kind+binding 组合唯一） */
  key?: string
}

const props = defineProps<{
  modelValue: SourceValue
  sources: AISourceItem[]
}>()

defineEmits<{
  (e: 'update:modelValue', v: SourceValue): void
}>()

function vkey(kind: string, bindingId?: number | null): string {
  return `${kind}:${bindingId ?? ''}`
}
const defaultValue = { kind: 'default', key: vkey('default') } as SourceValue
const defaultName = computed(() => {
  const d = props.sources.find((s) => s.is_default && s.enabled)
  return d ? `${d.name}${d.model ? `（${d.model}）` : ''}` : ''
})
/** 可用排上、禁用沉底（稳定排序，各组内保持后端原顺序；默认项在模板内首位不动；
 * 只认 enabled === false 为禁用，缺字段视为可用，避免误沉）。
 * 另：system/env 类条目不可用时直接隐藏（无 Key/未配置时展示无意义，有 Key 时正常出现）；
 * binding 类禁用条目保留可见（队列管理需要看到它们）。 */
const sortedSources = computed(() =>
  [...props.sources]
    .filter((s) => s.enabled !== false || (s.kind !== 'system' && s.kind !== 'env'))
    .sort((a, b) => Number(a.enabled === false) - Number(b.enabled === false)),
)

function optionValue(s: AISourceItem): SourceValue {
  if (s.kind === 'binding')
    return { kind: 'binding', binding_id: s.binding_id, key: vkey('binding', s.binding_id) }
  return { kind: s.kind, key: vkey(s.kind) }
}
function optionLabel(s: AISourceItem): string {
  const base = `${s.name}${s.model ? `（${s.model}）` : ''}`
  return s.enabled ? base : `${base} — ${s.disabled_reason}`
}
function sourceIcon(s: AISourceItem): string {
  if (s.kind === 'system') return '⚙'
  if (s.kind === 'env') return '⌘'
  return ''
}
</script>

<style scoped>
.ass-opt-sub {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
</style>
