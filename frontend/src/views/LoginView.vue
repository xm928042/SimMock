<template>
  <div class="login-page" @click="onBgClick">
    <!-- 底层：3D 场景（WebGL2，纯装饰；不支持时自动隐藏，回落到 CSS 渐变） -->
    <LoginBg3D />
    <lang-switcher tone="dark" class="login-lang" />
    <canvas ref="netCanvas" class="net-bg" aria-hidden="true" />
    <div
      v-if="starTip"
      class="star-tip"
      :class="{ gold: starTip.gold, achievement: starTip.achieve }"
      :style="{ left: starTip.x + 'px', top: starTip.y + 'px' }"
      @click.stop
    >
      <div v-if="starTip.achieve" class="star-tip-banner">★ ACHIEVEMENT UNLOCKED ★</div>
      <div class="star-tip-head">
        <span class="star-tip-fmt">{{ starTip.fmt }}</span>
        <span class="star-tip-method">{{ starTip.method }}</span>
        <span class="star-tip-path">{{ starTip.path }}</span>
        <span class="star-tip-status" :class="{ err: !starTip.ok }">{{ starTip.status }}</span>
      </div>
      <pre class="star-tip-body" v-html="starTip.html" />
      <div class="star-tip-foot">{{ starTip.ms }}ms · mock hit</div>
    </div>
    <main class="login-card" role="form" :aria-label="t('auth.login.formAria')">
      <!-- 左：品牌区 -->
      <aside class="login-left">
        <div class="brand-block">
          <div class="brand-line">
            <img class="brand-logo" src="/logo.svg" :alt="t('auth.login.brandAlt')" />
            <div class="brand-title">
            <!-- 品牌名只在中文界面出现；英文界面用纯 SimMock 字样 -->
            <template v-if="isZh">易摹<br />SimMock</template>
            <template v-else>SimMock</template>
          </div>
          </div>
          <div class="terminal">
            <div class="terminal-header">
              <span class="td red"></span>
              <span class="td yellow"></span>
              <span class="td green"></span>
              <span class="terminal-title">{{ t('auth.login.terminalTitle') }}</span>
            </div>
            <div class="terminal-body">
              <span ref="typeTarget" class="type-target"><span class="cursor"></span></span>
              <div ref="interceptLog" class="intercept-log"></div>
            </div>
          </div>
        </div>
      </aside>

      <!-- 右：表单 -->
      <section class="login-right">
        <div class="form-header">
          <div class="form-title">{{ t('auth.login.welcome') }}</div>
          <div class="form-subtitle">{{ t('auth.login.subtitle') }}</div>
        </div>

        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          hide-required-asterisk
          :show-message="false"
          class="login-form"
          :class="{ shake: shaking }"
          @keyup.enter="onSubmit"
        >
          <el-form-item prop="username" class="input-group">
            <label class="input-label">{{ t('auth.login.account') }}</label>
            <el-input
              ref="usernameInput"
              v-model="form.username"
              :placeholder="t('auth.login.username')"
              autocomplete="username"
              :prefix-icon="User"
            />
          </el-form-item>

          <el-form-item prop="password" class="input-group">
            <label class="input-label">{{ t('auth.login.password') }}</label>
            <el-input
              v-model="form.password"
              type="password"
              show-password
              :placeholder="t('auth.login.password')"
              autocomplete="current-password"
              :prefix-icon="Lock"
            />
          </el-form-item>

          <div class="remember-row">
            <el-checkbox v-model="rememberMe">{{ t('auth.login.remember') }}</el-checkbox>
            <span class="forgot-link" @click="forgotPassword">{{ t('auth.login.forgot') }}</span>
          </div>

          <button type="button" class="login-btn" :class="{ success: loginOk }" :disabled="loading" @click="onSubmit">
            <span v-if="loading && !loginOk" class="btn-spinner" />{{ loginOk ? t('auth.login.success') : loading ? t('auth.login.submitting') : t('auth.login.submit') }}
          </button>
        </el-form>

        <div class="form-footer">
          {{ t('auth.login.footer') }}<span class="apply-link" @click="applyAccount">{{ t('auth.login.apply') }}</span>
        </div>
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
import { userFacingErrorText } from '@/utils/errorText'
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { type FormInstance, type FormRules } from 'element-plus'
import { User, Lock } from '@element-plus/icons-vue'

import LoginBg3D from '@/components/LoginBg3D.vue'
import LangSwitcher from '@/components/common/LangSwitcher.vue'
import { login } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { currentLocale } from '@/locales/index.ts'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const { t } = useI18n()
const isZh = computed(() => currentLocale.value === 'zh-CN')

const formRef = ref<FormInstance>()
const usernameInput = ref<{ focus: () => void } | null>(null)
const loading = ref(false)
// 记住我：只记用户名 + 持久化 token（REQ-036：永不存明文密码）。
// token 持久化由 authStore.setToken(remember) 负责；这里仅做用户名回填。
const CRED_KEY = 'simmock:cred'
const rememberMe = ref(true)
const shaking = ref(false)
const typeTarget = ref<HTMLElement | null>(null)
const interceptLog = ref<HTMLElement | null>(null)
const netCanvas = ref<HTMLCanvasElement | null>(null)
const loginOk = ref(false)

const form = reactive({ username: '', password: '' })
/* 校验文案随语言切换：computed 让 el-form 拿到新的 rules 对象 */
const rules = computed<FormRules>(() => ({
  username: [{ required: true, message: t('auth.login.usernameRequired'), trigger: 'blur' }],
  password: [{ required: true, message: t('auth.login.passwordRequired'), trigger: 'blur' }],
}))

