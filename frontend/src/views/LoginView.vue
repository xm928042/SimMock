<!--
  登录页 - Full-bleed mesh canvas + 居中玻璃卡片

  设计目标（参考 ui-ux-pro-max 给工具型产品的 Aurora UI 方向）：
  1. 整页就是品牌画布，不再依赖左右分栏靠 viewport 宽度判断；
     这样在 1024 / 1440 / 768 / 414 都能稳定出片，不会再出现
     之前「viewport 不够宽 -> 左品牌 pane 高度坍缩 -> 只剩浅蓝」的崩布局
  2. 画布层使用 4 个 radial-gradient 模拟 mesh aurora（蓝紫青同源），
     底色 #0b1220，自带噪点 SVG（避免大色块出现 banding）
  3. 表单是 Glassmorphism 卡：白色 92% 不透明 + backdrop-filter blur 18px，
     边框 1px rgba(255,255,255,0.55)，双层投影 + 顶部高光内描边
  4. 卡左上小品牌 row + 主标题，底部一行版本号 + 找回密码提示
  5. 不引入新依赖；不放营销长文；保持极简、给工程师看的质感
-->
<template>
  <div class="login-page">
    <!-- 画布层：mesh aurora（底图） -->
    <div class="canvas-base" aria-hidden="true"></div>
    <!-- 噪点层：避免大色块出现 banding -->
    <div class="canvas-noise" aria-hidden="true"></div>
    <!-- 渐变蒙层：让中部稍微变暗，把视觉焦点收回卡片 -->
    <div class="canvas-vignette" aria-hidden="true"></div>

    <main class="login-card" role="form" aria-label="MockPlant 登录">
      <header class="lc-head">
        <div class="lc-brand">
          <span class="lc-logo" aria-hidden="true"></span>
          <span class="lc-name">MockPlant</span>
        </div>
        <h1 class="lc-title">登录到 MockPlant</h1>
        <p class="lc-subtitle">为测试工程师打造的 Mock 平台</p>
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
        <span class="lc-foot-version">v0.1 · 内测</span>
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
    // 异步拉用户信息，不阻塞跳转
    authStore.fetchUser()
    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/projects'
    router.replace(redirect)
  } catch (err: any) {
    // 兜底错误提示：拦截器已经会弹一次 ElMessage，但这里再显式弹一次，
    // 以防响应被 silent 配置吞或 ElMessage 容器还没就绪（开发时排查过）；
    // 同时把后端 message / detail 都纳入兜底。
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
/*
 * 画布：full-bleed mesh aurora。
 * .login-page 用 position: relative + min-height: 100vh，
 * 子背景层 inset:0 / inset:-10%；不再依赖左右分栏，
 * 避免之前因子元素高度坍缩看不到深色背景的情况。
 */
.login-page {
  position: relative;
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 20px;
  overflow: hidden;
  background: #0b1220;
  isolation: isolate;
}

/* mesh aurora：4 道 radial 同源蓝紫青 + 1 道 linear 兜底色 */
.canvas-base {
  position: absolute;
  inset: -10%;
  z-index: 0;
  background:
    radial-gradient(38% 42% at 18% 22%, rgba(96, 165, 250, 0.65), transparent 65%),
    radial-gradient(34% 38% at 82% 18%, rgba(167, 139, 250, 0.6), transparent 65%),
    radial-gradient(42% 38% at 72% 84%, rgba(56, 189, 248, 0.55), transparent 65%),
    radial-gradient(36% 34% at 22% 78%, rgba(99, 102, 241, 0.5), transparent 65%),
    linear-gradient(140deg, #1e293b 0%, #0b1220 55%, #020617 100%);
  filter: saturate(1.08);
  animation: auroraShift 22s ease-in-out infinite alternate;
}
@keyframes auroraShift {
  0%   { transform: translate3d(0, 0, 0) scale(1); }
  100% { transform: translate3d(-2%, -1%, 0) scale(1.04); }
}

/* 噪点：内嵌 SVG turbulence，overlay 混合 */
.canvas-noise {
  position: absolute;
  inset: 0;
  z-index: 0;
  opacity: 0.16;
  pointer-events: none;
  background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='200' height='200'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='0.85' numOctaves='2' stitchTiles='stitch'/><feColorMatrix values='0 0 0 0 1  0 0 0 0 1  0 0 0 0 1  0 0 0 0.65 0'/></filter><rect width='100%25' height='100%25' filter='url(%23n)'/></svg>");
  background-size: 200px 200px;
  mix-blend-mode: overlay;
}

/* vignette：中部一圈暗，把焦点收到卡片 */
.canvas-vignette {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background: radial-gradient(80% 60% at 50% 50%, transparent 0%, rgba(2, 6, 23, 0.35) 70%, rgba(2, 6, 23, 0.55) 100%);
}

/* 登录玻璃卡 */
.login-card {
  position: relative;
  z-index: 1;
  width: 100%;
  max-width: 408px;
  padding: 36px 36px 26px;
  background: rgba(255, 255, 255, 0.92);
  border: 1px solid rgba(255, 255, 255, 0.55);
  border-radius: 18px;
  backdrop-filter: blur(18px) saturate(1.1);
  -webkit-backdrop-filter: blur(18px) saturate(1.1);
  box-shadow:
    0 20px 50px -16px rgba(2, 6, 23, 0.55),
    0 6px 20px -10px rgba(37, 99, 235, 0.35),
    inset 0 1px 0 rgba(255, 255, 255, 0.9);
}

.lc-head { margin-bottom: 22px; }
.lc-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 18px;
}
.lc-logo {
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: linear-gradient(135deg, #60a5fa 0%, #6366f1 50%, #a78bfa 100%);
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.35),
    0 6px 14px rgba(99, 102, 241, 0.35);
}
.lc-name {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.2px;
  color: var(--mp-color-text-primary);
}
.lc-title {
  margin: 0 0 6px;
  font-size: 22px;
  font-weight: 700;
  color: var(--mp-color-text-primary);
  line-height: 1.25;
}
.lc-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--mp-color-text-secondary);
}

.lc-form { margin-top: 4px; }

.lc-submit {
  width: 100%;
  margin-top: 8px;
  height: 44px;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.5px;
  border-radius: 10px;
  background: linear-gradient(135deg, #2563eb 0%, #4f46e5 100%);
  border: none;
  box-shadow:
    0 4px 14px rgba(37, 99, 235, 0.35),
    inset 0 1px 0 rgba(255, 255, 255, 0.25);
  transition: filter 200ms ease, transform 200ms ease;
}
.lc-submit:hover,
.lc-submit:focus {
  filter: brightness(1.05);
}
.lc-submit:active {
  transform: translateY(1px);
}

.lc-foot {
  margin-top: 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.lc-foot-version {
  font-weight: 600;
  letter-spacing: 0.4px;
  color: var(--mp-color-text-regular);
}

:deep(.el-form-item__label) {
  font-size: 13px;
  color: var(--mp-color-text-regular);
  padding-bottom: 6px;
  font-weight: 500;
}
:deep(.el-input__wrapper) {
  background: rgba(248, 250, 252, 0.85);
  border-radius: 10px;
}

/* 窄屏：缩边距，让卡片几乎全宽 */
@media (max-width: 480px) {
  .login-page { padding: 16px; }
  .login-card { padding: 26px 22px 22px; border-radius: 14px; }
  .lc-title { font-size: 20px; }
  .lc-foot { flex-direction: column; align-items: flex-start; gap: 6px; }
}
</style>
