/**
 * AI 输入意图守卫（2026-08-31 用户需求）：
 * 拦截无意义输入（如 "123123123"），给出示例引导而不是烧一次 LLM 调用。
 *
 * 纯启发式规则（零 LLM token）：宁可漏拦（让 AI 自己应对模糊需求），
 * 不误拦真实需求——规则只抓明显无语义的输入。
 */
export const INTENT_HINT =
  '这个描述不太具体，无法生成有效内容。请描述想要的结果，例如：' +
  '"返回订单列表，vip 用户打 8 折"、"生成 5 条用户数据，姓名随机"'

/** 是否为无意义输入：过短 / 重复字符 / 数字占比过高 / 无任何中英文字母 */
export function meaninglessIntent(text: string): boolean {
  const s = (text || '').trim()
  if (!s) return true
  if (s.length < 2) return true
  // 纯重复数字/字母："111111"、"aaaaaa"（≥5 位重复）
  if (/^(\d|a|b|c)\1{4,}$/i.test(s)) return true
  // 数字占比 ≥80% 且长度 ≥5："123123123"、"123 456"
  const digits = s.replace(/\D/g, '')
  if (s.length >= 5 && digits.length >= s.length * 0.8) return true
  // 无任何中英文字母："？！。。。"
  if (!/[a-zA-Z一-龥]/.test(s)) return true
  return false
}
