<!--
  个人中心 → 偏好设置（项目 C）。

  两张选择卡用「色板条」表达浅/深，不复制整套主题色。
  刻意不设空保存按钮：点击卡片就写 localStorage 并生效，再点一次保存是空操作。
-->
<template>
  <el-card class="ss-card" shadow="never">
    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.theme.label') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.theme.hint') }}</div>
      </div>
    </div>

    <div class="tp-cards" role="radiogroup" :aria-label="t('preferences.theme.label')">
      <button
        v-for="opt in options"
        :key="opt.value"
        type="button"
        class="tp-card"
        :class="{ 'is-selected': codeThemeStore.theme === opt.value }"
        role="radio"
        :aria-checked="codeThemeStore.theme === opt.value"
        @click="opt.apply()"
      >
        <span class="tp-card-hd">
          <span class="tp-card-title">{{ t(opt.label) }}</span>
          <span class="tp-check" aria-hidden="true">
            {{ codeThemeStore.theme === opt.value ? '✓' : '' }}
          </span>
        </span>
        <span class="tp-swatch" :class="opt.swatch" aria-hidden="true">
          <span class="tp-bar"></span>
          <span class="tp-bar tp-bar-w2"></span>
          <span class="tp-bar tp-bar-w3"></span>
        </span>
        <!-- 只有选中卡片才写「当前选中」；空态保留同高，切换时卡片不跳 -->
        <span class="tp-card-sub" aria-hidden="true">
          {{ codeThemeStore.theme === opt.value ? t('preferences.theme.selected') : '' }}
        </span>
      </button>
    </div>

    <div class="ss-row">
      <div class="ss-row-main">
        <div class="ss-row-label mp-item-name">{{ t('preferences.theme.language') }}</div>
        <div class="ss-row-desc mp-item-desc">{{ t('preferences.theme.languageHint') }}</div>
      </div>
      <div class="ss-ctrl">
        <el-select :model-value="locale" class="tp-select" @change="onLocaleChange">
          <el-option value="zh-CN" :label="t('preferences.theme.languageZh')" />
          <el-option value="en" :label="t('preferences.theme.languageEn')" />
        </el-select>
      </div>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { updateMyProfile } from '@/api/profile'
import { currentLocale, hasStoredLocale, revertLocale, setLocale, type Locale } from '@/locales'
import { useAuthStore } from '@/stores/auth'
import { useCodeThemeStore, type CodeTheme } from '@/stores/codeTheme'

const { t } = useI18n()
const authStore = useAuthStore()
const codeThemeStore = useCodeThemeStore()
const locale = computed(() => currentLocale.value)
let committedLocale: Locale = locale.value
let committedHadStorage: boolean = hasStoredLocale()
let localeInflight = 0
let localeSaveSeq = 0

watch(
  () => authStore.user?.locale,
  () => {
    if (localeInflight === 0) {
      committedLocale = locale.value
      committedHadStorage = hasStoredLocale()
    }
  },
)

const options: { value: CodeTheme; label: string; swatch: string; apply: () => void }[] = [
  { value: 'light', label: 'preferences.theme.light', swatch: 'tp-swatch-light', apply: () => codeThemeStore.setTheme('light') },
  { value: 'dark', label: 'preferences.theme.dark', swatch: 'tp-swatch-dark', apply: () => codeThemeStore.setTheme('dark') },
]

async function onLocaleChange(next: Locale) {
  if (next === locale.value) return
  const ownerId = authStore.user?.id
  const seq = ++localeSaveSeq
  localeInflight += 1
  setLocale(next, ownerId)
  try {
    const res = await updateMyProfile({ locale: next })
    if (seq !== localeSaveSeq) return
    committedLocale = (res.data.locale as Locale | null) ?? next
    committedHadStorage = true
    if (authStore.user) authStore.user.locale = res.data.locale ?? next
  } catch {
    if (seq === localeSaveSeq) {
      revertLocale(committedLocale, { persist: committedHadStorage, ownerId })
    }
  } finally {
    localeInflight = Math.max(0, localeInflight - 1)
  }
}
</script>

<style scoped>
/* 设置页行样式（与 ProfileTab / 系统设置同数值）：跨组件 scoped 不生效，保留本地副本。 */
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
.tp-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
  margin: 4px 0 16px;
}
.tp-card {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  width: 100%;
  padding: 12px;
  text-align: left;
  cursor: pointer;
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-lg);
  background: var(--mp-color-bg-card);
  transition: border-color 150ms ease, box-shadow 150ms ease;
}
.tp-card:hover { border-color: #cbd5e1; }
.tp-card.is-selected {
  border-color: var(--mp-color-primary);
  box-shadow: 0 0 0 2px var(--mp-color-primary-soft);
}
.tp-card-hd { display: flex; align-items: center; justify-content: space-between; width: 100%; }
.tp-card-title { font-size: 13.5px; font-weight: 600; color: var(--mp-color-text-primary); }
.tp-check { color: var(--mp-color-primary); font-weight: 700; }
.tp-swatch {
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: 100%;
  padding: 10px;
  border-radius: var(--mp-radius-sm);
  height: 52px;
  box-sizing: border-box;
}
/* 色板条是「选择器本身的身份」，不随全局主题变；两块各写自己的底色 */
.tp-swatch-light { background: #fafbfc; border: 1px solid #e2e8f0; }
.tp-swatch-dark { background: #1e1e1e; border: 1px solid #3e3e3e; }
.tp-bar { display: block; height: 6px; border-radius: 3px; }
.tp-swatch-light .tp-bar { background: #24292f; opacity: 0.85; }
.tp-swatch-dark .tp-bar { background: #d4d4d4; opacity: 0.85; }
.tp-bar-w2 { width: 70%; }
.tp-bar-w3 { width: 45%; }
.tp-card-sub { width: 100%; font-size: 12px; color: var(--mp-color-text-secondary); min-height: 18px; line-height: 18px; }
.tp-card.is-selected .tp-card-sub { color: var(--mp-color-primary); }
.tp-select { width: 200px; }
</style>
