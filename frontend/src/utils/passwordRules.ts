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
 *
 * 2026-10-29 i18n：文案改为 key，由调用方用 `t()` 渲染（标签与错误句分开，
 * 英文标签是短名词、错误句是完整祈使句，不能靠中文前缀拼接）。
 */
import { i18n } from '../locales/index.ts'

export const PASSWORD_MIN = 8
export const PASSWORD_MAX = 128

export type PasswordRuleKey = 'length' | 'upper' | 'lower' | 'digit' | 'nospace'

export interface PasswordRule {
  /** 规则 key，便于在前端绑定 v-for */
  key: PasswordRuleKey
  /** 规则在 UI 上的短标签（i18n key） */
  labelKey: string
  /** 未满足时的完整错误句（i18n key） */
  messageKey: string
  /** 判定函数：true 表示已满足 */
  test: (v: string) => boolean
}

/** 5 条规则的中央定义 */
export const PASSWORD_RULES: PasswordRule[] = [
  {
    key: 'length',
    labelKey: 'common.password.ruleLength',
    messageKey: 'common.password.needLength',
    test: (v) => v.length >= PASSWORD_MIN && v.length <= PASSWORD_MAX,
  },
  {
    key: 'upper',
    labelKey: 'common.password.ruleUpper',
    messageKey: 'common.password.needUpper',
    test: (v) => /[A-Z]/.test(v),
  },
  {
    key: 'lower',
    labelKey: 'common.password.ruleLower',
    messageKey: 'common.password.needLower',
    test: (v) => /[a-z]/.test(v),
  },
  {
    key: 'digit',
    labelKey: 'common.password.ruleDigit',
    messageKey: 'common.password.needDigit',
    test: (v) => /\d/.test(v),
  },
  {
    key: 'nospace',
    labelKey: 'common.password.ruleNoSpace',
    messageKey: 'common.password.needNoSpace',
    test: (v) => !/\s/.test(v),
  },
]

/**
 * 校验密码，返回首个未通过规则的提示（当前语言）；全部通过返回 null。
 * 用法：
 *   const err = validatePassword(value)
 *   if (err) cb(new Error(err))
 */
export function validatePassword(v: string): string | null {
  if (typeof v !== 'string') return i18n.global.t('common.password.mustBeString')
  for (const r of PASSWORD_RULES) {
    if (!r.test(v)) return i18n.global.t(r.messageKey)
  }
  return null
}
