<!--
  登录页 - 双栏布局：左品牌、右表单。窄屏自动单栏。
  登录成功后将 token 写入 store 并跳转 redirect 或 /projects。
-->
<template>
  <div class="login-page">
    <aside class="login-brand">
      <div class="brand-inner">
        <div class="brand-mark">
          <el-icon class="brand-mark-icon"><magic-stick /></el-icon>
          <span class="brand-mark-text">MockPlant</span>
        </div>
        <h2 class="brand-tagline">为测试工程师量身打造的企业级 Mock 平台</h2>
        <p class="brand-desc">
          可视化维护接口契约、模板渲染、命中规则与调用日志，<br />
          让上下游联调和回归测试不再被「等真接口」卡住。
        </p>
        <ul class="brand-points">
          <li>
            <el-icon><document /></el-icon>
            <div>
              <strong>动态模板</strong>
              <span>Jinja2 + JSON 指令，支持嵌套循环 / 条件 / 随机</span>
            </div>
          </li>
          <li>
            <el-icon><aim /></el-icon>
            <div>
              <strong>精准命中</strong>
              <span>多 example 按 header / query 路由，并可一键测试是否命中</span>
            </div>
          </li>
          <li>
            <el-icon><data-line /></el-icon>
            <div>
              <strong>调用日志</strong>
              <span>完整记录请求 / 响应 body、耗时、命中接口与 example</span>
            </div>
          </li>
        </ul>
        <p class="brand-footer">v0.1 · 内测版</p>
      </div>
    </aside>

    <main class="login-form-wrap">
      <div class="login-form">
        <header class="form-head">
          <h1>账号登录</h1>
          <p>请使用管理员发放的账号登录</p>
        </header>

        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          size="large"
          @keyup.enter="onSubmit"
        >
          <el-form-item label="用户名" prop="username">
            <el-input
              v-model="form.username"
              placeholder="请输入用户名"
              autocomplete="username"
              :prefix-icon="User"
            />
          </el-form-item>

          <el-form-item label="密码" prop="password">
            <el-input
              v-model="form.password"
              type="password"
              show-password
              placeholder="请输入密码"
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
            登 录
          </el-button>
        </el-form>

        <p class="form-tip">忘记密码请联系平台管理员重置</p>
      </div>
    </main>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import {
  Aim,
  DataLine,
  Document,
  Lock,
  MagicStick,
  User,
} from '@element-plus/icons-vue'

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
 * 登录页样式
 * - 双栏：左侧深蓝品牌带产品价值要点（无装饰圆球 / orbs），
 *   右侧白色表单区，整页占满视口
 * - 不使用 card-in-card：表单直接落在右侧大白板上
 * - 窄屏 (<880px) 自动单栏，品牌区收起为顶部窄条
 */
.login-page {
  min-height: 100vh;
  display: grid;
  grid-template-columns: minmax(360px, 5fr) minmax(420px, 4fr);
  background: #f6f7fb;
  color: #1f2937;
}

/* ---------- 左：品牌区 ---------- */
.login-brand {
  position: relative;
  background:
    radial-gradient(120% 80% at 20% 0%, rgba(255, 255, 255, 0.12) 0%, transparent 60%),
    linear-gradient(135deg, #1e3a8a 0%, #1d4ed8 50%, #1e40af 100%);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 48px 56px;
  overflow: hidden;
}
.brand-inner {
  width: 100%;
  max-width: 480px;
}
.brand-mark {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 22px;
  font-weight: 600;
  letter-spacing: 0.5px;
}
.brand-mark-icon {
  font-size: 26px;
  background: rgba(255, 255, 255, 0.16);
  border-radius: 6px;
  padding: 6px;
}
.brand-tagline {
  margin: 40px 0 16px;
  font-size: 28px;
  line-height: 1.35;
  font-weight: 600;
}
.brand-desc {
  margin: 0 0 32px;
  font-size: 14px;
  line-height: 1.7;
  color: rgba(255, 255, 255, 0.82);
}
.brand-points {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.brand-points li {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  font-size: 13.5px;
  line-height: 1.55;
}
.brand-points li > .el-icon {
  font-size: 18px;
  margin-top: 2px;
  color: rgba(255, 255, 255, 0.95);
  background: rgba(255, 255, 255, 0.12);
  border-radius: 6px;
  padding: 7px;
  flex: 0 0 auto;
}
.brand-points li strong {
  display: block;
  font-weight: 600;
  margin-bottom: 2px;
  color: #fff;
}
.brand-points li span {
  color: rgba(255, 255, 255, 0.78);
}
.brand-footer {
  margin-top: 48px;
  font-size: 12px;
  color: rgba(255, 255, 255, 0.55);
  letter-spacing: 0.5px;
}

/* ---------- 右：表单区 ---------- */
.login-form-wrap {
  background: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 48px 56px;
}
.login-form {
  width: 100%;
  max-width: 360px;
}
.form-head {
  margin-bottom: 32px;
}
.form-head h1 {
  margin: 0 0 6px;
  font-size: 26px;
  font-weight: 600;
  color: #111827;
}
.form-head p {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
}
.submit-btn {
  width: 100%;
  margin-top: 8px;
  height: 44px;
  font-size: 15px;
  letter-spacing: 4px;
}
.form-tip {
  margin: 16px 0 0;
  font-size: 12.5px;
  color: #9ca3af;
  text-align: center;
}

/* ---------- 窄屏（<880px）单栏，品牌区折叠成顶部窄条 ---------- */
@media (max-width: 880px) {
  .login-page {
    grid-template-columns: 1fr;
  }
  .login-brand {
    padding: 24px 24px 28px;
    align-items: flex-start;
  }
  .brand-tagline { display: none; }
  .brand-desc { display: none; }
  .brand-points { display: none; }
  .brand-footer { display: none; }
  .login-form-wrap {
    padding: 32px 24px 48px;
  }
}
</style>
