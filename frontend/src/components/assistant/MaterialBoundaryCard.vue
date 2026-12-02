<!--
  本地素材边界卡。
  planner 在 0 步回答里申报「缺少本地素材」（context_missing.kind="asset"）时，
  聊天流末尾追加这张行动卡：先去资源库上传文件，或回填输入框补充说明。
  它只是附加行动：0 步回答仍由 /stream 流式返回，卡片不替换回答，也不调用
  /v2/plan；不渲染图片或 URL。
-->
<template>
  <aside class="ai-material-boundary" role="note">
    <button
      class="ai-material-close"
      type="button"
      :aria-label="t('aiAssistant.close')"
      @click="emit('dismiss')"
    >
      <el-icon><Close /></el-icon>
    </button>
    <strong class="ai-material-title">{{ t('aiAssistant.v2MaterialTitle') }}</strong>
    <p class="ai-material-body">{{ t('aiAssistant.v2MaterialBody') }}</p>
    <p class="ai-material-file">
      {{ props.fileName || t('aiAssistant.v2MaterialGenericName') }}
    </p>
    <div class="ai-material-actions">
      <el-button size="small" type="primary" :icon="Upload" @click="emit('open-assets')">
        {{ t('aiAssistant.v2MaterialOpenAssets') }}
      </el-button>
      <el-button size="small" :icon="Refresh" @click="emit('replan')">
        {{ t('aiAssistant.v2MaterialReplan') }}
      </el-button>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import { Close, Refresh, Upload } from '@/components/icons'

const props = defineProps<{
  fileName?: string | null
}>()

const emit = defineEmits<{
  (e: 'open-assets'): void
  (e: 'replan'): void
  (e: 'dismiss'): void
}>()

const { t } = useI18n()
</script>

<style scoped>
/* 390px 窄屏：卡片跟随容器收窄，长文件名折行，按钮换行；不写死宽度。 */
.ai-material-boundary {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 100%;
  min-width: 0;
  box-sizing: border-box;
  margin-top: 8px;
  padding: 10px 34px 10px 11px;
  border: 1px solid var(--mp-color-border-light);
  border-radius: var(--mp-radius-sm);
  background: var(--mp-color-warning-soft);
}
.ai-material-title {
  color: var(--mp-color-text-primary);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.ai-material-body {
  margin: 0;
  color: var(--mp-color-text-regular);
  font-size: 11px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.ai-material-file {
  margin: 0;
  color: var(--mp-color-text-primary);
  font-size: 11px;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.ai-material-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
/* EP 给相邻按钮加 margin-left；这里用 gap，去掉叠加。 */
.ai-material-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}
.ai-material-close {
  position: absolute;
  top: 5px;
  right: 5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  min-height: 24px;
  padding: 0;
  border: 0;
  border-radius: var(--mp-radius-sm);
  background: transparent;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
}
.ai-material-close:hover {
  color: var(--mp-color-text-primary);
}
</style>
