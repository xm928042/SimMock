/**
 * 日志录制原文确认的错误判定。
 *
 * 后端在「展示副本与待发布原文确有差异」时返回 409 + 精确的
 * `message_key`。只认这个键：普通 409（重名/并发）与其它日志错误
 * （maskedBody / emptyBody）都不能被 UI 当成“可确认后继续”。
 */
export const RAW_CONFIRM_REQUIRED_KEY = 'errors.log.rawConfirmRequired'

export function isRawConfirmRequired(error: unknown): boolean {
  const data = (
    error as { response?: { data?: unknown } } | null | undefined
  )?.response?.data
  if (!data || typeof data !== 'object') return false
  return (
    (data as Record<string, unknown>).message_key === RAW_CONFIRM_REQUIRED_KEY
  )
}
