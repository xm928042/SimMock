/**
 * provider `addCaptureDrafts` 的编排层。
 *
 * 设计 §3.5 / §5：变量推荐只能追加为**未保存草稿行**，有新增时切到变量区并聚焦；
 * 同名/非法建议必须跳过并提示，不得静默。这里把「加行 → 聚焦 → 提示」收成
 * 一个可执行函数：
 * 组件 provider 只注入 UI 副作用（addRule / focus / ElMessage），不复制判据；
 * 判重与文案仍复用 的 `planCaptureMerge` / `captureMergeNote`，
 * 没有第二份变量名校验或提示词。
 *
 * 绝不调用任何保存/运行端点，也不自动落库（Global Constraints）。
 */
import {
  captureMergeNote, planCaptureMerge,
} from './bankOpFormApply.ts'

export interface BankOpCaptureDraftPayload {
  suggestions?: unknown[] | null
}

export interface BankOpCaptureDraftsDeps {
  readonly: boolean
  existing: { var?: string | null }[] | null | undefined
  addRule: (rule: { var: string; path: string }) => void
  focusCaptureArea: () => void
  /** kind 只决定展示级别；文案本身来自 captureMergeNote。 */
  notify: (message: string, kind: 'success' | 'warning') => void
}

export interface BankOpCaptureDraftsResult {
  added: number
  skipped: number
  conflictNames: string[]
  invalidNames: string[]
}

export function applyBankOpCaptureDrafts(
  payload: BankOpCaptureDraftPayload,
  deps: BankOpCaptureDraftsDeps,
): BankOpCaptureDraftsResult {
  if (deps.readonly) {
    return { added: 0, skipped: 0, conflictNames: [], invalidNames: [] }
  }
  const plan = planCaptureMerge(deps.existing, payload.suggestions)
  for (const r of plan.rows) {
    if (r.action === 'add') deps.addRule({ var: r.var, path: r.path })
  }
  if (plan.added > 0) deps.focusCaptureArea()
  const note = captureMergeNote(plan)
  if (note) deps.notify(note, plan.skipped > 0 ? 'warning' : 'success')
  return {
    added: plan.added,
    skipped: plan.skipped,
    conflictNames: plan.conflictNames,
    invalidNames: plan.invalidNames,
  }
}
