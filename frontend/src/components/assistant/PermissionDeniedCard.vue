<!--
  权限拒绝提示卡。
  服务端因操作权限关闭拒绝本轮动作时，渲染在助手气泡 / 任务卡旁：
  按动作列出「开启后我可以直接帮你做什么」，并给出「去开启」入口。
  只消费白名单动作（上层已过滤），未知值不渲染。
  视觉沿用 `.dry-result` 的「单一边框、不整块染色」：中性内嵌面 + 图标 +
  13px 标题 + 12px 正文，圆角与系统卡片同档（8px）。
-->
<template>
  <aside v-if="items.length" class="ai-permission-card" role="note">
    <div class="ai-permission-head">
      <el-icon class="ai-permission-icon" aria-hidden="true"><WarningFilled /></el-icon>
      <strong class="ai-permission-card-title">{{ t('aiAssistant.permissionDeniedTitle') }}</strong>
    </div>
    <p v-for="action in items" :key="action" class="ai-permission-card-line">
      {{ t(MESSAGE_KEYS[action]) }}
    </p>
    <div class="ai-permission-actions">
      <el-button size="small" type="primary" :icon="Setting" @click="openSettings">
        {{ t('aiAssistant.permissionOpenSettings') }}
      </el-button>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { Setting, WarningFilled } from '@/components/icons'
import {
  PERMISSION_ACTIONS,
  type PermissionAction,
} from '@/utils/assistantChatItem'
import { useAssistantStore } from '@/stores/assistant'

const props = defineProps<{ actions: PermissionAction[] }>()
const { t } = useI18n()
const store = useAssistantStore()

/** 渲染前再按白名单收敛一次：父层数据可能来自旧历史 / 脏 meta。 */
const items = computed<PermissionAction[]>(() =>
  PERMISSION_ACTIONS.filter((action) => props.actions.includes(action)),
)

const MESSAGE_KEYS: Record<PermissionAction, string> = {
  create: 'aiAssistant.permissionDeniedCreate',
  update: 'aiAssistant.permissionDeniedUpdate',
  delete: 'aiAssistant.permissionDeniedDelete',
  datasource_query: 'aiAssistant.permissionDeniedDatasourceQuery',
}

function openSettings(): void {
  store.openAssistantPermissions(items.value)
}
</script>

<style scoped>
.ai-permission-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  box-sizing: border-box;
  min-width: 0;
  margin-top: 8px;
  padding: 10px 12px;
  border: 1px solid var(--mp-color-border-light);
  border-radius: var(--mp-radius-md);
  background: var(--mp-color-bg-soft);
}
.ai-permission-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.ai-permission-icon {
  flex: none;
  font-size: 16px;
  color: var(--mp-color-warning);
}
.ai-permission-card-title {
  color: var(--mp-color-text-primary);
  font-size: 13px;
  font-weight: 600;
  line-height: 18px;
}
.ai-permission-card-line {
  margin: 0;
  padding-left: 24px;
  color: var(--mp-color-text-secondary);
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.ai-permission-actions {
  display: flex;
  flex-wrap: wrap;
  padding-left: 24px;
}
/* EP 给相邻按钮加 margin-left；这里用布局间距，去掉叠加。 */
.ai-permission-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}
</style>
