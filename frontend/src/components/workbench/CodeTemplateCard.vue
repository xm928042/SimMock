<!-- frontend/src/components/workbench/CodeTemplateCard.vue -->
<template>
  <section class="code-card">
    <!-- 顶部附加区（可选）：给「与编辑器同属一个框」的内容用，例如接口请求的 URL
         行。只有传了 slot 才渲染，其它使用方（SQL 卡 / 响应模板卡）不受影响。 -->
    <div v-if="$slots.top" class="code-card__top">
      <slot name="top" />
    </div>
    <header class="code-card__header">
      <slot name="format" />
      <span class="code-card__actions"><slot name="actions" /></span>
    </header>
    <div class="code-card__editor"><slot name="editor" /></div>
    <div v-if="$slots.preview" class="code-card__preview">
      <div class="code-card__preview-head">
        <button type="button" class="code-card__preview-toggle" :aria-expanded="!previewCollapsed" @click="emit('toggle-preview')">
          {{ previewCollapsed ? '▸' : '▾' }} {{ t('exampleEditor.livePreview') }}
        </button>
        <!-- 预览区右上角的动作（放大等）：放在**标题行**里，不随内容滚动 -->
        <span class="code-card__preview-actions"><slot name="preview-actions" /></span>
      </div>
      <div v-show="!previewCollapsed" class="code-card__preview-body"><slot name="preview" /></div>
    </div>
  </section>
</template>
<script setup lang="ts">
import { useI18n } from 'vue-i18n'

const { t } = useI18n()

withDefaults(defineProps<{ previewCollapsed?: boolean }>(), { previewCollapsed: false })
const emit = defineEmits<{ (e: 'toggle-preview'): void }>()
</script>
<style scoped>
.code-card { background: var(--code-bg); border: 1px solid var(--code-border); border-radius: 12px; padding: 12px 14px; color: var(--code-text); }
/* 窄屏必须能换行：格式 tab 组是定宽的 radio-group（实测 297px），
   与图标组塞不进同一行时，原先的 nowrap 会把图标组压成 36px 并溢出 33px，
   6 个按钮（引用资源/格式化/复制/放大/换行/试一试）**全部**被裁掉看不见。
   允许换行后图标组整体落到第二行，正是期望的位置；宽屏放得下时行为不变。 */
/* 顶部附加区与页签条之间的分隔：同一张卡里上下两段，靠这条线分界 */
.code-card__top { padding-bottom: 10px; margin-bottom: 8px; border-bottom: 1px solid var(--code-border); }
.code-card__header { display: flex; justify-content: space-between; align-items: center; gap: 8px; border-bottom: 1px solid var(--code-border); padding-bottom: 10px; margin-bottom: 6px; flex-wrap: wrap; }
/* 自身也要能换行：图标组落到第二行后若仍比头部宽，得在组内折行而不是再次溢出。 */
.code-card__actions { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; min-width: 0; }
.code-card__preview { border-top: 1px solid var(--code-border); margin-top: 8px; padding-top: 8px; font-size: 12px; }
.code-card__preview-toggle { background: none; border: 0; color: var(--code-tok-key); cursor: pointer; font-size: 12px; padding: 0; }
.code-card__preview-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.code-card__preview-actions { display: inline-flex; align-items: center; gap: 4px; }
</style>
