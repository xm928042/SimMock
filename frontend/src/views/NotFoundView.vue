<!-- 404 占位页 -->
<template>
  <div class="not-found">
    <h1>404</h1>
    <p>页面不存在</p>
    <div class="nf-actions">
      <el-button size="small" @click="$router.back()">返回上一页</el-button>
      <router-link to="/projects">返回项目列表</router-link>
    </div>
  </div>
</template>

<script setup lang="ts">
// 无逻辑：返回上一页用 $router.back()，兜底项目列表
</script>

<style scoped>
.not-found {
  height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  color: #606266;
  gap: 12px;
}

.not-found h1 {
  font-size: 72px;
  margin: 0;
  color: #2563eb;
}
/* REQ-062：回跳入口 */
.nf-actions {
  display: flex;
  align-items: center;
  gap: 16px;
}
</style>
