<!-- 空态占位：用户在树上还没选接口时出现 -->
<template>
  <div class="placeholder">
    <el-icon :size="48" color="var(--mp-color-text-placeholder)"><DataLine /></el-icon>
    <p class="title">{{ t('workbench.home.title') }}</p>
    <p class="hint">{{ t('workbench.home.hint') }}</p>
    <!-- REQ-062：新用户三步引导 -->
    <div class="guide">
      <div class="guide-title">{{ t('workbench.home.guideTitle') }}</div>
      <!-- 三条步骤里的示例代码走插槽：i18n 设计 §5.3 禁止把一句话拆成几段拼接。 -->
      <ol>
        <li>
          <i18n-t keypath="workbench.home.step1" tag="span">
            <template #code><code>GET /hello</code></template>
          </i18n-t>
        </li>
        <li>
          <i18n-t keypath="workbench.home.step2" tag="span">
            <template #code><code>{"hello": "world"}</code></template>
          </i18n-t>
        </li>
        <li>{{ t('workbench.home.step3') }}</li>
      </ol>
      <p class="guide-note">{{ t('workbench.home.guideNote') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { DataLine } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
</script>

<style scoped>
.placeholder {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--mp-color-text-secondary);
  padding: 24px;
}
.title {
  font-size: 16px;
  font-weight: 500;
  color: var(--mp-color-text-regular);
  margin: 0;
}
.hint {
  font-size: 13px;
  margin: 0;
}
/* REQ-062：三步引导卡 */
.guide {
  margin-top: 12px;
  max-width: 460px;
  background: #f8fafc;
  border: 1px solid var(--mp-color-border-light);
  border-radius: 8px;
  padding: 12px 18px;
  font-size: 13px;
  text-align: left;
}
.guide-title {
  font-weight: 700;
  color: var(--mp-color-text-primary);
  margin-bottom: 6px;
}
.guide ol {
  margin: 0;
  padding-left: 20px;
  display: grid;
  gap: 4px;
}
.guide code {
  font-family: ui-monospace, Menlo, Consolas, monospace;
  background: #eef2f7;
  padding: 0 4px;
  border-radius: 3px;
}
.guide-note {
  margin: 8px 0 0;
  font-size: 12px;
  color: #a8abb2;
}
</style>
