/**
 * 后端 `match-test.conditions` → 「试一试」逐条判定行（DryRow）的**唯一**映射。
 *
 * ## 为什么前端不再自己算命中
 *
 * 之前 TryRunner 用 `buildDryRows` + `checkDryCond` 在前端复刻
 * 后端的算子语义，body 还写了第二份 JSON dot-path（`resolveDryBodyActual`）。
 * 后端 已经逐条返回 `conditions`（含 ok / actual / error / missing），
 * 且它的 body 解析覆盖 JSON / 表单 / XML 三种格式 —— 前端那份必然漂移。
 * 现在前端只做字段改名：
 *
 * group/key/operator 原样
 * expected ← raw（条件模板原文，**不是** rendered 解析值）
 * actual ← 后端 actual；error 非空时换成调用方给的本地化文案
 * hit ← ok
 *
 * ## error 文案为什么由调用方传入
 *
 * 这个文件是纯函数、可被 node 直测（`scripts/try-dry-rows.test.mts`），
 * 不 import vue-i18n。`error` 是后端枚举代码（`variable_undefined` /
 * `bad_expr`），展示文案（「变量 X 未定义」）属于 UI 语言层，由 TryRunner
 * 通过 `errorText` 回调注入；没有回调时原样显示代码，绝不猜中文。
 *
 * ## disabled 行为什么要兜
 *
 * 后端 `build_condition_results` 已整条省略 disabled 条件（它们不参与匹配，
 * 展示成失败会误导）。这里仍跳过 `enabled === false` 的行：调用方可能把
 * example 的原始条件直接传进来（例如老数据/其它消费面），不跳过就会把
 * 用户已关闭的条件显示成红行。
 */

export type DryGroup = 'headers' | 'query' | 'body' | 'path'

/** 后端 `MatchConditionResult` 的前端形状（api/examples.ts 同名字段对齐）。 */
export interface DryConditionRow {
  group: string
  key: string
  operator: string
  /** 条件模板原文（用于展示期望值）。 */
  raw: string
  /** 渲染后的期望值；仅调试用，映射不消费它。 */
  rendered?: string | null
  actual: string | null
  ok: boolean
  /** 后端错误枚举：`variable_undefined` / `bad_expr` / null。 */
  error?: string | null
  /** 未定义的变量原文（`vars.global.nope` 这种 strip 形态）。 */
  missing?: string[]
  /** 后端不发 disabled 行；防御调用方传入原始条件。 */
  enabled?: boolean
}

/** 「试一试」逐条判定行（保持 2026-10 既有字段，不新增渲染分支字段）。 */
export interface DryRow {
  group: DryGroup
  key: string
  operator: string
  expected: string
  actual: string | null
  hit: boolean
  /**
   * 后端错误代码（可选）：模板用它把「变量错误」与「值不匹配」区分开，
   * 避免非 JSON 请求体时被中性灰标签盖住。null 表示不是变量错误。
   */
  error?: string | null
}

export interface MapConditionsOptions {
  /**
   * 把 error 行换成可读文案。返回 null/undefined 时回退到 error 代码本身。
   * 入参是后端原始行（可读 `missing` / `raw` / `operator`）。
   */
  errorText?: (row: DryConditionRow) => string | null | undefined
}

const GROUPS: readonly DryGroup[] = ['headers', 'query', 'body', 'path']

/**
 * 把后端逐条件结果映射为 UI 行。
 *
 * - `conditions` 缺失（老后端 / 请求失败）→ 空数组，调用方据此隐藏整块；
 * - 单行缺字段按空串/null 兜住，不抛异常（它跑在渲染路径上）；
 * - 完全不做算子求值：`ok` 就是真源。
 */
export function mapConditionsToDryRows(
  conditions: readonly DryConditionRow[] | null | undefined,
  options: MapConditionsOptions = {},
): DryRow[] {
  if (!Array.isArray(conditions)) return []
  const out: DryRow[] = []
  for (const row of conditions) {
    if (!row || row.enabled === false) continue
    const group = (GROUPS as readonly string[]).includes(row.group)
      ? (row.group as DryGroup)
      : 'body'
    const error = row.error ?? null
    let actual: string | null = row.actual ?? null
    if (error) {
      const text = options.errorText?.(row)
      // 回调可能只处理一种 error 代码；返回空则回退到代码本身，绝不显示原文模板
      actual = text ?? error
    }
    out.push({
      group,
      key: String(row.key ?? ''),
      operator: String(row.operator || 'equalTo'),
      expected: row.raw === undefined || row.raw === null ? '' : String(row.raw),
      actual,
      hit: row.ok === true,
      error,
    })
  }
  return out
}
