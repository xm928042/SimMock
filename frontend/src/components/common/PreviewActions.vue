<!--
  预览动作组：下载 / 新标签打开 / 全屏，统一资源预览、实时预览、试一试与
  前后置步骤结果的按钮位置与外观。

  - `variant="dark"` 给深底预览头（AssetResponsePreview）用；
    `variant="light"` 给白底预览工具条用。
  - 有 `openTabHref` 时渲染成真链接（资源已有 objectURL / 外链）；
    只给 `canOpenTab` 时渲染成按钮并由父级生成 Blob（文本响应）。
  - 全屏按钮只发事件，状态由外层弹窗持有（资源预览用 el-dialog fullscreen，
    实时预览用 .preview-modal.is-fullscreen）。
-->
<template>
  <div class="mp-preview-actions" :class="`mp-preview-actions--${variant}`">
    <button
      v-if="canDownload"
      type="button" class="mp-preview-action"
      :disabled="downloadDisabled"
      :title="t('common.action.download')" :aria-label="t('common.action.download')"
      @click="emit('download')"
    >
      <Download />
    </button>
    <a
      v-if="openTabHref"
      class="mp-preview-action"
      :href="openTabHref" target="_blank" rel="noopener noreferrer"
      :title="t('assets.previewOpenTab')" :aria-label="t('assets.previewOpenTab')"
    >
      <TopRight />
    </a>
    <button
      v-else-if="canOpenTab"
      type="button" class="mp-preview-action"
      :title="t('assets.previewOpenTab')" :aria-label="t('assets.previewOpenTab')"
      @click="emit('open-tab')"
    >
      <TopRight />
    </button>
    <button
      v-if="showFullscreen && !fullscreen"
      type="button" class="mp-preview-action"
      :title="t('common.action.fullscreen')"
      :aria-label="t('common.action.fullscreen')"
      @click="emit('toggle-fullscreen')"
    >
      <FullScreen />
    </button>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { Download, FullScreen, TopRight } from '@/components/icons'

withDefaults(defineProps<{
  /** dark = 深底预览头；light = 白底工具条 */
  variant?: 'light' | 'dark'
  canDownload?: boolean
  downloadDisabled?: boolean
  /** 已经拿到可打开的 URL（资源 objectURL / 外链） */
  openTabHref?: string
  /** 没有现成 URL，但父级可以生成 Blob 打开 */
  canOpenTab?: boolean
  fullscreen?: boolean
  showFullscreen?: boolean
}>(), {
  variant: 'light',
  canDownload: false,
  downloadDisabled: false,
  openTabHref: '',
  canOpenTab: false,
  fullscreen: false,
  showFullscreen: false,
})

const emit = defineEmits<{
  (e: 'download'): void
  (e: 'open-tab'): void
  (e: 'toggle-fullscreen'): void
}>()

const { t } = useI18n()
</script>

<style scoped>
.mp-preview-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: 0 0 auto;
  margin-left: auto;
}
.mp-preview-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
  text-decoration: none;
  transition: background-color 0.15s ease, color 0.15s ease;
}
.mp-preview-action svg { width: 16px; height: 16px; }
.mp-preview-action:hover {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-primary);
}
.mp-preview-action:focus-visible {
  outline: 2px solid var(--mp-color-primary);
  outline-offset: 1px;
}
.mp-preview-action:disabled { opacity: 0.5; cursor: not-allowed; }
.mp-preview-action.is-on {
  color: var(--mp-color-primary);
  background: var(--mp-color-primary-soft);
}
.mp-preview-actions--dark .mp-preview-action { color: var(--code-text-secondary); }
.mp-preview-actions--dark .mp-preview-action:hover {
  background: var(--code-bg-chip);
  color: var(--code-text);
}
.mp-preview-actions--dark .mp-preview-action.is-on {
  color: var(--code-text-strong);
  background: var(--code-bg-chip);
}
</style>
