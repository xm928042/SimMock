/**
 * 密码强度规则 - 与后端 backend/app/schemas/user.py 保持口径一致
 *
 * V1 简化规则：
 *   - 长度 8 - 128
 *   - 必须包含大写字母、小写字母、数字
 *   - 不含任何空白字符（空格/制表符/换行，防止首尾空格误输入导致登录失败）
 *   - 不强制特殊字符（容易劝退测试同学，但允许）
 *
 * 单独抽出来，让 AppShell（修改密码）、UserManagementView（新建/重置密码）
 * 都能复用同一份策略和文案；同时让 PasswordStrength 组件能基于同一组规则
 * 计算"满足/未满足"的状态显示。
 */

export const PASSWORD_MIN = 8
export const PASSWORD_MAX = 128

export interface PasswordRule {
  /** 规则 key，便于在前端绑定 v-for */
  key: 'length' | 'upper' | 'lower' | 'digit' | 'nospace'
  /** 规则在 UI 上的中文描述 */
  label: string
  /** 判定函数：true 表示已满足 */
  test: (v: string) => boolean
}

/** 5 条规则的中央定义 */
export const PASSWORD_RULES: PasswordRule[] = [
  {
    key: 'length',
    label: `长度 ${PASSWORD_MIN} - ${PASSWORD_MAX} 位`,
    test: (v) => v.length >= PASSWORD_MIN && v.length <= PASSWORD_MAX,
  },
  { key: 'upper', label: '含大写字母', test: (v) => /[A-Z]/.test(v) },
  { key: 'lower', label: '含小写字母', test: (v) => /[a-z]/.test(v) },
  { key: 'digit', label: '含数字', test: (v) => /\d/.test(v) },
  { key: 'nospace', label: '不含空格', test: (v) => !/\s/.test(v) },
]

/**
 * 校验密码，返回首个未通过规则的中文提示；全部通过返回 null。
 * 用法：
 *   const err = validatePassword(value)
 *   if (err) cb(new Error(err))
 */
export function validatePassword(v: string): string | null {
  if (typeof v !== 'string') return '密码必须是字符串'
  for (const r of PASSWORD_RULES) {
    if (!r.test(v)) return `密码${r.label}`
  }
  return null
}
