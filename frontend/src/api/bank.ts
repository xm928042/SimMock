/**
 * 数据银行 API（数据源 / 操作资产 / 变量 / AI 助手）。
 *
 * 数据银行 = Postman 变量管理器的增强版：
 * - 数据源：数据库连接配置（密码只写不读）
 * - 操作：db_query（只读 SELECT）/ http_request，可配 JSONPath 捕获规则
 * - 变量：两个命名空间 —— 项目级 ${vars.global.xxx}、接口级 ${vars.interface.xxx}；
 *   操作捕获写回的变量按捕获规则的 scope 落层（**默认 interface**，勾「全局」才进 global）
 */
import type { BodyFormRowWire } from '@/utils/httpBodyFormat'
import api from './client'

export type DbType = 'mysql' | 'postgres' | 'sqlite' | 'redis'

export interface DataSource {
  id: number
  name: string
  db_type: DbType
  host: string
  port: number | null
  database_name: string
  username: string
  description?: string | null
  has_password: boolean
  /** 来源：system=系统预设授权物化（只读），project=项目自建 */
  source: 'system' | 'project'
  preset_id?: number | null
  /** 系统行：预设是否启用；项目行恒为 null */
  preset_enabled?: boolean | null
  /** 系统行：预设是否已配置密码；项目行恒为 null */
  preset_has_password?: boolean | null
  is_enabled?: boolean
}

export interface DataSourcePayload {
  name: string
  db_type?: DbType
  host: string
  port?: number | null
  database_name: string
  username: string
  password?: string
  password_cipher?: string
  key_id?: string
  description?: string | null
  is_enabled?: boolean
}

export interface CaptureRule {
  var: string
  /**
   * JSONPath，如 `$.data.token`。
   *
   * 起**可空**（规格 §2.1）：与 `regex` 至少填一个。
   * 两种填法：只填 path（存量，行为不变）/ 只填 regex（新增，正则跑在整段
   * 零缩进规范文本 `T` 上，多命中 → 列表）/ 两者都填（先 path 再 regex）。
   * 存量规则全都带 path，**不需要数据迁移**。
   */
  path?: string | null
  /** interface=接口级（本接口持久值 + 本次请求期捕获）；global=项目级（写回数据银行，
   *  `${vars.global.*}` 引用）。前端表单里由「全局」复选框承载，回显见 opCaptureRules。 */
  scope?: 'interface' | 'global'
  /**
   * 可选子串捕获：只填 path 时对 path 取到的**字符串**再跑一次正则，
   * 取第 1 个捕获组（无捕获组取整个匹配，**只出一个结果**）；不填 path 时则是
   * 跑在整段规范文本 `T` 上并**取全部命中**。不填 = 纯 JSONPath。
   */
  regex?: string | null
}

export interface BankOperation {
  id: number
  name: string
  op_type: 'db_query' | 'http_request'
  datasource_id?: number | null
  sql_text?: string | null
  http_method?: string | null
  http_url?: string | null
  http_headers?: Record<string, string> | null
  http_body?: string | null
  /** 正文格式（0047）。NULL = raw（改造前的唯一形态，存量行都是这个） */
  http_body_format?: 'none' | 'urlencoded' | 'raw' | 'form_data' | 'binary' | null
  /** raw 的子类型；NULL = json */
  http_raw_type?: 'json' | 'text' | 'xml' | null
  /** x-www-form-urlencoded 的有序行 */
  http_urlencoded?: BodyFormRowWire[] | null
  /** form-data 的有序行（type=file 的行按 asset_id 从资产库取字节） */
  http_form_data?: BodyFormRowWire[] | null
  /** binary 正文取自哪个资产 */
  http_body_asset_id?: number | null
  capture_rules?: CaptureRule[] | null
  timeout_ms: number
  max_rows: number
  /** 写入开关；开后仅允许自建源单条 DML，试运行走红框确认 */
  is_write: boolean
  description?: string | null
}

