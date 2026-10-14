/**
 * 模板调试相关接口。
 *
 * 这些接口给"模板编辑器 + 函数库 + 用户手册"几个面板用，
 * 不直接对接 Mock 引擎本身——Mock 引擎的渲染发生在 mock 入口路由。
 */
import type { AxiosRequestConfig } from 'axios'
import api from './client'

export interface RequestCtx {
  method?: string
  path?: string
  headers?: Record<string, any>
  query?: Record<string, any>
  body?: string | null
  path_params?: Record<string, any>
  client_ip?: string | null
}

/**
 * 一条快照在预览里的身份与新鲜度（后端 capture_cache 产出）。
 *
 * `stale=true` = 配置指纹对不上，这份值是**改之前**的配置跑出来的。
 * 这不是可选装饰：不标就等于让用户相信一条**测过但没测当前这一条**的
 * 规则（本项目在 BankOpDialog.applyPreview 上已经吃过一次这种亏）。
 */
export interface PreviewSnapshotOp {
  operation_id: number
  op_name: string
  /** epoch 秒（后端存 BIGINT，避��� datetime 双库方言差异） */
  captured_at: number
  vars: string[]
  stale: boolean
}

export interface PreviewSnapshot {
  used: boolean
  /** 任一命中的操作配置已改 → 整体标「配置已改」 */
  stale: boolean
  ops: PreviewSnapshotOp[]
  /**
   * B 方案回退：这些变量的值来自变量表当前值，不是上次捕获快照
   * （甚至可能根本没有快照）。前端要加一句提示，别让人把预览值
   * 当成真实请求会拿到的值。
   */
  fallback?: string[]
}

export interface PreviewResult {
  ok: boolean
  mode: 'json' | 'text' | string
  output?: string | null
  error?: { code: string; message: string; path?: string | null } | null
  /** 传了 project_id 才有；渲染失败时也会回传（用户同样要知道值有多旧） */
  snapshot?: PreviewSnapshot | null
}

export interface ValidateIssue {
  level: 'error' | 'warning'
  code: string
  message: string
  path?: string | null
  // 1-based 行 / 列 / 区间，给编辑器 setMarkers 用
  line?: number | null
  column?: number | null
  end_line?: number | null
  end_column?: number | null
}

export interface ValidateResult {
  ok: boolean
  mode: string
  issues: ValidateIssue[]
}

export interface TryResult {
  ok: boolean
  value?: any
  type?: string | null
  error?: { code: string; message: string; path?: string | null } | null
}

export interface FunctionMeta {
  name: string
  category: string
  signature: string
  description: string
  example: string
  returns: string
  /**
   * 面板行为开关：
   * - `expr`（缺省）：合法表达式，给「试运行」「插入」两个按钮
   * - `snippet`：JSON 结构级片段（`$if` / `$repeat` 等），**不给按钮** ——
   *   插到光标处插进去就是语法错；「试运行」也只会**假成功**
   *   （`/template/try` 走 eval_expression，把它当 dict 字面量求值后原样回显）
   *
   * ⚠️ **可选**：后端 407 条里只有 22 条带这个键；另外 385 条没有 ——
   * 346 条由 faker_doc 批量生成，39 条手写在 manual.py 里（random / time /
   * encode / http / id / utils），**不只是 faker 分类**。
   * 读侧必须按缺省（expr）处理，不能假设它一定存在。
   */
  kind?: 'expr' | 'snippet'
}

export interface FunctionsResp {
  categories: { key: string; label: string }[]
  functions: FunctionMeta[]
}

export function previewTemplate(
  payload: {
    template: string
    mode?: 'auto' | 'json' | 'text'
    request?: RequestCtx
    /**
     * 项目 id。**只用来读「上次快照」**（前置步骤捕获值的结构），
     * 让预览能渲染出 `${vars.global.*}` 而不必每次点「试一试」。
     * 缺省 = 不读快照，行为与 2026-10-02 之前逐字一致。
     */
    project_id?: number | null
    /**
     * 接口 id（2026-10-14 一期返工，spec §5.3）。**只用来读该接口的接口级持久值**，
     * 喂进 `${vars.interface.*}` —— 与 `project_id` 并列在顶层，故意**不放进
     * `RequestCtx`**：`RequestCtx` 是「模板里能引用的请求上下文」，而 api_id 是
     * 「读哪一批持久值」的维度（后端 `PreviewRequest.api_id` 有完整理由）。
     * 缺省 = 不读接口级，`${vars.interface.X}` 在预览里判未定义。
     */
    api_id?: number | null
  },
  config?: AxiosRequestConfig,
) {
  return api.post<PreviewResult>('/api/v1/template/preview', payload, config)
}

export function validateTemplate(
  payload: { template: string; mode?: 'auto' | 'json' | 'text' },
  config?: AxiosRequestConfig,
) {
  return api.post<ValidateResult>('/api/v1/template/validate', payload, config)
}

export function tryExpression(payload: {
  expression: string
  request?: RequestCtx
  /**
   * 项目 id：传了才会读快照 + 变量表当前值喂 vars.global，
   * hover 回显 `${vars.global.X}` 才有值可言（2026-10-13 修：
   * 这条路以前不读变量，凡引用全局变量一律报未定义）。
   */
  projectId?: number | null
  /**
   * 接口 id：同 `previewTemplate` 的 `api_id`，取该接口的接口级持久值喂
   * `${vars.interface.X}`（hover 回显那条路）。
   */
  apiId?: number | null
}) {
  return api.post<TryResult>('/api/v1/template/try', {
    ...payload,
    project_id: payload.projectId ?? undefined,
    api_id: payload.apiId ?? undefined,
  })
}

/**
 * 一个可用的假数据语言。
 *
 * `label` 已是后端算好的显示文案（无地区后缀只写语言名、有后缀才加括号），
 * 前端**直接渲染 label**，不要再自己拼「语言（国家）」—— 那套规则依赖
 * 「语言名是否含国名」「是否与同组无后缀项撞名」等判断，抄一份必然分叉。
 */
export interface FakerLocale {
  /** 存进 DB 的值，如 `zh_CN` */
  code: string
  /** 中文名，如 `简体中文`、`德语（德国）` */
  label: string
  /** 该语言自称，如 `Deutsch` —— 搜索要能匹配它 */
  native: string
  /** 语言标记，`${faker_en}` 用它，如 `en` */
  short: string
  /** 非空表示该 locale 已被上游标记废弃，值是替代建议 */
  deprecated: string
}

export interface FakerLocalesResp {
  /** 后端默认语言（当前是 zh_CN） */
  default: string
  locales: FakerLocale[]
}

/**
 * 可用假数据语言清单（项目设置下拉的数据源）。
 *
 * 列表由**后端随 Faker 版本派生**，不是前端硬编码 —— 硬编码会在
 * Faker 升降级后与实际可用集合脱节。
 */
export function listFakerLocales() {
  return api.get<FakerLocalesResp>('/api/v1/template/faker/locales')
}

export function listFunctions(category?: string) {
  return api.get<FunctionsResp>('/api/v1/template/functions', {
    params: category ? { category } : undefined,
  })
}

export function getManual() {
  return api.get<{ format: string; content: string }>(
    '/api/v1/template/manual',
  )
}
