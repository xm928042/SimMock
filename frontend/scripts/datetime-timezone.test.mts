/**
 * 时间解析的时区口径（2026-10-12）
 *
 * 被测：`src/utils/datetime.ts` 的 `parseUtc` / `formatTime` / `localNaiveToUtcIso`
 * 跑法：cd frontend && node --experimental-strip-types scripts/datetime-timezone.test.mts
 *   整组跑：cd frontend && npm test
 *
 * ## 为什么值得一份独立用例
 *
 * 2026-10-12 用户实测：下午 13:00 点「试一试」，界面显示 05:00 —— 差 8 小时。
 * 根因是后端返回**无时区后缀**的 UTC ISO 串（`2026-10-12T05:36:09`），而 JS 规范
 * 规定无时区的 date-time 串按【本地时区】解析。`formatTime` 直接 `new Date(raw)`
 * 就把 UTC 05:00 当成本地 05:00。同一个 bug 经由 formatTime 扩散到 11 个展示点
 * （变量表/调用日志/审计日志/令牌过期/成员/AI 会话/示例版本/用户/资产…）。
 *
 * 团队其实早就踩过：`aiSqlPanel.convTime` 与 `AiAssistDrawer.parseUtc` 都有
 * 「直接 Date.parse 会差 8 小时」的注释并正确补了 Z，偏偏覆盖面最广的
 * formatTime 没补 —— 三份复制的判据里漏了最重要的那份。
 *
 * ⚠️ **TZ 必须在 import 之前钉死**：CI 的 ubuntu-latest 默认 UTC，而在 UTC 上
 * "naive 串按本地解析"与"按 UTC 解析"完全等价 —— 把 parseUtc 改回
 * `new Date(raw)`（本 bug 的本体），整套断言在 UTC 机器上**依然全绿**，
 * 这条专为本 bug 写的用例会形同虚设。Node 运行时改 process.env.TZ 立即生效
 * （实测 getTimezoneOffset() 变 480），所以这里钉死 Asia/Shanghai，
 * 让"UTC+8 上 05:36 必须显示 13:36"成为无条件断言。
 */
process.env.TZ = 'Asia/Shanghai'

import { formatHistoryTime, formatTime, localNaiveToUtcIso, parseUtc } from '../src/utils/datetime.ts'

let pass = 0
let fails = 0

function yes(got: unknown, expected: unknown, label: string): void {
  const ok = JSON.stringify(got) === JSON.stringify(expected)
  if (ok) pass += 1
  else {
    fails += 1
    console.log(`✗ ${label}`)
    console.log(`    期望 ${JSON.stringify(expected)}，实际 ${JSON.stringify(got)}`)
  }
}

/* ---- 1. 无时区串必须按 UTC 解析（本 bug 的核心） ----------------------- */
// 锚点是 Date.UTC，与运行机器时区无关：解析对了才等于这个 epoch
const UTC_0536 = Date.UTC(2026, 9, 12, 5, 36, 9)
yes(parseUtc('2026-10-12T05:36:09').getTime(), UTC_0536, '无时区 T 分隔串按 UTC 解析')
yes(parseUtc('2026-10-12 05:36:09').getTime(), UTC_0536, 'MySQL/str() 的空格分隔同样按 UTC')
yes(parseUtc('2026-10-12T05:36:09.250254').getTime(), Date.UTC(2026, 9, 12, 5, 36, 9, 250),
  '微秒（6 位）截断到毫秒并保留精度，不炸')

/* ---- 2. 已带时区信息的串不重复补 Z（补两个 Z 会解析失败） --------------- */
yes(parseUtc('2026-10-12T05:36:09Z').getTime(), UTC_0536, '已带 Z 原样解析')
// 后端 UTCDateTime 装饰器上线后，**真实出口就是这一种**（pydantic 序列化 aware
// UTC 产出 +00:00）—— 第一版测试漏了它，等于没测当前 100% 的输入。
yes(parseUtc('2026-10-12T05:36:09+00:00').getTime(), UTC_0536, '后端现出口 +00:00')
yes(parseUtc('2026-10-12T13:36:09+08:00').getTime(), UTC_0536, '已带 +08:00 偏移原样解析')
yes(parseUtc('2026-10-12T01:36:09-04:00').getTime(), UTC_0536, '已带 -04:00 偏移原样解析')

