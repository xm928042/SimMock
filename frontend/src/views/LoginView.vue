<!--
  登录页 - 居中卡片 + 用户名/密码表单
  登录成功后将 token 写入 store 并跳转 redirect 或 /projects。
-->
<template>
  <div class="login-page">
    <el-card class="login-card" shadow="never">
      <h1 class="brand">MockPlant</h1>
      <p class="subtitle">企业级 Mock 数据平台</p>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        @keyup.enter="onSubmit"
      >
        <el-form-item label="用户名" prop="username">
          <el-input
            v-model="form.username"
            placeholder="请输入用户名"
            autocomplete="username"
          />
        </el-form-item>

        <el-form-item label="密码" prop="password">
          <el-input
            v-model="form.password"
            type="password"
            show-password
            placeholder="请输入密码"
            autocomplete="current-password"
          />
        </el-form-item>

        <el-button
          type="primary"
          :loading="loading"
          class="submit-btn"
          @click="onSubmit"
        >
          登录
        </el-button>
      </el-form>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'

import { login } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const formRef = ref<FormInstance>()
const loading = ref(false)

const form = reactive({
  username: '',
  password: '',
})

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
    // 异步拉取用户信息，不阻塞跳转
    authStore.fetchUser()
    ElMessage.success('登录成功')

    const redirect = (route.query.redirect as string) || '/projects'
    router.replace(redirect)
  } catch {
    // 拦截器已经弹过错误提示，这里不再重复处理
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(135deg, #2563eb 0%, #1e40af 100%);
  padding: 24px;
}

.login-card {
  width: 100%;
  max-width: 420px;
  padding: 32px 24px 24px;
  border-radius: 8px;
}

.brand {
  margin: 0 0 4px;
  font-size: 28px;
  color: #1f2937;
  text-align: center;
}

.subtitle {
  margin: 0 0 24px;
  text-align: center;
  color: #6b7280;
  font-size: 14px;
}

.submit-btn {
  width: 100%;
  margin-top: 8px;
}
</style>
