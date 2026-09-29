/**
 * AI 面板四态 + 回填合并的断言。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/ai-sql-panel.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================ 断言清单（8 组 / 128 条）============================
 *   1) 四态判定（12，含 browse 优先于 convId 这条承重次序）
 *   2) 会话排序与时间显示（28，含无时区标记 UTC 这条 8 小时陷阱）
 *   3) assistant 消息解析（32，含非 JSON / 脏 meta 不吞不炸）
 *   4) 可回填轮次判定（7，含「最后一条失败不能用上一条通过顶替」的形状）
 *   5) 覆盖确认判据（9）
 *   6) 捕获建议合并（16，含同名追加 = 静默覆盖这条数据正确性防线）
 *   7) 丢弃分支提示语（6，含「判据必须是发起时的编号」这条回归）
 *   8) 迟到响应立即补绑的判据（18，含三个方向各一格 + 脏值 + 单槽/代次键的判别力）
 *
 * 各组条数与下面的 `// ---- N) …（条数）----` 一律对得上，改断言时同步改这两处：
 * 清单与实际条数对不上时，谁也说不清哪套数字是真的，这个文件唯一的职责就废了。
 * 编号在组内连续递增。
 * ===========================================================================
 */
import {
  captureMergeNote,
  convTime,
  convTitle,
  discardTurnHint,
  formatConvTime,
  lateBindOpId,
  latestFillableTurn,
  needsOverwriteConfirm,
  panelMode,
  parseSqlTurn,
  planCaptureMerge,
  sortConvsByRecency,
  turnCount,
} from '../src/utils/aiSqlPanel.ts'

let fails = 0
let pass = 0

function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else {
    pass++
    console.log(`✓ ${label}`)
  }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

// ---- 1) 四态判定（12）----
{
  eq(panelMode({ visible: false, convId: 0, browsing: false }), 'closed', '1.1 关闭态：初始（无 conv、无 browse）')
  eq(panelMode({ visible: false, convId: 7, browsing: true }), 'closed', '1.2 关闭态优先于任何标记（回填后）')
  eq(panelMode({ visible: true, convId: 0, browsing: false }), 'new', '1.3 新会话：该 op 无历史')
  eq(panelMode({ visible: true, convId: 0, browsing: true }), 'browse', '1.4 新会话 + browse 残留 = 浏览态（防御：切换路径漏清标志）')
  eq(panelMode({ visible: true, convId: 7, browsing: false }), 'last', '1.5 上次记录：有 conv 且非浏览')
  eq(panelMode({ visible: true, convId: 7, browsing: true }), 'browse', '1.6 ★浏览态优先于 convId（承重次序）')
  eq(panelMode({ visible: true, convId: -1, browsing: false }), 'new', '1.7 负 convId 视作无（新库脏数据不炸）')
  eq(panelMode({ visible: true, convId: 0.5, browsing: false }), 'new', '1.8 小数 convId 不算已开（>0 判定）')
  eq(panelMode({ visible: true, convId: 1, browsing: false }), 'last', '1.9 convId=1 也算有会话（不以 2 起）')
  yes(typeof panelMode({ visible: true, convId: 0, browsing: false }) === 'string', '1.10 返回字符串（模板直接渲染）')
  eq([panelMode({ visible: false, convId: 0, browsing: false }), panelMode({ visible: true, convId: 0, browsing: false })],
    ['closed', 'new'], '1.11 关闭→打开：态迁移是 新会话')
  eq([panelMode({ visible: true, convId: 3, browsing: false }), panelMode({ visible: false, convId: 0, browsing: false })],
    ['last', 'closed'], '1.12 回填后的迁移：上次记录 → 关闭')
}

