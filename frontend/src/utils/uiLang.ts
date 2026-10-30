/**
 * 界面语言 → 发给后端 AI 服务的 `ui_lang`。
 *
 * 为什么需要这个函数（2026-10-30 第二轮审计实测）：后端 `ai_assist.py` 的提示词
 * 分支写的是 `ui_lang == "zh"`（精确比较），把 UI 的 locale 标签 `'zh-CN'` 直接
 * 传过去会被判成**英文** —— 中文界面拿到英文提示词，反向也一样。
 * 所以这里只发归一化后的 `'zh' | 'en'`。
 *
 * 抽成纯函数的理由与 `utils/snippetBody.ts` 相同：形状断言（"表达式里包含
 * `locale.value`"）挡不住 `ui_lang: locale.value` 这种写法，只有真跑才判得准。
 */
export type UiLang = 'zh' | 'en'

export function uiLangFor(locale: string): UiLang {
  // 用前缀判断而不是 `=== 'en'`：将来加 'en-US' / 'en-GB' 时不用再改这里
  // （后端只认 'zh' | 'en' 两个值，前端负责归一化）。
  return locale.toLowerCase().startsWith('en') ? 'en' : 'zh'
}
