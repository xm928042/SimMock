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
          <div class="terminal">
            <div class="terminal-header">
              <span class="td red"></span>
              <span class="td yellow"></span>
              <span class="td green"></span>
              <span class="terminal-title">易摹 SimMock - zsh</span>
            </div>
            <div class="terminal-body">
              <span ref="typeTarget" class="type-target"><span class="cursor"></span></span>
            </div>
          </div>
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
            <span class="forgot-link" @click="forgotPassword">忘记密码？</span>
          </div>

          <button type="button" class="login-btn" :disabled="loading" @click="onSubmit">
            <span v-if="loading" class="btn-spinner" />{{ loading ? '登录中…' : '登录' }}
          </button>

          <p v-if="errorText" class="login-error" role="alert">{{ errorText }}</p>
        </el-form>

        <div class="form-footer">
          还没有账户？<span class="apply-link" @click="applyAccount">申请账号</span>
        </div>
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
// 记住我：只记用户名 + 持久化 token（REQ-036：永不存明文密码）。
// token 持久化由 authStore.setToken(remember) 负责；这里仅做用户名回填。
const CRED_KEY = 'simmock:cred'
const rememberMe = ref(true)
const errorText = ref('')
const shaking = ref(false)
const typeTarget = ref<HTMLElement | null>(null)

const form = reactive({ username: '', password: '' })
const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

