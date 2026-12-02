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
import {
  DEFAULT_LOCALE,
  SUPPORTED,
  isLocale,
  matchSupportedLocale,
  negotiateLocale,
  type Locale,
} from './negotiate.ts'

export { DEFAULT_LOCALE, SUPPORTED, isLocale, matchSupportedLocale, negotiateLocale }
export type { Locale }

const STORAGE_KEY = 'simmock:lang'
/** 记录当前本地缓存所属用户 ID（均以 simmock: 开头，登出时随 sweepUiStateForLogout 一并清理）。 */
const OWNER_STORAGE_KEY = 'simmock:lang-uid'

function safeGetItem(key: string): string | null {
  if (typeof window === 'undefined') return null
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function safeSetItem(key: string, value: string): void {
  if (typeof window === 'undefined') return
  try {
    localStorage.setItem(key, value)
  } catch {
    /* 隐私模式写不进去：本次会话仍然生效 */
  }
}

function safeRemoveItem(key: string): void {
  if (typeof window === 'undefined') return
  try {
    localStorage.removeItem(key)
  } catch {
    /* ignore */
  }
}

/** 按浏览器语言列表做 BCP 47 谈判；无 window 或无中英匹配时兜底 `en`。 */
export function detectBrowserLocale(): Locale {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') return DEFAULT_LOCALE
  const tags = navigator.languages?.length ? navigator.languages : [navigator.language]
  return negotiateLocale(tags, DEFAULT_LOCALE)
}

/**
 * 首屏检测顺序：
 * 1. 本地已缓存的显式语言选择（localStorage['simmock:lang']）；
 * 2. 浏览器语言 BCP 47 谈判（zh/yue* → zh-CN，en* → en，其它语种跳过看后续）；
 * 3. 浏览器内兜底 `en`。
 *
 * 非浏览器环境（Node 测试 / 构建期）直接返回 `zh-CN`（不让 `navigator` 未定义把测试拖挂，
 * 也保持既有前端单测的 Node 基线一致）。
 */
export function detectLocale(): Locale {
  if (typeof window === 'undefined') return 'zh-CN'
  const saved = safeGetItem(STORAGE_KEY)
  if (isLocale(saved)) return saved
  return detectBrowserLocale()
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

function applyLocale(
  next: Locale,
  opts?: { persistLocal?: boolean; ownerId?: number | string | null },
): void {
  if (!isLocale(next)) return
  i18n.global.locale.value = next
  if (opts?.persistLocal !== false) {
    safeSetItem(STORAGE_KEY, next)
    if (opts?.ownerId !== undefined && opts.ownerId !== null) {
      safeSetItem(OWNER_STORAGE_KEY, String(opts.ownerId))
    }
  }
  if (typeof document !== 'undefined') {
    document.documentElement.lang = next
  }
  elementConfig.locale = next === 'en' ? elementEn : elementZhCn
}

export function hasStoredLocale(): boolean {
  return isLocale(safeGetItem(STORAGE_KEY))
}

/**
 * 切换语言：同时更新 i18n、localStorage、`<html lang>`、Element Plus。
 * axios 的 `Accept-Language` 由请求拦截器实时读取，不在这里推送。
 * 不刷新页面、不改 URL（设计 §5.6）。
 */
export function setLocale(next: Locale, ownerId?: number | string | null): void {
  applyLocale(next, { persistLocal: true, ownerId })
}

/** 回滚未持久化成功的语言切换：若原先无本地缓存，清除临时写入并恢复浏览器/原语言。 */
export function revertLocale(
  prev: Locale,
  opts?: { persist?: boolean; ownerId?: number | string | null },
): void {
  if (opts?.persist) {
    applyLocale(prev, { persistLocal: true, ownerId: opts.ownerId })
    return
  }
  safeRemoveItem(STORAGE_KEY)
  safeRemoveItem(OWNER_STORAGE_KEY)
  applyLocale(prev, { persistLocal: false })
}

/**
 * 从当前登录用户对象同步界面语言（以账号设置为准）。
 *
 * - 若 `user.locale` 已设置（'zh-CN' | 'en'）：强制对齐账号偏好并更新本地缓存及归属。
 * - 若 `user.locale == null`（新用户/未显式设置）：
 *   - 若本地缓存属于其他账号（公共设备无登出换号），清掉异主缓存并回落浏览器谈判语言；
 *   - 若无有效本地缓存，按浏览器语言应用（不写死覆盖库，保持账号为 null）；
 *   - 若本地有同主缓存或无归属预设值（如测试注入），保持当前缓存生效。
 */
export function syncLocaleFromUser(
  user: { id?: number | string | null; locale?: string | null } | null | undefined,
): void {
  if (!user) return
  if (isLocale(user.locale)) {
    applyLocale(user.locale, { persistLocal: true, ownerId: user.id ?? null })
    return
  }
  const cachedOwner = safeGetItem(OWNER_STORAGE_KEY)
  if (
    cachedOwner !== null &&
    user.id !== undefined &&
    user.id !== null &&
    cachedOwner !== String(user.id)
  ) {
    safeRemoveItem(STORAGE_KEY)
    safeRemoveItem(OWNER_STORAGE_KEY)
    applyLocale(detectBrowserLocale(), { persistLocal: false })
    return
  }
  const saved = safeGetItem(STORAGE_KEY)
  if (!isLocale(saved)) {
    applyLocale(detectBrowserLocale(), { persistLocal: false })
  } else {
    applyLocale(saved, { persistLocal: false })
  }
}

let storageSyncInstalled = false

/** 同源多标签页同步语言切换（只更新内存与 DOM，不再写回 storage 避免循环）。 */
export function installLocaleStorageSync(): void {
  if (storageSyncInstalled || typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return
  }
  storageSyncInstalled = true
  window.addEventListener('storage', (e: StorageEvent) => {
    if (e.key !== STORAGE_KEY) return
    if (isLocale(e.newValue)) {
      applyLocale(e.newValue, { persistLocal: false })
    } else if (e.newValue === null) {
      applyLocale(detectBrowserLocale(), { persistLocal: false })
    }
  })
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
