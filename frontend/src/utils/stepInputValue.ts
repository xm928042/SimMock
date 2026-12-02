/**
 * 步骤表单取值纯函数。
 *
 * 存在理由：数据源选项的 value 是数字 id（后端 V2FormField.options 为
 * `Array<string | { value: string | number; label: string }>`）。旧实现用
 * `textValue()` 把 modelValue 一律 `String()`，数字 4 会变成 "4"：select 既
 * 匹配不上 number 选项，回传后执行器又拿字符串 id 去查数据源。
 *
 * 这里把「取值 / 选项 / 折叠」规则抽成纯函数，测试直接 import 真跑；
 * 模板只负责接线，避免守卫只能靠正则猜行为。
 */

export type FormOption = string | { value: string | number; label: string }

/** 选项显示值：字符串选项原样，对象选项取 value（数字 id 不转字符串）。 */
export function optionValue(option: FormOption): string | number {
  return typeof option === 'string' ? option : option.value
}

/** 选项文案：字符串选项原样，对象选项取 label。 */
export function optionLabel(option: FormOption): string {
  return typeof option === 'string' ? option : option.label
}

/**
 * select 当前值：只放行 string / number，number 原样返回（不得 String 化）。
 * undefined / null / boolean / 对象等非标量走防御性兜底 → undefined；
 * 不提供 clearable 清空入口，避免提交空 patch。
 */
export function selectRawValue(
  modelValue: Record<string, unknown>,
  name: string,
): string | number | undefined {
  const value = modelValue[name]
  if (typeof value === 'string' || typeof value === 'number') return value
  return undefined
}

/* 只读代码块超过该行数或字符数即折叠。 */
export const CODE_FOLD_LINES = 12
export const CODE_FOLD_CHARS = 2000

/** 按 \r\n / \r / \n 统一 token 化；末尾分隔符产生的空串不算一行。 */
export function codeLineCount(text: string): number {
  if (!text) return 0
  const lines = text.split(/\r\n|\r|\n/)
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop()
  return lines.length
}

export function isCodeCollapsible(text: string): boolean {
  return codeLineCount(text) > CODE_FOLD_LINES || text.length > CODE_FOLD_CHARS
}

/**
 * 折叠展示前 CODE_FOLD_LINES 行；内容逐字保留，不 trim、不重排。
 * 单行超长（字符数超阈值但行数少）按 CODE_FOLD_CHARS 截断。
 */
export function foldCode(text: string): string {
  if (text.length > CODE_FOLD_CHARS && codeLineCount(text) <= CODE_FOLD_LINES) {
    return text.slice(0, CODE_FOLD_CHARS)
  }
  const lines = text.split(/\r\n|\r|\n/)
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop()
  return lines.slice(0, CODE_FOLD_LINES).join('\n')
}

/** 表单单字段是否变化：数字 4 与字符串 "4" 必须判脏（不得 String 化）。 */
export function isStepFieldChanged(baseValue: unknown, draftValue: unknown): boolean {
  if (Object.is(baseValue, draftValue)) return false
  const empty = (value: unknown) => value === null || value === undefined || value === ''
  if (empty(baseValue) && empty(draftValue)) return false
  if (baseValue && typeof baseValue === 'object'
    && draftValue && typeof draftValue === 'object') {
    const normalized = (value: unknown) => {
      if (!value || typeof value !== 'object') return JSON.stringify(value)
      if (Array.isArray(value)) return JSON.stringify(value)
      const entries = Object.entries(value as Record<string, unknown>)
        .sort(([a], [b]) => a.localeCompare(b))
      return JSON.stringify(entries)
    }
    return normalized(baseValue) !== normalized(draftValue)
  }
  return true
}
