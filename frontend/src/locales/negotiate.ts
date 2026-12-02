/**
 * BCP 47 语言谈判与归一化纯函数（与后端 `backend/app/i18n.py` 同口径）。
 *
 * 独立成纯模块（不导入 vue-i18n / element-plus），便于测试、工具模块直接复用。
 *
 * 规则：
 * 1. 支持 `zh-CN` 与 `en`，其余语言与无信号情况一律兜底 `en`。
 * 2. 标签归一化：去空白、下划线 `_` 转连字符 `-`、转小写（如 `zh_Hans_CN` → `zh-hans-cn`）。
 * 3. L1 精确匹配支持集 → L2 语族匹配（`zh` / `yue` → `zh-CN`，`en` → `en`）→ 跳过不支持语种继续看后续候选。
 */

export const SUPPORTED = ['zh-CN', 'en'] as const
export type Locale = (typeof SUPPORTED)[number]
export const DEFAULT_LOCALE: Locale = 'en'

const SUPPORTED_BY_LOWER: Record<string, Locale> = {
  'zh-cn': 'zh-CN',
  en: 'en',
}

const PRIMARY_TO_LOCALE: Record<string, Locale> = {
  zh: 'zh-CN',
  yue: 'zh-CN',
  en: 'en',
}

export function isLocale(value: unknown): value is Locale {
  return value === 'zh-CN' || value === 'en'
}

export function normalizeLocaleTag(tag: string | null | undefined): string {
  if (!tag) return ''
  return tag.trim().replace(/_/g, '-').toLowerCase()
}

export function matchSupportedLocale(tag: string | null | undefined): Locale | null {
  const norm = normalizeLocaleTag(tag)
  if (!norm || norm === '*') return null
  const exact = SUPPORTED_BY_LOWER[norm]
  if (exact) return exact
  const primary = norm.split('-')[0]
  return PRIMARY_TO_LOCALE[primary] ?? null
}

export function negotiateLocale(
  candidates: readonly (string | null | undefined)[],
  fallback: Locale = DEFAULT_LOCALE,
): Locale {
  for (const tag of candidates) {
    const matched = matchSupportedLocale(tag)
    if (matched) return matched
  }
  return fallback
}