export interface OperationRunResult {
  op_type: string
  result: unknown
  capture: Record<string, unknown>
  /**
   * 本次有多少条捕获规则因**请求预算耗尽**被短路（值按未命中处理）。
   * 0 / 缺省 = 没有发生短路。用于区分"真的没捕获到"与"预算不够、根本没跑"
   * 两者在 capture 里都是 null。
   */
  capture_skipped?: number
  /**
   * 本次写入的**全局**变量名 → 值。**仅当调用 runOperation 时传了
   * `write_project_vars: true` 才可能有值**；否则恒为空对象。
   */
  written_vars?: Record<string, unknown>
  /** 因值超限等原因**未**写入的**全局**变量：[{name, reason}]，同上受该开关约束。 */
  skipped_vars?: { name: string; reason: string }[]
  /**
   * 本次写入的**接口级**变量名 → 值。
   * **只要传了 `api_id` 就可能有值**，不需要 write_project_vars
   * 「带 api 上下文」等价于「这些捕获有所属接口」，接口级落库与全局写入解耦。
   */
  interface_written_vars?: Record<string, unknown>
  /** 因值超限等原因**未**写入的**接口级**变量：[{name, reason}]。 */
  interface_skipped_vars?: { name: string; reason: string }[]
}

export interface BankVariable {
  id: number
  name: string
  value?: string | null
  scope: 'global' | 'interface'
  /**
   * 接口级变量挂在哪个接口；global 行为 null。
   * `scope`/`api_id` 是接口级变量的**身份**（两元组，两个命名空间允许同名），
   * 少任何一个都分不出"这个值属于哪个命名空间"。
   */
  api_id?: number | null
  /** 接口名（后端 join 带出，列表展示用）；global 行为 null。 */
  api_name?: string | null
  description?: string | null
  /** 来源（只读；后端暂未返回时按“手动”展示） */
  source?: string | null
  updated_at?: string | null
}

