<!--
  改密表单。
  两处复用：AppShell 的（强制）改密 dialog、个人中心个人资料的「修改密码」弹窗。
  唯一实现放这里，避免两份 rules/提交逻辑漂移。
  契约：
  `submit()`：校验 → 调 PUT /users/me/password → 成功提示 → 清空 → emit('saved')
  `loading`：提交中，父级 footer 按钮直接绑
  失败不关窗（错误由 axios 拦截器提示，用户可重试）
-->
<template>
  <el-form
    ref="formRef"
    :model="form"
    :rules="rules"
    label-position="top"
    @keyup.enter="submit"
  >
    <el-form-item :label="t('shell.password.old')" prop="old_password">
      <el-input v-no-space v-model="form.old_password" type="password" show-password autocomplete="current-password" maxlength="128" />
    </el-form-item>
    <el-form-item :label="t('shell.password.new')" prop="new_password">
      <el-input v-no-space v-model="form.new_password" type="password" show-password autocomplete="new-password" maxlength="128" />
      <password-strength :value="form.new_password" />
    </el-form-item>
    <el-form-item :label="t('shell.password.confirm')" prop="confirm_password">
      <el-input v-no-space v-model="form.confirm_password" type="password" show-password autocomplete="new-password" maxlength="128" />
    </el-form-item>
  </el-form>
</template>

<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'

import { changePassword } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import PasswordStrength from '@/components/PasswordStrength.vue'
import { validatePassword } from '@/utils/passwordRules'

const emit = defineEmits<{ (e: 'saved'): void }>()
const { t } = useI18n()
const authStore = useAuthStore()

const formRef = ref<FormInstance>()
const loading = ref(false)
let submitting = false
const form = reactive({ old_password: '', new_password: '', confirm_password: '' })

const rules = computed<FormRules>(() => ({
  old_password: [{ required: true, message: t('shell.password.oldRequired'), trigger: 'blur' }],
  new_password: [
    { required: true, message: t('shell.password.newRequired'), trigger: 'blur' },
    {
      // 复用集中策略：长度 8-128 + 大写 + 小写 + 数字
      validator: (_r, v: string, cb) => {
        const err = validatePassword(v)
        if (err) cb(new Error(err))
        else cb()
      },
      trigger: 'blur',
    },
  ],
  confirm_password: [
    { required: true, message: t('shell.password.confirmRequired'), trigger: 'blur' },
    {
      validator: (_r, v: string, cb) => {
        if (v !== form.new_password) cb(new Error(t('shell.password.mismatch')))
        else cb()
      },
      trigger: 'blur',
    },
  ],
}))

async function submit() {
  /* 连打 Enter 会绕过按钮的 :loading：第一次请求在途时第二次提交会让旧密码
     失效，或让两次结果互相覆盖。重入一律丢弃（含校验 await 期间的重入）。 */
  if (submitting) return
  const f = formRef.value
  if (!f) return
  submitting = true
  try {
    const valid = await f.validate().catch(() => false)
    if (!valid) return
    loading.value = true
    try {
      const res = await changePassword(form.old_password, form.new_password)
      if (res.data?.access_token) {
        authStore.replaceToken(res.data.access_token)
      }
      ElMessage.success(t('shell.password.updated'))
      form.old_password = ''
      form.new_password = ''
      form.confirm_password = ''
      emit('saved')
    } catch {
      // 拦截器统一弹错误；保持表单内容让用户重试
    } finally {
      loading.value = false
    }
  } finally {
    submitting = false
  }
}

defineExpose({ submit, loading })
</script>
