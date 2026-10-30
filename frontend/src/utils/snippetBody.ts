/**
 * 片段正文的语言选择（SnippetMenu 的「点中后插入什么」）。
 *
 * 为什么单独抽出来：这段逻辑住在 `SnippetMenu.vue` 的 `onPick` 里时**测不到**——
 * 前端没有组件测试器，只能读源码做形状断言；而形状断言在实现改动时要么
 * 跟着烂掉、要么挡住无害重构。抽成纯函数后守卫直接 import 真跑三档：
 *   - 英文 + 有 snippetEn → 英文
 *   - 英文 + 无 snippetEn → 回落中文（结构片段没有语言差异）
 *   - 中文 → 永远中文（哪怕英文变体存在）
 *
 * 2026-10-30 用户实测：英文界面插入「Error body」片段得到
 * `"message": "缺少必填参数"` —— 示例载荷里的人类可读文案要跟界面语言走。
 */
export interface LocalizedSnippet {
  snippet: string
  /** 英文界面插入的正文；纯结构片段（键名/指令/占位符）不写这一项。 */
  snippetEn?: string
}

export function pickSnippetBody(s: LocalizedSnippet, isEn: boolean): string {
  // ⚠️ 判的是 `trim()` 不是真值：`snippetEn: '   '` 是真值，直接返回会插出一片空白
  // 正文（2026-10-30 审计实测）。空白等于"没写英文变体"，回落中文原文。
  const en = s.snippetEn
  if (isEn && en && en.trim()) return en
  return s.snippet
}
