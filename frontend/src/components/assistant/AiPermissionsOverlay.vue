<!--
  操作权限浮层。
  复用历史浮层的容器类（.ai-history-overlay 由 Dock 的 scoped 样式提供），
  在 .ai-content 内绝对定位覆盖聊天区，开/关不改变消息区宽度。
  契约：四项开关即时保存（store.saveAIPermissions → PUT /permissions），
  只有服务端返回后才写本地状态；失败回滚旧值并提示。每项权限单独收紧，
  不提供会掩盖逐项选择的批量动作。
-->
<template>
  <aside v-if="store.permissionsOpen" class="ai-history-overlay ai-permissions-overlay">
    <div class="ai-history-head">
      <strong>{{ t('aiAssistant.permissionsTitle') }}</strong>
      <button
        class="ai-icon-btn"
        type="button"
        :aria-label="t('aiAssistant.close')"
        @click="store.closeAssistantPermissions()"
      ><el-icon><Close /></el-icon></button>
    </div>
    <p class="ai-permissions-hint">{{ t('aiAssistant.permissionsHint') }}</p>
    <div class="ai-permission-rows">
      <div
        v-for="row in ROWS"
        :key="row.action"
        class="ai-permission-row"
        :class="{ 'is-highlighted': store.highlightedPermissions.includes(row.action) }"
      >
        <div class="ai-permission-main">
          <span class="ai-permission-label">{{ t(row.labelKey) }}</span>
          <span class="ai-permission-risk" :class="'risk-' + row.risk">
            {{ t(row.riskKey) }}
          </span>
        </div>
        <el-switch
          :model-value="store.permissionFlags[row.flag]"
          :disabled="store.permissionsSaving"
          @update:model-value="onRowToggle(row, $event)"
        />
      </div>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { Close } from '@/components/icons'
import { useAssistantStore } from '@/stores/assistant'
import type { AIPermissions } from '@/api/aiAssistant'
import type { PermissionAction } from '@/utils/assistantChatItem'

const { t } = useI18n()
const store = useAssistantStore()

type PermissionFlag = keyof AIPermissions

interface PermissionRow {
  action: PermissionAction
  flag: PermissionFlag
  labelKey: string
  riskKey: string
  risk: 'low' | 'medium' | 'high'
}

/** 四行固定顺序；风险标签与计划/后端动作语义对齐（新增中低、修改中、删除高、查询中）。 */
const ROWS: PermissionRow[] = [
  {
    action: 'create',
    flag: 'allow_create',
    labelKey: 'aiAssistant.permissionActionCreate',
    riskKey: 'aiAssistant.permissionRiskLowMedium',
    risk: 'low',
  },
  {
    action: 'update',
    flag: 'allow_update',
    labelKey: 'aiAssistant.permissionActionUpdate',
    riskKey: 'aiAssistant.permissionRiskMedium',
    risk: 'medium',
  },
  {
    action: 'delete',
    flag: 'allow_delete',
    labelKey: 'aiAssistant.permissionActionDelete',
    riskKey: 'aiAssistant.permissionRiskHigh',
    risk: 'high',
  },
  {
    action: 'datasource_query',
    flag: 'allow_datasource_query',
    labelKey: 'aiAssistant.permissionActionDatasourceQuery',
    riskKey: 'aiAssistant.permissionRiskMedium',
    risk: 'medium',
  },
]

function onRowToggle(row: PermissionRow, value: string | number | boolean): void {
  void store.saveAIPermissions({
    ...store.permissionFlags,
    [row.flag]: value === true,
  })
}

</script>

<style scoped>
.ai-permissions-overlay { gap: 9px; }
.ai-permissions-hint {
  margin: 0;
  color: var(--mp-color-text-secondary);
  font-size: 11px;
  line-height: 1.6;
}
.ai-permission-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow: auto;
}
.ai-permission-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--mp-color-border-light);
  border-radius: 9px;
  background: var(--mp-color-bg-card);
}
.ai-permission-row.is-highlighted {
  border-color: var(--mp-color-primary);
  background: var(--mp-color-primary-soft);
}
.ai-permission-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.ai-permission-label {
  color: var(--mp-color-text-primary);
  font-size: 12px;
  font-weight: 600;
}
.ai-permission-risk {
  color: var(--mp-color-text-secondary);
  font-size: 10px;
}
.ai-permission-risk.risk-high { color: var(--mp-color-danger); }
.ai-permission-risk.risk-medium { color: var(--mp-color-warning); }
</style>
