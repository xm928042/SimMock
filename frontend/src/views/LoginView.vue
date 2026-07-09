<template>
  <div class="login-page">
    <main class="login-card" role="form" aria-label="Mock API Platform 登录">
      <header class="lc-head">
        <div class="lc-brand">
          <span class="lc-logo" aria-hidden="true"></span>
          <span class="lc-name">Mock API Platform</span>
        </div>
      </header>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        size="large"
        hide-required-asterisk
        class="lc-form"
        @keyup.enter="onSubmit"
      >
        <el-form-item label="账号" prop="username">
          <el-input
            v-model="form.username"
            placeholder="用户名"
            autocomplete="username"
            :prefix-icon="User"
          />
        </el-form-item>

        <el-form-item label="密码" prop="password">
          <el-input
            v-model="form.password"
            type="password"
            show-password
            placeholder="密码"
            autocomplete="current-password"
            :prefix-icon="Lock"
          />
        </el-form-item>

        <el-button
          type="primary"
          size="large"
          :loading="loading"
          class="lc-submit"
          @click="onSubmit"
        >
          登录
        </el-button>
      </el-form>

      <footer class="lc-foot">
        <span class="lc-foot-tip">忘记密码请联系平台管理员重置</span>
      </footer>
    </main>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { User, Lock } from '@element-plus/icons-vue'

import { login } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const formRef = ref<FormInstance>()
const loading = ref(false)

const form = reactive({ username: '', password: '' })
const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

async function onSubmit() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  loading.value = true
  try {
    const res = await login(form)
    authStore.setToken(res.data.access_token)
    await authStore.fetchUser()
    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/projects'
    router.replace(redirect)
  } catch (err: any) {
    const data = err?.response?.data
    const msg =
      data?.message ||
      data?.detail ||
      (typeof data === 'string' ? data : '') ||
      err?.message ||
      '登录失败，请稍后再试'
    ElMessage.error(msg)
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login-page {
  position: relative;
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 20px;
  background: url('/login-bg.svg') center center / cover no-repeat, #0f172a;
}

.login-card {
  position: relative;
  width: 100%;
  max-width: 408px;
  padding: 36px 36px 26px;
  background: #fff;
  border-radius: 12px;
  box-shadow: 0 8px 30px rgba(0, 0, 0, 0.25);
}

.lc-head { margin-bottom: 18px; }
.lc-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}
.lc-logo {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background: linear-gradient(135deg, #60a5fa 0%, #6366f1 50%, #a78bfa 100%);
}
.lc-name {
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 0.2px;
  color: var(--mp-color-text-primary);
}

.lc-form { margin-top: 4px; }

.lc-submit {
  width: 100%;
  margin-top: 8px;
  height: 44px;
  font-size: 14px;
  font-weight: 600;
  border-radius: 10px;
}

.lc-foot {
  margin-top: 18px;
  display: flex;
  justify-content: flex-end;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}

:deep(.el-form-item__label) {
  font-size: 13px;
  color: var(--mp-color-text-regular);
  padding-bottom: 6px;
  font-weight: 500;
}
:deep(.el-input__wrapper) {
  border-radius: 10px;
}

@media (max-width: 480px) {
  .login-page { padding: 16px; }
  .login-card { padding: 26px 22px 22px; border-radius: 10px; }
  .lc-foot { justify-content: center; text-align: center; }
}
</style>
