/**
 * i18n 单一真源（设计 §4 / §5.1）。
 *
 * 任何地方都不得自行读写 `localStorage` 的语言键；要切换语言调 `setLocale()`，
 * 要读当前语言用 `currentLocale`（响应式）或 `currentLocaleTag()`（非组件模块）。
 *
 * 静态打包两个 locale：首屏与切换都不产生异步加载，不会闪中文再跳英文。
 */
import { computed, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import elementZhCn from 'element-plus/dist/locale/zh-cn.mjs'
import elementEn from 'element-plus/dist/locale/en.mjs'
import zhCN, { type MessageSchema } from './zh-CN.ts'
import en from './en.ts'

export const SUPPORTED = ['zh-CN', 'en'] as const
export type Locale = (typeof SUPPORTED)[number]

const STORAGE_KEY = 'mockapi:lang'

export function isLocale(value: unknown): value is Locale {
  return value === 'zh-CN' || value === 'en'
}

/**
 * 检测顺序（设计 §5.2）：
 * 1. 用户手动选择过（localStorage）；
 * 2. 浏览器语言按顺序：zh* → zh-CN，en* → en；
 * 3. 兜底 zh-CN（浏览器既非中英时保持中文）。
 *
 * 非浏览器环境（Node 测试 / 构建期）直接返回 zh-CN，不让 `navigator` 未定义把测试拖挂。
 */
export function detectLocale(): Locale {
  if (typeof window === 'undefined') return 'zh-CN'
  try {
    const saved = localStorage.getItem(STORAGE_KEY)
    if (isLocale(saved)) return saved
  } catch {
    /* 隐私模式读不到，继续走浏览器语言 */
  }
  const tags = navigator.languages?.length ? navigator.languages : [navigator.language]
  for (const tag of tags) {
    const normalized = (tag || '').toLowerCase()
    if (normalized.startsWith('zh')) return 'zh-CN'
    if (normalized.startsWith('en')) return 'en'
  }
  return 'zh-CN'
}

/** Vite 的 `import.meta.env` 在 Node 下不存在，可选链避免测试导入时炸掉。 */
const DEV = (import.meta as { env?: { DEV?: boolean } }).env?.DEV ?? false

export const i18n = createI18n({
  legacy: false,
  locale: detectLocale(),
  fallbackLocale: 'zh-CN',
  messages: { 'zh-CN': zhCN, en },
  missingWarn: DEV,
  fallbackWarn: DEV,
})

/**
 * Element Plus 的语言真源。
 *
 * 必须是 `reactive` 且随 `setLocale()` 更新：EP 2.14 的 `provideGlobalConfig`
 * 把 locale 作为 computed 注入 app context，命令式 `ElMessage` / `ElMessageBox`
 * 的 vnode 也指向同一个 app context —— 这样声明式组件与命令式弹窗会一起跟随，
 * 不需要 `<el-config-provider>`，也不会出现两处真源（设计 §5.5）。
 */
export const elementConfig = reactive({
  locale: i18n.global.locale.value === 'en' ? elementEn : elementZhCn,
})

/** 组件里 watch 这个 ref 即可响应语言切换（例如手册抽屉重新拉取）。 */
export const currentLocale = computed<Locale>(() => i18n.global.locale.value as Locale)

export function currentLocaleTag(): Locale {
  return i18n.global.locale.value as Locale
}

/**
 * 切换语言：同时更新 i18n、localStorage、`<html lang>`、Element Plus。
 * axios 的 `Accept-Language` 由请求拦截器实时读取，不在这里推送。
 * 不刷新页面、不改 URL（设计 §5.6）。
 */
export function setLocale(next: Locale): void {
  if (!isLocale(next)) return
  i18n.global.locale.value = next
  try {
    localStorage.setItem(STORAGE_KEY, next)
  } catch {
    /* 隐私模式写不进去：本次会话仍然生效 */
  }
  if (typeof document !== 'undefined') {
    document.documentElement.lang = next
  }
  elementConfig.locale = next === 'en' ? elementEn : elementZhCn
}

/** 首屏同步 `<html lang>`；在 main.ts 里调用一次。 */
export function applyHtmlLang(): void {
  if (typeof document === 'undefined') return
  const tag = currentLocaleTag()
  document.documentElement.lang = tag
  document.documentElement.dir = 'ltr'
}

/* 让 `t('...')` 的键也受 vue-tsc 检查（设计 §5.3）。 */
declare module 'vue-i18n' {
  interface DefineLocaleMessage extends MessageSchema {}
}
