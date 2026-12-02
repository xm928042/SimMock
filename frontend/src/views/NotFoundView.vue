<!-- 404 占位页 -->
<template>
  <div class="not-found">
    <h1>{{ t('notFound.code') }}</h1>
    <p>{{ t('notFound.title') }}</p>
    <div class="nf-actions">
      <el-button size="small" :icon="ArrowLeft" @click="$router.back()">{{ t('notFound.back') }}</el-button>
      <router-link to="/projects" class="nf-link">{{ t('notFound.home') }}</router-link>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { ArrowLeft } from '@/components/icons'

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
/* 回跳入口 */
.nf-actions {
  display: flex;
  align-items: center;
  gap: 16px;
}
/* 必须显式给色：Vue Router 给无 class 的 <router-link> 渲染 class=""，
   全局 `a:not([class])` 匹配不到（属性存在即算有 class），链接会退回
   UA 色 —— 深色下是 Chrome 的淡紫 #9E9EFF。这里用主色，与 404 数字同色。 */
.nf-link {
  color: var(--mp-color-primary);
  text-underline-offset: 3px;
}
</style>
