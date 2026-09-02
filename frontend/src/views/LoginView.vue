<template>
  <div class="login-page">
    <main class="login-card" role="form" aria-label="易摹 SimMock 登录">
      <!-- 左：品牌区 -->
      <aside class="login-left">
        <div class="brand-block">
          <div class="brand-line">
            <img class="brand-logo" src="/logo.svg" alt="易摹 SimMock" />
            <div class="brand-title">易摹<br />SimMock</div>
          </div>
          <p class="brand-desc">接口未动，数据先行</p>
          <pre class="json-snippet"><span class="jb">{</span>
  <span class="jk">"name"</span><span class="jp">:</span> <span class="js">"易摹 SimMock"</span><span class="jp">,</span>
  <span class="jk">"code"</span><span class="jp">:</span> <span class="jn">200</span><span class="jp">,</span>
  <span class="jk">"status"</span><span class="jp">:</span> <span class="js">"ready"</span>
<span class="jb">}</span></pre>
        </div>
      </aside>

      <!-- 右：表单 -->
      <section class="login-right">
        <div class="form-header">
          <div class="form-title">欢迎回来</div>
          <div class="form-subtitle">登录你的易摹 SimMock 账户</div>
        </div>

        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          hide-required-asterisk
          class="login-form"
          :class="{ shake: shaking }"
          @keyup.enter="onSubmit"
        >
          <el-form-item prop="username" class="input-group">
            <label class="input-label">账号</label>
            <el-input
              ref="usernameInput"
              v-model="form.username"
              placeholder="用户名"
              autocomplete="username"
              :prefix-icon="User"
            />
          </el-form-item>

          <el-form-item prop="password" class="input-group">
            <label class="input-label">密码</label>
            <el-input
              v-model="form.password"
              type="password"
              show-password
              placeholder="密码"
              autocomplete="current-password"
              :prefix-icon="Lock"
            />
          </el-form-item>

          <div class="remember-row">
            <el-checkbox v-model="rememberMe">记住我</el-checkbox>
          </div>

          <button type="button" class="login-btn" :disabled="loading" @click="onSubmit">
            <span v-if="loading" class="btn-spinner" />{{ loading ? '登录中…' : '登录' }}
          </button>

          <p v-if="errorText" class="login-error" role="alert">{{ errorText }}</p>
        </el-form>

        <div class="form-footer">
          还没有账户？<span>立即注册（请联系管理员）</span>
        </div>

        <p class="reset-tip">忘记密码请联系平台管理员重置</p>
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { User, Lock } from '@element-plus/icons-vue'

import { login } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const formRef = ref<FormInstance>()
const usernameInput = ref<{ focus: () => void } | null>(null)
const loading = ref(false)
const rememberMe = ref(true)
const errorText = ref('')
const shaking = ref(false)

const form = reactive({ username: '', password: '' })
const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

onMounted(() => {
  // 自动聚焦用户名，减少一次点击
  usernameInput.value?.focus()
})

async function onSubmit() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  errorText.value = ''
  loading.value = true
  try {
    const res = await login(form)
    authStore.setToken(res.data.access_token, rememberMe.value)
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
    // 失败：输入区轻微抖动 + 下方红字提示（而非弹条/alert）
    errorText.value = msg
    triggerShake()
  } finally {
    loading.value = false
  }
}

function triggerShake() {
  shaking.value = false
  requestAnimationFrame(() => {
    shaking.value = true
  })
  window.setTimeout(() => {
    shaking.value = false
  }, 400)
}
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 20px;
  background: linear-gradient(135deg, #0f172a 0%, #1e1b4b 60%, #312e81 100%);
}

.login-card {
  display: grid;
  grid-template-columns: 1fr 1fr;
  width: 900px;
  max-width: 100%;
  min-height: 540px;
  background: #fff;
  border-radius: 16px;
  overflow: hidden;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.15);
}