// ---- 数据源 ----
export function listDataSources(projectId: number) {
  return api.get<DataSource[]>(`/api/v1/projects/${projectId}/datasources`)
}
export function createDataSource(projectId: number, payload: DataSourcePayload) {
  return api.post<DataSource>(`/api/v1/projects/${projectId}/datasources`, payload)
}
export function updateDataSource(projectId: number, id: number, payload: Partial<DataSourcePayload>) {
  return api.put<DataSource>(`/api/v1/projects/${projectId}/datasources/${id}`, payload)
}
export function deleteDataSource(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/datasources/${id}`)
}
export function testDataSource(projectId: number, id: number) {
  return api.post<{ ok: boolean; detail: unknown }>(
    `/api/v1/projects/${projectId}/datasources/${id}/test`,
  )
}

// ---- 操作资产 ----
/**
 * 操作列表的**分页信封**。与后端 `schemas/bank.py::OperationPage`
 * 同形，与 `BankVariableList` / `assets.ts::AssetList` 口径一致。
 *
 * ⚠️ **响应从 `BankOperation[]` 变成 `{items,total}`**（破坏性变更）。
 * 两个消费者（`DataBankDrawer.vue` / `ExampleEditor.vue`）都必须读 `.data.items`，
 * 直接把 `.data` 当数组用的话，运行时是一个对象，`rows.value = data` 之后表格
 * 整个空掉 —— 而且**不报错**，是最难查的那种坏。
 *
 * `total` 是**筛选后的总数**（服务端分页），不是当页条数；拿它驱动分页器，
 * 别用 `items.length`。
 */
export interface OperationList {
  items: BankOperation[]
  total: number
}

/**
 * 操作列表查询条件。与 `VariableListQuery` 同款对象形：位置参数再加两个就会变成
 * `listOperations(pid, 2, false, 3, 'x')` 这种「两个布尔挨着两个数字」的调用，
 * 传错顺序编译不报错、运行时安静地查错页。
 */
export interface OperationListQuery {
  /** 从 1 起。越界（0 / 负数 / 超 MAX_PAGE）是 422，不是「静默回第一页」。 */
  page?: number
  /** 每页条数，后端上限 200。不传用后端默认 20。 */
  pageSize?: number
  /** 按名称/SQL/URL/备注模糊搜索（后端四字段 OR，`%` / `_` 按字面匹配）。 */
  keyword?: string
  /** 按类型精确筛选；不传 = 全部。 */
  opType?: 'db_query' | 'http_request'
}

/**
 * 操作列表。`keyword` 空串一律不发（`|| undefined`）：后端 `if keyword:` 判的是
 * 「有值」，发空串与不发等价，但排障时请求 URL 里那个 `keyword=` 会让人以为筛了
 * 个空串。`opType` 同理。
 *
 * ⚠️ **筛选在服务端**，不要在前端对 `items` 再过滤一遍：前端只有当前这一页，
 * 过滤它等于「只在第 1 页里搜」，而分页器上的 total 还是未筛前的数。
 */
export function listOperations(projectId: number, query: OperationListQuery = {}) {
  const { page = 1, pageSize = PAGE_SIZE, keyword, opType } = query
  return api.get<OperationList>(`/api/v1/projects/${projectId}/bank-operations`, {
    params: {
      page,
      page_size: pageSize,
      keyword: keyword || undefined,
      op_type: opType || undefined,
    },
  })
}
export function createOperation(projectId: number, payload: Partial<BankOperation>) {
  return api.post<BankOperation>(`/api/v1/projects/${projectId}/bank-operations`, payload)
}
export function updateOperation(projectId: number, id: number, payload: Partial<BankOperation>) {
  return api.put<BankOperation>(`/api/v1/projects/${projectId}/bank-operations/${id}`, payload)
}
/**
 * 单个操作的**未脱敏**读取，**只供编辑器回填**。
 *
 * 列表（listOperations）把 http_headers 的每个值掩码成 "***"（公开项目里任何
 * 登录用户都能读），拿列表行回填编辑器再保存 = 把用户所有密钥头静默写成
 * "***"。所以编辑必须走这个口（后端挂在写权限上，没有写权限 403）。
 * 失败时调用方应回退到列表行，别把弹窗卡住。
 */
export function getOperation(projectId: number, id: number) {
  return api.get<BankOperation>(`/api/v1/projects/${projectId}/bank-operations/${id}`)
}
export function deleteOperation(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/bank-operations/${id}`)
}
/**
 * 试运行：真实执行并返回结果 + JSONPath 捕获。
 * `request_ctx` 可选，缺省时**不发 body**。
 * 形态见后端 OpRunRequest：query / headers / body / path / method，可选 response。
 *
 * ## options
 *
 * 三个开关各由调用方决定，签名收成一个 options 对象而不是继续加位置参数
 * 三个调用点（BankOpDialog / DataBankDrawer / ExampleEditor）各写各的位置参数
 * 迟早会串位（`(pid, id, ctx, true)` 里那个 true 是什么，读代码时看不出来）。
 *
 * `write_project_vars`：把 **scope=global** 的捕获写回全局变量。
 * **默认不发，必须显式传 true** —— /run 另有 DataBankDrawer 的「运行」与
 * ExampleEditor 的「测试这一步」两个调用方，它们都只想看结果，不该顺手改掉
 * 项目级共享变量。只有 BankOpDialog 的写入按钮传 true。
 * `api_id`：调用方的 **api 上下文**。带了它，后端就写**接口级**变量（无需
 * write_project_vars，两者解耦）；不带则降级为纯预览（WorkbenchView 那条
 * 全局入口路径）。**null / undefined 都不发这个键**：后端判据是
 * `body.api_id is not None`，两者等价，不发让排障时 body 干净。
 */
