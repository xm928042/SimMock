/**
 * AI 生成模板的展示/应用前统一格式化。
 *
 * AI 返回的 template 常是压缩单行 JSON（模型输出习惯），直接填进模板
 * 编辑器是一整行密文，不可读。应用/展示前美化成 2 空格缩进。
 *
 * 安全性：JSON 模板里的 ${...} 表达式都位于字符串值内，JSON.parse 不受
 * 影响；美化只调整空白，渲染语义完全不变。
 */
export function prettyTemplate(tpl: string): string {
  if (!tpl) return tpl
  try {
    const parsed = JSON.parse(tpl)
    // 只美化对象/数组；标量（数字/纯字符串模板）原样返回，避免意外改写
    if (parsed === null || typeof parsed !== 'object') return tpl
    return JSON.stringify(parsed, null, 2)
  } catch {
    // 非 JSON 模板（text 模式 / 裸字符串老用例）原样应用，校验器会兜底
    return tpl
  }
}