onMounted(() => {
  // 记住我：只回填用户名；历史版本若存过明文密码，一次性清除
  try {
    const raw = localStorage.getItem(CRED_KEY)
    if (raw) {
      const saved = JSON.parse(raw)
      if (saved?.username) form.username = saved.username
      if (saved && 'password' in saved) {
        localStorage.setItem(CRED_KEY, JSON.stringify({ username: saved.username || '' }))
      }
      rememberMe.value = true
    } else {
      rememberMe.value = false
    }
  } catch {
    /* ignore */
  }
  // 自动聚焦用户名，减少一次点击
  usernameInput.value?.focus()
  // 启动终端 JSON 流式输出
  setTimeout(typeNext, 400)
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
    // 记住我：只存用户名（token 持久化已由上一行按勾选处理）
    try {
      if (rememberMe.value) {
        localStorage.setItem(CRED_KEY, JSON.stringify({ username: form.username }))
      } else {
        localStorage.removeItem(CRED_KEY)
      }
    } catch {
      /* ignore */
    }
    await authStore.fetchUser()
    ElMessage.success('登录成功')
    const redirect = (route.query.redirect as string) || '/projects'
    router.replace(redirect)
  } catch (err: any) {
    const data = err?.response?.data
    const detail = data?.detail
    // 422 detail 是数组（含 input 回显的 password_cipher，绝不能直接渲染）：
    // 只取第一条的人话 msg，去掉 pydantic 的 "Value error, " 前缀
    let msg: string = data?.message || ''
    if (!msg) {
      if (typeof detail === 'string') msg = detail
      else if (Array.isArray(detail)) msg = detail[0]?.msg ?? ''
    }
    msg = msg.replace(/^Value error, /, '')
    // 公钥轮换的兜底（正常走 withFreshPubkey 自动重试，用户基本看不到）
    if (msg.includes('key_id')) msg = '登录超时，请重试'
    if (!msg) msg = err?.message || '登录失败，请稍后再试'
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

// ===== 左侧终端 JSON 流式输出（打字机）=====
const CODE_SEGMENTS: Array<{ text: string; cls?: string }> = [
  { text: '{' },
  { text: '\n  "code": ', cls: 'key' },
  { text: '200', cls: 'number' },
  { text: ',' },
  { text: '\n  "name": ', cls: 'key' },
  { text: '"易摹 SimMock"', cls: 'string' },
  { text: ',' },
  { text: '\n  "title": ', cls: 'key' },
  { text: '"化繁为易，以摹代真"', cls: 'string' },
  { text: ',' },
  { text: '\n  "status": ', cls: 'key' },
  { text: '"ready"', cls: 'string' },
  { text: ',' },
  { text: '\n  "mock": ', cls: 'key' },
  { text: 'true', cls: 'boolean' },
  { text: '\n}' },
]
let segIndex = 0
let charPos = 0
function typeNext() {
  const target = typeTarget.value
  if (!target) return
  // 全部输出完 → 短暂停留后清空重播
  if (segIndex >= CODE_SEGMENTS.length) {
    setTimeout(() => {
      if (typeTarget.value) typeTarget.value.innerHTML = '<span class="cursor"></span>'
      segIndex = 0
      charPos = 0
      typeNext()
    }, 4000)
    return
  }
  const seg = CODE_SEGMENTS[segIndex]
  const text = seg.text
  const cursor = target.querySelector('.cursor')
  if (charPos < text.length) {
    const ch = text.charAt(charPos)
    if (ch === '\n') {
      target.insertBefore(document.createElement('br'), cursor)
    } else {
      const span = document.createElement('span')
      span.className = seg.cls || ''
      span.textContent = ch
      target.insertBefore(span, cursor)
    }
    charPos++
    setTimeout(typeNext, 32 + Math.random() * 50)
  } else {
    segIndex++
    charPos = 0
    setTimeout(typeNext, 90)
  }
}

function forgotPassword() {
  ElMessage.info('忘记密码请联系平台管理员重置')
}

function applyAccount() {
  ElMessage.info('注册功能暂未开放，请联系管理员申请账号')
}
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 20px;
  background: 
    radial-gradient(circle at 20% 30%, rgba(99, 102, 241, 0.15) 0%, transparent 50%),
    radial-gradient(circle at 80% 70%, rgba(139, 92, 246, 0.12) 0%, transparent 50%),
    linear-gradient(135deg, #0f172a 0%, #1e1b4b 60%, #312e81 100%);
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
  gap: 24px;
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

/* 终端窗口（左侧 JSON 流式输出）*/
.terminal {
  width: 380px;
  max-width: 100%;
  background: rgba(0, 0, 0, 0.4);
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 12px;
  overflow: hidden;
  backdrop-filter: blur(10px);
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.3);
  text-align: left;
}
.terminal-header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 16px;
  background: rgba(255, 255, 255, 0.03);
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
}
.td {
  width: 10px;
  height: 10px;
  border-radius: 50%;
}
.td.red { background: #ff5f56; }
.td.yellow { background: #ffbd2e; }
.td.green { background: #27c93f; }
.terminal-title {
  margin-left: 8px;
  font-size: 11px;
  color: rgba(255, 255, 255, 0.3);
  font-family: 'JetBrains Mono', 'Fira Code', ui-monospace, Menlo, monospace;
}
.terminal-body {
  padding: 18px 16px;
  min-height: 220px;
  font-family: 'JetBrains Mono', 'Fira Code', ui-monospace, Menlo, monospace;
  font-size: 13px;
  line-height: 1.8;
  color: #a5b4fc;
}
:deep(.terminal-body .key) { color: #818cf8; }
:deep(.terminal-body .string) { color: #86efac; }
:deep(.terminal-body .number) { color: #fca5a5; }
:deep(.terminal-body .boolean) { color: #c084fc; }
.cursor {
  display: inline-block;
  width: 8px;
  height: 15px;
  background: #6366f1;
  vertical-align: middle;
  margin-left: 2px;
  animation: blink 1s step-end infinite;
}
@keyframes blink {
  0%,
  100% { opacity: 1; }
  50% { opacity: 0; }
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
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: -2px 0 16px;
}
.forgot-link {
  font-size: 13px;
  color: #6366f1;
  font-weight: 500;
  cursor: pointer;
}
.forgot-link:hover { color: #4f46e5; }
.apply-link {
  font-size: 13px;
  color: #6366f1;
  font-weight: 600;
  cursor: pointer;
}
.apply-link:hover { color: #4f46e5; text-decoration: underline; }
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