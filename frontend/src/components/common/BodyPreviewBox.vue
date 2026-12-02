<!--
  BodyPreviewBox：预览正文的统一深底盒子（响应模板响应预览那一套）。
  - 盒子样式逐条照抄响应模板原 .preview-box 声明，不新造配色、不做微调
  - 盒子不做截断 / 不做格式嗅探 / 不定义任何颜色：全交 JsonTreeView（单源）
  - 根类名固定 .mp-body-box：宿主要并排布局时写 .mp-body-box { flex: 1; min-width: 0 }
    即可命中（Vue 会把父 scope id 打到子组件根元素上，不需要 :deep）
-->
<template>
  <div class="mp-body-box" :style="{ maxHeight }">
    <div v-if="$slots.head" class="mp-body-box-head"><slot name="head" /></div>
    <json-tree-view
      v-if="text.trim()" :text="text" :format="format"
      :pickable="pickable" @pick="emit('pick', $event)"
      @pick-range="emit('pick-range', $event)" />
    <p v-else class="mp-body-box-empty">{{ emptyText || t('common.state.empty') }}</p>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import JsonTreeView from './JsonTreeView.vue'
import type { PickDetail, PickRangeDetail } from '@/utils/pickRule'

const { t } = useI18n()

const emit = defineEmits<{
  pick: [detail: PickDetail]
  'pick-range': [detail: PickRangeDetail]
}>()

withDefaults(defineProps<{
  /** 原始文本 */
  text: string
  /** 强制格式；默认 auto 按内容嗅探 */
  format?: 'auto' | 'json' | 'xml' | 'html' | 'text'
  /** 盒子最大高度（超出内部滚动）。各处沿用自己原有高度，不传则 320px */
  maxHeight?: string
  /** 空文本占位 */
  emptyText?: string
  /**
   * 拾取 opt-in：本壳只做透传，默认 false 时与加这个 prop 之前
   * 完全一致（JsonTreeView 不落 data-jpath、不挂监听）。
   * 真正的点击/拖选交互在 PickableBodyBox（任务 11），本壳不实现。
   */
  pickable?: boolean
}>(), { format: 'auto', maxHeight: '320px', emptyText: '', pickable: false })
</script>

<style scoped>
.mp-body-box {
  background: var(--code-bg-soft);
  border: 1px solid var(--code-border);
  border-radius: 8px;
  padding: 10px 12px;
  color: var(--code-text);
  font-size: 12.5px;
  overflow: auto;
}
/* 头部：左标题右动作（照抄响应预览 .preview-html-src-head 的排布） */
.mp-body-box-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}
.mp-body-box-empty {
  margin: 0;
  font-size: 12px;
  color: var(--code-text-secondary);
}
</style>