/* ---- 2b. 空值/无效输入不抛（调用点靠这个省守卫） ----------------------- */
yes(Number.isNaN(parseUtc('').getTime()), true, '空串 → Invalid Date（不抛）')
yes(Number.isNaN(parseUtc(null).getTime()), true, 'null → Invalid Date（不抛）')
yes(Number.isNaN(parseUtc(undefined).getTime()), true, 'undefined → Invalid Date（不抛）')
yes(formatTime(''), '', 'formatTime 空串仍走 !raw 短路')

/* ---- 3. formatTime 的显示必须是本地时区（解析 UTC + 显示本地） ---------- */
const localStr = formatTime('2026-10-12T05:36:09')
const expectLocal = formatTime(new Date(UTC_0536).toISOString())
yes(localStr, expectLocal, 'formatTime 输出 = 该 UTC 时刻的本地表示')
// 解析那一侧单独钉：getUTCHours 必须是 5（若按本地解析，UTC+8 上会变成 21 或反过来）
yes(parseUtc('2026-10-12T05:36:09').getUTCHours(), 5, '解析后 UTC 小时仍是 5（没被本地时区污染）')

/* ---- 4. UTC+8 上的端到端回归（用户报的就是这个） ----------------------- */
// TZ 已在文件顶部钉成 Asia/Shanghai，所以这里无条件断言 —— 见到 480 之外的
// 偏移说明 process.env.TZ 没生效（Node 版本变了？），那是测试环境坏了的信号，
// 必须红，不能静默跳过。
const offsetMinutes = -new Date(2026, 0, 1).getTimezoneOffset()
yes(offsetMinutes, 480, 'TZ 已钉死为 UTC+8（否则本文件对目标 bug 失明）')
yes(formatTime('2026-10-12T05:36:09'), '2026-10-12 13:36:09',
  'UTC+8：后端 05:36 应显示 13:36（修复前显示 05:36）')

/* ---- 5. 空值与解析失败的回退 ------------------------------------------- */
yes(formatTime(''), '', '空串 → 空')
yes(formatTime(null), '', 'null → 空')
yes(formatTime(undefined), '', 'undefined → 空')
yes(formatTime('not-a-date'), 'not-a-date', '解析失败回退原始串')

/* ---- 6. localNaiveToUtcIso：审计筛选的逆向转换 -------------------------- */
// picker 给本地 naive 串，后端按 UTC 比 —— 必须转成带 Z 的 UTC
const naiveLocal = '2026-10-12T13:00:00'
yes(localNaiveToUtcIso(naiveLocal), new Date(naiveLocal).toISOString(),
  '本地 naive 串 → 带 Z 的 UTC ISO')
// 本地 13:00 应是 UTC 05:00（TZ 已钉死，无条件断言）
yes(localNaiveToUtcIso('2026-10-12T13:00:00'), '2026-10-12T05:00:00.000Z',
  '本地 13:00 → UTC 05:00Z')

/* ---- 7. 会话历史列表：后端 Z 输入按浏览器本地时区显示 ------------------ */
// 2026-11-09 实测：会话列表 API 返回 `2026-11-09T01:21:42Z`，Asia/Shanghai
// 浏览器应显示 09:21。now 固定在同一个本地日，避免用例只在运行当天成立；
// locale 显式传 zh-CN，避免 Node 默认 locale 造成环境相关假红。
const HISTORY_NOW = new Date('2026-11-09T15:00:00Z') // Asia/Shanghai 23:00
yes(formatHistoryTime('2026-11-09T01:21:42Z', HISTORY_NOW, 'zh-CN'), '09:21',
  'Z 输入在 UTC+8 显示本地 09:21')
// 跨本地日走日期分支，而不是错误地在 00:00 附近显示成次日的时间。
yes(formatHistoryTime('2026-11-09T01:21:42Z', new Date('2026-11-10T15:00:00Z'), 'zh-CN'),
  '2026/11/9', '非同一本地日显示本地日期')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
