<!--
  语言切换器（设计 §5.6）。

  两种形态：
  - 文字（默认）：`中文 / English`，当前语言加粗，登录页与展开态侧栏使用；
  - 图标（compact）：侧栏收起成 64px 时收成一枚图标按钮 + tooltip，不隐藏。

  语言名用各自的母语写法（中文 / English），不跟随界面语言翻译 —— 否则
  英文界面里只剩 "Chinese / English"，人在找自己的语言时反而多一次翻译。
-->
<template>
  <el-tooltip
    v-if="compact"
    :content="t('shell.lang.switch')"
    placement="right"
    :show-after="150"
  >
    <button
      type="button"
      class="lang-icon"
      :class="{ 'is-dark': tone === 'dark' }"
      :aria-label="t('shell.lang.switch')"
      @click="toggle"
    >
      <el-icon :size="16"><SwitchIcon /></el-icon>
    </button>
  </el-tooltip>

  <div
    v-else
    class="lang-switch"
    :class="{ 'is-dark': tone === 'dark' }"
    role="group"
    :aria-label="t('shell.lang.switch')"
  >
    <button
      v-for="opt in OPTIONS"
      :key="opt.value"
      type="button"
      class="lang-opt"
      :class="{ active: locale === opt.value }"
      :aria-pressed="locale === opt.value"
      @click="choose(opt.value)"
    >
      {{ t(opt.key) }}
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Switch as SwitchIcon } from '@element-plus/icons-vue'
import { currentLocale, setLocale, type Locale } from '@/locales/index.ts'

const props = withDefaults(
  defineProps<{
    /** 收成一枚图标按钮（侧栏 64px 窄态） */
    compact?: boolean
    /** 深色底（登录页）：白字 + 半透明胶囊 */
    tone?: 'default' | 'dark'
  }>(),
  { compact: false, tone: 'default' },
)

const { t } = useI18n()
const locale = computed(() => currentLocale.value)

const OPTIONS: Array<{ value: Locale; key: 'shell.lang.zh' | 'shell.lang.en' }> = [
  { value: 'zh-CN', key: 'shell.lang.zh' },
  { value: 'en', key: 'shell.lang.en' },
]

function choose(next: Locale) {
  if (next !== locale.value) setLocale(next)
}

function toggle() {
  setLocale(props.compact && locale.value === 'en' ? 'zh-CN' : 'en')
}
</script>

<style scoped>
.lang-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 12.5px;
  line-height: 1;
}

.lang-opt {
  border: 0;
  background: transparent;
  padding: 3px 5px;
  border-radius: 6px;
  font: inherit;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
  transition: color 0.15s, background-color 0.15s;
}

.lang-opt:hover {
  color: var(--mp-color-text-primary);
  background: var(--mp-color-bg-soft);
}

.lang-opt.active {
  color: var(--mp-color-text-primary);
  font-weight: 600;
}

.lang-opt:focus-visible,
.lang-icon:focus-visible {
  outline: 2px solid var(--mp-color-primary);
  outline-offset: 1px;
}

/* 深色底（登录页深色渐变） */
.lang-switch.is-dark {
  padding: 3px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.14);
  backdrop-filter: blur(6px);
}

.lang-switch.is-dark .lang-opt {
  color: rgba(255, 255, 255, 0.68);
}

.lang-switch.is-dark .lang-opt:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.12);
}

.lang-switch.is-dark .lang-opt.active {
  color: #fff;
}

.lang-icon {
  width: 28px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--mp-radius-md);
  background: transparent;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
  transition: color 0.15s, background-color 0.15s;
}

.lang-icon:hover {
  color: var(--mp-color-text-primary);
  background: var(--mp-color-bg-soft);
}

.lang-icon.is-dark {
  color: rgba(255, 255, 255, 0.8);
}

.lang-icon.is-dark:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.12);
}
</style>