export function runOperation(
  projectId: number, id: number,
  options?: {
    request_ctx?: Record<string, unknown> | null
    write_project_vars?: boolean
    api_id?: number | null
  },
) {
  const body: Record<string, unknown> = {}
  if (options?.request_ctx) body.request_ctx = options.request_ctx
  if (options?.write_project_vars) body.write_project_vars = true
  if (options?.api_id != null) body.api_id = options.api_id
  return api.post<OperationRunResult>(
    `/api/v1/projects/${projectId}/bank-operations/${id}/run`,
    Object.keys(body).length ? body : undefined,
  )
}

/** 行数预览：返回操作将读/写多少行，不真实改库（写操作走 COUNT 派生）。 */
export function countBankOperation(
  projectId: number, opId: number,
  requestCtx?: Record<string, unknown> | null,
  apiId?: number | null,
) {
  return api.post<{ count: number }>(
    `/api/v1/projects/${projectId}/bank-op-count`,
    {
      op_id: opId,
      ...(requestCtx ? { request_ctx: requestCtx } : {}),
      // 含 `${vars.interface.*}` 的写操作，COUNT 不带 api_id 会 400。
      ...(apiId != null ? { api_id: apiId } : {}),
    },
  )
}

/* JSONPath 即时求值。`regex` 可选：对取到的字符串再抠一段。 */
export function testJsonPath(
  projectId: number, sample: string, path: string, regex?: string,
) {
  return api.post<{ values: unknown[] }>(
    `/api/v1/projects/${projectId}/bank-jsonpath-test`,
    // 空串 = 不传：后端 `if body.regex` 判的是「有值」，传空串与不传等价，
    // 但 body 里多个空字段会让排障时看到的请求体与界面上的"没填正则"对不上。
    { sample, path, ...(regex ? { regex } : {}) },
  )
}

/**
 * 草稿试运行：跑**未保存**的操作，不落库。
 *
 * 写操作两段式（`is_write=true`）：第一次只 `derive_count_sql` 计数、
 * **绝不执行**，回 `need_confirm:true` + `confirm_token`；用户确认后重发同一
 * 请求并带 `confirm_write:true, confirm_token` 才真执行（票据一次性，
 * 重放 409）。所以 `confirm_token` 与 `confirm_write` 只在**第二次**那一发里给。
 */
export interface OperationPreviewPayload {
  op_type: 'db_query' | 'http_request'
  datasource_id?: number | null
  sql_text?: string | null
  http_method?: string | null
  http_url?: string | null
  http_headers?: Record<string, string> | null
  http_body?: string | null
  /** 正文格式五列（0047）：草稿试运行必须带上，否则配好的 form-data 会按 raw 发 */
  http_body_format?: 'none' | 'urlencoded' | 'raw' | 'form_data' | 'binary' | null
  http_raw_type?: 'json' | 'text' | 'xml' | null
  http_urlencoded?: BodyFormRowWire[] | null
  http_form_data?: BodyFormRowWire[] | null
  http_body_asset_id?: number | null
  capture_rules?: CaptureRule[] | null
  timeout_ms: number
  max_rows: number
  is_write: boolean
  confirm_write?: boolean
  confirm_token?: string | null
  request_ctx?: Record<string, unknown> | null
  /**
   * 调用方的 api 上下文：草稿试运行里 `${vars.interface.*}` 的值
   * 按它取。null/undefined 都不发键（与 runOperation 同口径）。
   */
  api_id?: number | null
  /**
   * 草稿可无名（null → 后端落成「草稿操作」）。只影响**日志**：进 HTTP 失败
   * 路径的 logger 与 request_logs 的 steps_detail[].op_name。
   * **不在红框文案里** —— 红框只讲表名与影响行数。
   */
  op_name?: string | null
}

export interface OperationPreviewResult {
  op_type: string
  /** 写操作确认前是 null（只回计数，不回结果） */
  result: unknown
  capture: Record<string, unknown>
  /* 本次因请求预算耗尽被短路的规则条数（0 = 没有发生短路）。 */
  capture_skipped?: number
  need_confirm: boolean
  /** 写操作预估影响行数；count_unavailable 时为 null */
  affected_rows: number | null
  /** true = 该语句计不出行数（INSERT 等），红框走「未知」文案 */
  count_unavailable: boolean
  confirm_token: string | null
}

