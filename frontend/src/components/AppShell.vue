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
          <router-link to="/users" class="nav-tab" :class="{ active: activeMenu.startsWith('/users') }">
            用户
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
                <el-dropdown-item command="password">修改密码</el-dropdown-item>
                <el-dropdown-item command="users">用户管理</el-dropdown-item>
                <el-dropdown-item command="add-user">新建用户</el-dropdown-item>
                <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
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

    <!-- 修改密码 -->
    <el-dialog v-model="pwdVisible" title="修改密码" width="420px">
      <el-form
        ref="pwdFormRef"
        :model="pwdForm"
        :rules="pwdRules"
        label-position="top"
        @keyup.enter="onChangePassword"
      >
        <el-form-item label="旧密码" prop="old_password">
          <el-input v-model="pwdForm.old_password" type="password" show-password autocomplete="current-password" />
        </el-form-item>
        <el-form-item label="新密码" prop="new_password">
          <el-input v-model="pwdForm.new_password" type="password" show-password autocomplete="new-password" />
        </el-form-item>
        <el-form-item label="确认新密码" prop="confirm_password">
          <el-input v-model="pwdForm.confirm_password" type="password" show-password autocomplete="new-password" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" :loading="pwdLoading" @click="onChangePassword">提交</el-button>
      </template>
    </el-dialog>

    <!-- 新建用户 -->
    <el-dialog v-model="userVisible" title="新建用户" width="420px">
      <el-form
        ref="userFormRef"
        :model="userForm"
        :rules="userRules"
        label-position="top"
        @keyup.enter="onCreateUser"
      >
        <el-form-item label="用户名" prop="username">
          <el-input v-model="userForm.username" placeholder="字母/数字/-_, 1-50 字符" />
        </el-form-item>
        <el-form-item label="初始密码" prop="password">
          <el-input v-model="userForm.password" type="password" show-password placeholder="至少 6 位" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="userVisible = false">取消</el-button>
        <el-button type="primary" :loading="userLoading" @click="onCreateUser">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { ArrowDown } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { changePassword, createUser } from '@/api/auth'

const route = useRoute()
const router = useRouter()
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
  if (cmd === 'logout') authStore.logout()
  else if (cmd === 'password') openPwdDialog()
  else if (cmd === 'add-user') openUserDialog()
  else if (cmd === 'users') router.push('/users')
}

/* ---------- 修改密码 dialog ---------- */
const pwdVisible = ref(false)
const pwdLoading = ref(false)
const pwdFormRef = ref<FormInstance>()
const pwdForm = reactive({ old_password: '', new_password: '', confirm_password: '' })
const pwdRules: FormRules = {
  old_password: [{ required: true, message: '请输入旧密码', trigger: 'blur' }],
  new_password: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    { min: 6, max: 128, message: '长度 6-128 位', trigger: 'blur' },
  ],
  confirm_password: [
    { required: true, message: '请再次输入新密码', trigger: 'blur' },
    {
      validator: (_r, v: string, cb) => {
        if (v !== pwdForm.new_password) cb(new Error('两次输入不一致'))
        else cb()
      },
      trigger: 'blur',
    },
  ],
}
function openPwdDialog() {
  pwdForm.old_password = ''
  pwdForm.new_password = ''
  pwdForm.confirm_password = ''
  pwdVisible.value = true
}
async function onChangePassword() {
  if (!pwdFormRef.value) return
  const valid = await pwdFormRef.value.validate().catch(() => false)
  if (!valid) return
  pwdLoading.value = true
  try {
    await changePassword(pwdForm.old_password, pwdForm.new_password)
    ElMessage.success('密码已更新，下次登录请使用新密码')
    pwdVisible.value = false
  } catch {
    // 拦截器统一弹错误
  } finally {
    pwdLoading.value = false
  }
}

/* ---------- 新建用户 dialog ---------- */
const userVisible = ref(false)
const userLoading = ref(false)
const userFormRef = ref<FormInstance>()
const userForm = reactive({ username: '', password: '' })
const userRules: FormRules = {
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    { min: 1, max: 50, message: '长度 1-50 位', trigger: 'blur' },
  ],
  password: [
    { required: true, message: '请输入初始密码', trigger: 'blur' },
    { min: 6, max: 128, message: '长度 6-128 位', trigger: 'blur' },
  ],
}
function openUserDialog() {
  userForm.username = ''
  userForm.password = ''
  userVisible.value = true
}
async function onCreateUser() {
  if (!userFormRef.value) return
  const valid = await userFormRef.value.validate().catch(() => false)
  if (!valid) return
  userLoading.value = true
  try {
    await createUser(userForm.username, userForm.password)
    ElMessage.success(`已创建用户 ${userForm.username}`)
    userVisible.value = false
  } catch {
    // 拦截器统一弹错误
  } finally {
    userLoading.value = false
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
