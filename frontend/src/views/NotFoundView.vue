<!-- 404 占位页 -->
<template>
  <div class="not-found">
    <h1>{{ t('notFound.code') }}</h1>
    <p>{{ t('notFound.title') }}</p>
    <div class="nf-actions">
      <el-button size="small" @click="$router.back()">{{ t('notFound.back') }}</el-button>
      <router-link to="/projects">{{ t('notFound.home') }}</router-link>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'

// 无逻辑：返回上一页用 $router.back()，兜底项目列表
const { t } = useI18n()
</script>

<style scoped>
.not-found {
  height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  /* ⚠️ 不许写回 #606266：token-drift.test.mts 全仓扫 EP 出厂灰阶。
     语义最近的是 --mp-color-text-regular（次要说明文字）。 */
  color: var(--mp-color-text-regular);
  gap: 12px;
}

.not-found h1 {
  font-size: 72px;
  margin: 0;
  color: var(--mp-color-primary);
}
/* REQ-062：回跳入口 */
.nf-actions {
  display: flex;
  align-items: center;
  gap: 16px;
}
</style>