export function previewOperation(projectId: number, payload: OperationPreviewPayload) {
  return api.post<OperationPreviewResult>(
    `/api/v1/projects/${projectId}/bank-operations/preview`,
    payload,
    // 错误不弹 toast：规格 §4.1 要求留在 Code 卡里红条展示，
    // toast 会在红条出现的同时把它盖掉（或直接消失）。
    { silent: true },
  )
}

/* 操作被哪些模板引用 + 变量被引用次数。 */
export interface BankUsage {
  operations: { op_id: number; used_by: { api_id: number; example_id: number; name: string }[] }[]
  variables: { name: string; used_by_count: number }[]
}
export function getBankUsage(projectId: number) {
  return api.get<BankUsage>(`/api/v1/projects/${projectId}/bank-usage`)
}

// ---- 变量 ----
/**
 * 变量列表的**分页信封**。与后端 `schemas/bank.py::VariablePage`
 * 同形，与 `assets.ts::AssetList` 口径一致。
 *
 * ⚠️ **响应从 `BankVariable[]` 变成 `{items,total}`**（破坏性变更）。两个前端
 * 消费者（`ProjectVarsView.vue` / `DataBankDrawer.vue`）都必须读 `.data.items`，
 * 直接把 `.data` 当数组用的话，运行时是一个对象，`rows.value = data` 之后表格
 * 整个空掉 —— 而且**不报错**，是最难查的那种坏。
 *
 * `total` 是**筛选后的总数**（服务端分页，见规格 §3.1），不是当页条数；
 * 但它不等于前端能自己数出来的条数，所以拿它驱动分页器，别用 `items.length`。
 */
export interface BankVariableList {
  items: BankVariable[]
  total: number
}

/** 与后端列表默认页长一致。改这里要同步改后端默认值，否则每页条数会错位。 */
export const PAGE_SIZE = 20

/** 后端 `app/utils/pagination.py` 的 `MAX_PAGE`：page 上界。前端做钳制，避免打 422。 */
export const MAX_PAGE = 1_000_000

/** 后端 `page_size` 上界。拉明文时按这个值一把拉满（见 ProjectVarsView 的 ensurePlaintext）。 */
export const MAX_PAGE_SIZE = 200

/**
 * 变量列表查询条件。
 *
 * 与 `assets.ts::AssetListQuery` 同理改成对象：位置参数再加两个就会变成
 * `listVariables(pid, false, true, 3, 'x')` 这种「两个布尔挨着两个数字」的调用，
 * 传错顺序编译不报错、运行时安静地查错页。
 */
export interface VariableListQuery {
  /** 从 1 起。越界（0 / 负数 / 超 MAX_PAGE）是 422，不是「静默回第一页」。 */
  page?: number
  /** 每页条数，后端上限 200。不传用后端默认 20。 */
  pageSize?: number
  /** 按**变量名**模糊搜索（后端转义后 LIKE，`%` / `_` 按字面匹配）。 */
  keyword?: string
  /** 按**来源**精确筛选（后端等值匹配）。不传 = 全部。 */
  source?: string
  /**
   * 按**作用域**筛选。不传 = `'global'`
   * 这是后端写死的硬契约，三个既有调用方（ProjectVarsView 两张表、
   * 变量预填、DataBankDrawer 全局 Tab）要的都是项目级。
   * `'interface'` 必须同时给 `apiId`，否则后端 **400**（接口级变量的身份是
   * (api, name) 两元组，没给 api 就没有"这批是不是该接口的"可言）。
   */
  scope?: 'global' | 'interface'
  /**
   * 接口 id。**只在 `scope === 'interface'` 时发送**（见下方 `listVariables`）：
   * 后端对「非 interface 却带 api_id」也是 400，宁可直接不发。
   */
  apiId?: number
  /**
   * true 时后端把 `value` **原位改写**为掩码（前3+***，短值全掩码），不另加字段。
   * false / 不传 = 拉明文（要成员权限，403）。
   */
  masked?: boolean
  /** true 时跳过全局错误 toast，调用方自己提示（如「查看」明文 403）。 */
  silent?: boolean
}