/* ---------- 左：品牌区 ---------- */
.login-left {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  text-align: center;
  padding: 44px 40px;
  color: #fff;
  background: #0f172a;
  overflow: hidden;
}
.login-left::before {
  content: '';
  position: absolute;
  inset: 0;
  background:
    repeating-linear-gradient(0deg, rgba(255, 255, 255, 0.02) 0 1px, transparent 1px 46px),
    repeating-linear-gradient(90deg, rgba(255, 255, 255, 0.02) 0 1px, transparent 1px 46px);
  pointer-events: none;
}
.login-left::after {
  content: '';
  position: absolute;
  bottom: -60px;
  right: -60px;
  width: 220px;
  height: 220px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 50%;
}
.brand-block {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 36px;
  position: relative;
  z-index: 1;
}
.brand-line {
  display: flex;
  align-items: center;
  gap: 16px;
}
.brand-logo {
  width: 54px;
  height: 54px;
  border-radius: 12px;
}
.brand-title {
  font-size: 28px;
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: 0.5px;
  text-align: left;
}
.brand-desc {
  margin: 0;
  font-size: 16px;
  font-weight: 500;
  line-height: 1.7;
  color: rgba(255, 255, 255, 0.85);
  text-align: center;
  max-width: 300px;
  letter-spacing: 1px;
}
.json-snippet {
  margin: 0;
  text-align: left;
}
.json-snippet {
  font-family: 'JetBrains Mono', 'Fira Code', ui-monospace, Menlo, Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.95;
  color: rgba(255, 255, 255, 0.72);
  position: relative;
  z-index: 1;
}
.jb { color: #e2e8f0; }
.jk { color: #7dd3fc; }
.js { color: #86efac; }
.jn { color: #fbbf24; }
.jp { color: rgba(255, 255, 255, 0.35); }

/* ---------- 右：表单 ---------- */
.login-right {
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 48px 46px;
}
.form-header { margin-bottom: 26px; }
.form-title {
  font-size: 22px;
  font-weight: 700;
  color: #1f2937;
}
.form-subtitle {
  margin-top: 5px;
  font-size: 13.5px;
  color: #9ca3af;
}
.login-form { display: block; }
.input-group { margin-bottom: 20px; }

/* 输入框：默认灰边，聚焦品牌色 + 柔和 ring */
:deep(.login-form .el-input__wrapper) {
  box-shadow: 0 0 0 1px #e5e7eb inset !important;
  border-radius: 10px;
}
:deep(.login-form .el-input__wrapper.is-focus) {
  box-shadow: 0 0 0 1px #4f46e5 inset, 0 0 0 4px #e0e7ff !important;
}
.remember-row {
  margin: -6px 0 12px;
  display: flex;
  justify-content: flex-start;
}
.login-error {
  margin: 10px 0 0;
  font-size: 12.5px;
  color: #f87171;
  text-align: center;
}
@keyframes shake {
  0%,
  100% { transform: translateX(0); }
  20%,
  60% { transform: translateX(-7px); }
  40%,
  80% { transform: translateX(7px); }
}
.shake { animation: shake 0.4s ease; }

.input-label {
  display: block;
  font-size: 13px;
  font-weight: 500;
  color: #4b5563;
  margin: 0 0 8px;
}
.login-btn {
  width: 100%;
  height: 46px;
  margin-top: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  background: linear-gradient(135deg, #0f172a 0%, #312e81 100%);
  color: #fff;
  border: none;
  border-radius: 10px;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.2s ease, filter 0.2s ease, transform 0.1s ease;
}
.login-btn:hover:not(:disabled) { filter: brightness(1.18); }
.login-btn:active:not(:disabled) { transform: translateY(1px); }
.login-btn:disabled { opacity: 0.7; cursor: not-allowed; }
.btn-spinner {
  width: 14px; height: 14px;
  border: 2px solid rgba(255, 255, 255, 0.4);
  border-top-color: #fff;
  border-radius: 50%;
  animation: spin 0.7s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

.form-footer {
  margin-top: 20px;
  font-size: 13px;
  color: #9ca3af;
  text-align: center;
}

.reset-tip {
  margin-top: 14px;
  font-size: 12px;
  color: #c0c4cc;
  text-align: center;
}

/* 窄屏：单栏 */
@media (max-width: 820px) {
  .login-card { grid-template-columns: 1fr; width: 100%; min-height: auto; }
  .login-left { padding: 30px 26px; min-height: 190px; }
  .login-right { padding: 30px 26px; }
  .login-page { padding: 16px; background: #fff; }
}
</style>