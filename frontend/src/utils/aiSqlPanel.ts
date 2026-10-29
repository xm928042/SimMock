/**
 * AI 生成 SQL 面板的纯函数：四态判定 / 会话消息解析 / 捕获建议合并 / 历史项显示。
 *
 * ============================ 改这个文件后必须重跑 ============================
 *   cd frontend && node --experimental-strip-types scripts/ai-sql-panel.test.mts
 *   # 或整组一起跑（CI 的 `npm test` 跑的就是这条）：
 *   cd frontend && npm test
 * ===========================================================================
 *
 * ### 为什么这些要独立成文件（而不是留在 BankOpDialog 里）
 * 与 `utils/opCaptureRules.ts` 同一个理由：**面板的四态与合并规则是承重概念，
 * 却是纯数据变换**。留在组件里就没有能钉住它的断言，而这一片最容易出的两类错
 * 都只能靠断言发现：
 * 1) **静默覆盖**：`capture_suggestions` 里出现与已有行同名的变量名时，
 *    `addRule` 只会**再追加一行**（它从不覆盖），于是同一个变量名出现两次 ——
 *    界面上看不出任何异常，保存时后端也照收（`buildCaptureRules` 不查重名），
 *    运行期后写入的那条覆盖前一条，用户却在变量表里看到两行「同名变量」。
 * 2) **把没通过试运行的 SQL 喂进编辑器**：`run_ok=false` 的那一轮仍然带 SQL
 *    （第 2 轮修复失败时的产物），回填按钮必须按 `run_ok` 判，不能按「有没有 SQL」。
 *
 * 两条都在下面有断言；组件只做编排。
 *
 * 断言清单（128 条，八组）抄在 `scripts/ai-sql-panel.test.mts` 的头部。
 */

// 相对路径 + 显式 .ts：本文件被 scripts/ai-sql-panel.test.mts 直接 import，
// node --experimental-strip-types 既不认 @/ 别名，值导入也必须有扩展名
// （import type 会被擦除所以看不出问题，值导入会直接 ERR_MODULE_NOT_FOUND）。
import { parseUtc } from './datetime.ts'
import { i18n } from '../locales/index.ts'

/**
 * 取译文。**调用时**取（不是模块级常量）：常量在 import 时求值一次，切语言会冻结。
 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

/** 与后端 `_VAR_NAME_PATTERN` / `opCaptureRules.VAR_NAME_RE` 同一套判据（字母开头）。 */
const VAR_NAME_RE = /^[a-zA-Z_][a-zA-Z0-9_]*$/

/** 历史项标题上限：后端建会话时就是 `intent[:50]`，这里再兜一次（老数据可能更长）。 */
const TITLE_MAX = 50

// ---------------------------------------------------------------------------
// 一、四态
// ---------------------------------------------------------------------------

/**
 * 面板四态（规格 §4.6）。**承重**：`browse` 必须排在 `convId` 之前 ——
 * 浏览历史时 `convId` 同样非空（它就是被浏览的那个），判反了会让只读态显示成
 * 「可继续编辑」的可写态。
 *
 * | 态 | 触发 | 面板内容 |
 * |---|---|---|
 * | `closed` | 初始 / 回填后 / 手动收起 | 无 |
 * | `new` | 该 op 无历史 / 点「新开窗口」 | 空白输入框 |
 * | `last` | 该 op 有历史，再次点 ✦ | 最近一次会话的完整消息流 |
 * | `browse` | 点历史项 | 只读该会话，可「继续编辑」接上 |
 */
export type AiPanelMode = 'closed' | 'new' | 'last' | 'browse'

export function panelMode(o: { visible: boolean; convId: number; browsing: boolean }): AiPanelMode {
  if (!o.visible) return 'closed'
  if (o.browsing) return 'browse'
  // 必须要求**正整数**：会话 id 来自后端，是整数。脏数据（0.5 / NaN）落到
  // `o.convId > 0` 会被当成「已开会话」，然后拿它去拼 `/conversations/0.5/messages`
  // —— 得到一个 404 的历史态，比老实开新会话更坏。
  return Number.isInteger(o.convId) && o.convId > 0 ? 'last' : 'new'
}

