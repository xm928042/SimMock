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
          <p class="brand-desc">简单易用的 Mock 数据平台——仿数据、出接口、套模板，打开就能用</p>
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
          @keyup.enter="onSubmit"
        >
          <el-form-item prop="username" class="input-group">
            <label class="input-label">账号</label>
            <el-input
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

          <button type="button" class="login-btn" :disabled="loading" @click="onSubmit">
            <span v-if="loading" class="btn-spinner" />{{ loading ? '登录中…' : '登录' }}
          </button>
        </el-form>

        <div class="divider"><span>或</span></div>

        <div class="sso-btns">
          <button class="sso-btn" type="button" @click="notOpen('GitHub 登录')">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"/></svg>
            GitHub
          </button>
          <button class="sso-btn" type="button" @click="notOpen('Google 登录')">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-1 17.93c-3.95-.49-7-3.85-7-7.93 0-.62.08-1.21.21-1.79L9 15v1c0 1.1.9 2 2 2v1.93zm6.9-2.54c-.26-.81-1-1.39-1.9-1.39h-1v-3c0-.55-.45-1-1-1H8v-2h2c.55 0 1-.45 1-1V7h2c1.1 0 2-.9 2-2v-.41c2.93 1.19 5 4.06 5 7.41 0 2.08-.8 3.97-2.1 5.39z"/></svg>
            Google
          </button>
        </div>

        <div class="form-footer">
          还没有账户？
          <a href="javascript:;" @click.prevent="registerNotOpen()">立即注册（请联系管理员）</a>
        </div>

        <p class="reset-tip">忘记密码请联系平台管理员重置</p>
      </section>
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

// SSO / 注册暂未开放；按钮保留，仅提示
function notOpen(kind: string) {
  ElMessage.info(`${kind}暂未开放，请使用账号密码登录`)
}
function registerNotOpen() {
  ElMessage.info('注册功能暂未开放，请联系管理员开通账号')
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
  box-shadow: 0 8px 40px rgba(0, 0, 0, 0.35);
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
  font-size: 14px;
  line-height: 1.7;
  color: rgba(255, 255, 255, 0.6);
  text-align: center;
  max-width: 300px;
}
.json-snippet {
  margin: 0;
  text-align: left;
}
.json-snippet {
  font-family: ui-monospace, 'SF Mono', 'Fira Code', monospace;
  font-size: 11.5px;
  line-height: 1.95;
  color: rgba(255, 255, 255, 0.72);
  position: relative;
  z-index: 1;
}
.jb { color: #e2e8f0; }
.jk { color: #7dd3fc; }
.js { color: #86efac; }
.jn { color: #fca5a5; }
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
.input-group { margin-bottom: 6px; }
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
  background: #111827;
  color: #fff;
  border: none;
  border-radius: 10px;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.2s ease, transform 0.1s ease;
}
.login-btn:hover:not(:disabled) { background: #1f2937; }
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

.divider {
  display: flex;
  align-items: center;
  margin: 18px 0 16px;
  color: #d1d5db;
  font-size: 12px;
}
.divider::before,
.divider::after {
  content: '';
  flex: 1;
  height: 1px;
  background: #e5e7eb;
}
.divider span { padding: 0 12px; }

.sso-btns { display: flex; gap: 10px; }
.sso-btn {
  flex: 1;
  height: 42px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
  font-size: 13px;
  color: #4b5563;
  cursor: pointer;
  transition: all 0.2s ease;
}
.sso-btn:hover { border-color: #d1d5db; background: #f9fafb; }

.form-footer {
  margin-top: 20px;
  font-size: 13px;
  color: #9ca3af;
  text-align: center;
}
.form-footer a {
  color: #111827;
  font-weight: 600;
  cursor: pointer;
}
.form-footer a:hover { text-decoration: underline; }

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