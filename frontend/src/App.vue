<!--
  根组件 - router-view + 全局浮层。
  全局布局 (导航条 / 侧栏) 放到 components/AppShell.vue 里，由具体页面按需引用；
  这里只放**所有页面共用**的东西：用户手册抽屉（助手要能引用它的锚点，
  所以它必须挂在 AppShell 之外、登录后任何页面都在的层）。
-->
<template>
  <router-view />
  <!--
    全局 AI 助手：登录后每个页面都在（含不经过 AppShell 的页面），
    登录页不挂 —— 那里既没有 token，也没有可携带的上下文。
  -->
  <AiAssistantV2Workspace v-if="showDock" />
  <!--
    个人 AI 配置：从助手面板的「去设置」或右上角用户菜单打开。
    必须挂在 AppShell 之外 —— 助手面板在非 AppShell 页面也在，而 /settings
    是 requiresAdmin 路由，非管理员跳过去会被弹回项目列表（死路）。
  -->
  <PersonalAiSettings v-if="showDock" v-model:visible="personalAiVisible" />
  <!--
    手册抽屉：v-if 而非 v-show —— ManualDrawer 靠 visible 的 false→true 重新
    按 anchor 定位，常驻反而会丢定位（见 stores/manual.ts 的说明）。
  -->
  <ManualDrawer
    v-if="manual.visible"
    v-model:visible="manual.visible"
    :anchor="manual.anchor"
  />
</template>

<script setup lang="ts">
import { computed, provide, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import AiAssistantV2Workspace from '@/components/assistant/AiAssistantV2Workspace.vue'
import PersonalAiSettings from '@/components/assistant/PersonalAiSettings.vue'
import ManualDrawer from '@/components/workbench/ManualDrawer.vue'
import { useAuthStore } from '@/stores/auth'
import { useManualStore } from '@/stores/manual'

const route = useRoute()
const manual = useManualStore()
const authStore = useAuthStore()

const showDock = computed(() => route.name !== 'login' && !!authStore.token)

// 深层组件（HelpIcon / ExampleEditor / 助手面板）统一走这个注入键；
// 键名与三处 inject 逐字一致，守卫见 scripts/manual-provider.test.mts
provide('openManual', manual.open)

// 个人 AI 配置由 AppShell 的用户菜单与助手面板的「去设置」共用；
// 守卫见 scripts/ai-assistant-dock.test.mts
const personalAiVisible = ref(false)
provide('openPersonalAiSettings', () => { personalAiVisible.value = true })

// 路由变化时自动关闭手册抽屉（迁移前在 AppShell，行为保持不变）
watch(() => route.fullPath, () => manual.close())
</script>

<style>
/* 全局基础样式：去掉浏览器默认 margin，让页面占满视口 */
html, body, #app {
  margin: 0;
  padding: 0;
  height: 100%;
}
/* 字体、颜色、背景由 styles/theme.css 统一接管，这里不再硬编码 */
</style>
