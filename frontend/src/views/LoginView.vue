<!--
  登录页 - 双栏「Aurora UI + 玻璃感卡片」

  方向参考：ui-ux-pro-max 给开发者工具的 Soft UI Evolution + Aurora UI 风格。
  - 左侧：深色 mesh 渐变背景 + 简洁产品名（不放口号长文），背景靠 SVG/CSS 制造质感
  - 右侧：白底卡片，标题字号收紧到 22px，配 14px 副标题
  - 不使用装饰性 orbs；用一层平铺的低对比噪点 SVG 提升质感
-->
<template>
  <div class="login-page">
    <!-- 左：品牌画布 -->
    <aside class="brand-pane" aria-hidden="true">
      <div class="brand-aurora"></div>
      <div class="brand-noise"></div>
      <div class="brand-inner">
        <div class="brand-logo-row">
          <span class="brand-logo"></span>
          <span class="brand-name">MockPlant</span>
        </div>
        <p class="brand-version">v0.1 · 内测</p>
      </div>
    </aside>

    <!-- 右：登录卡片 -->
    <main class="form-pane">
      <section class="form-card">
        <header class="form-head">
          <h1>欢迎回来</h1>
          <p>请使用管理员发放的账号登录</p>
        </header>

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

        <p class="form-foot">忘记密码请联系平台管理员重置</p>
      </section>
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
    authStore.fetchUser()
    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/projects'
    router.replace(redirect)
  } catch {
    // 拦截器已弹错误提示
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
/*
 * 两栏 60/40：左 mesh aurora 渐变 + 噪点；右 384px 表单卡片居中。
 * 窄屏 (<860px) 时左栏折叠，只保留小品牌条
 */
.login-page {
  min-height: 100vh;
  display: grid;
  grid-template-columns: minmax(360px, 6fr) minmax(420px, 4fr);
  background: var(--mp-color-bg-card);
}

/* ---------- 左：品牌区 ---------- */
.brand-pane {
  position: relative;
  overflow: hidden;
  background: #0b1220;
  color: #fff;
}
/*
 * 多层 conic-gradient 模拟 mesh，比单一线性渐变质感好。
 * 控制色相在 220-280 之间，与产品主色（蓝）保持同源；
 * 透明黑 layer 把高光收回去，整体看起来低饱和但有层次。
 */
.brand-aurora {
  position: absolute;
  inset: -10%;
  background:
    radial-gradient(60% 50% at 18% 22%, rgba(96, 165, 250, 0.55), transparent 60%),
    radial-gradient(50% 50% at 80% 18%, rgba(167, 139, 250, 0.55), transparent 65%),
    radial-gradient(70% 55% at 65% 85%, rgba(56, 189, 248, 0.45), transparent 60%),
    linear-gradient(140deg, #1e293b 0%, #0b1220 60%, #020617 100%);
  filter: saturate(1.05);
}
/* 8% 透明黑噪点 SVG，平铺一层加质感；不要超过 8%，否则会变脏 */
.brand-noise {
  position: absolute;
  inset: 0;
  opacity: 0.18;
  pointer-events: none;
  background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='180' height='180'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='2' stitchTiles='stitch'/><feColorMatrix values='0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 0.6 0'/></filter><rect width='100%25' height='100%25' filter='url(%23n)'/></svg>");
  background-size: 180px 180px;
  mix-blend-mode: overlay;
}
.brand-inner {
  position: relative;
  z-index: 1;
  height: 100%;
  padding: 40px 48px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}
.brand-logo-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.brand-logo {
  width: 26px;
  height: 26px;
  border-radius: 7px;
  background:
    linear-gradient(135deg, #60a5fa 0%, #a78bfa 100%);
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.25),
    0 4px 16px rgba(96, 165, 250, 0.4);
}
.brand-name {
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.2px;
}
.brand-version {
  margin: 0;
  font-size: 12px;
  color: rgba(255, 255, 255, 0.45);
  letter-spacing: 0.5px;
}

/* ---------- 右：表单区 ---------- */
.form-pane {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 48px;
  background: var(--mp-color-bg-card);
}
.form-card {
  width: 100%;
  max-width: 384px;
}
.form-head {
  margin-bottom: 28px;
}
.form-head h1 {
  margin: 0 0 6px;
  font-size: 22px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
  line-height: 1.2;
}
.form-head p {
  margin: 0;
  font-size: 13px;
  color: var(--mp-color-text-secondary);
}
.submit-btn {
  width: 100%;
  margin-top: 12px;
  height: 44px;
  font-size: 14px;
  font-weight: 500;
  letter-spacing: 0;
}
.form-foot {
  margin: 16px 0 0;
  text-align: center;
  font-size: 12.5px;
  color: var(--mp-color-text-secondary);
}

:deep(.el-form-item__label) {
  font-size: 13px;
  color: var(--mp-color-text-regular);
  padding-bottom: 6px;
  font-weight: 500;
}

/* 窄屏：单栏 */
@media (max-width: 860px) {
  .login-page {
    grid-template-columns: 1fr;
  }
  .brand-pane {
    min-height: 120px;
  }
  .brand-inner {
    padding: 18px 24px;
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
  }
  .form-pane {
    padding: 32px 24px 48px;
  }
}
</style>
