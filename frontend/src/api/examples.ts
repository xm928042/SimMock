/**
 * ApiExample（响应样本）接口。
 *
 * 一个 Api 下挂多个 Example：
 * - is_default=true 的是兜底；没有显式默认时，id 最小的 example 接替默认（后端
 *   select_example 同口径，前端列表也要按这个规则显示"默认"标签）
 * - 其余 example 用 match_headers / match_query 做路由分流
 */
import api from './client'
import type { AxiosRequestConfig } from 'axios'

export interface ApiExample {
  id: number
  api_id: number
  name: string
  match_headers?: Record<string, string | { operator: string; value: string; caseInsensitive?: boolean }> | null
  match_query?: Record<string, string | { operator: string; value: string; caseInsensitive?: boolean }> | null
  match_body?: Record<string, { operator: string; value: string; caseInsensitive?: boolean } | string> | null
  /** 路由模式：all=全部条件同时满足（默认），any=任一条件满足 */
  match_mode?: 'all' | 'any' | null
  /** 路径参数匹配条件：{"id": {"operator": "equalTo", "value": "123"}} */
  match_path_params?: Record<string, string | { operator: string; value: string; caseInsensitive?: boolean }> | null
  // 数据银行前置步骤：渲染前按序执行的操作引用，产出按捕获规则的 scope 落层
  // （**默认 interface** 注入 ${vars.interface.*}，勾「全局」才注入 ${vars.global.*}）
  // required=false 表示失败继续，fallback 为兜底变量
  pre_steps?: { op_id: number; required?: boolean; fallback?: Record<string, unknown> }[] | null
  status_code: number
  response_headers?: Record<string, string> | null
  response_body?: string | null
  // M18 响应格式：与编辑器顶部的 JSON/XML/HTML/Text tab 一一对应
  // 后端会按 显式 Content-Type > response_format > 兜底 json 的优先级派发 CT
  //
  // 新增 asset（B4）：body 是 `asset:<资源id>`（仅静态数字，
  // v1 不支持插值），运行时按该资源当前的 kind/mime/delivery 下发。
  // URL 型只 302 不代抓。asset 会让上面那条优先级**反转**（见规格 §6）。
  //
  // ⚠️ `image`（内联 base64，≤64KB）已下线，**别加回来**。
  // 曾经还有一个平行值：它与 asset 在界面上无法区分（都出图），区别只是
  // 「内联本体」vs「引用」，用户必须先想清要哪种才能选对。这个类型是
  // `Literal[*RESPONSE_FORMATS]` 的前端镜像，后端去了 image 而这里留着，
  // 就会出现「新建能选、存进去 422」的分叉。
  response_format?: 'json' | 'xml' | 'html' | 'text' | 'asset' | null

  // 模板级「预览 / 下载」**覆盖**，与资源库那一级（`asset.delivery`）分层。
  // - undefined / null = 跟随资源库（默认，不覆盖）
  // - 'inline' = 这个模板强制预览；'attachment' = 这个模板强制下载
  // 只影响**这一个** example，不回写资源库；资源库改设置时继承的模板跟着变，
  // 显式覆盖的不变 —— 这正是要三态而不是两态开关的原因（见 ExampleEditor.vue）。
  //
  // ⚠️ `| null` 不能省，且**可选标记 `?` 也要留着**：
  // - 少了 `| null`，继承态在 TS 眼里只剩 undefined，而这两者在后端
  //   `body.model_dump(exclude_unset=True)` 下是两件不同的事（见下）。
  // - 写成必填会让所有构造 ApiExample 字面量的地方编译失败，包括后端尚未
  //   上线该字段的存量响应。
  //
  // ⚠️ 「重置为跟随」必须**显式发 `asset_delivery: null`**：`routers/examples.py`
  //   的 update 用 `model_dump(exclude_unset=True)`，**不发这个 key 等于「没改」**，
  //   库里原来的 inline/attachment 原样留着 —— 界面显示「跟随」而库里还是覆盖，
  //   用户刷新后又被改回去，且全程无报错。省略 ≠ 设为 null。
  asset_delivery?: 'inline' | 'attachment' | null

  is_recorded?: boolean

  response_delay: number
  // M17 延迟策略；后端会根据 strategy + delay_min/max 计算实际延迟
  delay_strategy?: 'none' | 'fixed' | 'random_max' | 'random_range' | 'weak_network'
  delay_min?: number | null
  delay_max?: number | null
  is_default: boolean
  sort_order?: number
  created_at?: string
}

export function listExamples(apiId: number, config?: AxiosRequestConfig) {
  return api.get<ApiExample[]>(`/api/v1/apis/${apiId}/examples`, config)
}

export function getExample(exampleId: number, config?: AxiosRequestConfig) {
  return api.get<ApiExample>(`/api/v1/examples/${exampleId}`, config)
}

export function createExample(
  apiId: number,
  payload: Partial<ApiExample>,
) {
  return api.post<ApiExample>(`/api/v1/apis/${apiId}/examples`, payload)
}

export function updateExample(
  exampleId: number,
  payload: Partial<ApiExample>,
  source?: 'manual' | 'ai_apply',
  ifMatch?: number | null,
) {
  // source 记入历史版本来源（manual=手动保存 ai_apply=AI 应用）
  // ifMatch：乐观锁，传当前最新 version_no；不传保持 last-write-wins
  const config: AxiosRequestConfig = {}
  if (source) config.params = { source }
  if (ifMatch != null) config.headers = { 'If-Match': `"${ifMatch}"` }
  return api.put<ApiExample>(
    `/api/v1/examples/${exampleId}`,
    payload,
    Object.keys(config).length ? config : undefined,
  )
}

