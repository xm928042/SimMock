<!--
  助手图片预览层。
  为什么不用 window.open(blobUrl)：部分浏览器在异步请求后打开新标签会被
  面板（z-index 3000）之上；Esc、右上角关闭、点遮罩都能退出。
-->
<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="aip-mask"
      role="dialog"
      aria-modal="true"
      :aria-label="alt || t('aiAssistant.imageAlt')"
      @click.self="emit('close')"
    >
      <button
        type="button"
        class="aip-close"
        :aria-label="t('aiAssistant.close')"
        @click="emit('close')"
      >
        <el-icon><Close /></el-icon>
      </button>
      <img v-if="src" :src="src" class="aip-img" :alt="alt || t('aiAssistant.imageAlt')" />
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Close } from '@/components/icons'

const props = defineProps<{ open: boolean; src: string | null; alt?: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()
const { t } = useI18n()

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape') return
  // 捕获阶段拦下：助手面板自己有 @keydown.esc 关闭面板，事件冒泡到那里
  // 会让「按 Esc 关预览」顺带把整个助手关掉。
  event.stopPropagation()
  emit('close')
}

watch(
  () => props.open,
  (open) => {
    if (open) window.addEventListener('keydown', onKeydown, true)
    else window.removeEventListener('keydown', onKeydown, true)
  },
  { immediate: true },
)

onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown, true))
</script>

<style scoped>
.aip-mask {
  position: fixed;
  inset: 0;
  z-index: 3200;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px;
  background: rgba(15, 23, 42, 0.78);
}
.aip-img {
  max-width: min(92vw, 1600px);
  max-height: 88vh;
  object-fit: contain;
  border-radius: 8px;
  background: var(--mp-color-bg-soft);
  box-shadow: 0 24px 80px rgba(0, 0, 0, 0.35);
}
.aip-close {
  position: absolute;
  top: 16px;
  right: 16px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  padding: 0;
  border: 1px solid rgba(255, 255, 255, 0.35);
  border-radius: 50%;
  background: rgba(15, 23, 42, 0.55);
  color: #fff;
  font-size: 18px;
  cursor: pointer;
}
.aip-close:hover { background: rgba(15, 23, 42, 0.8); }
@media (max-width: 640px) {
  .aip-mask { padding: 16px; }
  .aip-close { top: 10px; right: 10px; }
}
</style>
