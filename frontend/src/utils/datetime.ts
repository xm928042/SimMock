/**
 * 时间格式化 - 全站统一口径
 *
 * 后端返回的时间戳形如 `2026-06-24T08:31:57.250254`（含微秒、UTC），
 * 早期不同页面各写了一份 formatTime（有的当天显示 HH:mm:ss，有的
 * 直接吐原始 ISO 字符串），用户看时容易"猜年份"。统一抽一份固定到
 * 「YYYY-MM-DD HH:mm:ss」，方便横向对照。
 *
 * 设计取舍：
 * - 用本地时区显示（new Date 的 getter 默认就是本地时区），符合
 *   测试同学在自己机器上看日志的直觉
 * - 解析失败时回退原始字符串，便于看出问题
 * - 输入 null / undefined / "" 都返回 ""
 */

function pad(n: number): string {
  return n < 10 ? `0${n}` : String(n)
}

/** 把 ISO 时间字符串格式化为「YYYY-MM-DD HH:mm:ss」 */
export function formatTime(raw: string | null | undefined): string {
  if (!raw) return ''
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw
  return (
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  )
}