export function deleteExample(exampleId: number) {
  return api.delete(`/api/v1/examples/${exampleId}`)
}

/**
 * 克隆一个 example。
 *
 * 后端会：
 * - 在同 API 下生成不冲突的 name（追加「（副本）」/「（副本）-2」/...）
 * - 复制所有字段
 * - is_default 强制 false，避免破坏「同 API 唯一默认」约束
 */
export function cloneExample(exampleId: number) {
  return api.post<ApiExample>(`/api/v1/examples/${exampleId}/clone`)
}

/** M14：example 命中测试请求体。*/
export interface MatchTestRequest {
  method?: string
  headers: Record<string, string>
  query: Record<string, string>
  body?: string | null
  /** 模拟请求路径，如 /orders/123；传了才提取路径参数 */
  path?: string | null
  /**
   * form-data 预判：把**解析后的行**原样传后端，
   * 由后端按 multipart 语义组装成与真跑同字段集的正文。
   * urlencoded 仍走 `body`（已有序列化字符串），不传这两个字段。
   */
  body_format?: 'none' | 'raw' | 'urlencoded' | 'form_data' | null
  body_rows?: { key: string; value: string; enabled?: boolean; type?: string }[] | null
}

/** M14：命中测试结果。*/
export interface MatchCandidate {
  example_id: number
  example_name: string
  is_default: boolean
  score: number[] | null
  selected: boolean
}

/** 后端逐条件判定结果（match-test.conditions）。 */
export interface MatchConditionResult {
  group: string
  key: string
  operator: string
  /** 条件模板原文（展示「期望值」用，不是渲染后的值） */
  raw: string
  /** 渲染后的期望值；error 非空时为 null */
  rendered: string | null
  actual: string | null
  ok: boolean
  /** `variable_undefined` / `bad_expr` / null */
  error: string | null
  /** 未定义的变量原文 */
  missing: string[]
}

export interface MatchTestResult {
  matches: boolean
  would_be_selected: boolean
  selected_example_id: number | null
  selected_example_name: string | null
  reason: string
  candidates: MatchCandidate[]
  /**
   * 候选模板超过评估上限：true 时结论只基于前 N 条，
   * 必须提示用户"可能还有更精确的模板未参与比较"。后端恒返回该字段。
   */
  candidates_truncated: boolean
  /* 目标模板的逐条件判定：前端不再复刻算子。 */
  conditions: MatchConditionResult[]
}

/**
 * 用模拟的 headers + query 问后端：本 example 在真实 mock 路由里
 * 是否会被选中？后端复用 mock_router 的真实选择逻辑，
 * 结果可直接当成「命中预期」来验证。
 */
export function matchTestExample(
  exampleId: number,
  body: MatchTestRequest,
) {
  return api.post<MatchTestResult>(
    `/api/v1/examples/${exampleId}/match-test`,
    body,
  )
}

/** M19：批量重排序 example。*/
export function reorderExamples(
  apiId: number,
  items: { id: number; sort_order: number }[],
) {
  return api.post(`/api/v1/apis/${apiId}/examples/reorder`, { items })
}

/** 批量删除 example。*/
export function batchDeleteExamples(apiId: number, ids: number[]) {
  return api.post(`/api/v1/apis/${apiId}/examples/batch-delete`, { ids })
}

// ---------------------------------------------------------------------------
// 历史版本：查看 / 回滚
// ---------------------------------------------------------------------------

export interface ExampleVersionMeta {
  id: number
  example_id: number
  version_no: number
  /** create=初始创建 manual=手动保存 ai_apply=AI 应用 rollback=版本回滚 */
  source: string
  created_by: number | null
  created_by_name: string | null
  display_name: string | null
  created_at: string
  body_chars: number
  status_code: number | null
  name: string | null
}

export interface ExampleVersionDetail extends ExampleVersionMeta {
  snapshot: Record<string, unknown>
}

/** 版本列表（新→旧，不含快照体） */
export function listExampleVersions(exampleId: number) {
  return api.get<ExampleVersionMeta[]>(`/api/v1/examples/${exampleId}/versions`)
}

/** 版本详情（完整快照，查看用） */
export function getExampleVersion(exampleId: number, versionNo: number) {
  return api.get<ExampleVersionDetail>(
    `/api/v1/examples/${exampleId}/versions/${versionNo}`,
  )
}

export interface ExampleVersionDiff {
  example_id: number
  base_no: number
  target_no: number
  changes: Array<{ field: string; base: unknown; target: unknown }>
}

/* 两个版本的字段级 diff */
export function diffExampleVersions(exampleId: number, baseNo: number, targetNo: number) {
  return api.get<ExampleVersionDiff>(
    `/api/v1/examples/${exampleId}/versions/${baseNo}/diff/${targetNo}`,
  )
}

/** 回滚到指定版本（返回回滚后的完整 example，已落库） */
export function rollbackExample(exampleId: number, versionNo: number) {
  return api.post<ApiExample>(
    `/api/v1/examples/${exampleId}/versions/${versionNo}/rollback`,
  )
}
