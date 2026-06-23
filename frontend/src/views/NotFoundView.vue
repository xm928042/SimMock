<!-- 404 占位页 -->
<template>
  <div class="not-found">
    <h1>404</h1>
    <p>页面不存在</p>
    <router-link to="/projects">返回项目列表</router-link>
  </div>
</template>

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
</style>
