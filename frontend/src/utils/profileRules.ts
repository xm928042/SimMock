/**
 * 个人资料的前端预检（项目 C）。
 *
 * ⚠️ 这里不是「第二套规则」：上限与邮箱正则逐字对齐后端
 * `app/schemas/user.py` 的 `DISPLAY_NAME_MAX_LEN` / `EMAIL_MAX_LEN` /
 * `_EMAIL_RE`。服务端仍是权威，前端只负责「别让人点了保存才看到红字」。
 * 改任何一侧都必须同步另一侧（守卫 `personal-center-shape.test.mts` 钉住值）。
 */

export const DISPLAY_NAME_MAX_LEN = 100
export const EMAIL_MAX_LEN = 255

/** 与后端 `_EMAIL_RE` 同口径：单 @、本地段无空白、域名至少一个点。 */
const EMAIL_RE = /^[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+$/

export type DisplayNameError = 'empty' | 'tooLong'

export function displayNameError(raw: string): DisplayNameError | null {
  const v = (raw ?? '').trim()
  if (!v) return 'empty'
  if (v.length > DISPLAY_NAME_MAX_LEN) return 'tooLong'
  return null
}

/** 空串 = 清空邮箱，合法；非空才校验格式与长度。 */
export function emailError(raw: string): 'invalid' | null {
  const v = (raw ?? '').trim()
  if (!v) return null
  if (v.length > EMAIL_MAX_LEN) return 'invalid'
  return EMAIL_RE.test(v) ? null : 'invalid'
}
