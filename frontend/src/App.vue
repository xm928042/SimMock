<!--
  根组件 - 只放一个 router-view，路由变更时切换到对应页面
  全局布局 (导航条 / 侧栏) 放到 components/AppShell.vue 里，
  由具体页面按需引用。这里保持轻薄，避免登录页也强制带导航。
-->
<template>
  <router-view />
</template>

<script setup lang="ts">
// 这里暂时不需要任何逻辑；保留 script setup 占位以便后续添加全局拦截。
</script>

<style>
/* 全局基础样式：去掉浏览器默认 margin，让页面占满视口 */
html, body, #app {
  margin: 0;
  padding: 0;
  height: 100%;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  background-color: #f5f7fa;
}
</style>