let netReducedMq: MediaQueryList | null = null
function onNetReducedChange() {
  if (netReducedMq?.matches) stopNetBg()
  else startNetBg()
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
  scheduleType(400)
  // 启动背景星尘粒子
  startNetBg()
  // 系统「减弱动态效果」运行中切换时，2D 星尘与底层 3D 场景一起停/启
  netReducedMq = window.matchMedia('(prefers-reduced-motion: reduce)')
  netReducedMq.addEventListener('change', onNetReducedChange)
  // 被跳回登录页且带了 reason=expired（token 过期 / 被挤下线）：
  // 终端回填一条中性提示。延一拍出手，免得和开场动画抢首屏；
  // 文案不透露"别处登录"——后端同样只给中性 401。
  if (route.query.reason === 'expired') {
    setTimeout(() => appendIntercept(401, t('auth.login.sessionExpired'), null), 600)
  }
})

onUnmounted(() => {
  window.clearTimeout(typeTimer)
  netReducedMq?.removeEventListener('change', onNetReducedChange)
  netReducedMq = null
  stopNetBg()
})

async function onSubmit() {
  if (!formRef.value) return
  // 前端校验失败也回填终端（本地 CHECK，未发请求）：收集各字段 message 并去重
  const valid = await formRef.value
    .validate()
    .then(() => true)
    .catch((fields) => {
      const msgs = Object.values(
        (fields ?? {}) as Record<string, Array<{ message?: string }>>,
      )
        .flat()
        .map((f) => f?.message)
        .filter((m): m is string => !!m)
      appendIntercept('VALID', [...new Set(msgs)].join('；') || t('auth.login.formInvalid'), null, {
        kind: 'info',
        method: 'CHECK',
        path: '/login/form',
      })
      return false
    })
  if (!valid) return

  loginOk.value = false
  loading.value = true
  const t0 = Date.now()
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
    // 成功：按钮变绿 + 终端回填这次登录（唯一反馈通道），随即跳转
    loginOk.value = true
    appendIntercept(200, t('auth.login.loginSuccess'), Date.now() - t0, { kind: 'ok' })
    const redirect = (route.query.redirect as string) || '/projects'
    router.replace(redirect)
  } catch (err: any) {
    const data = err?.response?.data
    const detail = data?.detail
    // 422 detail 是数组（含 input 回显的 password_cipher，绝不能直接渲染）：
    // 只取第一条的人话 msg，去掉 pydantic 的 "Value error, " 前缀
    // 先走全局链（message_key → message → detail → 传输层 → 兜底），
    // 再叠登录页特有的两步：公钥轮换判定、以及**绝不再回退 err.message**
    // （那是 axios 英文引擎原文，会出现在左侧终端里）。
    let msg: string = userFacingErrorText(err) || data?.message || ''
    if (!msg) {
      if (typeof detail === 'string') msg = detail
      else if (Array.isArray(detail)) msg = detail[0]?.msg ?? ''
    }
    msg = msg.replace(/^Value error, /, '')
    // 公钥轮换的兜底（正常走 withFreshPubkey 自动重试，用户基本看不到）
    if (msg.includes('key_id')) msg = t('auth.login.timeout')
    if (!msg) msg = t('auth.login.failed')
    // 失败：输入区轻微抖动，
    // 左侧终端回填这次拦截的真实信息（唯一的文字反馈通道，不回显任何凭证）
    triggerShake()
    appendIntercept(err?.response?.status ?? 'ERR', msg, Date.now() - t0)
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
// 文案随语言切换重建（品牌名与 slogan 是目录里的两条）；切换时清空重播。
function buildCodeSegments(): Array<{ text: string; cls?: string }> {
  return [
    { text: '{' },
    { text: '\n  "code": ', cls: 'key' },
    { text: '200', cls: 'number' },
    { text: ',' },
    { text: '\n  "name": ', cls: 'key' },
    { text: `"${t('auth.login.terminalBrand')}"`, cls: 'string' },
    { text: ',' },
    { text: '\n  "title": ', cls: 'key' },
    { text: `"${t('auth.login.terminalSlogan')}"`, cls: 'string' },
    { text: ',' },
    { text: '\n  "status": ', cls: 'key' },
    { text: '"ready"', cls: 'string' },
    { text: ',' },
    { text: '\n  "mock": ', cls: 'key' },
    { text: 'true', cls: 'boolean' },
    { text: '\n}' },
  ]
}
let CODE_SEGMENTS = buildCodeSegments()
let segIndex = 0
let charPos = 0
/* 单链式 setTimeout：切换语言要重启打字机，旧链必须被取消，否则两链并发出重复字符 */
let typeTimer = 0
function scheduleType(delay: number) {
  window.clearTimeout(typeTimer)
  typeTimer = window.setTimeout(typeNext, delay)
}
function typeNext() {
  const target = typeTarget.value
  if (!target) return
  // 全部输出完 → 短暂停留后清空重播；一旦回填过拦截信息就停在现场
  if (segIndex >= CODE_SEGMENTS.length) {
    if (interceptMode) return
    window.clearTimeout(typeTimer)
    typeTimer = window.setTimeout(() => {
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
    scheduleType(32 + Math.random() * 50)
  } else {
    segIndex++
    charPos = 0
    scheduleType(90)
  }
}

// ===== 背景：星尘粒子（DeepSeek / Moonshot 式深色粒子场）=====
// 呼吸辉光打底 + 细密星尘漂移；鼠标靠近时星尘被点亮推开，带整体视差与辉光跟随。
// 星星可点：悬停放大 + pointer，点击后在鼠标旁弹出一段 fake mock 返回（starTip）。
// 同一颗星星点开永远是同一份内容（种子 = 星星序号，刷新页面才重排）。
interface Star { id: number; x: number; y: number; r: number; depth: number; vx: number; vy: number; ox: number; oy: number; tw: number; kind: 'normal' | 'runner'; taps: number; test?: boolean; mock?: StarHit }
interface StarHit { fmt: 'JSON' | 'XML' | 'TEXT' | 'CSV' | 'GQL' | 'SSE' | 'CHASE'; gold?: boolean; achieve?: boolean; method: string; path: string; status: number; ok: boolean; ms: number; html: string; x: number; y: number }
const starTip = ref<StarHit | null>(null)
let starTipTimer = 0
// 点击卡片空白处（非登录卡）才允许命中星星，避免弹层遮挡表单
function starClickable(e: MouseEvent) {
  return (e.target as HTMLElement).closest('.login-card, .star-tip') == null
}
// fake 数据生成器：mulberry32 种子随机，与业务数据无关；
// 同一颗星星（同一 id）永远生成同一份内容，刷新页面重排星星后才变。
function mulberry32(seed: number) {
  let a = seed >>> 0
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
const FAKE_METHODS = ['GET', 'POST', 'PUT', 'DELETE']
const FAKE_PATHS = ['/api/v1/orders', '/api/v1/users', '/api/v1/payments', '/api/v1/notify', '/api/v2/search', '/api/v1/files', '/api/v2/reports', '/api/v1/tokens']
const FAKE_WORDS = ['nova', 'pixel', 'atlas', 'comet', 'drift', 'ember', 'flux', 'halo', 'ion', 'jolt', 'kelp', 'lumen', 'moss', 'nebula', 'onyx', 'prism', 'quartz', 'ridge', 'solar', 'tide']
const FAKE_FIRST = ['Ada', 'Bob', 'Cid', 'Dot', 'Eli', 'Fay', 'Gus', 'Hal', 'Ivy', 'Jay']
const FAKE_CC = ['USD', 'EUR', 'CNY', 'JPY']
const FAKE_LANG = ['en', 'zh', 'ja', 'de']
function fakeMockFor(star: Star): Omit<StarHit, 'x' | 'y'> {
  const starId = star.id
  const rnd = mulberry32(starId * 2654435761)
  const pick = <T>(arr: readonly T[]): T => arr[(rnd() * arr.length) | 0]
  const word = () => pick(FAKE_WORDS)
  const num = (min: number, max: number) => min + ((rnd() * (max - min)) | 0)
  // K/V 着色小工具，减少模板里的重复拼接
  const K = (k: string) => `<span class="sj-k">"${k}"</span>`
  const V = (v: string) => `<span class="sj-v">"${v}"</span>`
  const N = (v: string | number) => `<span class="sj-n">${v}</span>`
  const B = (v: boolean) => `<span class="sj-b">${v}</span>`
  const T = (v: string) => `<span class="sj-t">${v}</span>`
  const C = (v: string) => `<span class="sj-c">${v}</span>`
  const ms = 5 + ((rnd() * 180) | 0)
  const reqId = `${word()}-${num(1000, 9999)}`
  // ===== 彩蛋分支（会跑的星，同星恒定）=====
  if (star.kind === 'runner') {
    const left = 3 - Math.min(star.taps, 3)
    if (left > 0) {
      return {
        fmt: 'CHASE', method: 'GET', path: '/api/v1/chase', status: 202, ok: true, ms,
        html: `${C(t('auth.login.starEscaped'))}\n${K('caught')}: ${N(`${star.taps}/3`)},\n${K('hint')}: ${V(left === 1 ? t('auth.login.starAlmost') : t('auth.login.starRemaining', { n: left }))}`,
      }
    }
    return {
      fmt: 'CHASE', gold: true, achieve: true, method: 'GET', path: '/api/v1/chase', status: 200, ok: true, ms,
      html: `${C(t('auth.login.starCaught'))}\n{\n  ${K('title')}: ${V(t('auth.login.starTitle'))},\n  ${K('caught_at')}: ${V('2026-09-06')},\n  ${K('req_id')}: ${V(reqId)}\n}`,
    }
  }
  // 模板按星星 id 均匀分布：10 种接口形态各不相同
  const tpl = starId % 10
  const method = pick(FAKE_METHODS)
  let fmt: StarHit['fmt']
  let path: string
  let status = 200
  let ok = true
  let html: string
  switch (tpl) {
    case 0: { // REST 嵌套对象：订单 + buyer + items
      fmt = 'JSON'
      path = `/api/v1/orders/${word()}/${num(1000, 9999)}`
      const price = (num(100, 9999) / 100).toFixed(2)
      html = `{\n  ${K('id')}: ${V(`${word()}-${num(1000, 9999)}`)},\n  ${K('buyer')}: {\n    ${K('name')}: ${V(`${pick(FAKE_FIRST)} ${word()}`)},\n    ${K('vip')}: ${B(rnd() < 0.4)},\n    ${K('addr')}: ${V(`${word()} st. ${num(1, 200)}`)}\n  },\n  ${K('items')}: [${N(num(1, 9))}],\n  ${K('total')}: ${N(price)},\n  ${K('currency')}: ${V(pick(FAKE_CC))}\n}`
      break
    }
    case 1: { // 分页列表
      fmt = 'JSON'
      path = `/api/v2/search?q=${word()}&page=${num(1, 9)}`
      const ids = [num(100, 999), num(100, 999), num(100, 999)].join(', ')
      html = `{\n  ${K('page')}: ${N(num(1, 9))},\n  ${K('per_page')}: ${N(20)},\n  ${K('total')}: ${N(num(200, 4000))},\n  ${K('ids')}: [${N(ids)}],\n  ${K('took_ms')}: ${N(ms)}\n}`
      break
    }
    case 2: { // GraphQL
      fmt = 'GQL'
      path = '/graphql'
      html = `${C('# query Get' + word())}\n${T('query')} { ${word()}(${K('id')}: ${N(num(1, 99))}) {\n  ${K('edges')}: [${N(num(2, 12))}],\n  ${K('cursor')}: ${V(`cur_${word()}`)}\n} }`
      break
    }
    case 3: { // Webhook 投递
      fmt = 'JSON'
      path = `/api/v1/notify/${word()}`
      html = `{\n  ${K('event')}: ${V(`${word()}.delivered`)},\n  ${K('attempt')}: ${N(num(1, 3))},\n  ${K('retry_in')}: ${N(num(5, 300))},\n  ${K('payload_sha')}: ${V(`sha256:${word()}${num(100, 999)}`)}\n}`
      break
    }
    case 4: { // SSE 事件流
      fmt = 'SSE'
      path = `/api/v1/stream/${word()}`
      html = `${C('event: tick')}\n${K('id')}: ${N(num(1000, 9999))}\n${K('data')}: ${V(`{"load":0.${num(10, 99)}}`)}\n\n${C('event: done')}\n${K('retry')}: ${N(num(1000, 5000))}`
      break
    }
    case 5: { // JWT 鉴权
      fmt = 'JSON'
      path = '/api/v1/tokens/verify'
      const b64 = (s: string) => btoa(s).replace(/=+$/, '').slice(0, 18)
      html = `{\n  ${K('sub')}: ${V(`${pick(FAKE_FIRST).toLowerCase()}_${word()}`)},\n  ${K('scope')}: ${V(`${word()}:read ${word()}:write`)},\n  ${K('exp_in')}: ${N(num(60, 3600))},\n  ${K('fp')}: ${V(b64(word() + reqId))}\n}`
      break
    }
    case 6: { // Prometheus 指标
      fmt = 'TEXT'
      path = '/metrics'
      html = `${C('# HELP mock_hits_total')}\n${K('mock_hits_total')}{app=${V(word())}} ${N(num(1000, 99999))}\n${K('mock_lat_p99')} ${N((num(5, 90) / 10).toFixed(1))}\n${C('# up 1')}`
      break
    }
    case 7: { // 带 trace 的错误
      fmt = 'JSON'
      path = `/api/v1/payments/${word()}`
      status = pick([400, 401, 404, 422, 500])
      ok = false
      const msg = pick(['invalid signature', 'token expired', 'resource not found', 'rate limited, retry later', 'schema mismatch at $.items[2]'])
      html = `{\n  ${K('code')}: ${N(status)},\n  ${K('error')}: ${V(msg)},\n  ${K('trace')}: ${V(`tr-${word()}-${num(100, 999)}`)},\n  ${K('req_id')}: ${V(reqId)}\n}`
      break
    }
    case 8: { // CSV 导出
      fmt = 'CSV'
      path = `/api/v2/reports/${word()}.csv`
      html = `${C('id,name,score,lang')}\n${num(100, 999)},${word()},${num(10, 100)},${pick(FAKE_LANG)}\n${num(100, 999)},${word()},${num(10, 100)},${pick(FAKE_LANG)}\n${num(100, 999)},${word()},${num(10, 100)},${pick(FAKE_LANG)}`
      break
    }
    default: { // XML + 日志行
      fmt = 'XML'
      path = `/api/v1/files/${word()}.xml`
      html = `${T('&lt;resp')} ${K('code')}=${V(`"${status}"`)}${T('&gt;')}\n  ${T('&lt;id&gt;')}${word()}-${num(100, 999)}${T('&lt;/id&gt;')}\n  ${T('&lt;at&gt;')}2026-09-06T${String(num(0, 23)).padStart(2, '0')}:${String(num(0, 59)).padStart(2, '0')}:00Z${T('&lt;/at&gt;')}\n${T('&lt;/resp&gt;')}`
      break
    }
  }
  return { fmt, method, path, status, ok, ms, html }
}
function showStarTip(star: Star, sx: number, sy: number) {
  // 同星同内容：第一次点开生成并缓存，后续直接复用（仅重算弹窗位置）；
  // runner 例外：追逐进度（taps）每次点都变，需失效缓存重算
  if (star.kind === 'runner') star.mock = undefined
  if (!star.mock) {
    star.mock = { ...fakeMockFor(star), x: 0, y: 0 }
  }
  const pad = 16
  const w = star.mock?.achieve ? 340 : 300
  const h = 260
  starTip.value = {
    ...star.mock,
    x: Math.min(Math.max(sx + 18, pad), window.innerWidth - w - pad),
    y: Math.min(Math.max(sy - h - 14, pad), window.innerHeight - h - pad),
  }
  window.clearTimeout(starTipTimer)
  starTipTimer = window.setTimeout(() => {
    starTip.value = null
  }, star.mock?.achieve ? 8000 : 4000)
}
function onBgClick(e: MouseEvent) {
  if (!starClickable(e)) return
  // 命中最近的星星（24px 内），否则收起弹层
  let best: Star | null = null
  let bestD2 = 24 * 24
  const w = window.innerWidth
  const h = window.innerHeight
  const px = netMouse.inside ? (netMouse.gx - w / 2) * 0.035 : 0
  const py = netMouse.inside ? (netMouse.gy - h / 2) * 0.035 : 0
  netStars.forEach((s) => {
    const dx = s.x + px * s.depth + s.ox - e.clientX
    const dy = s.y + py * s.depth + s.oy - e.clientY
    const d2 = dx * dx + dy * dy
    if (d2 < bestD2) {
      bestD2 = d2
      best = s
    }
  })
  if (best) {
    const hit = best as Star
    // runner 被点中一次记一次，三次后束手就擒
    if (hit.kind === 'runner') hit.taps += 1
    const rippleCol = hit.kind === 'runner' ? '#34D399' : '#C7D2FE'
    netRipples.push({ x: e.clientX, y: e.clientY, r: 4, max: 44, col: rippleCol })
    showStarTip(hit, e.clientX, e.clientY)
  } else {
    starTip.value = null
  }
}
let netRaf = 0
let netStars: Star[] = []
let netRipples: Array<{ x: number; y: number; r: number; max: number; col: string }> = []
let netLast = 0
let netT = 0
let netHover: Star | null = null
let netHoverT = 0
// runner 逃跑冷静期：瞬移后 0.6s 内不再跑，防止一帧内反复横跳
let netFleeT = 0
const netMouse = { x: -9999, y: -9999, gx: -9999, gy: -9999, inside: false }
function seedStars() {
  const w = window.innerWidth
  const h = window.innerHeight
  const n = Math.max(120, Math.min(260, Math.round((w * h) / 5500)))
  netStars = Array.from({ length: n }, (_, i) => {
    // 彩蛋种类由 id 决定：会跑的星约 2%，同星恒定
    const roll = (i * 2654435761) % 100
    const kind = roll < 2 ? 'runner' : 'normal'
    return {
      id: i,
      kind,
      taps: 0,
      x: Math.random() * w,
      y: Math.random() * h,
      r: 0.8 + Math.random() * 1.6,
      depth: 0.3 + Math.random() * 0.7,
      vx: (Math.random() - 0.5) * 9,
      vy: (Math.random() - 0.5) * 9,
      ox: 0,
      oy: 0,
      tw: 0.5 + Math.random(),
    }
  })
  // 测试钩子：?redstar=1 时在右侧空白处放一颗大红色 runner，不跑，点 3 次看成就
  if (new URLSearchParams(window.location.search).has('redstar')) {
    netStars.push({
      id: 99991, kind: 'runner', taps: 0, test: true,
      x: w * 0.5, y: 56, r: 7, depth: 0, vx: 0, vy: 0, ox: 0, oy: 0, tw: 1,
    })
  }
}
function startNetBg() {
  const cv = netCanvas.value
  if (!cv || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  const ctx = cv.getContext('2d')
  if (!ctx) return
  const fit = () => {
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    cv.width = window.innerWidth * dpr
    cv.height = window.innerHeight * dpr
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    seedStars()
  }
  const onMove = (e: MouseEvent) => {
    netMouse.x = e.clientX
    netMouse.y = e.clientY
    netMouse.inside = true
    // 悬停命中节流计算（约 8/帧）：渲染循环只读 netHover，避免每帧全量扫描
    const now = performance.now()
    if (now - netHoverT < 120) return
    netHoverT = now
    netHover = null
    const overCard = (e.target as HTMLElement | null)?.closest?.('.login-card, .star-tip') != null
    if (overCard) return
    const w = window.innerWidth
    const h = window.innerHeight
    const px = (netMouse.gx - w / 2) * 0.035
    const py = (netMouse.gy - h / 2) * 0.035
    const H2 = 18 * 18
    for (const s of netStars) {
      const dx = s.x + px * s.depth + s.ox - e.clientX
      const dy = s.y + py * s.depth + s.oy - e.clientY
      if (dx * dx + dy * dy < H2) {
        netHover = s
        break
      }
    }
    // runner 逃跑：鼠标靠近 70px 内，往反方向瞬移（冷静 0.6s，瞬移后清悬停）
    if (now - netFleeT > 600) {
      const F2 = 70 * 70
      for (const s of netStars) {
        if (s.kind !== 'runner' || s.test) continue
        const dx = s.x + px * s.depth + s.ox - e.clientX
        const dy = s.y + py * s.depth + s.oy - e.clientY
        if (dx * dx + dy * dy < F2) {
          const w = window.innerWidth
          const h = window.innerHeight
          const ang = Math.atan2(dy, dx) + (Math.random() - 0.5) * 1.2
          const dist = 140 + Math.random() * 160
          s.x = Math.min(Math.max(s.x + Math.cos(ang) * dist, 20), w - 20)
          s.y = Math.min(Math.max(s.y + Math.sin(ang) * dist, 20), h - 20)
          s.ox = 0
          s.oy = 0
          s.mock = undefined
          netFleeT = now
          if (netHover === s) netHover = null
          break
        }
      }
    }
  }
  const onLeave = () => {
    netMouse.inside = false
  }
  fit()
  window.addEventListener('resize', fit)
  window.addEventListener('mousemove', onMove)
  document.documentElement.addEventListener('mouseleave', onLeave)
  netLast = performance.now()
  netT = 0
  const frame = (ts: number) => {
    netRaf = requestAnimationFrame(frame)
    const dt = Math.min(ts - netLast, 50)
    netLast = ts
    netT += dt
    const w = window.innerWidth
    const h = window.innerHeight
    ctx.clearRect(0, 0, w, h)
    const k = 0.12
    netMouse.gx += (netMouse.x - netMouse.gx) * k
    netMouse.gy += (netMouse.y - netMouse.gy) * k
    // 鼠标辉光（平滑跟随）。大面积的呼吸辉光已交给底层 3D 场景，
    // 这一层只保留指针反馈，避免两层光晕叠加发灰。
    const orb = (x: number, y: number, r: number, col: string, a: number) => {
      const g = ctx.createRadialGradient(x, y, 0, x, y, r)
      g.addColorStop(0, col)
      g.addColorStop(1, 'transparent')
      ctx.globalAlpha = a
      ctx.fillStyle = g
      ctx.beginPath()
      ctx.arc(x, y, r, 0, 7)
      ctx.fill()
      ctx.globalAlpha = 1
    }
    if (netMouse.inside) {
      orb(netMouse.gx, netMouse.gy, 260, '#818CF8', 0.16)
    }
    // 星尘：漂移 + 视差 + 靠近鼠标被点亮推开；悬停态读 netHover 缓存
    const R = 170
    const px = netMouse.inside ? (netMouse.gx - w / 2) * 0.035 : 0
    const py = netMouse.inside ? (netMouse.gy - h / 2) * 0.035 : 0
    netStars.forEach((s) => {
      s.x += (s.vx * dt) / 1000
      s.y += (s.vy * dt) / 1000
      if (s.x < -10) s.x = w + 10
      else if (s.x > w + 10) s.x = -10
      if (s.y < -10) s.y = h + 10
      else if (s.y > h + 10) s.y = -10
      const rx = s.x + px * s.depth + s.ox
      const ry = s.y + py * s.depth + s.oy
      let a = 0.42
      if (netMouse.inside) {
        const dx = rx - netMouse.gx
        const dy = ry - netMouse.gy
        const d = Math.hypot(dx, dy)
        if (d < R && d > 0.01) {
          const f = 1 - d / R
          const push = 0.08
          s.ox += ((dx / d) * f * 26 - s.ox) * push
          s.oy += ((dy / d) * f * 26 - s.oy) * push
          a = 0.42 + f * 0.58
        } else {
          s.ox *= 0.94
          s.oy *= 0.94
        }
      } else {
        s.ox *= 0.94
        s.oy *= 0.94
      }
      a *= 0.75 + 0.25 * Math.sin(netT * 0.001 * s.tw + s.x)
      // 悬停反馈：读 mousemove 节流缓存的 netHover，本循环内零查询
      let rr = s.r
      if (netHover === s && cv) {
        rr = s.r * 1.8
        a = Math.min(1, a + 0.35)
        cv.style.cursor = 'pointer'
      } else if (cv && cv.style.cursor === 'pointer' && netHover == null) {
        cv.style.cursor = ''
      }
      ctx.globalAlpha = Math.max(0, Math.min(1, a))
      // runner 被悬停时画绿色暗示"可抓"；测试星画大红
      if (s.test) {
        ctx.save()
        ctx.shadowColor = '#EF4444'
        ctx.shadowBlur = 14
      }
      ctx.fillStyle = s.test ? '#EF4444' : netHover === s && s.kind === 'runner' ? '#6EE7B7' : '#C7D2FE'
      ctx.beginPath()
      ctx.arc(rx, ry, rr, 0, 7)
      ctx.fill()
      if (s.test) ctx.restore()
    })
    ctx.globalAlpha = 1
    // 点击波纹
    netRipples = netRipples.filter((rp) => {
      rp.r += dt * 0.05
      if (rp.r >= rp.max) return false
      ctx.globalAlpha = Math.max(0, 1 - rp.r / rp.max) * 0.7
      ctx.strokeStyle = rp.col
      ctx.lineWidth = 1.5
      ctx.beginPath()
      ctx.arc(rp.x, rp.y, rp.r, 0, 7)
      ctx.stroke()
      ctx.globalAlpha = 1
      return true
    })
  }
  netRaf = requestAnimationFrame(frame)
  ;(startNetBg as unknown as { cleanup?: () => void }).cleanup = () => {
    window.removeEventListener('resize', fit)
    window.removeEventListener('mousemove', onMove)
    document.documentElement.removeEventListener('mouseleave', onLeave)
  }
}
function stopNetBg() {
  cancelAnimationFrame(netRaf)
  ;(startNetBg as unknown as { cleanup?: () => void }).cleanup?.()
  netStars = []
  netRipples = []
  netHover = null
  netMouse.inside = false
  window.clearTimeout(starTipTimer)
}

// ===== 左侧终端：登录失败回填拦截信息 =====
// 一旦回填，打字机停止清空重播，终端停在"介绍 JSON + 拦截日志"的现场
let interceptMode = false
function escHtml(s: string) {
  return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string))
}
function appendIntercept(
  status: number | string,
  msg: string,
  ms: number | null,
  opts: { kind?: 'fail' | 'info' | 'ok'; method?: string; path?: string } = {},
) {
  interceptMode = true
  const box = interceptLog.value
  if (!box) return
  const { kind = 'fail', method = 'POST', path = '/api/auth/login' } = opts
  const time = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  const mark =
    kind === 'ok'
      ? `<span class="il-ok">✓ ${escHtml(String(status))}</span>`
      : kind === 'info'
        ? `<span class="il-info">ℹ ${escHtml(String(status))}</span>`
        : `<span class="il-fail">✕ ${escHtml(String(status))}</span>`
  const subLabel =
    kind === 'ok'
      ? t('auth.login.interceptResult')
      : kind === 'info'
        ? t('auth.login.interceptHint')
        : t('auth.login.interceptReason')
  const line = document.createElement('div')
  line.className = 'il-line'
  line.innerHTML =
    `<div class="il-head"><span class="il-time">${time}</span> ` +
    mark + ' ' +
    `<span class="il-method">${escHtml(method)}</span> <span class="il-path">${escHtml(path)}</span> ` +
    `<span class="il-ms">${ms == null ? 'local' : `${ms}ms`}</span></div>` +
    `<div class="il-sub">${subLabel}：${escHtml(msg)}</div>`
  box.appendChild(line)
  // 下方日志区独立滚动（无滚动条）：回填后自动沉底，保证最新一条可见
  box.scrollTop = box.scrollHeight
  while (box.children.length > 10) box.firstChild?.remove()
}

function forgotPassword() {
  appendIntercept(200, t('auth.login.forgotHint'), null, {
    kind: 'info', method: 'GET', path: '/api/users/reset-policy',
  })
}

function applyAccount() {
  appendIntercept(403, t('auth.login.registerClosed'), null, {
    kind: 'info', method: 'GET', path: '/api/auth/register',
  })
}

/* 语言切换：终端是逐字打出来的，不重启就会在英文界面里留着中文；
   星星的 fake 返回按生成时的语言缓存，也一并失效重算。 */
watch(currentLocale, () => {
  CODE_SEGMENTS = buildCodeSegments()
  interceptMode = false
  if (interceptLog.value) interceptLog.value.innerHTML = ''
  if (typeTarget.value) typeTarget.value.innerHTML = '<span class="cursor"></span>'
  segIndex = 0
  charPos = 0
  starTip.value = null
  netStars.forEach((star) => { star.mock = undefined })
  scheduleType(120)
})
</script>

<style scoped>
/* ⚠️ 这里必须是 height:100dvh + overflow-y:auto，不能是 height:100vh + overflow:hidden：
   2026-10-28 审计实测，旧写法在窄视口把 990px 高的卡片垂直居中后上下切死 ——
   768x900 卡片顶 -45px、390x844 登录按钮超出视口 5px、375x667 超出 94px、
   320x568 超出 143px，且 docScrollH==vh 无任何可滚动祖先（页面滚不动），
   375/320 下 elementFromPoint(按钮中心) 返回 null = 触屏点击落空。
   这违反 WCAG SC 1.4.10 Reflow 与 SC 2.1.1 Keyboard（手机用户打不开登录页）。

   ⚠️ 也不能用 min-height:100dvh：App.vue 把 html/body/#app 全钉成 height:100%，
   外层没有滚动能力，滚动必须由 .login-page 自己承担；而 min-height 的 flex 容器
   会被内容撑到内容高（768x900 实测 clientH=1022 > vh=900），overflow:auto
   在"容器和内容一样高"时无从可滚 —— 等于没修。必须用固定 height 锁住容器边界。

   ⚠️ align-items 用 flex-start 而非 center：flex 滚动容器里 center 有经典 bug ——
   内容超过容器时，居中会把头部推到负坐标（768x900 实测卡片 [-106,884]，
   顶部 106px 被切、要滚才看得见，而视觉上完全看不出"上面还有东西"）。
   flex-start 让内容从顶部堆起，超高时靠滚动兜底，两端都不会丢。

   ⚠️ 但 flex-start 一刀切会让**能放下的正常桌面**也失去垂直居中（用户反馈
   「为什么都不居中了」）。居中与不裁切是可以同时拿到的：flex-start 定住对齐
   容器，再给卡片 `margin: auto 0` —— 交叉轴 auto margin 在**有剩余空间时**居中，
   在**空间为负时按规范解析为 0**，于是超高自动退回顶端、靠滚动兜底。
   两条一起写才是完整语义：flex-start 是"溢出时的对齐"，auto margin 是"放得下时的居中"。
   （不用 `align-items: safe center`：它对 flex 交叉轴的支持面比 auto margin 窄，
   而这里是登录页，浏览器/内嵌 WebView 版本不可控。） */
.login-page {
  position: relative;
  box-sizing: border-box;
  height: 100vh;
  height: 100dvh; /* 移动端浏览器工具栏会伸缩，dvh 才是真实可视高 */
  overflow-y: auto;
  overflow-x: hidden;
  -webkit-overflow-scrolling: touch;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 32px 20px;
  background:
    radial-gradient(circle at 20% 30%, rgba(99, 102, 241, 0.15) 0%, transparent 50%),
    radial-gradient(circle at 80% 70%, rgba(139, 92, 246, 0.12) 0%, transparent 50%),
    linear-gradient(135deg, #0f172a 0%, #1e1b4b 60%, #312e81 100%);
}
/* 语言切换：钉在视口右上角，不随登录卡滚动；深色胶囊由组件 tone="dark" 提供 */
.login-lang {
  position: fixed;
  top: 16px;
  right: 16px;
  z-index: 20;
}
@media (max-width: 620px) {
  .login-lang {
    top: 10px;
    right: 10px;
  }
}
/* 星尘背景画布：铺满登录页，卡片之下 */
.net-bg {
  position: absolute;
  top: 0; right: 0; bottom: 0; left: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
/* 星星弹出的 mock JSON 卡片：跟随点击位置，终端风语法高亮 */
.star-tip {
  position: absolute;
  z-index: 2;
  width: 300px;
  background: rgba(8, 12, 30, 0.94);
  border: 1px solid rgba(129, 140, 248, 0.35);
  border-radius: 10px;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.5);
  padding: 10px 12px 8px;
  font-family: 'JetBrains Mono', 'Fira Code', ui-monospace, Menlo, monospace;
  animation: star-tip-in 0.22s ease;
  pointer-events: auto;
}
@keyframes star-tip-in {
  from { opacity: 0; transform: translateY(6px) scale(0.97); }
  to { opacity: 1; }
}
.star-tip-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  padding-bottom: 8px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}
.star-tip-fmt {
  font-size: 9px;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: #0b1026;
  background: #818cf8;
  border-radius: 4px;
  padding: 1px 5px;
}
.star-tip-method { color: #fbbf24; font-weight: 700; }
.star-tip-path {
  color: #a5b4fc;
  flex: 1;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.star-tip-status { color: #34d399; font-weight: 700; }
.star-tip-status.err { color: #f87171; }
.star-tip-body {
  margin: 8px 0 4px;
  font-size: 11.5px;
  line-height: 1.8;
  color: #e8ebf7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.star-tip-body :deep(.sj-k) { color: #818cf8; }
.star-tip-body :deep(.sj-v) { color: #86efac; }
.star-tip-body :deep(.sj-n) { color: #fca5a5; }
.star-tip-body :deep(.sj-b) { color: #c084fc; }
.star-tip-body :deep(.sj-t) { color: #7dd3fc; }
.star-tip-body :deep(.sj-c) { color: rgba(255, 255, 255, 0.45); }
.star-tip.gold {
  border-color: rgba(251, 191, 36, 0.65);
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.5), 0 0 32px rgba(251, 191, 36, 0.25);
}
.star-tip.gold .star-tip-fmt { background: #fbbf24; }
/* 成就弹层：更大 + 顶部金色横幅 + 8 秒停留（普通弹层 4 秒） */
.star-tip.achievement {
  width: 340px;
  border-width: 2px;
  animation: achieve-pop 0.45s cubic-bezier(0.2, 1.4, 0.4, 1);
}
@keyframes achieve-pop {
  from { opacity: 0; transform: scale(0.8); }
  to { opacity: 1; }
}
.star-tip-banner {
  margin: -10px -12px 8px;
  padding: 8px 12px;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.14em;
  text-align: center;
  color: #0b1026;
  background: linear-gradient(135deg, #fbbf24, #f59e0b);
  border-radius: 8px 8px 0 0;
}
.star-tip-foot {
  font-size: 10px;
  color: rgba(255, 255, 255, 0.4);
  text-align: right;
}
.login-card {
  position: relative;
  z-index: 1;
  /* 交叉轴 auto margin：放得下时垂直居中，放不下（空间为负）时解析为 0、
     回到 flex-start，不会被推成负坐标 —— 见 .login-page 注释。 */
  margin: auto 0;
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
  top: 0; right: 0; bottom: 0; left: 0;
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
  height: 300px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  font-family: 'JetBrains Mono', 'Fira Code', ui-monospace, Menlo, monospace;
  font-size: 13px;
  line-height: 1.8;
  color: #a5b4fc;
}
.type-target {
  display: block;
  flex: none;
  /* 上区固定高度：介绍 JSON 共 7 行（13px × 1.8 行高），打字过程中不再撑缩 */
  height: 12.8em;
  overflow: hidden;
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

/* 拦截日志（登录失败回填；动态 innerHTML 需 :deep 才能命中 scoped 样式） */
:deep(.intercept-log:empty) { display: none; }
:deep(.intercept-log) {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: none;
  -ms-overflow-style: none;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed rgba(255, 255, 255, 0.12);
  font-family: 'JetBrains Mono', 'Fira Code', ui-monospace, Menlo, monospace;
  font-size: 11px;
  line-height: 2;
}
:deep(.intercept-log::-webkit-scrollbar) { display: none; width: 0; }
:deep(.il-line) {
  animation: il-in 0.3s ease;
}
:deep(.il-head) {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
@keyframes il-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; }
}
:deep(.il-time) { color: rgba(255, 255, 255, 0.35); }
:deep(.il-fail) { color: #f87171; font-weight: 600; }
:deep(.il-ok) { color: #34d399; font-weight: 600; }
:deep(.il-info) { color: #7dd3fc; font-weight: 600; }
:deep(.il-method) { color: #fbbf24; font-weight: 600; }
:deep(.il-path) { color: #a5b4fc; }
:deep(.il-ms) { color: rgba(255, 255, 255, 0.45); }
:deep(.il-sub) {
  color: rgba(255, 255, 255, 0.75);
  overflow-wrap: anywhere;
  line-height: 1.7;
  margin: 1px 0 5px;
}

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
/* 登录成功：按钮变绿（与终端 ✓ 200 的薄荷绿呼应） */
.login-btn.success {
  background: linear-gradient(135deg, #065f46 0%, #059669 100%);
}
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
  color: var(--mp-color-text-secondary);
  text-align: center;
}

/* 窄屏：单栏。
   ⚠️ 这里除了换栏，还要管**高度**：旧版只有 grid-template-columns 那一行，
   卡片仍是 990px（.login-left 的 terminal + 品牌区撑开的固定内容高），
   在 ≤820px 的矮屏上照样被上下切死。
   关键实现细节（768x900 实测踩过一轮）：滚动必须由 **.login-page 自己**承担，
   不能在 .login-card 上设 max-height + overflow-y:auto —— .login-page 是
   min-height 的 flex 容器，子项会被 flex 拉伸到容器高，卡片自己的 max-height
   于是失效（实测 cardMaxH=868 但 card 仍 868 高且 pageH 被钉在 900，
   docScrollH==vh 页面滚不动，按钮落在卡片内部滚动区、页面级 elementFromPoint
   取不到 → 触屏点击落空）。所以这里只让页面可滚 + 卡片贴顶，高度全部交给内容。 */
@media (max-width: 820px) {
  .login-card { grid-template-columns: 1fr; width: 100%; min-height: auto; }
  .login-left { padding: 30px 26px; min-height: 190px; }
  .login-right { padding: 30px 26px; }
  .login-page { padding: 16px; background: #fff; align-items: flex-start; }
}

/* 更矮的屏（横屏手机 / 小窗口）：连品牌区也压掉，只留表单本体。
   断点按内容定：终端块 + 品牌标题在 620px 以下必然挤掉登录按钮。
   注意这条**不设 max-height**：卡片跟着页面一起滚，靠隐藏 .login-left
   把高度压到一屏内（实测隐藏后卡片 446px，390/375/320 三个视口全部一屏放得下）。 */
@media (max-height: 620px), (max-width: 480px) {
  .login-left { display: none; }
  /* ⚠️ 隐藏左栏必须同时把栅格收成 1 列，否则 `.login-card` 仍是
     `1fr 1fr` 的两列：表单落进第 1 列、第 2 列留一块纯白，卡片还是一个
     900px 的半空壳（2026-10-29 实测 900x400 / 844x390 就是这个形态 ——
     横屏手机与"窗口拖矮"都命中 max-height:620 而 max-width>820）。
     收成单列后按表单本身的舒适宽限一下（420px），大屏不再被 900px 撑开。 */
  .login-card { grid-template-columns: 1fr; width: min(420px, 100%); }
  .form-header { margin-bottom: 12px; }
}

/* 中间地带：820px 断点内的单栏卡片 + 视口高 620~960。
   实测 768x900 是唯一还需要滚动的组合（卡片 990px vs 可用 868px）——
   桌面窗口拖到这个尺寸时登录按钮要滚一下才看得见。这里把终端窗口收掉
   （它是品牌区里最高的一块，实测 ~220px），卡片降到一屏内。
   注意不能简单隐藏 .login-left：820~480px 之间左栏是唯一的品牌表达。 */
@media (min-width: 481px) and (max-width: 820px) and (max-height: 960px) {
  .login-left .terminal { display: none; }
  .login-left { min-height: auto; padding: 22px 26px; }
  .login-card { min-height: auto; }
}
</style>