/**
 * 变量列表。masked / silent 的语义见 `VariableListQuery`。
 *
 * ⚠️ `keyword` 空串一律不发（`|| undefined`）：后端 `if keyword:` 判的是「有值」，
 * 发空串与不发等价，但排障时请求 URL 里那个 `keyword=` 会让人以为筛了个空串。
 */
export function listVariables(projectId: number, query: VariableListQuery = {}) {
  const {
    page = 1, pageSize = PAGE_SIZE, keyword, source,
    scope, apiId, masked = false, silent = false,
  } = query
  return api.get<BankVariableList>(`/api/v1/projects/${projectId}/bank-variables`, {
    params: {
      page,
      page_size: pageSize,
      keyword: keyword || undefined,
      // ⚠️ 空串不能发：后端对空串是 `source = ''`，一条都不返回，
      source: source || undefined,
      // scope 缺省不发 = 后端按 global 处理（等价，但少一个会被人误读的键）。
      scope: scope || undefined,
      // ⚠️ api_id **只在 interface 时发**：后端对「global + api_id」直接 400
      //   （静默忽略一个筛选条件会让用户以为筛过了）。发它就要带上 scope。
      api_id: scope === 'interface' ? (apiId ?? undefined) : undefined,
      masked: masked ? true : undefined,
    },
    silent,
  })
}

/**
 * 补全用的变量名册：只要名字与说明，**不带 value**。
 *
 * 与 listVariables 的两点差别都是为补全服务的：不返回 value（掩码口径，
 * 变量常存 token），且不分页（list_variables 的 page_size 上限 200，会被墙）。
 * 后端见 routers/bank.py::list_variable_names。
 *
 * 可选 `apiId`。带上它时后端额外返回 `interface_items`（该接口的
 * 持久变量名 + 有效 pre_steps 的捕获名）；`items` 仍是项目级全集，与 apiId 无关。
 */
export function listBankVarNames(projectId: number, apiId?: number | null) {
  return api.get<{
    items: { name: string; description: string | null; source: string; updated_at: string | null }[]
    interface_items?: { name: string; description: string | null; source: string; updated_at: string | null }[]
  }>(`/api/v1/projects/${projectId}/bank-variables/names`, {
    // 空值不发：undefined 表示「不带」，apiId=0 不是一个合法接口 id。
    params: { api_id: apiId ?? undefined },
  })
}

/**
 * 取变量来源的**固定枚举**（手动 / 自动写入）。
 *
 * 翻转：这个函数原先取的是「本项目实际出现过的 source」（distinct），
 * 前端注释还写着「不能硬编码」。那条理由的前提是 source 不是固定枚举 —— 而来源
 * 已收窄成受控枚举（后端 `app/models/bank_variable.py` 顶部有完整理由），前提
 * 就没了：动态取在项目没有接口写回的变量时，下拉只剩「手动」一项，筛选等于失效。
 *
 * 起**前端已不再调用它**（来源下拉改走 utils/varSource.ts 的固定
 * 枚举）：本端点返回的是后端的中文原值，而调用方既要拿它当筛选参数（必须中文）
 * 又要把它当 option label 显示（英文界面下必须是英文）—— 一个值两种身份，
 * 任何一侧的翻译都会让另一侧失效。端点保留：后端测试仍以它锁定「空库也返回
 * 两项 / 不泄操作名」这条契约，且它是对外 API 的既有形状，删它要改文档。
 */
export function listVariableSources(projectId: number) {
  return api.get<{ items: string[] }>(
    `/api/v1/projects/${projectId}/bank-variables/sources`,
  )
}

