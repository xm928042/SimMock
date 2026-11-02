<!--
  助手消息气泡。

  只负责展示与派发事件：手册锚点交给上层（dock 注入的 openManual），
  跳转交给上层（dock 的 router.push）。这样消息组件不依赖路由与 provide，
  以后放进别的容器（比如工作台侧栏）也能用。
-->
<template>
  <div class="ai-msg" :class="`ai-msg--${message.role}`">
    <div class="ai-bubble">
      <p v-if="message.content" class="ai-text">{{ message.content }}</p>
      <p v-else-if="message.pending" class="ai-pending">{{ t('aiAssistant.thinking') }}</p>

      <div v-if="message.citations.length" class="ai-cites">
        <span class="ai-cites-label">{{ t('aiAssistant.citations') }}</span>
        <button
          v-for="c in message.citations"
          :key="c.anchor"
          type="button"
          class="ai-chip"
          :title="t('aiAssistant.openManual')"
          @click="emit('open-manual', c.anchor)"
        >
          {{ c.title }}
        </button>
      </div>

      <button
        v-if="message.navigate"
        type="button"
        class="ai-nav"
        @click="emit('navigate', message.navigate.route)"
      >
        <el-icon><Right /></el-icon>{{ t('aiAssistant.navigate') }}
      </button>

      <!-- 生成降级说明：答案照常给，但要说明"为什么没生成"（审计 I-5）。
           与 error 分开渲染：error 是"这轮失败了"，notice 是"降级了但仍有答案"。 -->
      <p v-if="message.notice" class="ai-notice">{{ message.notice }}</p>

      <p v-if="message.error !== null" class="ai-error">{{ errorText }}</p>

      <ActionCard
        v-if="message.action"
        :card="message.action"
        @confirm="emit('action-confirm', message.action)"
        @cancel="emit('action-cancel', message.action)"
        @grant="emit('action-grant', message.action)"
        @undo="emit('action-undo', message.action)"
        @complete-project="(values) => emit('project-complete', message.action!, values)"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Right } from '@element-plus/icons-vue'

import type { ChatItem } from '@/stores/assistant'
import type { ActionCardState } from '@/api/aiAssistant'
import ActionCard from './ActionCard.vue'

const props = defineProps<{ message: ChatItem }>()
const emit = defineEmits<{
  (e: 'open-manual', anchor: string): void
  (e: 'navigate', route: string): void
  (e: 'action-confirm', card: ActionCardState): void
  (e: 'action-cancel', card: ActionCardState): void
  (e: 'action-grant', card: ActionCardState): void
  (e: 'action-undo', card: ActionCardState): void
  (e: 'project-complete', card: ActionCardState, values: { code: string; name: string }): void
}>()

const { t } = useI18n()

/**
 * 错误码 → 文案。空串表示「后端没给文案」（网络中断 / 帧损坏），
 * 与 null（无错误）是两回事，见 stores/assistant.ts 的 ChatItem 注释。
 */
const errorText = computed(() => {
  const code = props.message.error
  if (!code) return t('aiAssistant.error')
  if (code === 'ai_not_configured') return t('aiAssistant.notConfigured')
  if (code === 'llm_failed') return t('aiAssistant.error')
  return code
})
</script>

<style scoped>
.ai-msg {
  display: flex;
  margin-bottom: 12px;
}
.ai-msg--user {
  justify-content: flex-end;
}
.ai-bubble {
  max-width: 86%;
  padding: 8px 12px;
  border-radius: var(--mp-radius-md);
  font-size: 13px;
  line-height: 1.6;
  color: var(--mp-color-text-primary);
  background: var(--mp-color-bg-soft);
  overflow-wrap: anywhere;
}
.ai-msg--assistant .ai-bubble {
  background: var(--mp-color-bg-card);
  border: 1px solid var(--mp-color-border-light);
}
.ai-text {
  margin: 0;
  white-space: pre-wrap;
}
.ai-pending {
  margin: 0;
  color: var(--mp-color-text-secondary);
}
.ai-cites {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.ai-cites-label {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
}
.ai-chip {
  padding: 2px 8px;
  border: 1px solid var(--mp-color-border);
  border-radius: 999px;
  background: var(--mp-color-primary-soft);
  color: var(--mp-color-primary);
  font-size: 11px;
  cursor: pointer;
}
.ai-chip:hover {
  border-color: var(--mp-color-primary);
}
.ai-nav {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-top: 8px;
  padding: 4px 10px;
  border: 1px solid var(--mp-color-primary);
  border-radius: var(--mp-radius-sm);
  background: transparent;
  color: var(--mp-color-primary);
  font-size: 12px;
  cursor: pointer;
}
.ai-nav:hover {
  background: var(--mp-color-primary-soft);
}
.ai-notice {
  margin: 8px 0 0;
  padding: 8px 10px;
  /* 系统既定的提示形态是全框浅底（.el-alert / .ai-nav 同族），不是左侧色条：
     左侧 3px 色条在这个系统里没有先例，而且正是「AI 生成界面」的典型记号。
     文字仍吃 --mp-chip-template（浅黄底上约 4.7:1，达 WCAG AA）。 */
  border: 1px solid var(--mp-color-border-light);
  border-radius: var(--mp-radius-sm);
  background: var(--mp-color-warning-soft);
  color: var(--mp-chip-template);
  font-size: 12px;
  line-height: 1.5;
}

.ai-error {
  margin: 6px 0 0;
  color: var(--mp-color-danger);
  font-size: 12px;
}
</style>
