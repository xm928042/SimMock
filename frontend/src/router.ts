/**
 * 路由配置 + 鉴权守卫
 *
 * 规则：
 *   - 标记 meta.requiresAuth 的页面，未登录时跳转 /login
 *   - 已登录用户访问 /login 自动重定向到 /projects
 */
import { createRouter, createWebHistory } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/',
      redirect: '/projects',
    },
    {
      path: '/login',
      name: 'login',
      // 登录页用懒加载，避免主包过大
      component: () => import('@/views/LoginView.vue'),
    },
    {
      path: '/projects',
      name: 'projects',
      component: () => import('@/views/ProjectListView.vue'),
      meta: { requiresAuth: true },
    },
    {
      path: '/audit',
      name: 'audit',
      component: () => import('@/views/AuditLogsView.vue'),
      meta: { requiresAuth: true },
    },
    {
      // 用户管理：全局视图，仅管理员可访问（路由守卫里按 meta.requiresAdmin 校验）
      path: '/users',
      name: 'users',
      component: () => import('@/views/UserManagementView.vue'),
      meta: { requiresAuth: true, requiresAdmin: true },
    },
    {
      // 系统设置：全局配置项，仅管理员可访问
      path: '/settings',
      name: 'settings',
      component: () => import('@/views/SystemSettingsView.vue'),
      meta: { requiresAuth: true, requiresAdmin: true },
    },
    {
      path: '/projects/:id',
      name: 'project-settings',
      component: () => import('@/views/ProjectSettingsView.vue'),
      meta: { requiresAuth: true },
    },
    {
      path: '/projects/:id/workbench',
      name: 'project-workbench',
      component: () => import('@/views/WorkbenchView.vue'),
      meta: { requiresAuth: true },
      children: [
        {
          path: '',
          name: 'workbench-home',
          component: () => import('@/views/WorkbenchHome.vue'),
        },
        {
          path: 'apis/:apiId',
          name: 'workbench-api',
          component: () => import('@/views/ApiDetailView.vue'),
        },
        {
          path: 'vars',
          name: 'workbench-vars',
          component: () => import('@/views/ProjectVarsView.vue'),
        },
        {
          // 资源库：上传一次、多处引用。权限走父路由的 requiresAuth，
          // 写权限由页面 inject('canEditProject') 与后端 require_member_strict 兜
          path: 'assets',
          name: 'workbench-assets',
          component: () => import('@/views/AssetLibraryView.vue'),
        },
        {
          path: 'logs',
          name: 'workbench-logs',
          component: () => import('@/views/LogListView.vue'),
        },
      ],
    },
    {
      // 兜底 404 路由，匹配所有未声明路径
      path: '/:pathMatch(.*)*',
      name: 'not-found',
      component: () => import('@/views/NotFoundView.vue'),
    },
  ],
})

// 全局前置守卫：根据 meta.requiresAuth 决定是否放行
router.beforeEach(async (to) => {
  const auth = useAuthStore()

  if (to.meta.requiresAuth && !auth.token) {
    // 把目标路径作为 query 带上，登录成功后可以跳回
    return { name: 'login', query: { redirect: to.fullPath } }
  }

  // 已登录用户不应该再看到登录页
  if (to.name === 'login' && auth.token) {
    return { name: 'projects' }
  }

  // requiresAdmin：仅管理员可访问，普通用户跳回项目列表
  // 刷新或首次进入时 user 可能还没填充，这里先 await fetchUser 把它拉回来，
  // 否则会出现"明明是 admin 也点不进去 /users"的竞态。
  if (to.meta.requiresAdmin) {
    if (!auth.user && auth.token) {
      await auth.fetchUser()
    }
    if (!auth.user?.is_admin) {
      return { name: 'projects' }
    }
  }

  return true
})

export default router