// ---------------------------------------------------------------------------
// 二、会话列表（按操作过滤后的那一份）
// ---------------------------------------------------------------------------

export interface ConvBriefLike {
  id: number
  title?: string | null
  updated_at?: string | null
}

/**
 * 会话按「最近更新」倒序。
 *
 * 列表接口已经排过序了，这里**再排一次**是零成本的：面板的「上次记录 = 列表第一项」
 * 是一条承重等式，把正确性押在「后端一直这么排」上不值当（加个 limit 改个排序
 * 就静默变成「看到别的会话」）。updated_at 是**无时区标记的 UTC**，同格式下
 * 字典序 == 时间序，解析不出来的一律排到最后。
 */
export function sortConvsByRecency<T extends ConvBriefLike>(convs: T[]): T[] {
  return [...(convs || [])].sort((a, b) => {
    const ta = convTime(a.updated_at)
    const tb = convTime(b.updated_at)
    if (ta === tb) return b.id - a.id
    if (ta === 0) return 1
    if (tb === 0) return -1
    return tb - ta
  })
}

/**
 * 后端时间是**无时区标记的 UTC**（`str(datetime)` 形如 `2026-09-29 02:41:13`）。
 * 直接 `Date.parse` 会按本地时区解析，差 8 小时 —— 「3 分钟前」会变成「11 小时前」，
 * 而面板的时间正是用来判断「哪条是上次记录」的辅助线索。必须补 Z。
 *
 * 口径统一收口到 `utils/datetime.ts` 的 `parseUtc`：这里（以及
 * `AiAssistDrawer.parseUtc`）曾各抄一份判据，2026-10-12 排查时区 bug 时发现
 * 覆盖面最广的 `formatTime` 反而没补 Z —— 复制第三份的代价。现在只此一处。
 */
export function convTime(s?: string | null): number {
  if (!s) return 0
  const t = parseUtc(s).getTime()
  return Number.isNaN(t) ? 0 : t
}

const pad2 = (n: number) => (n < 10 ? `0${n}` : `${n}`)

/**
 * 历史项时间：60 秒内「刚刚」→ 分/小时前 → 昨天 HH:mm → 更早落到日期。
 *
 * **没有「今天 HH:mm」这一档**（曾经写过，随后删掉）：上面三档已把 <24h 全接住，
 * 而 ≥24h 的时间戳按定义就不可能是「今天」（夏令时让某天只有 23 小时也救不回来：
 * 差 24 小时的时刻必然落在昨天或更早）。一段永不渲染的分支比没有更坏 ——
 * 它会让人以为「今天的记录会显示成时刻」，从而对「3 小时前」这种显示感到意外。
 */
