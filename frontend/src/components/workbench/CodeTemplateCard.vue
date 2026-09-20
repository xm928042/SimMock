<!-- frontend/src/components/workbench/CodeTemplateCard.vue -->
<template>
  <section class="code-card">
    <header class="code-card__header">
      <slot name="format" />
      <span class="code-card__actions"><slot name="actions" /></span>
    </header>
    <div class="code-card__editor"><slot name="editor" /></div>
    <div v-if="$slots.preview" class="code-card__preview">
      <button type="button" class="code-card__preview-toggle" :aria-expanded="!previewCollapsed" @click="emit('toggle-preview')">
        {{ previewCollapsed ? '▸' : '▾' }} 实时预览
      </button>
      <div v-show="!previewCollapsed" class="code-card__preview-body"><slot name="preview" /></div>
    </div>
  </section>
</template>
<script setup lang="ts">
withDefaults(defineProps<{ previewCollapsed?: boolean }>(), { previewCollapsed: false })
const emit = defineEmits<{ (e: 'toggle-preview'): void }>()
</script>
<style scoped>
.code-card { background: #1e1e1e; border: 1px solid #3e3e3e; border-radius: 12px; padding: 12px 14px; color: #d4d4d4; }
.code-card__header { display: flex; justify-content: space-between; align-items: center; gap: 8px; border-bottom: 1px solid #3e3e3e; padding-bottom: 10px; margin-bottom: 6px; }
.code-card__preview { border-top: 1px solid #3e3e3e; margin-top: 8px; padding-top: 8px; font-size: 12px; }
.code-card__preview-toggle { background: none; border: 0; color: #9cdcfe; cursor: pointer; font-size: 12px; padding: 0; }
</style>
