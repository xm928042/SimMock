<!--
  登录页 - 极简单列：浅灰画布 + 居中表单卡片

  设计参考：ui-ux-pro-max 给开发者工具的 Minimalism + Inter 字体方向；
  内容只保留登录所需要的元素，不放口号、价值点、装饰图形。
  登录成功后将 token 写入 store 并跳转 redirect 或 /projects。
-->
<template>
  <div class="login-page">
    <main class="login-card">
      <!-- 顶部品牌：极小的几何 logo + 字号克制的产品名；不写口号 -->
      <div class="brand">
        <span class="brand-logo" aria-hidden="true"></span>
        <span class="brand-name">MockPlant</span>
      </div>

      <h1 class="form-title">登录</h1>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        size="large"
        hide-required-asterisk
        @keyup.enter="onSubmit"
      >
        <el-form-item label="用户名" prop="username">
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
          class="submit-btn"
          @click="onSubmit"
        >
          登录
        </el-button>
      </el-form>
    </main>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Lock, User } from '@element-plus/icons-vue'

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
/*
 * 极简单列：整页是温和的浅灰画布，居中一张白色表单卡片。
 * - 没有口号 / 装饰图形，只保留一个 8px 圆角的纯色 logo + 产品名
 * - 384px 卡宽对齐 Inter 字体的舒适阅读宽度
 * - hover / focus 走主色，不靠阴影制造层级
 */
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--mp-color-bg-page);
}

.login-card {
  width: 100%;
  max-width: 384px;
  padding: 40px 36px 36px;
  background: var(--mp-color-bg-card);
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-lg);
  box-shadow: var(--mp-shadow-md);
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 32px;
}
.brand-logo {
  width: 22px;
  height: 22px;
  border-radius: 6px;
  background:
    linear-gradient(135deg, var(--mp-color-primary) 0%, #60a5fa 100%);
  /* 极小的高光，强调“图形”而不是“图标”，控制信息量 */
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.18);
}
.brand-name {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
  color: var(--mp-color-text-primary);
}

.form-title {
  margin: 0 0 24px;
  font-size: 22px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
  line-height: 1.2;
}

.submit-btn {
  width: 100%;
  margin-top: 12px;
  height: 44px;
  font-size: 14px;
  font-weight: 500;
  letter-spacing: 0;
}

/* el-form-item label 的字号 / 字色按设计 token 走 */
:deep(.el-form-item__label) {
  font-size: 13px;
  color: var(--mp-color-text-regular);
  padding-bottom: 6px;
  font-weight: 500;
}
</style>
