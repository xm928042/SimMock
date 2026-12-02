/**
 * 数据银行操作弹窗：SQL 覆盖确认 + 捕获建议合并的纯函数。
 *
 * 这是数据银行操作回填判据的唯一实现（BankOpDialog 与 AI 动作卡共用）。
 * 历史上曾有一份面板侧副本；统一后副本只 re-export 本文件，旧面板下线时
 * 一并删除，不再保留第二份实现。
 *
 * cd frontend && node --experimental-strip-types scripts/bank-op-form-apply.test.mts
 * # 或整组一起跑（CI 的 `npm test` 跑的就是这条）：
 * cd frontend && npm test
 * ===========================================================================
 *
 * 两条承重判据（离开组件单独成文件，就是为了能钉住它们）：
 * 1) **同名静默覆盖**：`addRule` 只追加不覆盖，同名建议会变成变量表里两行同名；
 * 保存后运行期后写入的盖掉前一条，界面完全看不出。判重只比裸名 trim 后逐字，
 * 不折叠大小写、不把 `global.` 前缀当同一个变量。
 * 2) **覆盖已有 SQL 前必须确认**：空表单/同文不弹，其余一律弹，绝不静默覆盖。
 *
 * 相对路径都带显式 .ts：scripts/ 下的守卫用 node --experimental-strip-types
 * 直接 import 真实源文件，值导入缺扩展名会 ERR_MODULE_NOT_FOUND。
 */
import { i18n } from '../locales/index.ts'

/** 取译文。**调用时**取（不是模块级常量）：常量在 import 时求值一次，切语言会冻结。 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

/** 与后端 `_VAR_NAME_PATTERN` / `opCaptureRules.VAR_NAME_RE` 同一套判据（字母开头）。 */
const VAR_NAME_RE = /^[a-zA-Z_][a-zA-Z0-9_]*$/

export interface CaptureSuggestion { var: string; path: string }

/** 捕获建议归一化：JSON 与纯文本解析共用这一份判据。 */
export function toSuggestion(x: unknown): CaptureSuggestion | null {
  if (!x || typeof x !== 'object' || Array.isArray(x)) return null
  const o = x as Record<string, unknown>
  const v = typeof o.var === 'string' ? o.var.trim() : ''
  const p = typeof o.path === 'string' ? o.path.trim() : ''
  if (!v || !p) return null
  return { var: v, path: p }
}

/**
 * 覆盖已有 SQL 前要不要弹确认。
 *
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