export function formatConvTime(s?: string | null, now: number = Date.now()): string {
  const t = convTime(s)
  // 解析不出来就**不显示**（返回空串），不编一个「刚刚」出来
  if (!t) return ''
  const d = new Date(t)
  const diff = Math.max(0, now - t)
  if (diff < 60_000) return tr('aiSqlPanel.justNow')
  if (diff < 3_600_000) return tr('aiSqlPanel.minutesAgo', { n: Math.floor(diff / 60_000) })
  if (diff < 86_400_000) return tr('aiSqlPanel.hoursAgo', { n: Math.floor(diff / 3_600_000) })
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  const today = new Date(now)
  // 日历减一天（不是减 86400 秒）：夏令时切换那天本地日长 23/25 小时，
  // 减 24 小时会算错「昨天」是哪天
  if (isSameLocalDay(d, new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1))) {
    return tr('aiSqlPanel.yesterdayAt', { time: hm })
  }
  if (d.getFullYear() === today.getFullYear()) {
    return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`
  }
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
}

function isSameLocalDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear()
    && a.getMonth() === b.getMonth()
    && a.getDate() === b.getDate()
}

/**
 * 历史项标题（首条意图）。**空标题给占位**而不是空串：一个没有字的历史项
 * 在列表里就是一块点不着的空白，用户会以为面板坏了。
 */
export function convTitle(c?: ConvBriefLike | null): string {
  const t = (c?.title || '').trim()
  if (!t) return tr('aiSqlPanel.untitledConv')
  return t.length > TITLE_MAX ? `${t.slice(0, TITLE_MAX)}…` : t
}

// ---------------------------------------------------------------------------
// 三、assistant 消息解析
// ---------------------------------------------------------------------------

export interface CaptureSuggestion { var: string; path: string }

/** 解析出来的一轮 assistant 结果（历史消息流里画的就是它）。 */
export interface SqlTurnView {
  sql: string
  explain: string
  suggestions: CaptureSuggestion[]
  /** 只有 `run_ok === true` 才允许回填 */
  runOk: boolean
  error: string
  attempts: number
}

interface TurnMeta {
  error?: string | null
  attempts?: number | null
}

function toSuggestion(x: unknown): CaptureSuggestion | null {
  if (!x || typeof x !== 'object' || Array.isArray(x)) return null
  const o = x as Record<string, unknown>
  const v = typeof o.var === 'string' ? o.var.trim() : ''
  const p = typeof o.path === 'string' ? o.path.trim() : ''
  if (!v || !p) return null
  return { var: v, path: p }
}

/**
 * 一条 assistant 消息 → 可展示的一轮结果。
 *
 * SQL 会话的 `content` 是 `{sql, explain, capture_suggestions, run_ok}` 的 JSON
 * （后端 `_append_messages` 的 kind=='sql' 分支），失败信息在 `meta.error`。
 * **解析失败不吞**：非 JSON 就把原文当 SQL 原文展示（runOk=false ⇒ 不可回填），
 * 宁可让用户看到一坨原始内容，也不要什么都不显示还标着「已生成」。
 */
export function parseSqlTurn(
  content?: string | null, meta?: TurnMeta | null,
): SqlTurnView {
  const out: SqlTurnView = {
    sql: '', explain: '', suggestions: [], runOk: false, error: '', attempts: 0,
  }
  let obj: Record<string, unknown> | null = null
  if (content) {
    try {
      const parsed: unknown = JSON.parse(content)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        obj = parsed as Record<string, unknown>
      }
    } catch { obj = null }
  }
  if (obj) {
    out.sql = typeof obj.sql === 'string' ? obj.sql : ''
    out.explain = typeof obj.explain === 'string' ? obj.explain : ''
    out.runOk = obj.run_ok === true
    out.suggestions = Array.isArray(obj.capture_suggestions)
      ? obj.capture_suggestions.map(toSuggestion).filter((s): s is CaptureSuggestion => !!s)
      : []
    if (typeof obj.error === 'string' && obj.error) out.error = obj.error
  } else {
    out.sql = content || ''
  }
  // meta 优先：SQL 会话的错误与轮数存在 meta，不在 content 里
  if (typeof meta?.error === 'string' && meta.error) out.error = meta.error
  const n = Number(meta?.attempts)
  out.attempts = Number.isFinite(n) && n > 0 ? Math.trunc(n) : 0
  return out
}

/** 轮数 = assistant 消息条数（用户消息不算「轮」）。 */
export function turnCount(messages: { role?: string }[] | null | undefined): number {
  return (messages || []).filter((m) => m?.role === 'assistant').length
}

/**
 * 这条流里**可回填**的那一轮：最近一条 `run_ok=true` 的 assistant。
 *
 * 为什么要「最近一条通过」而不是「最后一条」：修复轮失败时最后一条是 `run_ok=false`
 * 的产物（SQL 未必能跑），回填它等于把一段没验证过的 SQL 写进编辑器。
 * 一条都没通过时回填按钮置灰（`applyBackfill` 里有二次保险）。
 */
export function latestFillableTurn(turns: { role?: string; turn: SqlTurnView }[] | null | undefined) {
  const list = turns || []
  for (let i = list.length - 1; i >= 0; i--) {
    const t = list[i]
    if (t?.role === 'assistant' && t.turn.runOk && t.turn.sql.trim()) return t.turn
  }
  return null
}

// ---------------------------------------------------------------------------
// 四、回填：SQL 覆盖确认 + 捕获建议合并
// ---------------------------------------------------------------------------

/**
 * 覆盖已有 SQL 前要不要弹确认。
 *
 * **同文不弹**：内容一模一样时确认框只会教用户「每次都要点两下」。
 * 空编辑器/纯空白不弹（没有可覆盖的东西）。
 */
export function needsOverwriteConfirm(current: string | null | undefined, incoming: string): boolean {
  const cur = (current || '').trim()
  if (!cur) return false
  return cur !== (incoming || '').trim()
}

export type CaptureMergeAction = 'add' | 'conflict' | 'invalid'

export interface CaptureMergeRow extends CaptureSuggestion {
  action: CaptureMergeAction
}

export interface CaptureMergePlan {
  rows: CaptureMergeRow[]
  added: number
  /** 被跳过的条数（含下面三种），组件据此决定用 success 还是 warning 提示 */
  skipped: number
  conflictNames: string[]
  invalidNames: string[]
  /** 压根不是 `{var, path}` 形态的脏数据条数（连名字都没有，说不出是哪个） */
  malformed: number
}

/**
 * AI 的 `capture_suggestions` → 逐条「加 / 同名跳过 / 非法跳过」。
 *
 * 判重是**必须的**（不是锦上添花）：`addRule` 只追加不覆盖，同名建议会变成
 * 变量表里两行同名，保存后运行期后一条静默盖掉前一条，界面上完全看不出。
 * 规格 §4.6 要求「变量名冲突则跳过并提示，不静默覆盖」——这里就是那句话的实现。
 *
 * 判重只比**裸名**（trim 后逐字），不做大小写折叠：`Token` 与 `token` 在
 * JSONPath 捕获里是两个变量，替用户合并才是越权。
 * `global.` 前缀不同（`global.token` 与 `token` 也是两个变量），同样不算冲突。
 */
export function planCaptureMerge(
  existing: { var?: string | null }[] | null | undefined,
  suggestions: (unknown)[] | null | undefined,
): CaptureMergePlan {
  const seen = new Set<string>()
  for (const r of existing || []) {
    const v = (r?.var || '').trim()
    if (v) seen.add(v)
  }
  const rows: CaptureMergeRow[] = []
  const conflictNames: string[] = []
  const invalidNames: string[] = []
  let malformed = 0
  for (const s of suggestions || []) {
    const norm = toSuggestion(s)
    if (!norm) {
      malformed += 1
      rows.push({ var: '', path: '', action: 'invalid' })
      continue
    }
    if (!VAR_NAME_RE.test(norm.var)) {
      rows.push({ ...norm, action: 'invalid' })
      invalidNames.push(norm.var)
      continue
    }
    if (seen.has(norm.var)) {
      rows.push({ ...norm, action: 'conflict' })
      conflictNames.push(norm.var)
      continue
    }
    seen.add(norm.var)
    rows.push({ ...norm, action: 'add' })
  }
  return {
    rows,
    added: rows.filter((r) => r.action === 'add').length,
    skipped: rows.filter((r) => r.action !== 'add').length,
    conflictNames,
    invalidNames,
    malformed,
  }
}

/**
 * 回填了变量时的提示文案。
 *
 * **跳过必须说出来**（规格原文：不静默覆盖）：只报成功数会让用户以为
 * 「AI 建议了 3 个变量」就等于「变量表里多了 3 个」。
 * 一条都没加进、也没东西可说时返回空串（不弹无内容的提示）。
 */
export function captureMergeNote(plan: CaptureMergePlan): string {
  const parts: string[] = []
  if (plan.added > 0) parts.push(tr('aiSqlPanel.capturedAdded', { n: plan.added }))
  const nameSep = tr('aiSqlPanel.nameSep')
  if (plan.conflictNames.length) {
    parts.push(tr('aiSqlPanel.conflictNames', { list: plan.conflictNames.join(nameSep) }))
  }
  if (plan.invalidNames.length) {
    parts.push(tr('aiSqlPanel.invalidNames', { list: plan.invalidNames.join(nameSep) }))
  }
  if (plan.malformed > 0) parts.push(tr('aiSqlPanel.malformedSkipped', { n: plan.malformed }))
  return parts.join(tr('aiSqlPanel.itemSep'))
}

// ---------------------------------------------------------------------------
// 五、迟到响应被丢弃时的提示语
// ---------------------------------------------------------------------------

/**
 * 「这一轮被丢弃了，但用户找不找得到它」的提示语。
 *
 * 判据是**发起那一发**的操作编号（`sentOpId`），**不是**响应回来那一刻的当前编号。
 * 两件事实钉死了这一点：
 * 1. `op_id` 只在**建会话**那一发落库 —— 后端 `sql_assist` 是
 *    `if conv is None: AIConversation(..., op_id=payload.op_id)`，续用已有会话时
 *    压根不看 `op_id`（`frontend/src/api/bank.ts` 里的说明是同一句）。
 * 2. 「会不会出现在左列」只由那一列 `op_id` 决定 —— `loadAiConvs` 没有 op_id 就早退，
 *    列表接口也按 op_id 过滤。
 *
 * 拿**当前**编号判会在这一格上说假话（真实回归路径）：
 *   草稿 → 新开窗口 → 发送（建会话 901，`sentOpId=null`，在飞）→ 关面板 → 重置表单
 *   → **在飞期间保存操作**（落成 99，当前编号由 null 变 99）→ 迟到响应
 * 会话 901 落库时 `op_id=NULL`（建会话那一刻还没有编号，发不出去），
 * 左列按 `op_id=99` 过滤**永远列不到它** —— 说「那一轮还在历史里」就是骗人。
 *
 * 两档与「每一格都成立」的对应（`sentOpId` 就是那一发带没带 op_id）：
 * - `null`（发起时是草稿）⇒ 会话是 `op_id=NULL` 的孤儿，左列**此刻必然是空的**
 *   ⇒ 「保存这次操作后可在历史里找到它」。这句的兑现由待绑名单兜底：
 *   `rememberAiConv` 把这一轮记进去，保存时 `bindAiSessionsToOp` 逐个补绑。
 * - 正整数（发起时操作已保存）⇒ 会话建在那个操作名下，而这一档里可达的会话全都
 *   带着 `op_id`（新建那一发带了编号 / 从左列点进来的 / 本次弹窗保存时已补绑的），
 *   那个操作也还在库里（弹窗开着删不掉它，删操作是另一个入口，且删操作会连带删掉
 *   绑在它名下的会话）⇒ 「那一轮还在历史里」属实。
 *
 * **唯一的缝隙**（不为它单开一档，写在这里备查）：那次保存的补绑整体失败（PATCH 404）
 * 时，会话仍是孤儿而编号已经存在。那一刻用户已经看到「AI 记录没能关联到这个操作」的
 * 告警，且它仍留在待绑名单里、下次保存会重试 —— 为一个已经被说过一次的失败再开一档，
 * 只会多出一句更长但同样无法兑现的承诺。
 */
export function discardTurnHint(sentOpId: number | null): string {
  // 判「带没带编号」而不是判 truthy：脏值（undefined / NaN / 0 / 负数）一律归到
  // 「没带」那一档 —— 那一档的承诺由待绑名单兜底，不依赖这个判据本身。
  const bound = typeof sentOpId === 'number' && Number.isInteger(sentOpId) && sentOpId > 0
  return tr('aiSqlPanel.discarded', {
    tail: bound ? tr('aiSqlPanel.discardedInHistory') : tr('aiSqlPanel.discardedAfterSave'),
  })
}

// ---------------------------------------------------------------------------
// 六、迟到响应的立即补绑：绑不绑、绑到哪条操作
// ---------------------------------------------------------------------------

export interface LateBindInput {
  /** 那一发**发起时**的操作编号（= 后端建会话那一发带没带 op_id），判据与 `discardTurnHint` 同源 */
  sentOpId: number | null
  /** 那一发的弹窗代号（`aiBindEpoch`） */
  epoch: number
  /** 现在的弹窗代号 */
  curEpoch: number
  /** 这一代弹窗**已经保存下来**的操作编号；null = 这一代从没保存过（没有 op_id 可绑） */
  savedOpId: number | null
}

/** 「是操作编号」判据：只有**正整数**才算（0 / 负数 / 小数 / NaN 一律不算）。 */
function isOpId(v: unknown): v is number {
  return typeof v === 'number' && Number.isInteger(v) && v > 0
}

/**
 * 迟到响应到达时，要不要**立刻**补绑 `op_id`，以及绑到哪条操作上。返回 op_id，不绑返回 null。
 *
 * ## 为什么需要这一步
 * `discardTurnHint` 那一档承诺「保存这次操作后可在历史里找到它」，兑现它的只有补绑。
 * 而**保存恰好发生在生成飞行途中**时，那次保存会把弹窗关掉，下一次打开时
 * `modelValue` watch 清空待绑名单（`aiSessionConvIds`）—— 于是这一轮刚记进去的会话
 * 再没有机会被 `bindAiSessionsToOp` 绑上，永久停在 `op_id=NULL`，界面上永远列不出来：
 * 用户看到的是一句**已经保存过**却兑现不了的话。补绑要提前到响应到达的那一刻。
 *
 * ## 判据（缺一不可，返回非 null 的条件）
 * 1. `sentOpId` **不是**正整数 ⇒ 不绑。那一发已经带过编号，会话建在那个操作名下
 *    （`sql_assist` 只在 `if conv is None` 时写 op_id），不需要也不会被搬走。
 * 2. `epoch === curEpoch` ⇒ 同一代弹窗。代次对不上就是**别的操作**的弹窗，
 *    那时表单里的编号是另一条操作的，绑过去等于把上一条操作的对话挂到新操作名下
 *    （用户会在左列里看到别的操作的对话，删也不是自己那条）。
 * 3. `savedOpId` 是正整数 ⇒ 有一代确实保存过，才有 op_id 可绑。
 *    飞行途中**没保存**就关掉弹窗的那一格，操作压根不存在，绑不了。
 *
 * ## 三个「不绑」的方向
 * - 判据 1 不成立：已在正确的名下，绑是多余的（多一次 PATCH 还会掩盖真正的失败）。
 * - 判据 2 不成立：**宁可漏绑也不绑错** —— 绑错的代价（别的操作的对话出现在左列里）
 *   比漏绑（这一轮列不出来，用户看到那句已经说过一次的告警）大，且不可自愈。
 * - 判据 3 不成立：没有可绑的目标。
 *
 * ## 脏值一律按「最保守的那一档」处理
 * `sentOpId` 脏（0 / 负数 / 小数 / NaN / undefined）归到**「没带」** ⇒ 可能真绑对了，
 * 因为补绑是幂等的（后端 `conv.op_id = payload.op_id` 无条件赋值，绑同值即 no-op），
 * 与 `discardTurnHint` 把同一批脏值归到「保存后」档是同一条道理。
 * `savedOpId` 脏则归到**「没保存」** ⇒ 不绑。
 * 代次判据**判不出来**（undefined / NaN：`NaN !== NaN`）⇒ 不绑。
 */
export function lateBindOpId(o: LateBindInput): number | null {
  if (isOpId(o.sentOpId)) return null      // 那一发已经带过编号：已在正确的名下
  if (o.epoch !== o.curEpoch) return null  // 跨代次：不是本次弹窗，绝不碰
  return isOpId(o.savedOpId) ? o.savedOpId : null
}
