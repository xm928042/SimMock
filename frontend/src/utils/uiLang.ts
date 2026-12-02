/**
 * 界面语言 → 发给后端 AI 服务的 `ui_lang`。
 *
 * 为什么需要这个函数：后端 `ai_assist.py` 的提示词
 * 分支写的是 `ui_lang == "zh"`（精确比较），把 UI 的 locale 标签 `'zh-CN'` 直接
 * 传过去会被判成**英文** —— 中文界面拿到英文提示词，反向也一样。
 * 所以这里只发归一化后的 `'zh' | 'en'`，并基于统一 BCP 47 谈判器避免将日韩德法等语言误归为中文。
 */
import { DEFAULT_LOCALE, negotiateLocale } from '../locales/negotiate.ts'

export type UiLang = 'zh' | 'en'

export function uiLangFor(locale: string): UiLang {
  return negotiateLocale([locale], DEFAULT_LOCALE) === 'zh-CN' ? 'zh' : 'en'
}
