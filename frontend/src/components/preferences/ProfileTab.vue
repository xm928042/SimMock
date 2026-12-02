<!--
  个人中心 → 个人资料（项目 C）。

  头像不直接喂 <img src="user.avatar_url">：该端点要 Bearer 头（全站无 cookie），
  必须 useAvatarUrl() 取 Blob → objectURL。上传成功/保存成功都重新 fetchUser，
  让 AppShell 顶栏、评论等处读到同一份最新用户。

  改密收在这里：按钮开弹窗（复用 PasswordChangeForm），不再单占一个 Tab。
  没有「重置」按钮——父级在切走 Tab 时卸载本组件，切回来草稿已从用户重建。
-->
<template>
  <el-card class="ss-card" shadow="never">
    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.profile.avatar') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.profile.avatarHint') }}</div>
      </div>
      <div class="ss-ctrl pf-avatar-ctrl">
        <span class="pf-avatar">
          <img v-if="avatarSrc" :src="avatarSrc" alt="" class="pf-avatar-img" />
          <span v-else class="pf-avatar-letter">{{ initial }}</span>
        </span>
        <el-button size="small" :loading="uploading" @click="fileRef?.click()" :icon="Picture">
          {{ t('preferences.profile.changeAvatar') }}
        </el-button>
        <input ref="fileRef" type="file" accept="image/png,image/jpeg" class="pf-file" @change="onPick" />
      </div>
    </div>

    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.profile.nick') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.profile.nickHint') }}</div>
      </div>
      <div class="ss-ctrl">
        <el-input v-model="draft.display_name" maxlength="100" class="pf-input" />
      </div>
    </div>

    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.profile.email') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.profile.emailHint') }}</div>
      </div>
      <div class="ss-ctrl">
        <el-input v-model="draft.email" maxlength="255" class="pf-input" />
      </div>
    </div>

    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.profile.username') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.profile.usernameHint') }}</div>
      </div>
      <div class="ss-ctrl">
        <el-input :model-value="auth.user?.username || ''" disabled class="pf-input" />
      </div>
    </div>

    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.profile.role') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.profile.roleHint') }}</div>
      </div>
      <div class="ss-ctrl">
        <el-tag size="small" :type="auth.user?.is_admin ? 'warning' : 'info'">
          {{ auth.user?.is_admin ? t('preferences.profile.roleAdmin') : t('preferences.profile.roleMember') }}
        </el-tag>
      </div>
    </div>

    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.profile.password') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.profile.passwordHint') }}</div>
      </div>
      <div class="ss-ctrl">
        <el-button size="small" @click="passwordOpen = true" :icon="Key">
          {{ t('preferences.profile.changePassword') }}
        </el-button>
      </div>
    </div>

    <div class="ss-actions">
      <el-button size="small" type="primary" :loading="saving" :disabled="!dirty" @click="onSave" :icon="Check">
        {{ t('preferences.profile.save') }}
      </el-button>
    </div>
  </el-card>

  <!-- append-to-body + destroy-on-close：每次打开都是干净表单，关闭即销毁。
       提交中锁死所有关闭路径：组件销毁后迟到的 saved 会关掉重新打开的弹窗。 -->
  <el-dialog
    v-model="passwordOpen"
    :title="t('preferences.profile.changePassword')"
    width="440px"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!pwdRef?.loading"
    :close-on-press-escape="!pwdRef?.loading"
    :show-close="!pwdRef?.loading"
  >
    <password-change-form ref="pwdRef" @saved="passwordOpen = false" />
    <template #footer>
      <el-button :disabled="pwdRef?.loading ?? false" @click="passwordOpen = false" :icon="Close">
        {{ t('common.action.cancel') }}
      </el-button>
      <el-button type="primary" :loading="pwdRef?.loading ?? false" @click="pwdRef?.submit()" :icon="Check">
        {{ t('common.action.save') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'

import { updateMyProfile, uploadMyAvatar } from '@/api/profile'
import PasswordChangeForm from '@/components/PasswordChangeForm.vue'
import { useAvatarUrl } from '@/composables/useAvatarUrl'
import { useAuthStore } from '@/stores/auth'
import { displayNameError, emailError } from '@/utils/profileRules'
import { Check, Close, Key, Picture } from '@/components/icons'

/** 与后端 MAX_AVATAR_BYTES 一致；前端预检只为省一次请求，服务端仍复判。 */
const MAX_AVATAR_BYTES = 2 * 1024 * 1024

const { t } = useI18n()
const auth = useAuthStore()
const { src: avatarSrc } = useAvatarUrl(() => auth.user?.avatar_url)

const draft = reactive({ display_name: '', email: '' })
const saving = ref(false)
const uploading = ref(false)
const fileRef = ref<HTMLInputElement | null>(null)
const passwordOpen = ref(false)
const pwdRef = ref<InstanceType<typeof PasswordChangeForm> | null>(null)

function syncFromUser() {
  draft.display_name = auth.user?.display_name || ''
  draft.email = auth.user?.email || ''
}
watch(() => [auth.user?.display_name, auth.user?.email], syncFromUser, { immediate: true })

const dirty = computed(() =>
  draft.display_name.trim() !== (auth.user?.display_name || '') ||
  draft.email.trim() !== (auth.user?.email || ''),
)
const initial = computed(() =>
  (auth.user?.display_name || auth.user?.username || 'U').slice(0, 1).toUpperCase(),
)

function warn(key: string) {
  ElMessage.warning(t(key))
}

async function onSave() {
  const nickErr = displayNameError(draft.display_name)
  if (nickErr) {
    warn(nickErr === 'empty' ? 'preferences.profile.nickEmpty' : 'preferences.profile.nickTooLong')
    return
  }
  const mailErr = emailError(draft.email)
  if (mailErr) {
    warn('preferences.profile.emailInvalid')
    return
  }
  saving.value = true
  try {
    await updateMyProfile({
      display_name: draft.display_name.trim(),
      email: draft.email.trim() || null,
    })
    ElMessage.success(t('preferences.profile.saved'))
    await auth.fetchUser()
  } catch {
    // 拦截器已提示
  } finally {
    saving.value = false
  }
}

async function onPick(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = '' // 允许连续选择同一文件
  if (!file) return
  if (!['image/png', 'image/jpeg'].includes(file.type)) {
    warn('preferences.profile.avatarType')
    return
  }
  if (file.size > MAX_AVATAR_BYTES) {
    warn('preferences.profile.avatarSize')
    return
  }
  uploading.value = true
  try {
    await uploadMyAvatar(file)
    ElMessage.success(t('preferences.profile.avatarUpdated'))
    await auth.fetchUser()
  } catch {
    // 拦截器已提示
  } finally {
    uploading.value = false
  }
}
</script>

<style scoped>
/* 设置页行样式（系统设置同款）：.ss-row* 在 SystemSettingsView 里是 scoped 的，
   跨组件不生效，这里保留一份同样数值的本地副本。 */
.ss-card {
  margin-bottom: 0;
  border: 0;
  background: transparent;
  box-shadow: none;
  border-radius: 0;
}
.ss-card :deep(.el-card__body) { padding: 0; }
.ss-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 8px 0;
}
.ss-row-main { flex: 1; min-width: 0; }
.ss-row + .ss-row { border-top: 1px solid var(--mp-color-border-light); }
.ss-row-label { display: flex; align-items: center; gap: 8px; }
.ss-row-desc { display: block; font-size: 12px; color: var(--el-text-color-secondary); line-height: 1.6; }
@container pc-page (max-width: 760px) {
  .ss-row { flex-direction: column; align-items: stretch; }
  .ss-ctrl { width: 100%; }
}
.pf-file { display: none; }
.pf-avatar-ctrl { display: flex; align-items: center; gap: 10px; }
.pf-avatar {
  width: 64px; height: 64px; flex: none;
  border-radius: 50%; overflow: hidden;
  background: var(--mp-color-primary-soft);
  color: var(--mp-color-primary);
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 24px; font-weight: 600;
}
.pf-avatar-img { width: 100%; height: 100%; object-fit: cover; }
.pf-input { width: 300px; }
@container pc-page (max-width: 760px) {
  .pf-input { width: 100%; }
}
</style>
