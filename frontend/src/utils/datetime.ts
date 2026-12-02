/**
 * 时间格式化 - 全站统一口径
 *
 * 后端返回的时间戳形如 `T08:31:57.250254`（含微秒、UTC），
 * 早期不同页面各写了一份 formatTime（有的当天显示 HH:mm:ss，有的
 * 「YYYY-MM-DD HH:mm:ss」，方便横向对照。
 *
 * 设计取舍：
 * **用本地时区显示**（parseUtc 之后 new Date 的 getter 默认就是本地时区），
 * 符合测试同学在自己机器上看日志的直觉
 * 解析失败时回退原始字符串，便于看出问题
 * 输入 null / undefined / "" 都返回 ""
 */

function pad(n: number): string {
  return n < 10 ? `0${n}` : String(n)
}

/**
 * 解析后端返回的时间字符串。
 *
 * **为什么必须补 'Z'**：后端一律用 UTC（模型 `default=_utcnow`）。历史上
 * 序列化出来的是**不带时区后缀**的 ISO 串，
 * 而 JS 规范规定无时区的 date-time 字符串按【本地时区】解析 —— UTC+8 用户
 * 看到的时间正好少 8 小时。
 *
 * 起后端加了 `UTCDateTime` TypeDecorator，出口统一带 `+00:00`/`Z`，
 * 走下面的 hasZone 支原样解析。naive 支保留是为兼容老数据/老接口
 * **两支都必须在**，删任何一支都会在另一类数据上复发。
 *
 * 这里显式补 'Z' 声明"这是 UTC"，再交给 new Date；后续 getter 取本地时区，
 * 显示值才是用户机器上的正确本地时间。**解析标 UTC + 显示取本地**，两步缺一不可。
 *
 * 已带时区信息（`Z` 或 `±HH:MM`）的串原样返回，不重复补。
 *
 * 空值/无效输入返回 Invalid Date（`.getTime()` 是 NaN）而不是抛
 * 调用点的 `if (!s)` 守卫因此可以省，但**别把守卫删了**：`:1173` 那种
 * 排序比较没有前置判断，靠的就是这里不抛。
 */
export function parseUtc(raw: string | null | undefined): Date {
  if (!raw) return new Date(NaN)
  // MySQL 的 "YYYY-MM-DD HH:mm:ss" 与 Python str() 的空格分隔都归一成 T
  let iso = raw.includes('T') ? raw : raw.replace(' ', 'T')
  // JS 只认 3 位毫秒，Python 的微秒（6 位）要截断，否则个别引擎解析失败
  iso = iso.replace(/(\.\d{3})\d+/, '$1')
  const hasZone = /(Z|[+-]\d\d:?\d\d)$/i.test(iso)
  return new Date(hasZone ? iso : `${iso}Z`)
}

/** 把 ISO 时间字符串格式化为「YYYY-MM-DD HH:mm:ss」 */
export function formatTime(raw: string | null | undefined): string {
  if (!raw) return ''
  const d = parseUtc(raw)
  if (Number.isNaN(d.getTime())) return raw
  return (
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  )
}

/**
 * 会话历史列表的时间：同一天显示本地 HH:mm，否则显示本地日期。
 *
 * 后端现在返回带 `Z`/`+00:00` 的 UTC 串，但这里仍必须走 `parseUtc`：
 * 老数据/老接口可能返回无时区串，直接 `new Date()` 会把 UTC 当本地，
 * 时区做回归；组件调用时使用浏览器默认值。
 */
export function formatHistoryTime(
  raw: string,
  now: Date = new Date(),
  locale?: string | string[],
): string {
  const date = parseUtc(raw)
  if (Number.isNaN(date.getTime())) return ''
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' })
  }
  return date.toLocaleDateString(locale)
}

/**
 * hover 提示用的时间文本：标明这是 **UTC 原值**。
 *
 * 单元格里显示的是本地时间（`formatTime`），而 `:title` 早年直接绑原始串。
 * 后端加 `UTCDateTime` 后原始串变成 `T05:36:09+00:00`，于是 hover
 * 看到 05:36、格内看到 13:36 —— 同一个时间两个数，用户第一反应是"数据错了"。
 * 这里显式加 `UTC ` 前缀：两个口径都给，且说清各自是什么。
 */
export function utcTitle(raw: string | null | undefined): string {
  return raw ? `UTC ${raw}` : ''
}

/**
 * 把「本地时间的无时区串」转成带 Z 的 UTC ISO 串（parseUtc 的逆向）。
 *
 * 用途：el-date-picker 之类选的是**本地**时间，`value-format` 却产出无时区
 * 标记的串。后端按 UTC 与 `created_at` 比较，
 * 直发会让整段筛选平移 8 小时（选 13:00–14:00 实际查到 UTC 13–14 点 =
 * 本地 21–22 点，用户以为的那段日志完全不在结果里）。
 *
 * 这里先按**本地**解析（与 picker 的语义一致），再输出 UTC —— 两步都不能省。
 *
 * 空值与无效输入返回 `''`：页支持 URL 回填筛选条件，`?since=xxx` 缺
 * `until` 时回填出的第二个元素是空串，`new Date('').toISOString()` 会抛
 * 没有任何错误 —— 像极了"真的没有记录"。
 */
export function localNaiveToUtcIso(raw: string): string {
  if (!raw) return ''
  const local = new Date(raw.includes('T') ? raw : raw.replace(' ', 'T'))
  if (Number.isNaN(local.getTime())) return ''
  return local.toISOString()
}
