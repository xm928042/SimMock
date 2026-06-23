<!--
  应用外层布局 - 导航条 + 用户下拉 + 面包屑 + 内容容器
  所有需要登录的页面都可以套这层 shell 保证视觉统一。
-->
<template>
  <div class="app-shell">
    <!-- 顶部导航 -->
    <header class="app-header">
      <div class="header-inner">
        <div class="logo">
          <router-link to="/" style="color: inherit; text-decoration: none">
            MockPlant
          </router-link>
        </div>

        <el-menu
          mode="horizontal"
          :default-active="activeMenu"
          class="nav-menu"
        >
          <el-menu-item index="/projects">
            <el-icon><list /></el-icon>
            <span>项目列表</span>
          </el-menu-item>
        </el-menu>

        <div class="header-right">
          <el-dropdown @command="handleMenuCmd">
            <span class="user-dropdown">
              {{ authStore.user?.username || '用户' }}
              <el-icon class="el-icon--right"><arrow-down /></el-icon>
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="logout" divided>
                  退出登录
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>
    </header>

    <!-- 面包屑 + 主内容区 -->
    <main class="app-main">
      <el-breadcrumb class="breadcrumb" separator="/">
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
import { ArrowDown, List } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const authStore = useAuthStore()

// 高亮当前菜单
const activeMenu = computed(() => route.path)

// 简单面包屑逻辑；子页面可以通过 provide/inject 覆盖
const breadcrumbs = computed(() => {
  const base = [{ path: '/projects', label: '项目列表' }]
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
  background: #fff;
  border-bottom: 1px solid #e8e8e8;
  height: 64px;
}

.header-inner {
  max-width: 1280px;
  margin: 0 auto;
  padding: 0 24px;
  height: 100%;
  display: flex;
  align-items: center;
  gap: 16px;
}

.logo {
  font-weight: 600;
  font-size: 18px;
  color: #303133;
  min-width: 100px;
}

.nav-menu {
  flex: 1;
  border-bottom: none;
}

.nav-menu :deep(.el-menu-item) {
  border-bottom: 2px solid transparent;
}

.header-right {
  display: flex;
  align-items: center;
}

.user-dropdown {
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 4px;
  color: #606266;
  user-select: none;
}

.app-main {
  flex: 1;
  max-width: 1280px;
  margin: 0 auto;
  padding: 24px;
  width: 100%;
}

.breadcrumb {
  margin-bottom: 16px;
}
</style>
