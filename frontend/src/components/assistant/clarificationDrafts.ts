/**
 * 澄清草稿与提交的纯逻辑。
 *
 * 澄清项可能是下拉、数字、开关或文本：判断「有没有填」不能只看字符串。
 * 组件只负责渲染与绑定，提交资格与答案组装全部走这里，便于 node 直接真跑。
 */

export type ClarificationDraft = string | number | boolean | null | undefined

export type ClarificationLike = {
  key: string
  required: boolean
  step_id?: string | null
  field_path?: string | null
  ready?: boolean
  control?: string
}

/** 按值类型判断是否已填：0 与 false 都是有效答案，空串不是。 */
export function isDraftFilled(value: ClarificationDraft): boolean {
  if (value === null || value === undefined) return false
  if (typeof value === 'string') return value.trim().length > 0
  if (typeof value === 'number') return Number.isFinite(value)
  return true
}

/**
 * 能否提交当前批次。
 *
 * - 必填项必须带 ``step_id`` 与 ``field_path``：后端只按声明的路径落位，
 *   缺一个就永远提交失败，不如在按钮上先挡住。
 * - 不要求一次答完：分批提交是设计行为，只要有一项就绪且已填即可。
 * - 未就绪项（``ready === false``）不计入可提交项。
 */
export function canSubmitClarifications(
  questions: ClarificationLike[],
  drafts: Record<string, ClarificationDraft>,
): boolean {
  if (questions.length === 0) return false
  // 只有声明了落位目标的题目才可提交；display-only required 问题按
  // contracts.TaskPlan.needs_input 的同一口径留在计划中展示，不阻塞提交。
  return questions.some(
    (question) =>
      Boolean(question.step_id && question.field_path)
      && question.ready !== false
      && isDraftFilled(drafts[question.key]),
  )
}

/**
 * 组装提交体：只收已就绪且已填的项，字符串 trim，数字/布尔保持类型。
 *
 * ``ready === false`` 的项即使有草稿也不发：依赖未满足时后端会明确拒绝，
 */
export function buildClarificationAnswers(
  questions: ClarificationLike[],
  drafts: Record<string, ClarificationDraft>,
): Record<string, unknown> {
  const answers: Record<string, unknown> = {}
  for (const question of questions) {
    if (!question.step_id || !question.field_path) continue
    if (question.ready === false) continue
    const value = drafts[question.key]
    if (!isDraftFilled(value)) continue
    answers[question.key] = typeof value === 'string' ? value.trim() : value
  }
  return answers
}