// ---- 2) 会话排序与时间显示（28）----
{
  eq(convTime('2026-09-29 02:41:13'), Date.UTC(2026, 8, 29, 2, 41, 13), '2.1 无时区标记按 UTC 解析（不是本地时区）')
  eq(convTime('2026-09-29T02:41:13Z'), Date.UTC(2026, 8, 29, 2, 41, 13), '2.2 带 Z 照常')
  eq(convTime('2026-09-29T02:41:13+00:00'), Date.UTC(2026, 8, 29, 2, 41, 13), '2.3 带 +00:00 照常')
  eq(convTime('2026-09-29T10:41:13+08:00'), Date.UTC(2026, 8, 29, 2, 41, 13), '2.4 带 +08:00 按真实偏移解析')
  eq(convTime(null), 0, '2.5 null → 0')
  eq(convTime(''), 0, '2.6 空串 → 0')
  eq(convTime('不是时间'), 0, '2.7 脏数据 → 0（不返回 NaN 让下游排序炸）')
  eq(convTime(undefined), 0, '2.8 undefined → 0')

  // 「今天/昨天/今年内」三档都按**本地时区**显示，所以断言不能写死偏移量。
  // 手法：输入 = 把目标时间戳的 **UTC 分量**写成 naive 串（这正是后端 `str(datetime)`
  // 的形态）；期望 = 同一个时间戳的**本地分量**。于是「输入 naive → 解析 → 本地渲染」
  // 这条链在两端都被钉住，且在任何 TZ（含半小时偏移区与 DST 切换前后）都成立。
  const pad2 = (n: number) => (n < 10 ? `0${n}` : `${n}`)
  const naiveUtc = (ms: number) => {
    const d = new Date(ms)
    return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())} `
      + `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}:${pad2(d.getUTCSeconds())}`
  }
  const hhmmLocal = (ms: number) => {
    const d = new Date(ms)
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  }
  const at = (y: number, m: number, d: number, h: number, mi: number) => new Date(y, m, d, h, mi, 0).getTime()
  const now = at(2026, 8, 29, 12, 0)
  const back = (ms: number) => now - ms
  eq(formatConvTime(naiveUtc(back(30_000)), now), '刚刚', '2.9 60 秒内「刚刚」')
  eq(formatConvTime(naiveUtc(back(2 * 60_000)), now), '2 分钟前', '2.10 分钟档')
  eq(formatConvTime(naiveUtc(back(3 * 3_600_000)), now), '3 小时前', '2.11 同一天内的 3 小时前也走小时档，不显示时刻')
  eq(formatConvTime(naiveUtc(back(25 * 60_000)), now), '25 分钟前', '2.12 25 分钟前走分钟档（今天 HH:mm 档不可达）')
  const yday = at(2026, 8, 28, 11, 35)
  eq(formatConvTime(naiveUtc(yday), now), `昨天 ${hhmmLocal(yday)}`, '2.13 昨天（按日历减一天，跨 DST 也准）')
  const thisYear = at(2026, 5, 15, 10, 30)
  eq(formatConvTime(naiveUtc(thisYear), now), `06-15 ${hhmmLocal(thisYear)}`, '2.14 今年内不重复年份')
  const lastYear = at(2025, 5, 15, 10, 30)
  eq(formatConvTime(naiveUtc(lastYear), now), '2025-06-15', '2.15 跨年给完整日期（无时刻）')
  eq(formatConvTime('脏数据', now), '', '2.16 解析不出来不编时间（空串）')
  eq(formatConvTime(null, now), '', '2.17 null 不编时间')
  eq(formatConvTime(naiveUtc(back(59 * 60_000 + 59_000)), now), '59 分钟前', '2.18 59 分 59 秒仍走分钟档')
  eq(formatConvTime(naiveUtc(back(24 * 3_600_000)), now), `昨天 ${hhmmLocal(back(24 * 3_600_000))}`, '2.19 恰好 24 小时前 = 昨天（不是「24 小时前」）')
  yes(formatConvTime(naiveUtc(now + 3_600_000), now) === '刚刚', '2.20 未来时间不显示负数（后端时钟超前时兜底）')

  const sorted = sortConvsByRecency([
    { id: 1, title: '旧', updated_at: '2026-09-20 03:30:00' },
    { id: 2, title: '新', updated_at: '2026-09-29 03:30:00' },
    { id: 3, title: '中', updated_at: '2026-09-25 03:30:00' },
  ])
  eq(sorted.map((c) => c.id), [2, 3, 1], '2.21 倒序（新→旧）')
  eq(sortConvsByRecency([
    { id: 7, title: '无时间', updated_at: null },
    { id: 8, title: '有时间', updated_at: '2026-09-29 03:30:00' },
  ]).map((c) => c.id), [8, 7], '2.22 无时间的排最后（不假装它是最新）')
  eq(sortConvsByRecency([
    { id: 1, title: 'a', updated_at: '2026-09-29 03:30:00' },
    { id: 2, title: 'b', updated_at: '2026-09-29 03:30:00' },
  ]).map((c) => c.id), [2, 1], '2.23 时间相同按 id 倒序（稳定可预期）')
  yes(sortConvsByRecency([]).length === 0, '2.24 空数组不炸')
  eq(convTitle({ id: 1, title: '查最近 10 个注册用户' }), '查最近 10 个注册用户', '2.25 短标题原样')
  eq(convTitle({ id: 1, title: 'x'.repeat(80) }), `${'x'.repeat(50)}…`, '2.26 长标题截到 50 字 + 省略号')
  eq(convTitle({ id: 1, title: '   ' }), '（无标题会话）', '2.27 空白标题给占位（不留点不着的空白行）')
  eq(convTitle(null), '（无标题会话）', '2.28 null 条目给占位')
}

// ---- 3) assistant 消息解析（32）----
{
  const ok = parseSqlTurn(JSON.stringify({
    sql: 'SELECT id FROM users LIMIT 10',
    explain: '按创建时间倒序取 10 条',
    capture_suggestions: [{ var: 'first_id', path: '$.rows[0].id' }],
    run_ok: true,
  }), { attempts: 2 })
  eq(ok.sql, 'SELECT id FROM users LIMIT 10', '3.1 sql 解析')
  eq(ok.explain, '按创建时间倒序取 10 条', '3.2 explain 解析')
  eq(ok.runOk, true, '3.3 run_ok=true')
  eq(ok.attempts, 2, '3.4 轮数来自 meta')
  eq(ok.suggestions, [{ var: 'first_id', path: '$.rows[0].id' }], '3.5 捕获建议解析')
  eq(ok.error, '', '3.6 无错误为空串（不是 undefined）')

  const bad = parseSqlTurn(JSON.stringify({
    sql: 'SELECT 1', run_ok: false,
  }), { error: 'You have an error in your SQL syntax', attempts: 3 })
  eq(bad.runOk, false, '3.7 run_ok=false 不可回填')
  eq(bad.error, 'You have an error in your SQL syntax', '3.8 错误来自 meta')
  eq(bad.attempts, 3, '3.9 失败轮数保留')
  eq(bad.suggestions, [], '3.10 缺 capture_suggestions 视作空数组')

  const raw = parseSqlTurn('SELECT * FROM users', null)
  eq(raw.sql, 'SELECT * FROM users', '3.11 ★非 JSON 原文当 SQL 展示（不吞内容）')
  eq(raw.runOk, false, '3.12 非 JSON 一律不可回填')
  eq(raw.error, '', '3.13 非 JSON 不编错误信息')

  eq(parseSqlTurn('', null).sql, '', '3.14 空 content 不炸')
  eq(parseSqlTurn(null, null).sql, '', '3.15 null content 不炸')
  eq(parseSqlTurn('[]', null).sql, '[]', '3.16 数组 content 当原文（不当作对象解）')
  eq(parseSqlTurn('"abc"', null).sql, '"abc"', '3.17 标量 JSON 当原文')
  eq(parseSqlTurn('null', null).sql, 'null', '3.18 JSON null 当原文')

  const dirty = parseSqlTurn(JSON.stringify({
    sql: 123, explain: null, run_ok: 'yes',
    capture_suggestions: [{ var: 'a' }, { var: '', path: '$.x' }, null, 'x', { var: 'b', path: ' $.y ' }],
  }), { attempts: '3', error: '' })
  eq(dirty.sql, '', '3.19 非字符串 sql → 空串（不把 123 画进代码框）')
  eq(dirty.explain, '', '3.20 null explain → 空串')
  eq(dirty.runOk, false, "3.21 run_ok='yes'（字符串）不算通过")
  eq(dirty.suggestions, [{ var: 'b', path: '$.y' }], '3.22 建议逐条过滤：缺 path/空 var/非对象都丢，剩下的 trim')
  eq(dirty.attempts, 3, "3.23 attempts='3' 字符串也认（后端 int，脏数据不炸）")
  eq(dirty.error, '', '3.24 meta.error 空串不覆盖 content 的 error')
  eq(parseSqlTurn('{}', { attempts: -5 }).attempts, 0, '3.25 负轮数归零')
  eq(parseSqlTurn('{}', { attempts: 2.9 }).attempts, 2, '3.26 小数轮数截断')
  eq(parseSqlTurn(JSON.stringify({ error: 'content 里的错误' }), null).error, 'content 里的错误', '3.27 content 自带 error 也认（双保险）')
  eq(parseSqlTurn(JSON.stringify({ capture_suggestions: 'nope' }), null).suggestions, [], '3.28 capture_suggestions 非数组 → 空')
  eq(turnCount([{ role: 'user' }, { role: 'assistant' }, { role: 'assistant' }]), 2, '3.29 轮数 = assistant 条数')
  eq(turnCount([]), 0, '3.30 空流 0 轮')
  eq(turnCount(null), 0, '3.31 null 流 0 轮')
  eq(parseSqlTurn('{"sql":"S","run_ok":true}', { error: 'meta 优先' }).error, 'meta 优先', '3.32 meta.error 覆盖 content.error')
}

// ---- 4) 可回填轮次判定（7）----
{
  const t = (sql: string, runOk: boolean) => parseSqlTurn(JSON.stringify({ sql, run_ok: runOk }), null)
  eq(latestFillableTurn([
    { role: 'assistant', turn: t('SELECT 1', true) },
    { role: 'user', turn: t('SELECT 1', true) },
  ])?.sql, 'SELECT 1', '4.1 忽略 user 消息')
  eq(latestFillableTurn([
    { role: 'assistant', turn: t('SELECT 1', true) },
    { role: 'assistant', turn: t('SELECT 2', false) },
  ])?.sql, 'SELECT 1', '4.2 ★最后一条未通过 → 取上一条通过的')
  eq(latestFillableTurn([{ role: 'assistant', turn: t('SELECT 1', false) }]), null, '4.3 一条都没通过 → 不可回填（按钮置灰）')
  eq(latestFillableTurn([{ role: 'assistant', turn: t('   ', true) }]), null, '4.4 SQL 只有空白 → 不可回填')
  eq(latestFillableTurn([]), null, '4.5 空流 → null')
  eq(latestFillableTurn(null), null, '4.6 null 流 → null')
  eq(latestFillableTurn([{ role: 'assistant', turn: t('SELECT 1', true) }, { role: 'assistant', turn: t('SELECT 2', true) }])?.sql,
    'SELECT 2', '4.7 多条通过 → 取最近一条')
}

// ---- 5) 覆盖确认判据（9）----
{
  yes(needsOverwriteConfirm('SELECT 1', 'SELECT 2'), '5.1 已有非空 SQL 且不同 → 弹确认')
  yes(!needsOverwriteConfirm('', 'SELECT 2'), '5.2 编辑器空 → 不弹')
  yes(!needsOverwriteConfirm('   \n ', 'SELECT 2'), '5.3 只有空白 → 不弹（视作空）')
  yes(!needsOverwriteConfirm(null, 'SELECT 2'), '5.4 null → 不弹')
  yes(!needsOverwriteConfirm(undefined, 'SELECT 2'), '5.5 undefined → 不弹')
  yes(!needsOverwriteConfirm('SELECT 2', 'SELECT 2'), '5.6 同文 → 不弹（不教用户多点一次）')
  yes(!needsOverwriteConfirm('  SELECT 2  ', 'SELECT 2'), '5.7 仅首尾空白差异 → 不弹')
  yes(needsOverwriteConfirm('SELECT 2', 'SELECT 2;'), '5.8 差一个分号也要弹（内容确实变了）')
  yes(needsOverwriteConfirm('SELECT 2', 'SELECT 2 /* 改 */'), '5.9 注释差异算变化')
}

// ---- 6) 捕获建议合并（16）----
{
  const sug = (list: unknown[]) => list
  const p = planCaptureMerge([{ var: 'token' }], sug([{ var: 'user_id', path: '$.rows[0].id' }]))
  eq(p.added, 1, '6.1 不同名 → 加')
  eq(p.skipped, 0, '6.2 无跳过')
  eq(p.rows[0].action, 'add', '6.3 行动作 = add')
  eq(captureMergeNote(p), '已回填 1 个变量', '6.4 提示只报加了几条')

  const c = planCaptureMerge([{ var: 'token' }], sug([{ var: 'token', path: '$.x' }, { var: 'sid', path: '$.y' }]))
  eq(c.added, 1, '6.5 同名跳过、无冲突的照加')
  eq(c.conflictNames, ['token'], '6.6 冲突名字被点名')
  eq(captureMergeNote(c), '已回填 1 个变量；同名未覆盖：token', '6.7 ★提示必须点名跳过了谁')

  eq(planCaptureMerge([{ var: 'token' }], sug([{ var: ' token ', path: '$.x' }])).rows[0].action,
    'conflict', '6.8 判重前 trim（表格里名字常有空格）')
  eq(planCaptureMerge([{ var: 'Token' }], sug([{ var: 'token', path: '$.x' }])).rows[0].action,
    'add', '6.9 大小写不同不算冲突（两个变量）')
  eq(planCaptureMerge([{ var: 'global.token' }], sug([{ var: 'token', path: '$.x' }])).rows[0].action,
    'add', '6.10 global. 前缀不同不算冲突（两个变量）')
  eq(planCaptureMerge([], sug([{ var: 'a', path: '$.a' }, { var: 'a', path: '$.b' }])).rows.map((r) => r.action),
    ['add', 'conflict'], '6.11 建议内部自己重名：先到先得，后一条跳过')
  eq(planCaptureMerge([], sug([{ var: '1bad', path: '$.a' }, { var: 'has space', path: '$.b' }])).invalidNames,
    ['1bad', 'has space'], '6.12 非法名逐个点名（字母开头、仅字母数字下划线）')
  eq(planCaptureMerge([], sug([null, 'x', {}, { var: 'ok', path: '$.ok' }])).malformed, 3, '6.13 脏数据条数单独计')
  const allConflict = planCaptureMerge([{ var: 'token' }, { var: 'sid' }], sug([
    { var: 'token', path: '$.x' }, { var: 'sid', path: '$.y' },
  ]))
  eq(allConflict.added, 0, '6.14 全部同名 → 一条都不加')
  eq(captureMergeNote(allConflict), '同名未覆盖：token、sid', '6.15 ★一条都没加时也必须说清跳过了谁')
  eq(captureMergeNote(planCaptureMerge([], [])), '', '6.16 什么都没有 → 空串（不弹无内容提示）')
}

// ---- 7) 丢弃分支提示语（6）----
{
  // 判据是**发起时**的操作编号：建会话那一发有没有带上 op_id。那一发的编号为 null
  // （发起时还是草稿）⇒ 会话落成 op_id=NULL 的孤儿，左列此刻必然空的 ⇒ 只能承诺
  // 「保存后能找到」；非 null ⇒ 会话建在那个操作名下 ⇒ 「还在历史里」属实。
  const inHistory = '这次生成属于别的会话，已丢弃；那一轮还在历史里'
  const afterSave = '这次生成属于别的会话，已丢弃；保存这次操作后可在历史里找到它'
  eq(discardTurnHint(null), afterSave, '7.1 ★发起时是草稿（sentOpId=null）→ 说「保存后可在历史里找到」')
  yes(!/还在历史里/.test(discardTurnHint(null)), '7.2 ★草稿那一档绝不说「还在历史里」（左列此刻必空）')
  eq(discardTurnHint(99), inHistory, '7.3 发起时操作已保存 → 说「那一轮还在历史里」')
  yes(!/保存这次操作后/.test(discardTurnHint(99)), '7.4 已保存那一档不说「保存后」（操作早就存过了）')
  // 脏值一律归到「没带编号」那一档：那一档的承诺由待绑名单兜底，不依赖这个判据本身。
  eq([discardTurnHint(undefined as unknown as number | null), discardTurnHint(0)],
    [afterSave, afterSave], '7.5 undefined / 0 → 归到「保存后」档（不猜）')
  eq([discardTurnHint(NaN), discardTurnHint(-1), discardTurnHint(1.5)],
    [afterSave, afterSave, afterSave], '7.6 NaN / 负数 / 小数 → 同样归到「保存后」档')
}

// ---- 8) 迟到响应立即补绑的判据（18）----
{
  // 三道判据：那一发带没带编号 / 是不是同一代弹窗 / 这一代保存过没有。
  // 记法：{sentOpId, epoch, curEpoch, savedOpId} → 返回 op_id 或 null。
  const B = (p: Partial<Parameters<typeof lateBindOpId>[0]> = {}) =>
    lateBindOpId({ sentOpId: null, epoch: 4, curEpoch: 4, savedOpId: 99, ...p })

  // ---- 该绑的那一格（本次要修的）----
  eq(B(), 99, '8.1 ★★草稿发起、在飞期间保存了 → 绑到刚保存出来的那条操作')
  eq(B({ savedOpId: 1 }), 1, '8.2 判的是「保存出来的编号」，不是碰巧等于某个常量')

  // ---- 三个「不绑」的方向 ----
  eq(B({ savedOpId: null }), null, '8.3 ★飞行途中没保存就关掉弹窗 → 不绑（操作还不存在，没有 op_id 可绑）')
  eq(B({ savedOpId: undefined as unknown as number | null }), null, '8.3b undefined 的 savedOpId 与 null 同义')
  eq(B({ curEpoch: 5 }), null, '8.4 ★★弹窗已被换掉（代次对不上）→ 不绑（宁可漏绑也不绑错）')
  eq(B({ epoch: 3, curEpoch: 5 }), null, '8.4b 跨代次：迟到的响应来自更早的一代，不碰')
  eq(B({ sentOpId: 99 }), null, '8.5 ★那一发已经带过编号 → 不绑（会话已建在那个操作名下）')
  eq(B({ sentOpId: 11, savedOpId: 99 }), null, '8.5b 带过别的编号也一样不绑（判据是「带没带」，不是「等不等于」）')

  // ---- 三个方向同时不成立时，以「不绑」为准（顺序无关）----
  eq(B({ sentOpId: 99, curEpoch: 5, savedOpId: null }), null, '8.6 三个方向全否 → 不绑')

  // ---- 脏值：sentOpId 一律当「没带」（可能真绑对了，补绑幂等），savedOpId 一律当「没保存」 ----
  eq([B({ sentOpId: 0 }), B({ sentOpId: -1 }), B({ sentOpId: 1.5 }), B({ sentOpId: NaN })],
    [99, 99, 99, 99], '8.7 sentOpId 脏值（0/负数/小数/NaN）→ 当作「没带」⇒ 照绑（与 7.6 同一条道理）')
  eq(B({ sentOpId: undefined as unknown as number | null }), 99, '8.7b undefined 的 sentOpId 同上')
  eq([B({ savedOpId: 0 }), B({ savedOpId: -1 }), B({ savedOpId: 1.5 }), B({ savedOpId: NaN })],
    [null, null, null, null], '8.8 savedOpId 脏值（0/负数/小数/NaN）→ 当作「没保存」⇒ 不绑（没有可绑的目标）')

  // ---- 代次判据「判不出来」时也不绑（NaN !== NaN）----
  eq(B({ epoch: NaN, curEpoch: NaN }), null, '8.9 代次都是 NaN → 判不出同一代 ⇒ 不绑')
  eq(B({ curEpoch: undefined as unknown as number }), null, '8.9b curEpoch 缺失 → 同样不绑')

  // ---- 两个「不」的方向各自的可达形状（回归保护：判据被谁先写谁后写都不影响结论）----
  eq(B({ sentOpId: null, curEpoch: 4, savedOpId: 99 }), 99, '8.10 同代次 + 没带编号 + 保存过 → 绑（三个判据缺一不可，这里是唯一成立的组合）')

  // ---- 键必须是**代次**而不是单槽：钉住真正能区分两者的那个形状 ----
  //
  // 单槽与代次键的差别**不在这个纯函数里**（`savedOpId` 是它收到的入参，函数无从知道
  // 它是从哪张表来的），差别在**调用点怎么取这个值**：组件是
  // `aiSavedOpByEpoch.get(epoch)`（键 = 代次），单槽只有一个格子、存「最近一次保存落成的
  // 编号」。所以下面把这一步也照组件那样建出来，让两种取法跑**同一个形状**。
  {
    // 形状（组件里真实可达的一条线）：第 2 代弹窗保存出了操作 99；第 3 代弹窗开了个草稿就
    // 发起一轮生成（建会话 901，飞行途中**没有保存**），响应回来时弹窗还没关、代次还是 3。
    const savedByEpoch = new Map<number, number>([[2, 99]])   // 组件的 aiSavedOpByEpoch
    /** 照组件那样取「发起那一代保存出过哪条」；single=true 即单槽实现（不管哪一代都用最后一个） */
    const lateBind = (epoch: number, curEpoch: number, single = false) => lateBindOpId({
      sentOpId: null, epoch, curEpoch,                      // 草稿发起（没带编号）· 同代次
      savedOpId: (single ? [...savedByEpoch.values()].pop() : savedByEpoch.get(epoch)) ?? null,
    })

    eq(lateBind(3, 3), null,
      '8.11 ★★上一代保存过、本代从没保存过 ⇒ 按代次查表查不到 ⇒ 不绑（宁可这一轮仍是孤儿）')
    eq(lateBind(3, 3, true), 99,
      '8.11b ★★同一个形状在单槽下会返回 99：把这条草稿的对话挂到上一条操作名下。8.11 与 8.11b 的差就是「键必须是代次」的全部 —— 把调用点换成单槽，8.11 立刻变红')
  }
  {
    // ★ 旧理由那个形状**区分不了两者**，别再拿它当理由：第 1 代在飞时保存出了 99、
    // 关掉重开又保存出 100；第 1 代那一发回来时 curEpoch 已经是 2 ⇒ 跨代次判据先挡住，
    // 单槽与代次键**结论相同**。这条同时钉住判据的次序（代次闸在 savedOpId 之前）。
    const twoGens = new Map<number, number>([[1, 99], [2, 100]])
    const oldShape = (single: boolean) => lateBindOpId({
      sentOpId: null, epoch: 1, curEpoch: 2,
      savedOpId: (single ? [...twoGens.values()].pop() : twoGens.get(1)) ?? null,
    })
    eq([oldShape(false), oldShape(true)], [null, null],
      '8.11c 「上一代在飞时保存了、关掉重开又保存了另一条」在单槽与代次键下结论相同（跨代次判据先挡住）—— 当年的理由钉不住任何实现')
  }
}

console.log(fails ? `\n${pass} 条断言：${pass} 通过, ${fails} 失败` : `\n${pass} 条断言全部通过`)
process.exit(fails ? 1 : 0)
