<!--
  应用外层布局 - 导航条 + 用户下拉 + 面包屑 + 内容容器
  所有需要登录的页面都可以套这层 shell 保证视觉统一。

  视觉：极简顶部条 (56px) + 左侧小 logo + 中间路由菜单（hover 走主色 soft）
        + 右侧用户头像菜单；面包屑放到主内容上方，字号 12px，颜色 secondary。
-->
<template>
  <div class="app-shell">
    <!-- 顶部导航 -->
    <header class="app-header">
      <div class="header-inner">
        <div class="logo">
          <router-link to="/projects" class="logo-link">
            <span class="logo-mark" aria-hidden="true"></span>
            <span class="logo-text">MockPlant</span>
          </router-link>
        </div>

        <nav class="nav-tabs">
          <router-link to="/projects" class="nav-tab" :class="{ active: activeMenu.startsWith('/projects') }">
            项目
          </router-link>
        </nav>

        <div class="header-right">
          <el-dropdown @command="handleMenuCmd" trigger="click">
            <span class="user-trigger">
              <span class="user-avatar">{{ initial }}</span>
              <span class="user-name">{{ authStore.user?.username || '用户' }}</span>
              <el-icon class="el-icon--right"><arrow-down /></el-icon>
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="logout">退出登录</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>
    </header>

    <!-- 面包屑 + 主内容区 -->
    <main class="app-main">
      <el-breadcrumb class="breadcrumb" separator="›">
        <el-breadcrumb-item v-for="item in breadcrumbs" :key="item.path">
          <router-link v-if="item.path" :to="item.path">
            {{ item.label }}
          </router-link>
          <span v-else>{{ item.label }}</span>
        </el-breadcrumb-item>
      </el-breadcrumb>

      <slot />
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { ArrowDown } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const authStore = useAuthStore()

// 高亮当前菜单
const activeMenu = computed(() => route.path)

// 用户名首字母（中英文均支持），用于头像圆点
const initial = computed(() => {
  const name = authStore.user?.username || ''
  return name ? name.slice(0, 1).toUpperCase() : 'U'
})

// 简单面包屑逻辑；子页面可以通过 provide/inject 覆盖
const breadcrumbs = computed(() => {
  const base = [{ path: '/projects', label: '项目' }]
  if (route.path.startsWith('/projects/') && route.params.id) {
    base.push({ path: '', label: '项目设置' })
  }
  return base
})

function handleMenuCmd(cmd: string) {
  if (cmd === 'logout') {
    authStore.logout()
  }
}
</script>

<style scoped>
.app-shell {
  min-height: 100%;
  display: flex;
  flex-direction: column;
}

.app-header {
  background: var(--mp-color-bg-card);
  border-bottom: 1px solid var(--mp-color-border);
  height: 56px;
  position: sticky;
  top: 0;
  z-index: 30;
  backdrop-filter: saturate(180%) blur(8px);
}

.header-inner {
  max-width: 1320px;
  margin: 0 auto;
  padding: 0 20px;
  height: 100%;
  display: flex;
  align-items: center;
  gap: 32px;
}

/* 左：logo */
.logo .logo-link {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--mp-color-text-primary);
  text-decoration: none;
}
.logo-mark {
  width: 18px;
  height: 18px;
  border-radius: 5px;
  background: linear-gradient(135deg, var(--mp-color-primary) 0%, #60a5fa 100%);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.18);
}
.logo-text {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0;
}

/* 中：路由 tab，hover/active 走主色 soft + 主色 */
.nav-tabs {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 4px;
  height: 100%;
}
.nav-tab {
  display: inline-flex;
  align-items: center;
  padding: 6px 12px;
  border-radius: 6px;
  font-size: 13.5px;
  font-weight: 500;
  color: var(--mp-color-text-secondary);
  text-decoration: none;
  cursor: pointer;
  transition: background 200ms ease, color 200ms ease;
}
.nav-tab:hover {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-primary);
}
.nav-tab.active {
  background: var(--mp-color-primary-soft);
  color: var(--mp-color-primary);
}

.header-right {
  display: flex;
  align-items: center;
}

.user-trigger {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px 4px 4px;
  border-radius: 999px;
  color: var(--mp-color-text-regular);
  user-select: none;
  transition: background 200ms ease;
}
.user-trigger:hover {
  background: var(--mp-color-bg-soft);
}
.user-avatar {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--mp-color-primary-soft);
  color: var(--mp-color-primary);
  font-size: 12px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.user-name {
  font-size: 13px;
  font-weight: 500;
}

.app-main {
  flex: 1;
  max-width: 1320px;
  margin: 0 auto;
  padding: 20px 24px 32px;
  width: 100%;
}

.breadcrumb {
  margin-bottom: 16px;
  font-size: 12.5px;
  --el-text-color-regular: var(--mp-color-text-secondary);
}
.breadcrumb :deep(a) {
  color: var(--mp-color-text-secondary);
}
.breadcrumb :deep(a:hover) {
  color: var(--mp-color-primary);
}
</style>
