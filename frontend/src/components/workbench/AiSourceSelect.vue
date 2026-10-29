<!--
  AI 源切换器（授权模型 Phase 5）：
  - 默认选中项目默认位（default），可选队列行 / 环境变量
  - 禁用源置灰不可选；抽屉级状态，切会话保留
  - AiAssistDrawer 与 DataBankDrawer(SQL 生成)复用
-->
<template>
  <el-select
    v-if="loading || usableSources.length"
    :model-value="modelValue"
    value-key="key"
    size="small"
    style="width: 100%"
    :placeholder="t('aiAssist.sourcePlaceholder')"
    :disabled="loading"
    :loading="loading"
    @change="$emit('update:modelValue', $event)"
  >
    <el-option
      v-for="s in sortedSources"
      :key="`${s.kind}:${s.binding_id ?? ''}`"
      :value="optionValue(s)"
      :disabled="!s.enabled"
      :label="optionLabel(s)"
    >
      <span>{{ sourceIcon(s) }} {{ s.name }}{{ s.model ? t('aiAssist.modelSuffix', { model: s.model }) : '' }}</span>
      <el-tag v-if="s.is_default" size="small" type="success" style="margin-left: 6px">{{ t('aiAssist.sourceDefaultTag') }}</el-tag>
      <!-- ⚠️ 2026-10-30 i18n：disabled_reason 中文原文只作回落，英文界面读 _key -->
      <span v-if="!s.enabled" class="ass-opt-sub"> — {{ reasonText(s) }}</span>
    </el-option>
  </el-select>
  <div v-else class="ass-empty">{{ t('aiAssist.sourceEmpty') }}</div>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { AISourceItem } from '@/api/bank'

const { t } = useI18n()

export interface SourceValue {
  kind: 'default' | 'binding' | 'env'
  binding_id?: number | null
  /** el-select value-key 比对用（kind+binding 组合唯一） */
  key?: string
}

const props = defineProps<{
  modelValue: SourceValue
  sources: AISourceItem[]
  /** 数据加载中：此时不展示“暂无相关配置”，也不做自动解析 */
  loading?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: SourceValue): void
}>()

/** 可用排上、禁用沉底（稳定排序，各组内保持后端原顺序；默认项在模板内首位不动；
 * 只认 enabled === false 为禁用，缺字段视为可用，避免误沉）。
 * 另：env 类条目不可用时直接隐藏（无 Key/未配置时展示无意义，有 Key 时正常出现）；
 * binding 类禁用条目保留可见（队列管理需要看到它们）。 */
const sortedSources = computed(() =>
  [...props.sources]
    .filter((s) => s.enabled !== false || s.kind !== 'env')
    .sort((a, b) => Number(a.enabled === false) - Number(b.enabled === false)),
)

/** 可用条目（enabled !== false；env 不可用已在 sortedSources 过滤） */
const usableSources = computed(() => sortedSources.value.filter((s) => s.enabled !== false))

/** 自动解析：有默认配置用默认（须可用），否则取第一个可用；无可用不碰（父级展示暂无提示）。
 * 只在当前值为 auto 哨兵（default）或已失效（不在可用中）时纠正，不跟用户显式选择抢。 */
function resolveSource() {
  if (props.loading) return
  const cur = props.modelValue
  const ok = cur && cur.kind !== 'default'
    && usableSources.value.some((s) => optionValue(s).key === cur.key)
  if (ok) return
  const pick = usableSources.value.find((s) => s.is_default) ?? usableSources.value[0]
  if (pick) emit('update:modelValue', optionValue(pick))
}
watch([() => props.sources, () => props.modelValue], resolveSource, { immediate: true })

function vkey(kind: string, bindingId?: number | null): string {
  return `${kind}:${bindingId ?? ''}`
}

function optionValue(s: AISourceItem): SourceValue {
  if (s.kind === 'binding')
    return { kind: 'binding', binding_id: s.binding_id, key: vkey('binding', s.binding_id) }
  return { kind: s.kind, key: vkey(s.kind) }
}
function optionLabel(s: AISourceItem): string {
  // ⚠️ 2026-10-30 i18n：原来这里是硬编码全角括号 `（model）`，英文界面下
  //   下拉框回显成「name（gpt-4）— 已禁用」这种中英混排。括号与破折号
  //   都走 aiAssist.modelSuffix（已存在的键，自带 locale 标点）。
  const base = `${nameText(s)}${s.model ? t('aiAssist.modelSuffix', { model: s.model }) : ''}`
  return s.enabled ? base : `${base} — ${reasonText(s)}`
}
/** 后端起的固定标签（如「环境变量」）走 name_key；用户数据 name 原样显示。 */
function nameText(s: AISourceItem): string {
  return s.name_key ? t(s.name_key) : s.name
}
/** disabled_reason 的翻译：有键且当前语言能译出来时用译文，否则回落中文原文。 */
function reasonText(s: AISourceItem): string {
  if (!s.disabled_reason) return ''
  const k = s.disabled_reason_key
  if (k && t(k) !== k) return t(k)
  return s.disabled_reason
}
function sourceIcon(s: AISourceItem): string {
  if (s.kind === 'env') return '⌘'
  return ''
}
</script>

<style scoped>
.ass-opt-sub {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.ass-empty {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  padding: 6px 0;
}
</style>