// ---- 接口级变量 ----
/**
 * 接口级变量：绑定到具体接口（api）的变量，作用域 `scope='interface'`。
 * 与全局变量并列，是数据银行「变量」Tab 的第二个子列表。引用时不带
 * `global.` / `project.` 前缀。
 *
 * ## 没有独立的请求函数
 *
 * 这里原先有一个 `listInterfaceVariables` **stub（恒返回空信封）**，等"另一个
 * agent 落地底层"。底层已就绪，且落地的正是当时推荐的**契约 A**：接口级列表
 * 与全局列表是**同一个端点**（`GET /bank-variables`），只差 `scope='interface'`
 * + `api_id` 两个参数。
 *
 * 所以 stub 删掉、不再另写一个包装函数：接口 Tab 直接
 * `listVariables(projectId, { scope: 'interface', apiId })`。多一层包装的代价是
 * **两处参数表会漂**——`apiId` 的「只在 interface 时发」这条规则已经在
 * `listVariables` 里写死（后端对 global+api_id 直接 400），包装函数再拼一遍
 * 参数就是第二个真相源。行的形状也用 `BankVariable`（它本就有 `api_id`/
 * `api_name` 两个字段），不再维护一套同形不同名的 `InterfaceVariable`。
 */

export function createVariable(projectId: number, payload: Partial<BankVariable>) {
  return api.post<BankVariable>(`/api/v1/projects/${projectId}/bank-variables`, payload)
}
export function updateVariable(projectId: number, id: number, payload: Partial<BankVariable>) {
  return api.put<BankVariable>(`/api/v1/projects/${projectId}/bank-variables/${id}`, payload)
}
export function deleteVariable(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/bank-variables/${id}`)
}

/** 批量删除的逐条结果。变量的失败原因只可能是「不存在 / 已被删」。 */
export interface BankVariableBatchDeleteResult {
  deleted: number[]
  /** reason 的中文原文（保留给知识库与中文界面）；reason_key 是它的 i18n 键 */
  failed: { id: number; reason: string; reason_key?: string }[]
}

/** 批量删除变量（后端逐条删、逐条记账，不整批原子）。 */
export function batchDeleteVariables(projectId: number, ids: number[]) {
  return api.post<BankVariableBatchDeleteResult>(
    `/api/v1/projects/${projectId}/bank-variables/batch-delete`,
    { ids },
  )
}

// ---- AI 配置（数据银行 AI 供应商配置段共用类型） ----

// ---- 数据银行 · AI 供应商配置（拍平后：本项目配置 + 被授系统行统一列表） ----
export interface AIThinkingMeta {
  supported?: boolean
  format?: string
  preferred?: string
}

export type AIProbeMode = 'auto' | 'models' | 'chat'

export type AIProtocol = 'openai_chat' | 'anthropic' | 'openai_responses'


export interface AIConfig {
  id: number
  scope: 'public' | 'project' | 'system'
  project_id?: number | null
  /**
   * 统一列表的行来源：system=被授系统配置（只读：可调启用与默认，不可改/删/测），
   * project=本项目配置（全功能）。缺省时按旧影子行兼容判断。
   */
  origin?: 'system' | 'project'
  name: string
  base_url: string
  model: string
  probe_mode: AIProbeMode
  api_format: AIProtocol
  proxy_url?: string | null
  timeout_s: number
  /** token 预算**生效值**（后端回显：没配 → 4000）。非 null 即当前基准。 */
  max_tokens?: number
  remark?: string | null
  is_active: boolean
  has_key: boolean
  has_hosted_key?: boolean
  priority?: number | null
  is_enabled?: boolean
  thinking_meta?: AIThinkingMeta | null
  input_price_per_1m?: number | null
  output_price_per_1m?: number | null
}

export interface AIConfigPayload {
  name: string
  scope: 'public' | 'project'
  project_id?: number | null
  base_url: string
  api_key?: string
  model: string
  probe_mode?: AIProbeMode
  api_format?: AIProtocol
  proxy_url?: string | null
  timeout_s?: number
  remark?: string | null
  activate?: boolean
}
