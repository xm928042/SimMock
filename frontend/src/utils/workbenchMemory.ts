/**
 * 记住「每个项目上次看的接口 + 响应模板」，供侧栏「工作台」返回时精确还原。
 *
 * ## 为什么需要它
 *
 * 侧栏的「工作台」入口是**固定目标** `workbench-home`。而接口详情在
 * `workbench-api/:apiId`、选中的响应模板靠 `?exampleId=` 承载。于是：
 * 点「资源库」→ 再点「工作台」，会回到**空态**，上次看的那张卡片没了。
 *
 * 那两个值本来就在 URL 里（`onSwitchExample` 会把 `?exampleId=` 同步进 URL），
 * 所以这里只需要在**离开接口详情时**把当时的 (apiId, exampleId) 记下来，
 * 由侧栏「工作台」读回去。不另造状态源，URL 仍是唯一真相。
 *
 * ## 约定（与 AppShell 的 rememberedProjectId 同一套）
 *
 * - `localStorage` + `simmock.` 前缀（无痕模式写失败可忽略，故 try/catch）
 * - **按项目分键**而不是存一个大 JSON：免得一个项目的坏数据牵连全部
 * - 读出来必须重新校验类型 —— 存的是 JSON，用户/旧版本可能留下任意形状
 */

/** 上次的位置。`exampleId` 为 null 表示「当时是默认模板，没选过具体某张」。 */
export interface WorkbenchSelection {
  apiId: number
  exampleId: number | null
}

const KEY_PREFIX = 'simmock.workbench.sel.'

function keyOf(projectId: number): string {
  return KEY_PREFIX + projectId
}

/** 正整数校验：路由参数与 localStorage 都可能给出 `NaN` / 负数 / 小数。 */
function positiveInt(v: unknown): number | null {
  const n = Number(v)
  return Number.isInteger(n) && n > 0 ? n : null
}

/**
 * 读某个项目上次的位置。**损坏或不合法一律当「没有记录」**——
 * 侧栏据此退回 `workbench-home`，那是安全的一侧（空态而非错位）。
 */
export function readSelection(projectId: number | null | undefined): WorkbenchSelection | null {
  const pid = positiveInt(projectId)
  if (pid === null) return null
  try {
    const raw = localStorage.getItem(keyOf(pid))
    if (!raw) return null
    const o = JSON.parse(raw) as unknown
    if (typeof o !== 'object' || o === null) return null
    const rec = o as Record<string, unknown>
    const apiId = positiveInt(rec.apiId)
    if (apiId === null) return null
    // exampleId 允许 null（=当时没选具体模板），但不允许非法的非空值
    const exampleId = rec.exampleId == null ? null : positiveInt(rec.exampleId)
    return { apiId, exampleId }
  } catch {
    return null
  }
}

/** 记下当前位置。`apiId` 非法时**不写**（避免把侧栏指向一个不存在的接口）。 */
export function writeSelection(
  projectId: number | null | undefined,
  sel: { apiId: number; exampleId?: number | null },
): void {
  const pid = positiveInt(projectId)
  const apiId = positiveInt(sel?.apiId)
  if (pid === null || apiId === null) return
  const exampleId = sel.exampleId == null ? null : positiveInt(sel.exampleId)
  try {
    localStorage.setItem(keyOf(pid), JSON.stringify({ apiId, exampleId }))
  } catch {
    /* 无痕模式等写失败可忽略 */
  }
}

/** 清掉某个项目的记录（接口被删等场景用）。 */
export function clearSelection(projectId: number | null | undefined): void {
  const pid = positiveInt(projectId)
  if (pid === null) return
  try {
    localStorage.removeItem(keyOf(pid))
  } catch {
    /* 忽略 */
  }
}